"""CBM disputes after payment and what the customer is told (journey audit Phase 3d, CU-16, JD-8)."""

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from services.billing import service
from shared.exceptions import ValidationError
from shared.tenant_context import UserRole

TENANT = "11111111-1111-1111-1111-111111111111"
BILLING = "22222222-2222-2222-2222-222222222222"
CUSTOMER = "33333333-3333-3333-3333-333333333333"
DISPUTE = "44444444-4444-4444-4444-444444444444"
TODAY = date(2026, 12, 20)


def _refusal(status: str, *, closes_on: date | None = date(2026, 12, 20), has_open=False, has_resolved=False):
    return service._cbm_dispute_refusal(
        {"status": status},
        closes_on=closes_on,
        window_days=14,
        has_open=has_open,
        has_resolved=has_resolved,
        today=TODAY,
    )


class TestWhoMayDispute:
    @pytest.mark.parametrize("status", ["unpaid", "partially_paid", "released_with_outstanding"])
    def test_an_unpaid_invoice_can_be_disputed_after_the_window(self, status):
        assert _refusal(status, closes_on=date(2026, 1, 1)) is None

    @pytest.mark.parametrize("status", ["paid", "overpaid"])
    def test_a_paid_invoice_can_be_disputed_up_to_and_on_the_last_day(self, status):
        assert _refusal(status, closes_on=TODAY) is None

    @pytest.mark.parametrize("status", ["paid", "overpaid"])
    def test_a_paid_invoice_cannot_be_disputed_the_day_after(self, status):
        refusal = _refusal(status, closes_on=date(2026, 12, 19))
        assert refusal is not None
        assert refusal.rule_id == "DISPUTE_WINDOW_CLOSED"
        assert "14 days after the invoice date" in str(refusal)
        assert "19 Dec 2026" in str(refusal)

    def test_a_paid_invoice_without_an_issue_date_is_closed(self):
        refusal = _refusal("paid", closes_on=None)
        assert refusal is not None and refusal.rule_id == "DISPUTE_WINDOW_CLOSED"

    @pytest.mark.parametrize("status", ["cancelled", "waived"])
    def test_cancelled_and_waived_invoices_cannot_be_disputed(self, status):
        assert _refusal(status).rule_id == "INVALID_BILLING_STATUS"

    def test_one_dispute_at_a_time(self):
        assert _refusal("unpaid", has_open=True).rule_id == "DISPUTE_ALREADY_OPEN"

    def test_none_after_one_was_resolved(self):
        assert _refusal("unpaid", has_resolved=True).rule_id == "DISPUTE_ALREADY_RESOLVED"


class TestWindowDates:
    def test_the_window_runs_from_billed_at(self):
        billing = {"billed_at": datetime(2026, 12, 1, 23, 30, tzinfo=UTC), "created_at": datetime(2026, 11, 1, tzinfo=UTC)}
        assert service._cbm_dispute_closes_on(billing, 14) == date(2026, 12, 15)

    def test_it_falls_back_to_created_at(self):
        assert service._cbm_dispute_closes_on({"billed_at": None, "created_at": "2026-12-01T08:00:00+00:00"}, 7) == date(
            2026, 12, 8
        )

    def test_no_dates_no_window(self):
        assert service._cbm_dispute_closes_on({}, 14) is None

    def test_the_tenant_policy_sets_the_days(self):
        with patch.object(service, "resolve_policy_for_date", return_value={"paid_window_days": 30}) as policy:
            assert service._paid_dispute_window_days(TENANT) == 30
        assert policy.call_args.args == (TENANT, "cbm_dispute")

    def test_the_default_is_14_days(self):
        from shared.tenant_policies import POLICY_DEFAULTS, POLICY_KEYS

        assert "cbm_dispute" in POLICY_KEYS
        assert POLICY_DEFAULTS["cbm_dispute"] == {"paid_window_days": 14}


class TestPolicyValidation:
    def _validate(self, value):
        from services.tenant_management.policies import _validate_policy_value

        return _validate_policy_value("cbm_dispute", value)

    def test_a_whole_number_of_days_is_kept(self):
        assert self._validate({"paid_window_days": "21"}) == {"paid_window_days": 21}

    @pytest.mark.parametrize("days", [0, 366, 2.5, "x", True])
    def test_out_of_range_or_not_whole_is_refused(self, days):
        with pytest.raises(ValidationError):
            self._validate({"paid_window_days": days})


class TestFilingAfterPayment:
    def _ctx(self):
        ctx = MagicMock()
        ctx.role = UserRole.TENANT_ADMIN
        ctx.must_scope_to_customer.return_value = False
        return ctx

    def _file(self, billing):
        req = SimpleNamespace(customer_measured_cbm=Decimal("1.0"), reason="smaller")
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "get_active_disputes", return_value=[]),
            patch.object(service.repo, "has_resolved_dispute", return_value=False),
            patch.object(
                service.repo, "create_cbm_dispute", return_value={"id": DISPUTE, "billing_id": BILLING, "status": "submitted"}
            ),
            patch.object(service, "_paid_dispute_window_days", return_value=14),
            patch.object(service, "log_audit"),
            patch.object(service, "notify_staff"),
        ):
            return service.file_cbm_dispute(TENANT, BILLING, req, actor_id="u", ctx=self._ctx())

    def test_a_recently_paid_invoice_is_accepted(self):
        billing = {"id": BILLING, "customer_id": CUSTOMER, "status": "paid", "total_cbm": 2, "billed_at": datetime.now(UTC)}
        assert self._file(billing)["status"] == "submitted"

    def test_an_old_paid_invoice_is_refused(self):
        from shared.exceptions import BusinessRuleViolationError

        billing = {
            "id": BILLING,
            "customer_id": CUSTOMER,
            "status": "paid",
            "total_cbm": 2,
            "billed_at": datetime(2026, 1, 1, tzinfo=UTC),
        }
        with pytest.raises(BusinessRuleViolationError) as exc:
            self._file(billing)
        assert exc.value.rule_id == "DISPUTE_WINDOW_CLOSED"


class TestOutcome:
    def _row(self, **over):
        return {
            "id": DISPUTE,
            "status": "resolved_adjusted",
            "disputed_cbm": Decimal("2.000000"),
            "agreed_cbm": Decimal("1.500000"),
            "total_before_ngn": Decimal("100000.00"),
            "total_after_ngn": Decimal("75000.00"),
            "resolved_at": datetime(2026, 12, 10, tzinfo=UTC),
            "resolution_notes": "internal: scanner was off",
            "refund_request_id": "55555555-5555-5555-5555-555555555555",
            "refund_amount_ngn": Decimal("25000.00"),
            "refund_status": "pending_review",
            **over,
        }

    def test_a_correction_carries_the_cbms_totals_and_refund(self):
        out = service._fmt_dispute_outcome(self._row())
        assert out["corrected_cbm"] == Decimal("1.500000")
        assert (out["total_before_ngn"], out["total_after_ngn"]) == (Decimal("100000.00"), Decimal("75000.00"))
        assert out["refund"] == {
            "id": "55555555-5555-5555-5555-555555555555",
            "amount_ngn": Decimal("25000.00"),
            "status": "pending_review",
        }

    def test_staff_notes_never_reach_the_customer(self):
        assert "internal" not in str(service._fmt_dispute_outcome(self._row()))

    @pytest.mark.parametrize("status", ["resolved_no_change", "rejected"])
    def test_an_upheld_cbm_shows_no_correction(self, status):
        out = service._fmt_dispute_outcome(self._row(status=status, refund_request_id=None))
        assert (out["corrected_cbm"], out["total_before_ngn"], out["total_after_ngn"], out["refund"]) == (None, None, None, None)
        assert out["original_cbm"] == Decimal("2.000000")


class TestCustomerNotices:
    def _send(self, event, **dispute):
        row = {"customer_id": CUSTOMER, "billing_id": BILLING, "disputed_cbm": Decimal("2.000000"), **dispute}
        with (
            patch.object(
                service.repo, "get_billing_by_id", return_value={"invoice_number": "INV-0042", "total_ngn": Decimal("75000")}
            ),
            patch.object(service, "notify_customer") as told,
        ):
            service._notify_dispute_customer(TENANT, row, event, request_id="req-1")
        return told

    def test_acknowledged(self):
        told = self._send("cbm_dispute_acknowledged")
        assert told.call_args.args == (TENANT, CUSTOMER, "cbm_dispute_acknowledged", "req-1", {"invoice_number": "INV-0042"})
        assert told.call_args.kwargs["entity_type"] == "billing"
        assert told.call_args.kwargs["entity_id"] == BILLING

    def test_adjusted_names_both_cbms_and_the_new_total(self):
        told = self._send("cbm_dispute_adjusted", agreed_cbm=Decimal("1.5"))
        assert told.call_args.args[4] == {
            "invoice_number": "INV-0042",
            "original_cbm": "2.000",
            "corrected_cbm": "1.500",
            "total_ngn": "75,000.00",
        }
        assert "75,000.00" in told.call_args.kwargs["bell_body"]
        assert "1.500" in told.call_args.kwargs["bell_body_zh"]

    def test_upheld_names_the_cbm(self):
        told = self._send("cbm_dispute_upheld")
        assert told.call_args.args[4] == {"invoice_number": "INV-0042", "cbm": "2.000"}

    def test_a_dispute_without_a_customer_sends_nothing(self):
        with patch.object(service, "notify_customer") as told:
            service._notify_dispute_customer(TENANT, {"billing_id": BILLING}, "cbm_dispute_upheld")
        told.assert_not_called()

    def _resolve(self, target):
        ctx = MagicMock()
        ctx.role = UserRole.TENANT_ADMIN
        ctx.has_role.side_effect = lambda *roles: UserRole.TENANT_ADMIN in roles
        req = SimpleNamespace(status=target, corrected_cbm=None, resolution_notes="checked")
        moved = {"id": DISPUTE, "billing_id": BILLING, "customer_id": CUSTOMER, "status": target}
        with (
            patch.object(service.repo, "get_cbm_dispute_by_id", return_value={"id": DISPUTE, "status": "investigating"}),
            patch.object(service.repo, "set_dispute_status", return_value=moved),
            patch.object(service, "log_audit"),
            patch.object(service, "_notify_dispute_customer") as notify,
        ):
            service.resolve_dispute(TENANT, DISPUTE, req, actor_id="u", ctx=ctx, request_id="req-1")
        return notify

    def test_no_change_tells_the_customer_the_cbm_stands(self):
        assert self._resolve("resolved_no_change").call_args.args[2] == "cbm_dispute_upheld"

    @pytest.mark.parametrize("target", ["investigating", "escalated_china"])
    def test_an_internal_step_tells_the_customer_nothing(self, target):
        self._resolve(target).assert_not_called()

    def test_acknowledge_and_reject_notify(self):
        ctx = MagicMock()
        ctx.role = UserRole.NIGERIA_OFFICE_STAFF
        row = {"id": DISPUTE, "billing_id": BILLING, "customer_id": CUSTOMER, "status": "submitted"}
        with (
            patch.object(service.repo, "get_cbm_dispute_by_id", return_value=row),
            patch.object(service.repo, "set_dispute_acknowledged", return_value={**row, "status": "acknowledged"}),
            patch.object(service.repo, "set_dispute_status", return_value={**row, "status": "rejected"}),
            patch.object(service, "log_audit"),
            patch.object(service, "_notify_dispute_customer") as notify,
        ):
            service.acknowledge_dispute(TENANT, DISPUTE, actor_id="u", request_id="r")
            service.reject_dispute(TENANT, DISPUTE, "matches the scan", "u", ctx, request_id="r")
        assert [c.args[2] for c in notify.call_args_list] == ["cbm_dispute_acknowledged", "cbm_dispute_upheld"]


class TestMessageTexts:
    BRANDING = {"company_name": "Acme Shipping"}
    DATA = {
        "cbm_dispute_acknowledged": {"invoice_number": "INV-0042"},
        "cbm_dispute_adjusted": {
            "invoice_number": "INV-0042",
            "original_cbm": "2.000",
            "corrected_cbm": "1.500",
            "total_ngn": "75,000.00",
        },
        "cbm_dispute_upheld": {"invoice_number": "INV-0042", "cbm": "2.000"},
    }

    @pytest.mark.parametrize("event", sorted(DATA))
    @pytest.mark.parametrize("locale", ["en", "zh"])
    def test_every_sms_fills_every_value(self, event, locale):
        from services.notification.service import format_sms

        text = format_sms(event, self.BRANDING, self.DATA[event], locale=locale)
        assert "{" not in text
        assert "Acme Shipping" in text and "INV-0042" in text

    def test_the_correction_sms_names_both_cbms_and_the_total(self):
        from services.notification.service import format_sms

        text = format_sms("cbm_dispute_adjusted", self.BRANDING, self.DATA["cbm_dispute_adjusted"])
        assert "2.000" in text and "1.500" in text and "NGN 75,000.00" in text

    @pytest.mark.parametrize("event", sorted(DATA))
    def test_whatsapp_sends_the_company_then_the_declared_values(self, event):
        from services.notification.service import WA_TEMPLATE_MAP, WA_TEMPLATE_MAP_ZH, WA_TEMPLATE_PARAMS, build_wa_components

        assert WA_TEMPLATE_MAP[event] == event
        assert WA_TEMPLATE_MAP_ZH[event] == f"{event}_zh"
        body = build_wa_components(self.BRANDING, self.DATA[event], event)[-1]
        values = [p["text"] for p in body["parameters"]]
        assert values == ["Acme Shipping", *(self.DATA[event][k] for k in WA_TEMPLATE_PARAMS[event])]

    @pytest.mark.parametrize("event", sorted(DATA))
    def test_they_are_operational_messages(self, event):
        from shared.notification_consent import OPERATIONAL_EVENTS

        assert event in OPERATIONAL_EVENTS
