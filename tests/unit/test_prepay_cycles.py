"""Paying ahead (migration 102): which cycle and price apply, the options, the route, and the second-admin rule."""

import json
from unittest.mock import patch

from services.tenant_management import invoicing, plan_catalog

TENANT_ID = "11111111-2222-3333-4444-555555555555"
MONTHLY = {
    "billing_cycle": "monthly",
    "pay_cycle": "monthly",
    "price_ngn_minor": 7_500_000,
    "price_ngn_quarterly_minor": 20_250_000,
    "price_ngn_annual_minor": 75_000_000,
}


class TestCyclePrice:
    def test_a_monthly_version_pays_on_the_tenants_choice(self) -> None:
        assert invoicing.subscription_cycle({**MONTHLY, "pay_cycle": "quarterly"}) == "quarterly"
        assert invoicing.cycle_price(MONTHLY, "quarterly") == 20_250_000
        assert invoicing.cycle_price(MONTHLY, "annual") == 75_000_000

    def test_a_version_priced_per_year_is_annual_at_its_own_price(self) -> None:
        yearly = {"billing_cycle": "annual", "pay_cycle": "monthly", "price_ngn_minor": 80_000_000}
        assert invoicing.subscription_cycle(yearly) == "annual"
        assert invoicing.cycle_price(yearly, "annual") == 80_000_000
        assert invoicing.billing_options(yearly) == [{"cycle": "annual", "price_minor": 80_000_000, "saving_minor": 0}]

    def test_a_cycle_without_a_price_is_not_offered(self) -> None:
        options = invoicing.billing_options({**MONTHLY, "price_ngn_quarterly_minor": None})
        assert [o["cycle"] for o in options] == ["monthly", "annual"]


class TestRoute:
    def _call(self, role: str, body: dict):
        from services.tenant_management import handler
        from shared.tenant_context import TenantContext, UserRole

        ctx = TenantContext(tenant_id=TENANT_ID, user_id="u1", role=UserRole(role))
        event = {
            "requestContext": {"http": {"method": "POST", "path": "/v1/tenants/me/plan/billing-cycle"}},
            "body": json.dumps(body),
        }
        with (
            patch("services.tenant_management.handler.get_tenant_context", return_value=ctx),
            patch("services.tenant_management.handler.check_idempotency", return_value=None),
            patch("services.tenant_management.handler.store_idempotency"),
            patch("services.tenant_management.handler.record_usage"),
            patch.object(invoicing, "request_cycle_change", return_value={"pending_billing_cycle": "annual"}) as change,
        ):
            return handler.lambda_handler(event, {}), change

    def test_a_tenant_admin_asks_to_pay_yearly(self) -> None:
        response, change = self._call("tenant_admin", {"billing_cycle": "annual"})
        assert response["statusCode"] == 200
        assert change.call_args.args == (TENANT_ID, "annual")

    def test_an_unknown_cycle_and_staff_are_refused(self) -> None:
        response, change = self._call("tenant_admin", {"billing_cycle": "weekly"})
        assert response["statusCode"] in (400, 422)
        response, _ = self._call("nigeria_office_staff", {"billing_cycle": "annual"})
        assert response["statusCode"] == 403
        change.assert_not_called()


class TestSecondAdmin:
    def test_changing_the_annual_price_is_a_price_change(self) -> None:
        assert "price_ngn_annual_minor" in plan_catalog._COMMERCIAL
        assert "price_ngn_quarterly_minor" in plan_catalog._COMMERCIAL

    def test_settings_plans_refuses_them(self) -> None:
        from services.tenant_management import platform

        assert "price_ngn_annual_minor" in platform._PRICE_KEYS
        assert "price_ngn_quarterly_minor" in platform._PRICE_KEYS
