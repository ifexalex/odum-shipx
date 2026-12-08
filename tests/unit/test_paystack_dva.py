"""Unit tests for Track 2: Tiered Paystack DVA (Option S1 & Option E1)."""

from __future__ import annotations

import hashlib
import hmac
import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from services.payment_release import handler as pr_handler
from services.payment_release import paystack
from services.payment_release import service as pr_service
from services.payment_release import webhook as wh
from services.payment_release.card_checkout import CheckoutRoute
from services.tenant_management import tenant_config
from services.tenant_management.models import PayoutAccountRequest, PaystackConfigRequest
from shared.exceptions import BusinessRuleViolationError, ExternalServiceError


class TestDvaVerificationFeeCalculation:
    def test_odum_managed_is_two_percent_capped_at_2000_with_no_minimum(self) -> None:
        assert paystack.calculate_verification_fee_ngn(Decimal("1000"), mode="odum_managed") == Decimal("20.00")
        assert paystack.calculate_verification_fee_ngn(Decimal("10000"), mode="odum_managed") == Decimal("200.00")
        assert paystack.calculate_verification_fee_ngn(Decimal("25000"), mode="odum_managed") == Decimal("500.00")
        assert paystack.calculate_verification_fee_ngn(Decimal("50000"), mode="odum_managed") == Decimal("1000.00")
        assert paystack.calculate_verification_fee_ngn(Decimal("75000"), mode="odum_managed") == Decimal("1500.00")
        assert paystack.calculate_verification_fee_ngn(Decimal("100000"), mode="odum_managed") == Decimal("2000.00")
        assert paystack.calculate_verification_fee_ngn(Decimal("1500000"), mode="odum_managed") == Decimal("2000.00")

    def test_enterprise_byo_paystack_uses_flat_fee(self) -> None:
        assert paystack.calculate_verification_fee_ngn(Decimal("500000"), mode="byo_paystack") == Decimal("1200.00")
        assert paystack.calculate_verification_fee_ngn(
            Decimal("500000"), mode="byo_paystack", flat_fee_override=Decimal("1500")
        ) == Decimal("1500.00")


class TestOptionS1AndE1Onboarding:
    def test_configure_payout_account_creates_subaccount_and_saves_odum_managed(self) -> None:
        req = PayoutAccountRequest(bank_code="058", bank_name="Guaranty Trust Bank", account_number="0123456789")
        with (
            patch("services.payment_release.paystack.get_platform_paystack_secret", return_value="sk_live_platform_12345"),
            patch.object(tenant_config.repo, "get_tenant_by_id", return_value={"company_name": "Demo Freight"}),
            patch("services.payment_release.paystack.resolve_bank_account", return_value={"account_name": "DEMO FREIGHT LTD"}),
            patch("services.payment_release.paystack.create_subaccount", return_value={"subaccount_code": "ACCT_demo123"}),
            patch.object(tenant_config.repo, "upsert_config") as mock_upsert,
            patch.object(tenant_config, "log_audit"),
        ):
            res = tenant_config.configure_payout_account("t1", req, actor_id="u1")

        assert res["mode"] == "odum_managed"
        assert res["subaccount_code"] == "ACCT_demo123"
        assert res["account_number_last4"] == "6789"
        mock_upsert.assert_called_once()

    def test_enterprise_byo_paystack_registers_odum_reverse_subaccount(self) -> None:
        req = PaystackConfigRequest(secret_key="sk_live_" + "a" * 24)
        with (
            patch(
                "services.payment_release.paystack.get_odum_settlement_bank",
                return_value={"bank_code": "058", "account_number": "0987654321", "business_name": "ODUM ShipX"},
            ),
            patch("services.payment_release.paystack.create_subaccount", return_value={"subaccount_code": "ACCT_odum99"}),
            patch("services.payment_release.paystack.create_flat_split", return_value={"split_code": "SPL_odum99"}),
            patch.object(tenant_config.repo, "upsert_config") as mock_upsert,
            patch.object(tenant_config, "log_audit"),
        ):
            res = tenant_config.update_paystack_config("t1", req, actor_id="u1")

        assert res["mode"] == "byo_paystack"
        assert res["odum_subaccount_code"] == "ACCT_odum99"
        assert res["odum_split_code"] == "SPL_odum99"
        mock_upsert.assert_called_once()

    def test_enterprise_byo_paystack_fails_closed_when_split_setup_fails(self) -> None:
        req = PaystackConfigRequest(secret_key="sk_live_" + "b" * 24)
        with (
            patch(
                "services.payment_release.paystack.get_odum_settlement_bank",
                return_value={"bank_code": "058", "account_number": "0987654321", "business_name": "ODUM ShipX"},
            ),
            patch(
                "services.payment_release.paystack.create_subaccount",
                side_effect=ExternalServiceError("Paystack", "HTTP 401"),
            ),
            patch.object(tenant_config.repo, "upsert_config") as mock_upsert,
        ):
            with pytest.raises(BusinessRuleViolationError) as exc:
                tenant_config.update_paystack_config("t1", req, actor_id="u1")
        assert exc.value.rule_id == "BYO_PAYSTACK_SPLIT_SETUP_FAILED"
        mock_upsert.assert_not_called()


class TestCreateDvaQuoteAndCoBrandedNaming:
    def test_option_s1_cobranded_naming_scoped_email_and_split_reuse(self) -> None:
        ctx = SimpleNamespace(user_id="user-1")
        customer = {"id": "cust-aaaa-1111", "name": "Chidi Okafor", "email": "chidi@example.com", "phone": "+2348011111111"}
        billing = {"id": "bill-1111", "customer_id": "cust-aaaa-1111", "status": "pending", "balance_ngn": Decimal("50000.00")}
        ps_cfg = {"enabled": True, "mode": "odum_managed", "subaccount_code": "ACCT_acme"}

        with (
            patch.object(pr_service.repo, "get_customer_by_user_id", return_value=customer),
            patch.object(pr_service.repo, "get_billing_by_id", return_value=billing),
            patch.object(pr_service.repo, "get_tenant_paystack_config", return_value=ps_cfg),
            patch.object(pr_service.repo, "get_active_customer_dva", return_value=None),
            patch.object(pr_service.repo, "get_tenant_company_name", return_value="Acme Freight Logistics Limited"),
            patch("services.payment_release.paystack.get_platform_paystack_secret", return_value="sk_live_platform_12345"),
            patch("services.payment_release.paystack.create_customer", return_value={"customer_code": "CUS_123"}) as mock_cust,
            patch(
                "services.payment_release.paystack.create_dedicated_account",
                return_value={
                    "id": 99,
                    "account_number": "9988776655",
                    "account_name": "SHIPX / ACME FREIGHT LOGIS CHIDI",
                    "bank": {"name": "Wema Bank", "slug": "wema-bank"},
                },
            ),
            patch.object(
                pr_service.repo,
                "upsert_customer_dva",
                return_value={
                    "id": "dva-1",
                    "account_number": "9988776655",
                    "account_name": "SHIPX / ACME FREIGHT LOGIS CHIDI",
                    "bank_name": "Wema Bank",
                    "active_split_code": None,
                },
            ),
            patch("services.payment_release.paystack.create_flat_split", return_value={"split_code": "SPL_new1"}) as mock_split,
            patch("services.payment_release.paystack.attach_dva_split") as mock_attach,
            patch.object(pr_service.repo, "update_customer_dva_quote"),
        ):
            quote = pr_service.create_dva_quote("11111111-aaaa-bbbb-cccc-000000000001", ["bill-1111"], ctx=ctx)

        # Verify co-branded NIBSS-safe identity & tenant-scoped email
        cust_kwargs = mock_cust.call_args.kwargs
        assert cust_kwargs["email"].startswith("dva+11111111.custaaaa@")
        assert cust_kwargs["first_name"] == "ACME FREIGHT LOGIS"
        assert cust_kwargs["last_name"] == "CHIDI"
        assert len(f"SHIPX / {cust_kwargs['first_name']} {cust_kwargs['last_name']}") <= 40
        assert quote["verification_fee_ngn"] == "1000.00"
        assert quote["total_to_transfer_ngn"] == "51000.00"
        mock_split.assert_called_once()
        mock_attach.assert_called_once()

        # Re-quoting the exact same invoice & amount reuses the existing split without calling Paystack
        existing_dva = {
            "id": "dva-1",
            "account_number": "9988776655",
            "account_name": "SHIPX / ACME FREIGHT LOGIS CHIDI",
            "bank_name": "Wema Bank",
            "active_split_code": "SPL_new1",
            "pending_billing_ids": ["bill-1111"],
            "pending_invoice_subtotal_ngn": Decimal("50000.00"),
            "pending_verification_fee_ngn": Decimal("1000.00"),
        }
        with (
            patch.object(pr_service.repo, "get_customer_by_user_id", return_value=customer),
            patch.object(pr_service.repo, "get_billing_by_id", return_value=billing),
            patch.object(pr_service.repo, "get_tenant_paystack_config", return_value=ps_cfg),
            patch.object(pr_service.repo, "get_active_customer_dva", return_value=existing_dva),
            patch("services.payment_release.paystack.get_platform_paystack_secret", return_value="sk_live_platform_12345"),
            patch("services.payment_release.paystack.create_flat_split") as mock_split_again,
            patch("services.payment_release.paystack.attach_dva_split") as mock_attach_again,
            patch.object(pr_service.repo, "update_customer_dva_quote"),
        ):
            reused = pr_service.create_dva_quote("11111111-aaaa-bbbb-cccc-000000000001", ["bill-1111"], ctx=ctx)
        assert reused["account_number"] == "9988776655"
        mock_split_again.assert_not_called()
        mock_attach_again.assert_not_called()

    def test_option_e1_create_dva_quote_fails_closed_without_odum_split_code(self) -> None:
        ctx = SimpleNamespace(user_id="user-1")
        customer = {"id": "cust-1", "name": "Ada Obi", "email": "ada@example.com"}
        billing = {"id": "bill-1", "customer_id": "cust-1", "status": "pending", "balance_ngn": Decimal("100000.00")}
        ps_cfg = {"enabled": True, "mode": "byo_paystack"}  # missing odum_split_code

        with (
            patch.object(pr_service.repo, "get_customer_by_user_id", return_value=customer),
            patch.object(pr_service.repo, "get_billing_by_id", return_value=billing),
            patch.object(pr_service.repo, "get_tenant_paystack_config", return_value=ps_cfg),
            patch.object(pr_service.repo, "get_tenant_paystack_secret", return_value="sk_live_" + "x" * 24),
            patch("services.payment_release.card_checkout.byo_key_allowed", return_value=True),
            patch(
                "services.payment_release.paystack.get_odum_settlement_bank",
                return_value={"bank_code": "058", "account_number": "0987654321", "business_name": "ODUM"},
            ),
        ):
            with pytest.raises(BusinessRuleViolationError) as exc:
                pr_service.create_dva_quote("t1", ["bill-1"], ctx=ctx)
        assert exc.value.rule_id == "BYO_PAYSTACK_SPLIT_NOT_CONFIGURED"


class TestWebhookDisambiguationAndSplitGuard:
    def test_checkout_bank_transfer_with_receiver_account_is_not_dva(self) -> None:
        checkout_payload = {
            "event": "charge.success",
            "data": {
                "id": 42,
                "status": "success",
                "currency": "NGN",
                "amount": 5000000,
                "reference": "bill-1.abc1234567",
                "channel": "bank_transfer",
                "authorization": {
                    "channel": "bank_transfer",
                    "receiver_bank_account_number": "1122334455",
                },
            },
        }
        extracted = wh.extract_paystack_payment(checkout_payload)
        assert extracted is not None
        assert extracted["is_dva"] is False
        assert extracted["billing_id"] == "bill-1"

        dva_payload = {
            "event": "charge.success",
            "data": {
                "id": 43,
                "status": "success",
                "currency": "NGN",
                "amount": 5100000,
                "reference": "T_dva_ref",
                "channel": "dedicated_nuban",
                "authorization": {
                    "channel": "dedicated_nuban",
                    "receiver_bank_account_number": "9988776655",
                },
            },
        }
        dva_extracted = wh.extract_paystack_payment(dva_payload)
        assert dva_extracted is not None
        assert dva_extracted["is_dva"] is True
        assert dva_extracted["receiver_account_number"] == "9988776655"

    def test_verify_enterprise_split_settlement_detects_valid_tampered_and_missing_sub(self) -> None:
        valid_split = {"shares": {"subaccounts": [{"subaccount_code": "ACCT_odum99", "amount": 120000}]}}
        ok, amt = wh.verify_enterprise_split_settlement(
            valid_split, expected_subaccount_code="ACCT_odum99", expected_fee_ngn=Decimal("1200.00")
        )
        assert ok is True
        assert amt == Decimal("1200.00")

        tampered_ok, tampered_amt = wh.verify_enterprise_split_settlement(
            {}, expected_subaccount_code="ACCT_odum99", expected_fee_ngn=Decimal("1200.00")
        )
        assert tampered_ok is False
        assert tampered_amt == Decimal("0.00")

        # Fail closed when expected_subaccount_code is empty
        missing_ok, missing_amt = wh.verify_enterprise_split_settlement(
            valid_split, expected_subaccount_code="", expected_fee_ngn=Decimal("1200.00")
        )
        assert missing_ok is False
        assert missing_amt == Decimal("0.00")

    def test_process_webhook_payment_honors_suppress_auto_release(self) -> None:
        recorded = SimpleNamespace(
            payment={"id": "pay-1", "created_at": "2026-12-01T00:00:00Z"},
            billing={"id": "b1", "status": "paid", "balance_ngn": Decimal("0.00")},
        )
        with (
            patch.object(
                pr_service.repo,
                "get_billing_by_id",
                return_value={"id": "b1", "status": "pending", "balance_ngn": Decimal("100000.00")},
            ),
            patch.object(pr_service.repo, "record_payment", return_value=recorded),
            patch.object(pr_service, "publish_event") as mock_pub,
            patch.object(pr_service, "log_audit") as mock_audit,
        ):
            res = pr_service.process_webhook_payment(
                tenant_id="t1",
                billing_id="b1",
                amount_ngn=Decimal("100000.00"),
                payment_method="paystack",
                payment_reference="ref-1",
                gateway_transaction_id="tx-1",
                suppress_auto_release=True,
            )

        assert res is not None
        assert res["release_note_available"] is False
        assert mock_pub.call_args.kwargs["payload"]["suppress_auto_release"] is True
        assert mock_audit.call_args.kwargs["after_state"]["suppress_auto_release"] is True

    def test_process_dva_webhook_payment_suppresses_auto_release_and_alerts_platform_on_tamper(self) -> None:
        dva_row = {
            "id": "dva-1",
            "tenant_id": "t1",
            "provider_mode": "byo_paystack",
            "pending_verification_fee_ngn": Decimal("1200.00"),
            "pending_total_ngn": Decimal("101200.00"),
            "pending_billing_ids": ["b1"],
        }
        extracted = {
            "amount_ngn": Decimal("101200.00"),
            "gateway_transaction_id": "tx-tamper-1",
            "payment_reference": "ref-1",
            "split_data": {},
        }
        with (
            patch("services.payment_release.split_guard.notify_staff") as mock_notify,
            patch.object(pr_service.repo, "insert_platform_audit_alert") as mock_platform_alert,
            patch.object(pr_service.repo, "record_platform_fee_ledger") as mock_ledger,
            patch.object(pr_service.repo, "get_billing_by_id", return_value={"id": "b1", "balance_ngn": Decimal("100000.00")}),
            patch.object(pr_service, "process_webhook_payment", return_value={"new_payment_status": "paid"}) as mock_proc,
            patch.object(pr_service.repo, "clear_customer_dva_quote") as mock_clear,
        ):
            pr_service.process_dva_webhook_payment(
                dva_row,
                extracted,
                tenant_paystack_cfg={"odum_subaccount_code": "ACCT_odum99"},
            )

        assert mock_ledger.call_args.args[0]["status"] == "split_tampered"
        assert mock_proc.call_args.kwargs["suppress_auto_release"] is True
        assert mock_proc.call_args.kwargs["amount_ngn"] == Decimal("100000.00")
        mock_notify.assert_called_once()
        mock_platform_alert.assert_called_once()
        assert mock_platform_alert.call_args.kwargs["action"] == "BYO_PAYSTACK_SPLIT_TAMPERED"
        mock_clear.assert_called_once_with("t1", "dva-1")

    def test_process_dva_webhook_payment_valid_bundle_and_partial_transfer_ledger(self) -> None:
        # Multi-invoice bundle on odum_managed
        dva_row = {
            "id": "dva-2",
            "tenant_id": "t1",
            "provider_mode": "odum_managed",
            "pending_verification_fee_ngn": Decimal("2000.00"),
            "pending_total_ngn": Decimal("152000.00"),
            "pending_billing_ids": ["b1", "b2"],
        }
        extracted = {
            "amount_ngn": Decimal("152000.00"),
            "gateway_transaction_id": "tx-bundle-1",
            "payment_reference": "ref-b",
            "split_data": {},
        }
        billings = {
            "b1": {"id": "b1", "balance_ngn": Decimal("100000.00")},
            "b2": {"id": "b2", "balance_ngn": Decimal("50000.00")},
        }
        with (
            patch.object(pr_service.repo, "record_platform_fee_ledger") as mock_ledger,
            patch.object(pr_service.repo, "get_billing_by_id", side_effect=lambda _t, bid: billings[bid]),
            patch.object(pr_service, "process_webhook_payment", return_value={"new_payment_status": "paid"}) as mock_proc,
            patch.object(pr_service.repo, "clear_customer_dva_quote") as mock_clear,
        ):
            pr_service.process_dva_webhook_payment(
                dva_row,
                extracted,
                tenant_paystack_cfg={"subaccount_code": "ACCT_tenant"},
            )

        assert mock_ledger.call_args.args[0]["status"] == "collected"
        assert mock_ledger.call_args.args[0]["collected_fee_ngn"] == Decimal("2000.00")
        assert mock_proc.call_count == 2
        assert mock_proc.call_args_list[0].kwargs["amount_ngn"] == Decimal("100000.00")
        assert mock_proc.call_args_list[1].kwargs["amount_ngn"] == Decimal("50000.00")
        assert mock_proc.call_args_list[1].kwargs["gateway_transaction_id"] == "tx-bundle-1:1"
        mock_clear.assert_called_once_with("t1", "dva-2")

        # Partial transfer on odum_managed does not overstate collected_fee_ngn
        partial_extracted = {
            "amount_ngn": Decimal("40000.00"),
            "gateway_transaction_id": "tx-partial-1",
            "payment_reference": "ref-p",
            "split_data": {},
        }
        with (
            patch.object(pr_service.repo, "record_platform_fee_ledger") as mock_ledger_p,
            patch.object(pr_service.repo, "get_billing_by_id", return_value={"id": "b1", "balance_ngn": Decimal("100000.00")}),
            patch.object(
                pr_service, "process_webhook_payment", return_value={"new_payment_status": "partially_paid"}
            ) as mock_proc_p,
            patch.object(pr_service.repo, "clear_customer_dva_quote"),
        ):
            pr_service.process_dva_webhook_payment(
                dva_row,
                partial_extracted,
                tenant_paystack_cfg={"subaccount_code": "ACCT_tenant"},
            )

        assert mock_ledger_p.call_args.args[0]["collected_fee_ngn"] == Decimal("0.00")
        assert mock_proc_p.call_args.kwargs["amount_ngn"] == Decimal("40000.00")


class TestDvaWebhookHandlerRouting:
    def _signed_event(self, payload: dict, secret: str) -> dict:
        body = json.dumps(payload)
        sig = hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha512).hexdigest()
        return {
            "requestContext": {"requestId": "req-wh", "http": {"method": "POST", "path": "/v1/webhooks/payment"}},
            "headers": {"x-paystack-signature": sig},
            "body": body,
            "isBase64Encoded": False,
        }

    def test_handler_routes_odum_managed_dva_and_catches_business_rule_error_as_200(self) -> None:
        platform_secret = "sk_live_platform_secret_key"
        payload = {
            "event": "charge.success",
            "data": {
                "id": 9001,
                "status": "success",
                "currency": "NGN",
                "amount": 5100000,
                "reference": "T_dva_9001",
                "channel": "dedicated_nuban",
                "authorization": {
                    "channel": "dedicated_nuban",
                    "receiver_bank_account_number": "9988776655",
                },
            },
        }
        dva_row = {
            "id": "dva-1",
            "tenant_id": "t1",
            "provider_mode": "odum_managed",
            "pending_billing_ids": ["b-cancelled"],
        }
        with (
            patch.object(pr_handler.repo, "find_dva_by_account_number", return_value=dva_row),
            patch("services.payment_release.paystack.get_platform_paystack_secret", return_value=platform_secret),
            patch.object(pr_handler.repo, "get_tenant_paystack_config", return_value={"mode": "odum_managed"}),
            patch.object(
                pr_handler.service,
                "process_dva_webhook_payment",
                side_effect=BusinessRuleViolationError("Billing cancelled", rule_id="BR-WEBHOOK-001"),
            ),
            patch.object(pr_handler, "notify_staff") as mock_notify,
        ):
            resp = pr_handler.lambda_handler(self._signed_event(payload, platform_secret), {})

        assert resp["statusCode"] == 200
        assert mock_notify.call_count == 2

    def test_handler_routes_checkout_bank_transfer_to_checkout_path(self) -> None:
        tenant_secret = "sk_live_tenant_secret_key"
        payload = {
            "event": "charge.success",
            "data": {
                "id": 9002,
                "status": "success",
                "currency": "NGN",
                "amount": 5000000,
                "reference": "b-checkout.abc1234567",
                "channel": "bank_transfer",
                "authorization": {
                    "channel": "bank_transfer",
                    "receiver_bank_account_number": "1122334455",
                },
            },
        }
        with (
            patch.object(pr_handler.repo, "find_dva_by_account_number") as mock_find_dva,
            patch.object(pr_handler.wh, "get_billing_tenant", return_value="t1"),
            patch.object(pr_handler.card_checkout, "resolve_route", return_value=CheckoutRoute("byo_paystack", tenant_secret)),
            patch.object(pr_handler.service, "process_webhook_payment", return_value={"new_payment_status": "paid"}) as mock_proc,
        ):
            resp = pr_handler.lambda_handler(self._signed_event(payload, tenant_secret), {})

        assert resp["statusCode"] == 200
        mock_find_dva.assert_not_called()
        mock_proc.assert_called_once()
        assert mock_proc.call_args.kwargs["billing_id"] == "b-checkout"
