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
        active_limits = {t: dict(v) for t, v in tier_limits.TIER_LIMITS.items()}

        def _fake_upsert(key: str, val: object, _actor: str) -> None:
            stored[key] = val

        def _fake_update_limits(
            tier: str,
            body: dict[str, object],
            *,
            actor_id: str,
            platform_user_id: str | None = None,
            ip_address: str | None = None,
        ) -> None:
            active_limits[tier].update(body)

        with (
            patch("services.tenant_management.plan_catalog.update_limits", side_effect=_fake_update_limits) as mock_lim,
            patch("shared.tier_limits._active_version_limits", side_effect=lambda: active_limits),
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

        mock_lim.assert_called_once()
        assert res["plans"]["starter"]["users"] == 6
        assert res["pricing"]["starter"]["monthly_price_ngn"] == 90000
        assert res["pricing"]["starter"]["monthly_price_usd"] == 62


class TestRemainingBackendFeatureGates:
    def test_starter_charge_type_capped_at_three(self) -> None:
        from services.tenant_management import rates

        existing = [{"id": f"ct-{i}", "is_active": True} for i in range(3)]
        with (
            patch("shared.tier_limits.get_tenant_tier", return_value="starter"),
            patch.object(rates.repo, "list_charge_types", return_value=existing),
        ):
            with pytest.raises(FeatureNotAvailableError) as exc:
                rates.create_charge_type("t1", {"name": "Escort Fee"}, actor_id="u1")
        assert exc.value.feature == "unlimited_charge_types"
        assert exc.value.required_tier == "business"

    def test_get_tenant_config_exposes_white_label_flag(self) -> None:
        from services.tenant_management import tenant_config

        rows = [{"config_key": "branding_config", "config_value": {"display_name": "Acme"}}]
        with (
            patch.object(tenant_config.repo, "get_all_configs", return_value=rows),
            patch.object(tenant_config, "with_logo_url", side_effect=lambda _t, v: v),
            patch("shared.tier_limits.get_tenant_tier", return_value="enterprise"),
        ):
            cfg = tenant_config.get_tenant_config("t1")
        assert cfg["branding_config"]["white_label"] is True

        with (
            patch.object(tenant_config.repo, "get_all_configs", return_value=rows),
            patch.object(tenant_config, "with_logo_url", side_effect=lambda _t, v: v),
            patch("shared.tier_limits.get_tenant_tier", return_value="starter"),
        ):
            cfg_starter = tenant_config.get_tenant_config("t1")
        assert cfg_starter["branding_config"]["white_label"] is False

    def test_scheduled_storage_fee_skips_starter_tenant(self) -> None:
        from services.scheduled import storage_fee

        with (
            patch.object(
                storage_fee,
                "_get_active_tenants",
                return_value=[{"id": "t-starter", "subscription_tier": "starter"}],
            ),
            patch.object(storage_fee, "_process_tenant") as mock_proc,
        ):
            res = storage_fee.lambda_handler.__wrapped__({}, None)
        assert res["skipped"] == 1
        assert res["processed"] == 0
        mock_proc.assert_not_called()

    def test_handler_gates_block_starter_across_new_routes(self) -> None:
        import json

        from services.excel import handler as excel_handler
        from services.notification import handler as notif_handler
        from services.tenant_management import handler as tm_handler
        from shared.tenant_context import TenantContext, UserRole

        admin_ctx = TenantContext(
            tenant_id="11111111-1111-1111-1111-111111111111",
            user_id="22222222-2222-2222-2222-222222222222",
            role=UserRole.TENANT_ADMIN,
        )

        def _event(method: str, path: str, body: dict | None = None) -> dict:
            return {
                "requestContext": {
                    "requestId": "req-1",
                    "http": {"method": method, "path": path, "sourceIp": "127.0.0.1"},
                },
                "body": json.dumps(body) if body is not None else None,
                "queryStringParameters": {},
                "headers": {},
            }

        gated_requests = [
            (tm_handler, "PATCH", "/v1/tenant/scheduled-reports/sr-1", {"enabled": False}),
            (tm_handler, "DELETE", "/v1/tenant/scheduled-reports/sr-1", None),
            (tm_handler, "POST", "/v1/tenant/webhooks/deliveries/d-1/retry", {}),
            (
                tm_handler,
                "POST",
                "/v1/tenant/config/logo/upload-url",
                {"filename": "a.png", "content_type": "image/png", "size_bytes": 100},
            ),
            (tm_handler, "PUT", "/v1/tenant/config/logo", {"file_key": "logos/a.png"}),
            (tm_handler, "POST", "/v1/tenant/config/webhook/rotate-secret", {}),
            (tm_handler, "POST", "/v1/tenant/config/webhook/test", {}),
            (tm_handler, "PUT", "/v1/tenant/config", {"branding": {"primary_color": "#112233"}}),
            (tm_handler, "POST", "/v1/tenant/users/u-2/sign-out", {}),
            (tm_handler, "PUT", "/v1/tenant/notification-templates/billing_created/sms", {"template_body": "Hi"}),
            (tm_handler, "GET", "/v1/customers/c-1/statement", None),
            (tm_handler, "POST", "/v1/customers/c-1/notes", {"body": "VIP"}),
            (tm_handler, "DELETE", "/v1/customers/c-1/notes/n-1", None),
            (excel_handler, "GET", "/v1/customers/c-1/statement/pdf", None),
            (excel_handler, "GET", "/v1/billing/receivables/export", None),
            (notif_handler, "PATCH", "/v1/notifications/announcements/requests/r-1/approve", {}),
        ]
        with (
            patch("shared.tier_limits.get_tenant_tier", return_value="starter"),
            patch("services.tenant_management.handler.get_tenant_context", return_value=admin_ctx),
            patch("services.tenant_management.handler.check_idempotency", return_value=None),
            patch("services.tenant_management.handler.record_usage"),
            patch("services.excel.handler.get_tenant_context", return_value=admin_ctx),
            patch("services.excel.handler.record_usage"),
            patch("services.notification.handler.get_tenant_context", return_value=admin_ctx),
            patch("services.notification.handler.record_usage"),
        ):
            for mod, method, path, body in gated_requests:
                entry = getattr(mod, "lambda_handler", None) or mod.http_handler
                resp = entry(_event(method, path, body), {})
                assert resp["statusCode"] == 403, f"Expected 403 for {method} {path}, got {resp['statusCode']}"
                parsed = json.loads(resp["body"])
                assert parsed["error_code"] == "FEATURE_NOT_AVAILABLE", f"Got {parsed} for {method} {path}"
