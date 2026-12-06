"""Automatic subscription invoices (migration 099): periods, paying, the webhook and the routes."""

import hashlib
import hmac
import json
from datetime import date
from unittest.mock import patch

import pytest

from services.tenant_management import invoicing
from shared.exceptions import BusinessRuleViolationError

INVOICE_ID = "6f1c2a8e-3b4d-4e5f-8a9b-0c1d2e3f4a5b"
TENANT_ID = "11111111-2222-3333-4444-555555555555"


class TestCurrentPeriod:
    @pytest.mark.parametrize(
        ("anchor", "cycle", "today", "period"),
        [
            (date(2026, 10, 15), "monthly", date(2026, 12, 6), (date(2026, 11, 15), date(2026, 12, 14))),
            (date(2026, 10, 15), "monthly", date(2026, 12, 15), (date(2026, 12, 15), date(2027, 1, 14))),
            (date(2026, 10, 15), "monthly", date(2026, 10, 15), (date(2026, 10, 15), date(2026, 11, 14))),
            # The 31st clamps to the month's end and comes back.
            (date(2026, 1, 31), "monthly", date(2026, 2, 28), (date(2026, 2, 28), date(2026, 3, 30))),
            (date(2026, 1, 31), "monthly", date(2026, 3, 31), (date(2026, 3, 31), date(2026, 4, 29))),
            (date(2026, 1, 10), "quarterly", date(2026, 5, 1), (date(2026, 4, 10), date(2026, 7, 9))),
            (date(2025, 6, 1), "annual", date(2026, 12, 6), (date(2026, 6, 1), date(2027, 5, 31))),
            # A date before the anchor is in the first period.
            (date(2026, 12, 20), "monthly", date(2026, 12, 6), (date(2026, 12, 20), date(2027, 1, 19))),
        ],
    )
    def test_period(self, anchor: date, cycle: str, today: date, period: tuple[date, date]) -> None:
        assert invoicing.current_period(anchor, cycle, today) == period

    def test_consecutive_periods_leave_no_gap_and_no_overlap(self) -> None:
        anchor = date(2026, 1, 31)
        day = anchor
        last_end = None
        for _ in range(400):
            start, end = invoicing.current_period(anchor, "monthly", day)
            if last_end is not None and start != last_end:
                assert (start - last_end).days == 1
            last_end = end
            day = end.fromordinal(end.toordinal() + 1)


class TestReference:
    def test_reads_the_invoice_id(self) -> None:
        assert invoicing.invoice_id_from_reference(f"SUB-{INVOICE_ID}.0123456789") == INVOICE_ID

    @pytest.mark.parametrize("ref", ["", INVOICE_ID, f"{INVOICE_ID}.0123456789", f"SUB-{INVOICE_ID}", "SUB-x.1"])
    def test_anything_else_is_not_one(self, ref: str) -> None:
        assert invoicing.invoice_id_from_reference(ref) is None


class TestStartPayment:
    def _invoice(self, **kw) -> dict:
        return {
            "id": INVOICE_ID,
            "tenant_id": TENANT_ID,
            "number": "SX-2026-00042",
            "amount_minor": 7_500_000,
            "currency": "NGN",
            "status": "issued",
            **kw,
        }

    def _start(self, invoice: dict | None, *, secret: str | None = "sk_platform", email: str = "a@b.test", callback=None):
        with (
            patch.object(invoicing, "execute_with_tenant", return_value=[invoice] if invoice else []),
            patch("services.payment_release.paystack.get_platform_paystack_secret", return_value=secret),
            patch("services.tenant_management.tenants.get_tenant", return_value={"primary_contact_email": email}),
            patch(
                "services.payment_release.paystack.initialize_transaction",
                return_value={"authorization_url": "https://checkout.paystack.com/x", "reference": "r"},
            ) as init,
        ):
            result = invoicing.start_payment(TENANT_ID, INVOICE_ID, callback_url=callback)
        return result, init.call_args.kwargs

    def test_charges_the_invoice_in_odums_account(self) -> None:
        result, kwargs = self._start(self._invoice())
        assert kwargs["secret_key"] == "sk_platform"
        assert str(kwargs["amount_ngn"]) == "75000"
        assert kwargs["billing_id"] == f"SUB-{INVOICE_ID}"
        assert kwargs["metadata"]["invoice_number"] == "SX-2026-00042"
        assert "subaccount" not in kwargs and "split_code" not in kwargs  # ODUM is the merchant
        assert result["invoice_number"] == "SX-2026-00042"

    @pytest.mark.parametrize(
        ("invoice", "rule"),
        [
            ({"status": "paid"}, "INVOICE_NOT_OPEN"),
            ({"status": "void"}, "INVOICE_NOT_OPEN"),
            ({"currency": "USD"}, "SUBSCRIPTION_INVOICE_NOT_NAIRA"),
        ],
    )
    def test_refuses_what_cannot_be_paid_online(self, invoice: dict, rule: str) -> None:
        with pytest.raises(BusinessRuleViolationError) as exc:
            self._start(self._invoice(**invoice))
        assert exc.value.rule_id == rule

    def test_refuses_without_the_platform_key(self) -> None:
        with pytest.raises(BusinessRuleViolationError) as exc:
            self._start(self._invoice(), secret=None)
        assert exc.value.rule_id == "PLATFORM_PAYSTACK_NOT_CONFIGURED"

    def test_refuses_a_foreign_callback(self) -> None:
        with patch.dict("os.environ", {"APP_BASE_URL": "https://app.shipx.test"}, clear=False):
            with pytest.raises(BusinessRuleViolationError) as exc:
                self._start(self._invoice(), callback="https://evil.example/cb")
        assert exc.value.rule_id == "BR-PAY-INIT-005"

    def test_an_invoice_of_another_tenant_is_not_found(self) -> None:
        from shared.exceptions import ResourceNotFoundError

        with pytest.raises(ResourceNotFoundError):
            self._start(None)


class TestConfirmPayment:
    def test_a_reference_for_another_invoice_is_refused_before_asking_paystack(self) -> None:
        with patch("services.payment_release.paystack.verify_transaction") as verify:
            with pytest.raises(BusinessRuleViolationError) as exc:
                invoicing.confirm_payment(TENANT_ID, INVOICE_ID, "SUB-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee.0123456789")
        assert exc.value.rule_id == "BR-PAY-VERIFY-001"
        verify.assert_not_called()

    def test_not_yet_successful_is_reported_not_raised(self) -> None:
        with (
            patch.object(invoicing, "execute_with_tenant", return_value=[{"status": "issued"}]),
            patch("services.payment_release.paystack.get_platform_paystack_secret", return_value="sk_platform"),
            patch("services.payment_release.paystack.verify_transaction", return_value={"status": "abandoned"}),
            patch.object(invoicing, "settle_payment") as settle,
        ):
            result = invoicing.confirm_payment(TENANT_ID, INVOICE_ID, f"SUB-{INVOICE_ID}.0123456789")
        assert result == {"gateway_status": "abandoned", "status": "issued"}
        settle.assert_not_called()


class TestWebhook:
    def _deliver(self, key: bytes):
        from services.payment_release import handler

        body = json.dumps(
            {
                "event": "charge.success",
                "data": {
                    "id": 5,
                    "status": "success",
                    "currency": "NGN",
                    "amount": 7_500_000,
                    "reference": f"SUB-{INVOICE_ID}.0123456789",
                    "channel": "card",
                },
            }
        )
        signature = hmac.new(key, body.encode(), hashlib.sha512).hexdigest()
        with (
            patch("services.payment_release.paystack.get_platform_paystack_secret", return_value="sk_platform"),
            patch.object(invoicing, "settle_payment") as settle,
            patch.object(handler.service, "process_webhook_payment") as billing_payment,
            patch.object(handler.wh, "get_billing_tenant") as billing_lookup,
        ):
            response = handler._webhook_routes(
                {"headers": {"x-paystack-signature": signature}, "body": body}, ["v1", "webhooks", "payment"], "POST", "r"
            )
        return response, settle, billing_payment, billing_lookup

    def test_a_subscription_payment_is_settled_as_one_never_as_a_billing_payment(self) -> None:
        response, settle, billing_payment, billing_lookup = self._deliver(b"sk_platform")
        assert response["statusCode"] == 200
        settle.assert_called_once()
        assert settle.call_args.args[0]["reference"] == f"SUB-{INVOICE_ID}.0123456789"
        billing_payment.assert_not_called()
        billing_lookup.assert_not_called()

    def test_one_signed_with_another_key_is_rejected(self) -> None:
        _, settle, billing_payment, _ = self._deliver(b"sk_some_tenant")
        settle.assert_not_called()
        billing_payment.assert_not_called()


class TestRoutes:
    def _call(self, role: str, action: str, body: dict) -> dict:
        from services.tenant_management import handler
        from shared.tenant_context import TenantContext, UserRole

        ctx = TenantContext(tenant_id=TENANT_ID, user_id="u1", role=UserRole(role))
        event = {
            "requestContext": {"http": {"method": "POST", "path": f"/v1/tenants/me/plan/invoices/{INVOICE_ID}/{action}"}},
            "body": json.dumps(body),
        }
        with (
            patch("services.tenant_management.handler.get_tenant_context", return_value=ctx),
            patch("services.tenant_management.handler.check_idempotency", return_value=None),
            patch("services.tenant_management.handler.store_idempotency"),
            patch("services.tenant_management.handler.record_usage"),
            patch.object(invoicing, "start_payment", return_value={"authorization_url": "https://x"}) as start,
            patch.object(invoicing, "confirm_payment", return_value={"status": "paid"}) as confirm,
        ):
            response = handler.lambda_handler(event, {})
        return {"response": response, "start": start, "confirm": confirm}

    def test_a_tenant_admin_pays_its_own_invoice(self) -> None:
        out = self._call("tenant_admin", "pay", {"callback_url": "https://app.shipx.test/settings/plan"})
        assert out["response"]["statusCode"] == 200
        assert out["start"].call_args.args == (TENANT_ID, INVOICE_ID)

    def test_staff_cannot(self) -> None:
        out = self._call("nigeria_office_staff", "pay", {})
        assert out["response"]["statusCode"] == 403
        out["start"].assert_not_called()

    def test_verify_checks_the_reference_shape(self) -> None:
        out = self._call("tenant_admin", "verify", {"reference": "not-a-reference"})
        assert out["response"]["statusCode"] in (400, 422)
        out["confirm"].assert_not_called()

    def test_verify_passes_the_reference(self) -> None:
        out = self._call("tenant_admin", "verify", {"reference": f"SUB-{INVOICE_ID}.0123456789"})
        assert out["response"]["statusCode"] == 200
        assert out["confirm"].call_args.args == (TENANT_ID, INVOICE_ID, f"SUB-{INVOICE_ID}.0123456789")
