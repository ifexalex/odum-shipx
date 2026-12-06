"""Plan prices from one source: the plan versions (migration 096).

Each plan version carries its USD list price (``price_minor``) and the naira price shown beside it (``price_ngn_minor``).
The tenant plan page, Settings → Plans and revenue read them; the ``plan_pricing`` setting is no longer read, and a price
change of either currency needs a second admin (decision D4), including from Settings → Plans.
"""

from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from services.tenant_management import plan_and_export, plan_catalog
from services.tenant_management import platform as platform_service
from shared import tier_limits
from shared.exceptions import BusinessRuleViolationError
from shared.tenant_context import TenantContext, UserRole

SUBJECT = "00000000-0000-0000-0000-00000000000a"
PLATFORM_USER = "aaaaaaaa-0000-0000-0000-000000000001"
TENANT_ID = "11111111-1111-1111-1111-111111111111"


def _platform() -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM", user_id=SUBJECT, role=UserRole.PLATFORM_ADMIN, platform_user_id=PLATFORM_USER, platform_role="owner"
    )


def _version(**overrides):
    return {
        "id": "pv-1",
        "tier": "starter",
        "version": 1,
        "name": "Starter",
        "description": "Core operations.",
        "price_minor": 5200,
        "price_ngn_minor": 7_500_000,
        "currency": "USD",
        "billing_cycle": "monthly",
        "limits": {"users": 5},
        "features": [],
        "status": "active",
        "subscribers": 2,
        **overrides,
    }


class TestPricingReadsThePlanVersions:
    def test_monthly_usd_and_naira_from_each_active_version(self) -> None:
        rows = [
            {**_version(), "tier": "starter"},
            {
                **_version(),
                "tier": "business",
                "name": "Business",
                "price_minor": 165600,
                "price_ngn_minor": 240_000_000,
                "billing_cycle": "annual",
                "version": 2,
            },
            {**_version(), "tier": "enterprise", "name": "Enterprise", "price_minor": 34500, "price_ngn_minor": None},
        ]
        with patch.object(tier_limits, "_query", return_value=rows):
            pricing = tier_limits.get_all_plan_pricing()
        assert pricing["starter"] == {
            "name": "Starter",
            "version": 1,
            "monthly_price_usd": 52,
            "monthly_price_ngn": 75000,
            "description": "Core operations.",
        }
        # An annual version counts a twelfth a month.
        assert pricing["business"]["monthly_price_usd"] == 138 and pricing["business"]["monthly_price_ngn"] == 200000
        # No naira price set: none is shown.
        assert pricing["enterprise"]["monthly_price_ngn"] is None

    def test_a_failed_read_falls_back_to_the_default_catalogue(self) -> None:
        with patch.object(tier_limits, "_query", return_value=None):
            pricing = tier_limits.get_all_plan_pricing()
        assert pricing["starter"]["monthly_price_ngn"] == 75000
        assert pricing["enterprise"]["monthly_price_usd"] == 345

    def test_the_plan_pricing_setting_is_not_read(self) -> None:
        assert not hasattr(tier_limits, "_read_setting")


class TestSettingsPlansEditor:
    @pytest.mark.parametrize(
        "body",
        [{"monthly_price_ngn": 90000}, {"monthly_price_usd": 62}, {"users": 6, "price_minor": 6200}, {"currency": "NGN"}],
    )
    def test_a_price_is_refused_with_a_pointer_to_the_approval_flow(self, body) -> None:
        with (
            patch.object(plan_catalog, "update_details") as update,
            patch.object(platform_service.repo, "upsert_platform_setting") as upsert,
            pytest.raises(BusinessRuleViolationError) as err,
        ):
            platform_service.update_plan("starter", body, actor_id=SUBJECT)
        assert err.value.rule_id == "PLAN_PRICE_NEEDS_APPROVAL"
        update.assert_not_called()
        upsert.assert_not_called()

    def test_limits_name_and_description_make_one_version(self) -> None:
        with (
            patch.object(plan_catalog, "update_details") as update,
            patch.object(platform_service, "get_plans", return_value={"plans": {}}),
        ):
            platform_service.update_plan(
                "starter",
                {"users": 6, "name": " Starter+ ", "description": "More seats", "monthly_price_ngn": None},
                actor_id=SUBJECT,
                platform_user_id=PLATFORM_USER,
            )
        update.assert_called_once()
        assert update.call_args.args == ("starter",)
        kwargs = update.call_args.kwargs
        assert kwargs["limits"] == {"users": 6}
        assert kwargs["name"] == "Starter+" and kwargs["description"] == "More seats"
        assert kwargs["platform_user_id"] == PLATFORM_USER

    def test_update_details_carries_subscribers_and_refuses_no_change(self) -> None:
        with (
            patch.object(plan_catalog, "active_version", return_value=_version()),
            patch.object(plan_catalog, "_create_version", return_value=(_version(), _version(version=2))) as create,
            patch.object(plan_catalog, "insert_platform_audit"),
        ):
            plan_catalog.update_details("starter", name="Starter+", actor_id=SUBJECT, platform_user_id=PLATFORM_USER)
        fields = create.call_args.args[1]
        assert fields["name"] == "Starter+" and fields["price_ngn_minor"] == 7_500_000 and fields["price_minor"] == 5200
        assert create.call_args.kwargs == {"created_by": PLATFORM_USER, "carry_subscribers": True}

        with (
            patch.object(plan_catalog, "active_version", return_value=_version()),
            pytest.raises(BusinessRuleViolationError) as err,
        ):
            plan_catalog.update_details("starter", name="Starter", actor_id=SUBJECT, platform_user_id=None)
        assert err.value.rule_id == "PLAN_VERSION_UNCHANGED"


class TestNairaPriceIsAPriceChange:
    def test_a_naira_change_needs_a_second_admin(self) -> None:
        with (
            patch.object(plan_catalog, "active_version", return_value=_version()),
            patch.object(plan_catalog.approvals, "request_protected_action", return_value={"outcome": "pending_approval"}) as req,
            patch.object(plan_catalog, "_create_version") as create,
        ):
            plan_catalog.request_version(_platform(), "starter", {"price_ngn_minor": 9_000_000}, confirm=None)
        create.assert_not_called()
        protected = req.call_args.args[1]
        assert protected.payload["fields"]["price_ngn_minor"] == 9_000_000
        assert "52.00 USD/month (NGN 90,000)" in protected.summary

    def test_a_request_made_before_096_keeps_the_current_naira_price(self) -> None:
        payload = {"tier": "starter", "from_version": 1, "fields": {"price_minor": 6200}, "requested_by": PLATFORM_USER}
        with (
            patch.object(plan_catalog, "active_version", return_value=_version()),
            patch.object(plan_catalog, "_create_version", return_value=(_version(), _version(version=2))) as create,
            patch.object(plan_catalog, "insert_platform_audit"),
        ):
            plan_catalog.execute_price_change(payload, SUBJECT, None)
        assert create.call_args.args[1]["price_ngn_minor"] == 7_500_000


class TestTenantPlanPage:
    def test_naira_comes_from_the_versions_and_the_tenants_own_version(self) -> None:
        catalog = {
            "tiers": [
                {"tier": t, "active": _version(tier=t, name=t.title(), price_ngn_minor=ngn), "versions": []}
                for t, ngn in (("starter", 7_500_000), ("business", 20_000_000), ("enterprise", None))
            ]
        }
        # The tenant is grandfathered on an older starter version with its own naira price.
        subscription = {
            "plan_name": "Starter",
            "version": 1,
            "price_minor": 9900,
            "price_ngn_minor": 14_000_000,
            "currency": "USD",
            "billing_cycle": "monthly",
            "renews_on": "2026-12-15",
            "status": "active",
            "trial_ends_at": None,
        }
        tenant = {
            "id": TENANT_ID,
            "company_name": "Acme",
            "subscription_tier": "starter",
            "created_at": datetime(2026, 3, 15, tzinfo=UTC),
        }
        quota = {"limits": {}, "period": "2026-12", "api_calls": 0, "notifications": {}}
        with (
            patch.object(plan_and_export, "get_tenant", return_value=tenant),
            patch.object(plan_and_export.platform_service, "get_tenant_quota", return_value=quota),
            patch.object(plan_and_export.repo, "get_all_configs", return_value=[]),
            patch("services.tenant_management.plan_catalog.list_catalog", return_value=catalog),
            patch("services.tenant_management.subscriptions.get_subscription", return_value=subscription),
            patch("services.tenant_management.subscriptions.list_invoices", return_value=[]),
        ):
            summary = plan_and_export.get_tenant_plan(TENANT_ID)
        assert summary["monthly_price_usd"] == 99.0 and summary["monthly_price_ngn"] == 140000.0
        plans = {p["tier"]: p for p in summary["available_plans"]}
        assert plans["starter"]["monthly_price_ngn"] == 75000.0 and plans["starter"]["monthly_price_usd"] == 52.0
        assert plans["business"]["price_ngn_minor"] == 20_000_000
        assert plans["enterprise"]["monthly_price_ngn"] is None
