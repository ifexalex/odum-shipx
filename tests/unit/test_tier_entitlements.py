"""Unit tests for Track 1: updated tier quotas, live plan pricing, and feature entitlements."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from services.metering import service as metering_service
from services.tenant_management import platform as platform_service
from shared import tier_limits
from shared.exceptions import FeatureNotAvailableError, UsageLimitExceededError


class TestTierLimitsAndFeatures:
    def test_updated_tier_limits_and_dimensions(self) -> None:
        assert tier_limits.TIER_LIMITS["starter"] == {
            "users": 5,
            "containers_per_month": 5,
            "storage_gb": 5.0,
            "warehouses": 2,
            "messages_per_month": 1500,
        }
        assert tier_limits.TIER_LIMITS["business"]["users"] == 20
        assert tier_limits.TIER_LIMITS["business"]["warehouses"] == 5
        assert tier_limits.TIER_LIMITS["enterprise"]["users"] == 100
        assert tier_limits.TIER_LIMITS["enterprise"]["warehouses"] == 999999

    def test_byo_paystack_is_enterprise_only(self) -> None:
        assert not tier_limits.has_tier_feature("starter", "byo_paystack")
        assert not tier_limits.has_tier_feature("business", "byo_paystack")
        assert tier_limits.has_tier_feature("enterprise", "byo_paystack")

        with patch.object(tier_limits, "get_tenant_tier", return_value="business"):
            with pytest.raises(FeatureNotAvailableError) as exc:
                tier_limits.require_tier_feature("t1", "byo_paystack")
        assert exc.value.error_code == "FEATURE_NOT_AVAILABLE"
        assert exc.value.status_code == 403
        assert exc.value.feature == "byo_paystack"
        assert exc.value.required_tier == "enterprise"

    def test_business_features_unlocked_on_business_and_enterprise(self) -> None:
        for feat in ("automated_storage_fees", "receivables_ageing", "approvals_inbox", "deeper_reports"):
            assert not tier_limits.has_tier_feature("starter", feat)
            assert tier_limits.has_tier_feature("business", feat)
            assert tier_limits.has_tier_feature("enterprise", feat)


class TestWarehouseAndMessageQuotas:
    def test_check_warehouse_limit_raises_when_at_cap(self) -> None:
        with (
            patch.object(metering_service, "_get_limits", return_value={"warehouses": 2}),
            patch.object(metering_service.repo, "count_active_warehouses", return_value=2),
        ):
            with pytest.raises(UsageLimitExceededError) as exc:
                metering_service.check_warehouse_limit("t1")
        assert exc.value.limit_type == "warehouses"

    def test_check_message_limit_reports_exceeded(self) -> None:
        with (
            patch.object(metering_service, "_get_limits", return_value={"messages_per_month": 1500}),
            patch.object(metering_service.repo, "count_messages_this_month", return_value=1500),
        ):
            status = metering_service.check_message_limit("t1")
        assert status == {"used": 1500, "max": 1500, "exceeded": True}


class TestPlatformLivePricingOverride:
    def test_update_plan_saves_both_limits_and_pricing(self) -> None:
        stored: dict[str, object] = {}

        def _fake_upsert(key: str, val: object, _actor: str) -> None:
            stored[key] = val

        with (
            patch.object(platform_service.repo, "get_platform_settings", return_value={}),
            patch.object(platform_service.repo, "upsert_platform_setting", side_effect=_fake_upsert),
            patch.object(platform_service.repo, "insert_platform_audit"),
            patch("shared.tier_limits._read_setting", side_effect=lambda k: stored.get(k)),
        ):
            res = platform_service.update_plan(
                "starter",
                {"users": 6, "monthly_price_ngn": 90000, "monthly_price_usd": 62},
                actor_id="pa-1",
            )

        assert res["plans"]["starter"]["users"] == 6
        assert res["pricing"]["starter"]["monthly_price_ngn"] == 90000
        assert res["pricing"]["starter"]["monthly_price_usd"] == 62
