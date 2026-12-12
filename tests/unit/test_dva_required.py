"""Customers pay by DVA or card only (owner's decision 2026-12-06), so ODUM's fee is never bypassed.

Normal bank transfer to the tenant's own account is retired: customers can no longer submit transfer claims, the
tenant's bank details are no longer shown or printed, and a tenant cannot disconnect its DVA setup. A key saved on
Enterprise stops issuing DVAs when the tenant leaves Enterprise; ODUM's DVA takes over once a payout account is set.
"""

import json
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from services.payment_release import card_checkout
from services.payment_release import service as pr_service
from shared.exceptions import BusinessRuleViolationError
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "11111111-2222-3333-4444-555555555555"
BYO = {"enabled": True, "mode": "byo_paystack", "secret_key_encrypted": "enc", "odum_split_code": "SPL_odum"}
MANAGED = {"enabled": True, "mode": "odum_managed", "subaccount_code": "ACCT_t"}


def _accepting(cfg: dict | None, tier: str) -> bool:
    with (
        patch.object(card_checkout.repo, "get_tenant_paystack_config", return_value=cfg),
        patch.object(card_checkout.repo, "get_tenant_paystack_secret", return_value="sk_t"),
        patch.object(card_checkout.paystack, "get_platform_paystack_secret", return_value="sk_platform"),
        patch.object(card_checkout, "get_tenant_tier", return_value=tier),
    ):
        return card_checkout.accepting_payments(TENANT_ID)


class TestAcceptingPayments:
    @pytest.mark.parametrize("tier", ["starter", "business", "enterprise"])
    def test_odums_dva_on_any_plan(self, tier: str) -> None:
        assert _accepting(MANAGED, tier) is True

    def test_its_own_key_on_enterprise(self) -> None:
        assert _accepting(BYO, "enterprise") is True

    def test_its_own_key_after_leaving_enterprise(self) -> None:
        assert _accepting(BYO, "business") is False

    def test_nothing_set_up(self) -> None:
        assert _accepting(None, "starter") is False


class TestDvaAfterLeavingEnterprise:
    def test_a_new_dva_on_the_tenants_own_key_is_refused(self) -> None:
        customer = {"id": "cust-1", "name": "Ada Obi", "email": "ada@example.com"}
        billing = {"id": "bill-1", "customer_id": "cust-1", "status": "unpaid", "balance_ngn": Decimal("100000.00")}
        with (
            patch.object(pr_service.repo, "get_customer_by_user_id", return_value=customer),
            patch.object(pr_service.repo, "get_billing_by_id", return_value=billing),
            patch.object(pr_service.repo, "get_tenant_paystack_config", return_value=BYO),
            patch.object(card_checkout, "get_tenant_tier", return_value="business"),
            patch("services.payment_release.paystack.create_dedicated_account") as create,
            pytest.raises(BusinessRuleViolationError) as exc,
        ):
            pr_service.create_dva_quote(TENANT_ID, ["bill-1"], ctx=SimpleNamespace(user_id="user-1"))
        assert exc.value.rule_id == "BYO_PAYSTACK_NOT_IN_PLAN"
        create.assert_not_called()


class TestTenantConfig:
    def _config(self, role: UserRole, rows: list[dict], tier: str) -> dict:
        from services.tenant_management import tenant_config

        ctx = TenantContext(tenant_id=TENANT_ID, user_id="u1", role=role)
        with (
            patch.object(tenant_config.repo, "get_all_configs", return_value=rows),
            patch.object(card_checkout.repo, "get_tenant_paystack_config", return_value=BYO),
            patch.object(card_checkout.repo, "get_tenant_paystack_secret", return_value="sk_t"),
            patch.object(card_checkout, "get_tenant_tier", return_value=tier),
        ):
            return tenant_config.get_tenant_config(TENANT_ID, ctx=ctx)

    ROWS = [
        {"config_key": "bank_transfer_config", "config_value": {"bank_name": "GTBank", "account_number": "0123456789"}},
        {"config_key": "paystack_config", "config_value": BYO},
    ]

    def test_customers_see_payments_closed_when_the_key_is_no_longer_in_the_plan(self) -> None:
        assert self._config(UserRole.CUSTOMER, self.ROWS, "business")["paystack_config"]["enabled"] is False
        assert self._config(UserRole.CUSTOMER, self.ROWS, "enterprise")["paystack_config"]["enabled"] is True

    def test_the_admin_is_told_too(self) -> None:
        assert self._config(UserRole.TENANT_ADMIN, self.ROWS, "business")["paystack_config"]["accepting_payments"] is False

    @pytest.mark.parametrize("role", [UserRole.CUSTOMER, UserRole.NIGERIA_OFFICE_STAFF, UserRole.TENANT_ADMIN])
    def test_the_tenants_own_bank_account_is_never_returned(self, role: UserRole) -> None:
        assert "bank_transfer_config" not in self._config(role, self.ROWS, "enterprise")

    def test_bank_details_can_no_longer_be_saved(self) -> None:
        from services.tenant_management import service
        from services.tenant_management.models import UpdateTenantConfigRequest

        req = UpdateTenantConfigRequest.model_validate({"bank_transfer_config": {"bank_name": "GTBank"}})
        with (
            patch.object(service.repo, "get_all_configs", return_value=[]),
            patch.object(service.repo, "upsert_config") as upsert,
        ):
            service.update_tenant_config(TENANT_ID, req, actor_id="u1")
        upsert.assert_not_called()


def _route(handler_module: str, method: str, path: str, role: UserRole, body: dict | None = None) -> dict:
    import importlib

    handler = importlib.import_module(f"services.{handler_module}.handler")
    ctx = TenantContext(tenant_id=TENANT_ID, user_id="u1", role=role)
    event = {"requestContext": {"http": {"method": method, "path": path}}, "body": json.dumps(body or {})}
    with (
        patch(f"services.{handler_module}.handler.get_tenant_context", return_value=ctx),
        patch(f"services.{handler_module}.handler.record_usage", create=True),
    ):
        return handler.lambda_handler(event, {})


class TestRetiredRoutes:
    def test_a_customer_cannot_submit_a_transfer_claim(self) -> None:
        body = {"amount_ngn": "1000", "evidence_file_key": "k", "evidence_file_name": "r.png"}
        response = _route("payment_release", "POST", "/v1/payments/b1/claims", UserRole.CUSTOMER, body)
        assert response["statusCode"] in (404, 405)

    def test_nor_upload_a_receipt_for_one(self) -> None:
        body = {"billing_id": "b1", "filename": "r.png", "content_type": "image/png"}
        response = _route("payment_release", "POST", "/v1/payments/claims/presigned-url", UserRole.CUSTOMER, body)
        assert response["statusCode"] in (404, 405)

    def test_a_tenant_cannot_disconnect_its_dva(self) -> None:
        response = _route("tenant_management", "DELETE", "/v1/tenant/config/paystack", UserRole.TENANT_ADMIN)
        assert response["statusCode"] in (404, 405)


class TestStaffRecordADirectTransfer:
    """A customer who pays straight into the tenant's own bank account is never blocked (owner's decision 2026-12-06).

    Staff record it on the invoice ("Record payment", method Bank transfer) whatever the plan and whether or not the
    tenant has a DVA; it marks the invoice paid like any other payment.
    """

    @pytest.mark.parametrize("role", [UserRole.ACCOUNTING_STAFF, UserRole.FINANCE_MANAGER, UserRole.TENANT_ADMIN])
    def test_staff_record_it_with_no_dva_set_up(self, role: UserRole) -> None:
        body = {"amount_ngn": "50656.00", "payment_method": "bank_transfer", "payment_reference": "NIP/GTB/001"}
        with (
            patch.object(pr_service.repo, "get_tenant_paystack_config", return_value=None),
            patch.object(pr_service, "confirm_payment", return_value={"new_payment_status": "paid"}) as record,
            patch("services.payment_release.handler.check_idempotency", return_value=None, create=True),
            patch("services.payment_release.handler.store_idempotency", create=True),
        ):
            response = _route("payment_release", "POST", "/v1/payments/b1/confirm", role, body)
        assert response["statusCode"] == 201
        assert record.call_args.args[2].payment_method == "bank_transfer"

    @pytest.mark.parametrize("status", ["unpaid", "partially_paid", "released_with_outstanding"])
    def test_any_invoice_still_owing_takes_it(self, status: str) -> None:
        billing = {"id": "b1", "status": status, "customer_id": "c1", "tenant_id": TENANT_ID}
        req = pr_service.ConfirmPaymentRequest(amount_ngn=Decimal("1000"), payment_method="bank_transfer")
        with (
            patch.object(pr_service.repo, "get_billing_by_id", return_value=billing),
            patch.object(pr_service.repo, "get_tenant_short", return_value="ACM"),
            patch.object(pr_service.repo, "record_payment", side_effect=RuntimeError("reached the write")),
        ):
            with pytest.raises(RuntimeError, match="reached the write"):  # past every refusal
                pr_service.confirm_payment(TENANT_ID, "b1", req, actor_id="u1", ctx=SimpleNamespace(role="tenant_admin"))
