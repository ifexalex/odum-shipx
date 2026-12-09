"""The storage job bills the cartons still in the warehouse once, however often a note is reissued.

Journey audit CU-02: reissuing an expired release note created a child carrying the
uncollected cartons but left the parent ``expired`` at its full count, and the job
billed ``expired`` notes. Once both were past the grace period the invoice paid for
the cartons twice; once the reissue was collected (pickups are recorded against it)
the parent was billed its full count every day, with no end. A reissue also
restarted the grace period.

Real Postgres as the application role: the job's own query runs, so the recursive
chain and the reissue test are what is checked, not a mock of them.
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest

from tests.db.support import _make_invoice, _rows

pytestmark = pytest.mark.db

_CONFIG = {"enabled": True, "grace_period_days": 14, "daily_fee_per_carton_ngn": "500"}


def _insert_note(
    admin,
    world,
    billing_id: str,
    *,
    days_ago: int,
    cartons: int,
    status: str = "active",
    parent: str | None = None,
    valid_days: int = 14,
) -> str:
    """A release note created ``days_ago`` days back, valid for ``valid_days`` from then."""
    note_id = str(uuid.uuid4())
    created = datetime.now(UTC) - timedelta(days=days_ago)
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO release_note (id, tenant_id, billing_id, customer_id, container_id, reference_number, status, "
            "total_cartons, parent_release_note_id, valid_until, created_at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                note_id,
                world["tenant"],
                billing_id,
                world["customers"][0],
                world["containers"][0],
                f"RN-SF-{note_id[:8]}",
                status,
                cartons,
                parent,
                created.date() + timedelta(days=valid_days),
                created,
            ),
        )
    return note_id


def _pickup(admin, world, note_id: str, cartons: int) -> None:
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO pickup_record (release_note_id, customer_id, tenant_id, cartons_count) VALUES (%s, %s, %s, %s)",
            (note_id, world["customers"][0], world["tenant"], cartons),
        )


def _run_job(world) -> None:
    """Today's run of the job for the test tenant, with storage fees switched on."""
    from services.scheduled import storage_fee

    with (
        patch.object(storage_fee, "_get_storage_fee_config", return_value=_CONFIG),
        patch.object(storage_fee, "publish_event"),
    ):
        storage_fee._process_tenant(world["tenant"])


def _fees(admin, billing_id: str) -> list[tuple]:
    return _rows(
        admin,
        "SELECT cartons_in_storage, amount_ngn FROM storage_fee_log WHERE billing_id = %s ORDER BY accrual_date",
        (billing_id,),
    )


class TestStorageFeeAfterReissue:
    def test_a_reissued_parent_and_its_reissue_bill_the_cartons_once(self, admin, world):
        billing_id = _make_invoice(admin, world)
        parent = _insert_note(admin, world, billing_id, days_ago=40, cartons=10, status="expired")
        _pickup(admin, world, parent, 4)
        # Reissued on day 16, after the parent's valid_until (day 14): 6 cartons left.
        _insert_note(admin, world, billing_id, days_ago=24, cartons=6, parent=parent)

        _run_job(world)

        assert _fees(admin, billing_id) == [(6, Decimal("3000.00"))], "6 cartons left, billed once, not 10 + 6"

    def test_nothing_is_billed_once_the_reissue_is_collected(self, admin, world):
        billing_id = _make_invoice(admin, world)
        parent = _insert_note(admin, world, billing_id, days_ago=40, cartons=10, status="expired")
        child = _insert_note(admin, world, billing_id, days_ago=24, cartons=10, status="picked_up", parent=parent)
        _pickup(admin, world, child, 10)

        _run_job(world)

        assert _fees(admin, billing_id) == [], "the goods are gone; the expired parent must not bill its full count"

    def test_a_reissue_does_not_restart_the_grace_period(self, admin, world):
        billing_id = _make_invoice(admin, world)
        parent = _insert_note(admin, world, billing_id, days_ago=20, cartons=10, status="expired", valid_days=3)
        # Reissued 5 days ago: its own age is inside the grace period, the chain's is not.
        _insert_note(admin, world, billing_id, days_ago=5, cartons=10, parent=parent)

        _run_job(world)

        assert _fees(admin, billing_id) == [(10, Decimal("5000.00"))]

    def test_an_expired_note_that_was_split_but_not_reissued_still_bills_its_own_cartons(self, admin, world):
        """A split child is created while the parent is valid, so it is not mistaken for a reissue."""
        billing_id = _make_invoice(admin, world)
        parent = _insert_note(admin, world, billing_id, days_ago=40, cartons=4, status="expired")
        _insert_note(admin, world, billing_id, days_ago=35, cartons=6, parent=parent, valid_days=30)

        _run_job(world)

        assert _fees(admin, billing_id) == [(10, Decimal("5000.00"))], "4 left on the parent + 6 on the split child"

    def test_carried_over_source_invoice_accrues_no_storage_fees(self, admin, world):
        from services.billing import repository as billing_repo
        from tests.db.support import INVOICE_PREFIX, _invoice_data

        source_id = _make_invoice(admin, world)
        target_inv, created = billing_repo.create_invoice(
            world["tenant"],
            _invoice_data(world["tenant"], world["customers"][0], world["containers"][1], "100000.00"),
            INVOICE_PREFIX,
            [],
            [],
        )
        assert created
        target_id = str(target_inv["id"])
        _insert_note(admin, world, source_id, days_ago=25, cartons=10, status="active")
        with admin.cursor() as cur:
            cur.execute(
                "INSERT INTO carryover_ledger (tenant_id, customer_id, source_billing_id, target_billing_id, "
                "carryover_amount_ngn, status) VALUES (%s, %s, %s, %s, 5000, 'applied')",
                (world["tenant"], world["customers"][0], source_id, target_id),
            )

        _run_job(world)

        assert _fees(admin, source_id) == []

    def test_reissued_note_with_null_valid_until_is_not_double_billed(self, admin, world):
        billing_id = _make_invoice(admin, world)
        parent = _insert_note(admin, world, billing_id, days_ago=40, cartons=10, status="expired")
        with admin.cursor() as cur:
            cur.execute("UPDATE release_note SET valid_until = NULL WHERE id = %s", (parent,))
        _insert_note(admin, world, billing_id, days_ago=20, cartons=6, parent=parent)

        _run_job(world)

        assert _fees(admin, billing_id) == [(6, Decimal("3000.00"))]

    def test_storage_reminders_use_chain_root_start_date(self, admin, world):
        from services.scheduled import storage_reminders

        billing_id = _make_invoice(admin, world)
        parent = _insert_note(admin, world, billing_id, days_ago=25, cartons=10, status="expired", valid_days=5)
        # Reissued 7 days ago (would match first_reminder=7 if using child.created_at, but chain is 25 days old).
        reissue = _insert_note(admin, world, billing_id, days_ago=7, cartons=10, status="active", parent=parent)

        notes = storage_reminders._get_active_release_notes(world["tenant"])
        row = next(n for n in notes if str(n["id"]) == reissue)
        with patch.object(storage_reminders, "enqueue_notification") as mock_send:
            sent = storage_reminders._maybe_send_reminder(world["tenant"], row, datetime.now(UTC).date(), 7, 13, 14)
        assert sent == 0
        mock_send.assert_not_called()


class TestReissueGuard:
    def test_a_reissued_note_cannot_be_reissued_again_even_once_its_reissue_expired(self, admin, world):
        from services.payment_release import repository as repo

        billing_id = _make_invoice(admin, world)
        parent = _insert_note(admin, world, billing_id, days_ago=40, cartons=10, status="expired")
        _insert_note(admin, world, billing_id, days_ago=24, cartons=10, status="expired", parent=parent)

        assert repo.has_reissue_child(world["tenant"], parent) is True

    def test_a_split_child_does_not_block_reissuing_the_expired_parent(self, admin, world):
        from services.payment_release import repository as repo

        billing_id = _make_invoice(admin, world)
        parent = _insert_note(admin, world, billing_id, days_ago=40, cartons=4, status="expired")
        _insert_note(admin, world, billing_id, days_ago=35, cartons=6, status="picked_up", parent=parent, valid_days=30)

        assert repo.has_reissue_child(world["tenant"], parent) is False
