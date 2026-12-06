"""Unit tests for Tenant Admin Console Phase 4 (TC-18, TC-19, TC-20, TC-21, D7, D8).

Covers:
  - TC-18: Deeper reports (receivables, sla, team, claims_refunds, storage_fees) with equal-length previous-period deltas.
  - TC-19: Scheduled report digest CRUD + scheduled_reports job runner.
  - TC-20: Plan page summary + upgrade request routing to platform team + downgrade rejection.
  - TC-21 / D7: Full tenant data export requiring step-up re-auth, once-a-day rate limit, audit rows, and 5-min link.
  - D8: Custom domain column dropped and dead lookup removed.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest

from services.tenant_management import handler as tm_handler
from services.tenant_management import plan_and_export, reports, repository
from services.tenant_management.models import (
    CreateScheduledReportRequest,
    PlanUpgradeRequest,
    ScheduledReportFrequency,
    ScheduledReportKind,
    SubscriptionTier,
)
from shared.exceptions import BusinessRuleViolationError, StepUpRequiredError
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "11111111-1111-1111-1111-111111111111"
ADMIN_ID = "22222222-2222-2222-2222-222222222222"


def _ctx(role: UserRole = UserRole.TENANT_ADMIN) -> TenantContext:
    return TenantContext(tenant_id=TENANT_ID, user_id=ADMIN_ID, role=role, roles=frozenset({role}))


class TestTC18AndTC19ReportsAndSchedules:
    def test_storage_fees_report_compares_equal_previous_period(self) -> None:
        curr_row = [
            {"accrued_ngn": Decimal("50000"), "waived_ngn": Decimal("10000"), "net_ngn": Decimal("40000"), "customers_charged": 4}
        ]
        prev_row = [
            {"accrued_ngn": Decimal("25000"), "waived_ngn": Decimal("0"), "net_ngn": Decimal("25000"), "customers_charged": 2}
        ]
        by_cust = [
            {
                "customer_id": "c1",
                "customer_name": "Ngozi Ltd",
                "days_charged": 5,
                "net_ngn": Decimal("40000"),
                "waived_ngn": Decimal("10000"),
            }
        ]

        with patch("services.tenant_management.reports.execute_with_tenant", side_effect=[curr_row, prev_row, by_cust]):
            res = reports.get_deeper_report(TENANT_ID, "storage_fees", created_after="2026-11-01", created_before="2026-11-15")

        assert res["kind"] == "storage_fees"
        by_key = {m["key"]: m for m in res["metrics"]}
        assert by_key["accrued_ngn"]["current"] == 50000.0
        assert by_key["accrued_ngn"]["previous"] == 25000.0
        assert by_key["accrued_ngn"]["delta_pct"] == 100.0
        assert res["rows"][0]["customer_name"] == "Ngozi Ltd"

    def test_scheduled_report_crud_and_job_runner(self) -> None:
        from services.scheduled import scheduled_reports

        req = CreateScheduledReportRequest(report_kind=ScheduledReportKind.summary, frequency=ScheduledReportFrequency.weekly)
        inserted = {
            "id": "sr-1",
            "report_kind": "summary",
            "frequency": "weekly",
            "recipient_user_ids": [],
            "enabled": True,
            "last_sent_at": None,
            "created_by": ADMIN_ID,
            "created_at": datetime(2026, 11, 28, tzinfo=UTC),
        }
        with (
            patch("services.tenant_management.reports.execute_write_with_tenant", return_value=inserted),
            patch("services.tenant_management.reports.log_audit") as mock_audit,
        ):
            created = reports.create_scheduled_report(TENANT_ID, req, actor_id=ADMIN_ID)
        assert created["id"] == "sr-1"
        mock_audit.assert_called_once()

        with (
            patch("shared.job_runs._start", return_value="run-1"),
            patch("shared.job_runs._finish"),
            patch.object(scheduled_reports, "run_due_scheduled_reports", return_value={"due": 1, "sent": 1, "errors": 0}),
        ):
            out = scheduled_reports.lambda_handler({"source": "cron", "job": "scheduled_reports"}, {})
        assert out == {"due": 1, "sent": 1, "errors": 0}


class TestTC20PlanAndUpgradeRequest:
    def test_plan_summary_and_upgrade_request(self) -> None:
        tenant = {
            "id": TENANT_ID,
            "company_name": "Acme Freight",
            "subscription_tier": "starter",
            "created_at": datetime(2026, 3, 15, tzinfo=UTC),
        }
        quota = {
            "tenant_id": TENANT_ID,
            "period": "2026-11",
            "subscription_tier": "starter",
            "limits": {
                "users": {"used": 5, "max": 10},
                "containers_per_month": {"used": 2, "max": 5},
                "storage_gb": {"used": 1.0, "max": 5.0},
            },
            "api_calls": 100,
            "notifications": {"sms_sent": 1, "whatsapp_sent": 2, "emails_sent": 3},
        }
        with (
            patch.object(plan_and_export, "get_tenant", return_value=tenant),
            patch.object(plan_and_export.platform_service, "get_tenant_quota", return_value=quota),
            patch.object(plan_and_export.repo, "get_all_configs", return_value=[]),
            patch("services.tenant_management.plan_catalog.list_catalog", return_value=_catalog()),
            patch("services.tenant_management.subscriptions.get_subscription", return_value=None),
            patch("services.tenant_management.subscriptions.list_invoices", return_value=[_invoice()]),
        ):
            summary = plan_and_export.get_tenant_plan(TENANT_ID)

        # Since platform audit Phase 4a: prices from the plan catalogue, invoices from the platform's records.
        assert summary["subscription_tier"] == "starter"
        assert summary["monthly_price_usd"] == 99.0
        assert summary["monthly_price_ngn"] is None
        assert len(summary["available_plans"]) == 3
        assert summary["invoices"] == [
            {
                "id": "SX-2026-00001",
                "period": "01 Nov 2026 to 30 Nov 2026",
                "amount_minor": 9900,
                "currency": "USD",
                "amount_usd": 99.0,
                "amount_ngn": None,
                "status": "overdue",
                "issued_at": "2026-11-01",
                "due_at": "2026-11-15",
                "paid_at": None,
                "invoice_id": "a1b2c3d4-0000-4000-8000-000000000001",  # migration 099
                "payable_online": False,
                "source": "manual",
                "line_items": [],
            }
        ]

        with (
            patch.object(plan_and_export, "get_tenant", return_value=tenant),
            patch.object(
                plan_and_export.repo, "get_user_by_id", return_value={"full_name": "Ada Admin", "email": "ada@acme.test"}
            ),
            patch.object(plan_and_export.repo, "upsert_config") as mock_upsert,
            patch.object(plan_and_export, "log_audit") as mock_audit,
            patch.object(plan_and_export, "_notify_platform_team_upgrade") as mock_notify,
        ):
            upg = plan_and_export.request_plan_upgrade(
                TENANT_ID,
                PlanUpgradeRequest(requested_tier=SubscriptionTier.business, notes="Need more seats"),
                actor_id=ADMIN_ID,
            )
        assert upg["requested_tier"] == "business"
        mock_upsert.assert_called_once()
        mock_audit.assert_called_once()
        mock_notify.assert_called_once()

        # Downgrade refused
        with patch.object(plan_and_export, "get_tenant", return_value={**tenant, "subscription_tier": "enterprise"}):
            with pytest.raises(BusinessRuleViolationError) as exc:
                plan_and_export.request_plan_upgrade(
                    TENANT_ID, PlanUpgradeRequest(requested_tier=SubscriptionTier.starter), actor_id=ADMIN_ID
                )
        assert exc.value.rule_id == "PLAN_DOWNGRADE_UNSUPPORTED"


class TestTC21FullTenantDataExportAndD8:
    def test_once_a_day_limit_and_five_minute_link(self) -> None:
        recent_export = {
            "id": "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee",
            "status": "completed",
            "requested_at": datetime.now(UTC) - timedelta(hours=2),
            "completed_at": datetime.now(UTC) - timedelta(hours=1),
            "object_key": f"{TENANT_ID}/exports/offboarding/eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee.zip",
            "size_bytes": 4096,
            "sha256": "abc123",
            "row_counts": {"customer": 10},
        }
        # Within 24h -> refused
        with patch.object(plan_and_export.tenant_export, "latest_export", return_value=recent_export):
            with pytest.raises(BusinessRuleViolationError) as exc:
                plan_and_export.request_tenant_data_export(TENANT_ID, actor_id=ADMIN_ID)
        assert exc.value.rule_id == "EXPORT_DAILY_LIMIT"

        # Presigned link issued with 300s expiry and audited
        class _FakeStorage:
            def presigned_get_url(self, key: str, *, expires_in: int, response_content_disposition: str) -> str:
                assert expires_in == 300
                return f"https://storage.example.com/{key}?exp={expires_in}"

        with (
            patch.object(plan_and_export, "get_tenant", return_value={"id": TENANT_ID, "slug": "acme"}),
            patch.object(plan_and_export.tenant_export, "latest_export", return_value=recent_export),
            patch.object(plan_and_export, "get_storage_provider", return_value=_FakeStorage()),
            patch.object(plan_and_export, "log_audit") as mock_audit,
        ):
            link = plan_and_export.create_tenant_data_export_link(TENANT_ID, actor_id=ADMIN_ID)

        assert link["download_url"].endswith("?exp=300")
        assert link["filename"].startswith("shipx-data-export-acme-")
        mock_audit.assert_called_once()

    def test_d8_custom_domain_lookup_removed(self) -> None:
        assert not hasattr(repository, "get_tenant_by_custom_domain")


class TestPhase4HandlerRoutes:
    def test_export_post_requires_step_up_and_all_routes_dispatch(self) -> None:
        admin_ctx = _ctx(UserRole.TENANT_ADMIN)
        with (
            patch("services.tenant_management.handler.get_tenant_context", return_value=admin_ctx),
            patch("services.tenant_management.handler.check_idempotency", return_value=None),
            patch("services.tenant_management.handler.store_idempotency"),
            patch("services.tenant_management.handler.record_usage"),
            patch.object(tm_handler.step_up, "require_step_up", side_effect=StepUpRequiredError()),
        ):
            denied = tm_handler.lambda_handler({"requestContext": {"http": {"method": "POST", "path": "/v1/tenant/export"}}}, {})
        assert denied["statusCode"] == 403

        with (
            patch("services.tenant_management.handler.get_tenant_context", return_value=admin_ctx),
            patch("services.tenant_management.handler.check_idempotency", return_value=None),
            patch("services.tenant_management.handler.store_idempotency"),
            patch("services.tenant_management.handler.record_usage"),
            patch("shared.tier_limits.get_tenant_tier", return_value="enterprise"),
            patch.object(tm_handler.step_up, "require_step_up"),
            patch.object(tm_handler.service, "get_deeper_report", return_value={"kind": "sla", "metrics": [], "rows": []}),
            patch.object(tm_handler.service, "list_scheduled_reports", return_value=[]),
            patch.object(tm_handler.service, "create_scheduled_report", return_value={"id": "sr-1"}),
            patch.object(tm_handler.service, "update_scheduled_report", return_value={"id": "sr-1", "enabled": False}),
            patch.object(tm_handler.service, "delete_scheduled_report"),
            patch.object(tm_handler.service, "get_tenant_plan", return_value={"subscription_tier": "starter"}),
            patch.object(tm_handler.service, "request_plan_upgrade", return_value={"requested_tier": "business"}),
            patch.object(tm_handler.service, "get_tenant_data_export_status", return_value={"status": "none"}),
            patch.object(tm_handler.service, "request_tenant_data_export", return_value={"status": "pending"}),
            patch.object(tm_handler.service, "create_tenant_data_export_link", return_value={"download_url": "https://x"}),
        ):
            r_rep = tm_handler.lambda_handler(
                {"requestContext": {"http": {"method": "GET", "path": "/v1/tenant/reports/sla"}}}, {}
            )
            r_sl = tm_handler.lambda_handler(
                {"requestContext": {"http": {"method": "GET", "path": "/v1/tenant/scheduled-reports"}}}, {}
            )
            r_sc = tm_handler.lambda_handler(
                {
                    "requestContext": {"http": {"method": "POST", "path": "/v1/tenant/scheduled-reports"}},
                    "body": json.dumps({"report_kind": "summary", "frequency": "weekly"}),
                },
                {},
            )
            r_su = tm_handler.lambda_handler(
                {
                    "requestContext": {"http": {"method": "PATCH", "path": "/v1/tenant/scheduled-reports/sr-1"}},
                    "body": json.dumps({"enabled": False}),
                },
                {},
            )
            r_sd = tm_handler.lambda_handler(
                {"requestContext": {"http": {"method": "DELETE", "path": "/v1/tenant/scheduled-reports/sr-1"}}}, {}
            )
            r_pl = tm_handler.lambda_handler({"requestContext": {"http": {"method": "GET", "path": "/v1/tenants/me/plan"}}}, {})
            r_pu = tm_handler.lambda_handler(
                {
                    "requestContext": {"http": {"method": "POST", "path": "/v1/tenants/me/plan/upgrade-request"}},
                    "body": json.dumps({"requested_tier": "business"}),
                },
                {},
            )
            r_eg = tm_handler.lambda_handler({"requestContext": {"http": {"method": "GET", "path": "/v1/tenant/export"}}}, {})
            r_ep = tm_handler.lambda_handler({"requestContext": {"http": {"method": "POST", "path": "/v1/tenant/export"}}}, {})
            r_el = tm_handler.lambda_handler(
                {"requestContext": {"http": {"method": "POST", "path": "/v1/tenant/export/link"}}}, {}
            )

        assert r_rep["statusCode"] == 200
        assert r_sl["statusCode"] == 200
        assert r_sc["statusCode"] == 201
        assert r_su["statusCode"] == 200
        assert r_sd["statusCode"] == 204
        assert r_pl["statusCode"] == 200
        assert r_pu["statusCode"] == 200
        assert r_eg["statusCode"] == 200
        assert r_ep["statusCode"] == 202
        assert r_el["statusCode"] == 200


def _catalog() -> dict:
    """The plan catalogue as plan_catalog.list_catalog returns it: each tier's active version 1."""
    prices = {"starter": 9900, "business": 29900, "enterprise": 79900}
    return {
        "tiers": [
            {
                "tier": tier,
                "active": {
                    "tier": tier,
                    "version": 1,
                    "name": tier.title(),
                    "description": "",
                    "price_minor": price,
                    "currency": "USD",
                    "billing_cycle": "monthly",
                    "limits": {},
                    "features": [],
                },
                "versions": [],
            }
            for tier, price in prices.items()
        ]
    }


def _invoice() -> dict:
    from datetime import date

    return {
        "id": "a1b2c3d4-0000-4000-8000-000000000001",
        "number": "SX-2026-00001",
        "period_start": date(2026, 11, 1),
        "period_end": date(2026, 11, 30),
        "amount_minor": 9900,
        "currency": "USD",
        "status": "issued",
        "state": "overdue",
        "issued_at": date(2026, 11, 1),
        "due_at": date(2026, 11, 15),
        "paid_at": None,
        "source": "manual",
        "payable_online": False,
        "line_items": [],
    }
