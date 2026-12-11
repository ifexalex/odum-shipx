"""CBM disputes after payment and the outcome on the invoice, against a real database (journey audit CU-16, JD-8).

A paid invoice can be disputed for ``cbm_dispute.paid_window_days`` after its invoice date; a correction stores the
totals before and after and the ``cbm_correction`` refund it opened, and the invoice shows that to the customer.
"""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from shared.exceptions import BusinessRuleViolationError
from shared.tenant_context import UserRole
from tests.db.support import _make_invoice

pytestmark = pytest.mark.db


def _staff(world) -> MagicMock:
    ctx = MagicMock()
    ctx.user_id = world["user"]
    ctx.role = UserRole.TENANT_ADMIN
    ctx.must_scope_to_customer.return_value = False
    ctx.has_role.side_effect = lambda *roles: UserRole.TENANT_ADMIN in roles
    return ctx


def _pay(world, billing_id: str, amount: str) -> None:
    from services.payment_release import repository as repo

    repo.record_payment(
        world["tenant"],
        billing_id,
        Decimal(amount),
        {"payment_method": "cash", "payment_date": "2026-11-14"},
        tolerance=Decimal("0.01"),
        receipt_prefix="RCT",
    )


def _paid_invoice(admin, world, *, issued_days_ago: int) -> str:
    billing_id = _make_invoice(admin, world, total="100000.00")
    _pay(world, billing_id, "100000.00")
    with admin.cursor() as cur:
        cur.execute(
            "UPDATE billing SET billed_at = %s WHERE id = %s",
            (datetime.now(UTC) - timedelta(days=issued_days_ago), billing_id),
        )
    return billing_id


def _set_window(admin, world, days: int) -> None:
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant_policy_history (tenant_id, policy_key, new_value, effective_date) VALUES (%s, 'cbm_dispute', %s, %s)",
            (world["tenant"], json.dumps({"paid_window_days": days}), date.today() - timedelta(days=1)),
        )


def _file(world, billing_id: str) -> dict:
    from services.billing import service

    req = SimpleNamespace(customer_measured_cbm=Decimal("0.5"), reason="Smaller than billed")
    with patch.object(service, "notify_staff"):
        return service.file_cbm_dispute(world["tenant"], billing_id, req, actor_id=world["user"], ctx=_staff(world))


def _move(admin, dispute_id: str, status: str) -> None:
    with admin.cursor() as cur:
        cur.execute("UPDATE cbm_dispute SET status = %s WHERE id = %s", (status, dispute_id))


def _resolve(world, dispute_id: str, status: str, corrected: str | None = None) -> dict:
    from services.billing import service

    req = SimpleNamespace(status=status, corrected_cbm=corrected, resolution_notes="Re-measured at the warehouse")
    with (
        patch.object(service, "notify_customer") as told,
        patch.object(service, "notify_customer_refund_awaiting_choice"),
        patch.object(service, "publish_event"),
    ):
        service.resolve_dispute(world["tenant"], dispute_id, req, actor_id=world["user"], ctx=_staff(world))
    return {"events": [c.args[2] for c in told.call_args_list], "data": [c.args[4] for c in told.call_args_list]}


def _invoice(world, billing_id: str) -> dict:
    from services.billing import service

    return service.get_billing(world["tenant"], billing_id, ctx=_staff(world))


class TestDisputeAfterPayment:
    def test_a_paid_invoice_can_be_disputed_within_the_default_14_days(self, admin, world):
        billing_id = _paid_invoice(admin, world, issued_days_ago=10)

        assert _invoice(world, billing_id)["can_dispute_cbm"] is True
        assert _file(world, billing_id)["status"] == "submitted"

    def test_after_the_window_a_paid_invoice_cannot_be_disputed(self, admin, world):
        billing_id = _paid_invoice(admin, world, issued_days_ago=15)

        invoice = _invoice(world, billing_id)
        assert invoice["can_dispute_cbm"] is False
        assert invoice["cbm_dispute_closes_on"] == (datetime.now(UTC).date() - timedelta(days=1)).isoformat()
        with pytest.raises(BusinessRuleViolationError) as exc:
            _file(world, billing_id)
        assert exc.value.rule_id == "DISPUTE_WINDOW_CLOSED"

    def test_the_tenant_policy_sets_the_window(self, admin, world):
        billing_id = _paid_invoice(admin, world, issued_days_ago=15)
        _set_window(admin, world, 30)

        assert _invoice(world, billing_id)["can_dispute_cbm"] is True
        assert _file(world, billing_id)["status"] == "submitted"

    def test_an_unpaid_invoice_has_no_window(self, admin, world):
        billing_id = _make_invoice(admin, world)
        with admin.cursor() as cur:
            cur.execute("UPDATE billing SET billed_at = NOW() - INTERVAL '90 days' WHERE id = %s", (billing_id,))

        assert _invoice(world, billing_id)["can_dispute_cbm"] is True
        assert _file(world, billing_id)["status"] == "submitted"


class TestOutcomeOnTheInvoice:
    def test_a_correction_shows_the_old_and_new_totals_and_the_refund(self, admin, world):
        billing_id = _paid_invoice(admin, world, issued_days_ago=2)
        dispute = _file(world, billing_id)
        _move(admin, dispute["id"], "investigating")

        sent = _resolve(world, dispute["id"], "resolved_adjusted", corrected="0.500")

        invoice = _invoice(world, billing_id)
        outcome = invoice["dispute_outcome"]
        new_total = Decimal(str(invoice["total_due_ngn"]))
        assert outcome["status"] == "resolved_adjusted"
        assert outcome["corrected_cbm"] == Decimal("0.500000")
        assert outcome["total_before_ngn"] == Decimal("100000.00")
        assert outcome["total_after_ngn"] == new_total < Decimal("100000.00"), "re-priced at the invoice's own rate"
        assert outcome["refund"]["amount_ngn"] == Decimal("100000.00") - new_total, "everything paid above the new total"
        with admin.cursor() as cur:
            cur.execute("SELECT refund_type FROM refund_request WHERE id = %s", (outcome["refund"]["id"],))
            assert cur.fetchone()[0] == "cbm_correction"
        assert sent["events"] == ["cbm_dispute_adjusted"]
        assert sent["data"][0]["corrected_cbm"] == "0.500"
        assert sent["data"][0]["total_ngn"] == f"{new_total:,.2f}"

    def test_a_correction_that_leaves_money_owed_opens_no_refund(self, admin, world):
        billing_id = _make_invoice(admin, world, total="100000.00")
        dispute = _file(world, billing_id)
        _move(admin, dispute["id"], "investigating")

        _resolve(world, dispute["id"], "resolved_adjusted", corrected="0.500")

        invoice = _invoice(world, billing_id)
        assert invoice["dispute_outcome"]["total_after_ngn"] == Decimal(str(invoice["total_due_ngn"]))
        assert invoice["dispute_outcome"]["refund"] is None

    def test_an_unchanged_cbm_shows_no_correction_and_ends_disputes(self, admin, world):
        billing_id = _make_invoice(admin, world)
        dispute = _file(world, billing_id)
        _move(admin, dispute["id"], "investigating")

        sent = _resolve(world, dispute["id"], "resolved_no_change")

        invoice = _invoice(world, billing_id)
        assert invoice["dispute_outcome"]["status"] == "resolved_no_change"
        assert invoice["dispute_outcome"]["corrected_cbm"] is None
        assert invoice["dispute_outcome"]["total_before_ngn"] is None
        assert (invoice["has_resolved_dispute"], invoice["can_dispute_cbm"]) == (True, False)
        assert sent["events"] == ["cbm_dispute_upheld"]

    def test_a_rejected_dispute_shows_its_outcome_and_can_be_filed_again(self, admin, world):
        from services.billing import service

        billing_id = _make_invoice(admin, world)
        dispute = _file(world, billing_id)
        with patch.object(service, "notify_customer") as told:
            service.reject_dispute(world["tenant"], dispute["id"], "Matches the warehouse scan", world["user"], _staff(world))

        invoice = _invoice(world, billing_id)
        assert invoice["dispute_outcome"]["status"] == "rejected"
        assert (invoice["has_resolved_dispute"], invoice["can_dispute_cbm"]) == (False, True)
        assert told.call_args.args[2] == "cbm_dispute_upheld"

    def test_the_outcome_is_hidden_while_another_dispute_is_open(self, admin, world):
        from services.billing import service

        billing_id = _make_invoice(admin, world)
        first = _file(world, billing_id)
        with patch.object(service, "notify_customer"):
            service.reject_dispute(world["tenant"], first["id"], "Matches the scan", world["user"], _staff(world))
        _file(world, billing_id)

        assert _invoice(world, billing_id)["dispute_outcome"] is None

    def test_acknowledging_tells_the_customer(self, admin, world):
        from services.billing import service

        billing_id = _make_invoice(admin, world)
        dispute = _file(world, billing_id)
        with patch.object(service, "notify_customer") as told:
            service.acknowledge_dispute(world["tenant"], dispute["id"], actor_id=world["user"])

        assert told.call_args.args[2] == "cbm_dispute_acknowledged"
        assert told.call_args.kwargs["entity_type"] == "billing"
        assert told.call_args.kwargs["entity_id"] == billing_id
