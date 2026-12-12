"""Free-storage terms, the first storage charge and unpaid storage at pickup, on the real schema (journey audit Phase 3b).

CU-14: the release note states when free storage ends and the daily rate after it, and the customer is told when the
first storage charge lands, with the new balance. JD-4 A: unpaid storage stops a pickup unless Nigeria office staff
allowed it with a reason; the allowance covers what was unpaid then, and is audited.

Real Postgres as the application role (migration 113): the chain walk, the override columns and their CHECKs, the
storage job's first-charge test and the pickup check run for real.
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import psycopg2
import pytest

from services.payment_release import service as pr_service
from services.payment_release.models import RecordPickupRequest
from shared.billing_money import adjust_billing
from shared.exceptions import BusinessRuleViolationError
from shared.tenant_context import TenantContext, UserRole
from tests.db.support import _make_invoice, _rows

pytestmark = pytest.mark.db

_CONFIG = {"enabled": True, "grace_period_days": 14, "daily_fee_per_carton_ngn": "500"}


@pytest.fixture
def setup(admin, world):
    """A business-tier tenant (storage fees on) and customer 0's invoice of NGN 100,000, not yet paid."""
    with admin.cursor() as cur:
        cur.execute("UPDATE tenant SET subscription_tier = 'business' WHERE id = %s", (world["tenant"],))
    return {"billing": _make_invoice(admin, world)}


def _note(admin, world, billing: str, *, days_ago: int, cartons: int = 4, parent: str | None = None, status="active") -> str:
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
                billing,
                world["customers"][0],
                world["containers"][0],
                f"RN-SN-{note_id[:8]}",
                status,
                cartons,
                parent,
                created.date() + timedelta(days=30),
                created,
            ),
        )
    return note_id


def _pay_in_full(world, billing: str) -> None:
    from shared.db import execute_write_with_tenant

    execute_write_with_tenant(
        world["tenant"],
        "UPDATE billing SET amount_paid_ngn = total_ngn, status = 'paid' WHERE tenant_id = %s AND id = %s RETURNING id",
        (world["tenant"], billing),
    )


def _charge_storage(admin, world, billing: str, amount: str, *, days_ago: int = 0) -> None:
    """A storage fee on the invoice, as the job writes it: a log row and the invoice total moved together."""
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO storage_fee_log (tenant_id, billing_id, customer_id, container_id, accrual_date, "
            "cartons_in_storage, daily_rate_ngn, amount_ngn, grace_period_days, days_in_storage) "
            "VALUES (%s, %s, %s, %s, %s, 4, 500, %s, 14, 1)",
            (
                world["tenant"],
                billing,
                world["customers"][0],
                world["containers"][0],
                datetime.now(UTC).date() - timedelta(days=days_ago),
                amount,
            ),
        )
    adjust_billing(world["tenant"], billing, Decimal(amount))


def _staff(world, role=UserRole.NIGERIA_OFFICE_STAFF) -> TenantContext:
    return TenantContext(tenant_id=world["tenant"], user_id=world["user"], role=role)


def _pickup(world, note_id: str, cartons: int = 1) -> dict:
    req = RecordPickupRequest(cartons_released=cartons, collected_by_name="Ada")
    with patch.object(pr_service.pickup_code, "is_configured", return_value=False):
        return pr_service.record_pickup(
            world["tenant"], note_id, req, actor_id=world["user"], ctx=_staff(world, UserRole.WAREHOUSE_ATTENDANT)
        )


def _allow(world, note_id: str, reason: str = "Customer paying at the gate") -> dict:
    return pr_service.allow_pickup_with_unpaid_storage(
        world["tenant"], note_id, reason, actor_id=world["user"], ctx=_staff(world, UserRole.ACCOUNTING_STAFF)
    )


class TestTheSchema:
    def test_an_allowance_is_all_or_nothing(self, admin, world, setup):
        note_id = _note(admin, world, setup["billing"], days_ago=1)
        with pytest.raises(psycopg2.errors.CheckViolation), admin.cursor() as cur:
            cur.execute("UPDATE release_note SET storage_override_amount_ngn = 500 WHERE id = %s", (note_id,))

    def test_a_blank_reason_is_refused(self, admin, world, setup):
        note_id = _note(admin, world, setup["billing"], days_ago=1)
        with pytest.raises(psycopg2.errors.CheckViolation), admin.cursor() as cur:
            cur.execute(
                "UPDATE release_note SET storage_override_amount_ngn = 500, storage_override_reason = '  ', "
                "storage_override_at = NOW() WHERE id = %s",
                (note_id,),
            )


class TestFreeStorageOnTheReleaseNote:
    def test_free_storage_runs_from_the_first_note_of_the_chain(self, admin, world, setup):
        root = _note(admin, world, setup["billing"], days_ago=10, status="expired")
        reissue = _note(admin, world, setup["billing"], days_ago=2, parent=root)

        note = pr_service.get_release_note(world["tenant"], reissue, _staff(world))

        root_day = (datetime.now(UTC) - timedelta(days=10)).date()
        assert note["storage_fees_enabled"] is True
        assert note["free_storage_until"] == (root_day + timedelta(days=14)).isoformat()
        assert note["storage_daily_fee_per_carton_ngn"] == "500.00"
        assert note["unpaid_storage_ngn"] == "0.00"
        assert note["pickup_blocked_by_storage"] is False

    def test_a_tenant_whose_plan_has_no_storage_fees_states_none(self, admin, world, setup):
        with admin.cursor() as cur:
            cur.execute("UPDATE tenant SET subscription_tier = 'starter' WHERE id = %s", (world["tenant"],))
        note_id = _note(admin, world, setup["billing"], days_ago=1)

        note = pr_service.get_release_note(world["tenant"], note_id, _staff(world))

        assert note["storage_fees_enabled"] is False
        assert note["free_storage_until"] is None


class TestUnpaidStorageAtPickup:
    def test_unpaid_storage_stops_the_pickup(self, admin, world, setup):
        note_id = _note(admin, world, setup["billing"], days_ago=16)
        _pay_in_full(world, setup["billing"])
        _charge_storage(admin, world, setup["billing"], "2000.00")

        with pytest.raises(BusinessRuleViolationError) as refused:
            _pickup(world, note_id)

        assert refused.value.rule_id == "STORAGE_FEES_OUTSTANDING"
        assert "NGN 2,000.00" in refused.value.message
        assert _rows(admin, "SELECT 1 FROM pickup_record WHERE release_note_id = %s", (note_id,)) == []
        assert pr_service.get_release_note(world["tenant"], note_id, _staff(world))["pickup_blocked_by_storage"] is True

    def test_staff_allowance_lets_the_goods_go_and_is_audited(self, admin, world, setup):
        note_id = _note(admin, world, setup["billing"], days_ago=16)
        _pay_in_full(world, setup["billing"])
        _charge_storage(admin, world, setup["billing"], "2000.00")

        allowed = _allow(world, note_id)
        result = _pickup(world, note_id)

        assert allowed["storage_override"]["amount_ngn"] == "2000.00"
        assert allowed["storage_override"]["by_name"] == "Test Staff"
        assert allowed["pickup_blocked_by_storage"] is False
        assert result["pickup_record_id"]
        audits = _rows(
            admin,
            "SELECT action, after_state->>'storage_override_amount_ngn' FROM audit_log "
            "WHERE tenant_id = %s AND action IN ('allow_unpaid_storage_pickup', 'CREATE') ORDER BY created_at",
            (world["tenant"],),
        )
        assert ("allow_unpaid_storage_pickup", "2000.00") in audits
        assert ("CREATE", "2000.00") in audits

    def test_storage_charged_after_the_allowance_stops_the_pickup_again(self, admin, world, setup):
        note_id = _note(admin, world, setup["billing"], days_ago=16)
        _pay_in_full(world, setup["billing"])
        _charge_storage(admin, world, setup["billing"], "2000.00", days_ago=1)
        _allow(world, note_id)
        _charge_storage(admin, world, setup["billing"], "2000.00")

        with pytest.raises(BusinessRuleViolationError) as refused:
            _pickup(world, note_id)

        assert refused.value.rule_id == "STORAGE_FEES_OUTSTANDING"
        assert "NGN 4,000.00" in refused.value.message

    def test_goods_unpaid_beyond_storage_count_storage_as_unpaid_in_full(self, admin, world, setup):
        note_id = _note(admin, world, setup["billing"], days_ago=16)
        _charge_storage(admin, world, setup["billing"], "2000.00")

        note = pr_service.get_release_note(world["tenant"], note_id, _staff(world))

        assert note["unpaid_storage_ngn"] == "2000.00"

    def test_a_credit_release_is_not_stopped(self, admin, world, setup):
        note_id = _note(admin, world, setup["billing"], days_ago=16)
        _charge_storage(admin, world, setup["billing"], "2000.00")
        with admin.cursor() as cur:
            cur.execute("UPDATE billing SET status = 'released_with_outstanding' WHERE id = %s", (setup["billing"],))

        assert _pickup(world, note_id)["pickup_record_id"]

    def test_nothing_to_allow_when_no_storage_is_unpaid(self, admin, world, setup):
        note_id = _note(admin, world, setup["billing"], days_ago=1)

        with pytest.raises(BusinessRuleViolationError) as refused:
            _allow(world, note_id)

        assert refused.value.rule_id == "NO_UNPAID_STORAGE"

    def test_a_customer_does_not_see_who_allowed_it(self, admin, world, setup):
        note_id = _note(admin, world, setup["billing"], days_ago=16)
        _pay_in_full(world, setup["billing"])
        _charge_storage(admin, world, setup["billing"], "2000.00")
        _allow(world, note_id)
        login = str(uuid.uuid4())
        with admin.cursor() as cur:
            cur.execute(
                "INSERT INTO tenant_user (id, tenant_id, email, full_name, role) VALUES (%s, %s, %s, 'Ada', 'customer')",
                (login, world["tenant"], f"ada-{login[:6]}@example.test"),
            )
            cur.execute("UPDATE customer SET user_id = %s WHERE id = %s", (login, world["customers"][0]))

        note = pr_service.get_release_note(
            world["tenant"], note_id, TenantContext(tenant_id=world["tenant"], user_id=login, role=UserRole.CUSTOMER)
        )

        assert note["storage_override"] is None
        assert note["unpaid_storage_ngn"] == "2000.00"


class TestFirstStorageCharge:
    def _run_job(self, world):
        from services.scheduled import storage_fee

        with (
            patch.object(storage_fee, "_get_storage_fee_config", return_value=_CONFIG),
            patch.object(storage_fee, "publish_event"),
            patch.object(storage_fee, "notify_customer") as notify,
        ):
            storage_fee._process_tenant(world["tenant"])
        return notify

    def test_the_first_charge_tells_the_customer_the_daily_charge_and_new_balance(self, admin, world, setup):
        _note(admin, world, setup["billing"], days_ago=15, cartons=4)
        _pay_in_full(world, setup["billing"])

        notify = self._run_job(world)

        notify.assert_called_once()
        args, kwargs = notify.call_args
        assert args[2] == "storage_fees_started"
        assert args[4]["amount_ngn"] == "2,000.00"
        assert args[4]["balance_ngn"] == "2,000.00"
        assert args[4]["carton_count"] == 4
        assert kwargs["entity_type"] == "billing"

    def test_a_later_charge_sends_nothing(self, admin, world, setup):
        _note(admin, world, setup["billing"], days_ago=16, cartons=4)
        _charge_storage(admin, world, setup["billing"], "2000.00", days_ago=1)

        notify = self._run_job(world)

        notify.assert_not_called()
        assert len(_rows(admin, "SELECT 1 FROM storage_fee_log WHERE billing_id = %s", (setup["billing"],))) == 2
