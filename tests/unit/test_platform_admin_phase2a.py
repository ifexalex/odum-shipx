"""Platform admin audit, Phase 2a: tenant health, the Overview, and the richer tenant list (C-01, C-06–C-09)."""

import json
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import pytest

from shared.tenant_context import TenantContext, UserRole
from shared.tenant_health import HealthInputs, band_for, score_tenant

NOW = datetime(2026, 11, 28, 12, tzinfo=UTC)
TENANT = "11111111-1111-1111-1111-111111111111"


def _inputs(**overrides) -> HealthInputs:
    base = {
        "now": NOW,
        "tenant_created_at": NOW - timedelta(days=200),
        "last_activity_at": NOW - timedelta(days=1),
        "api_calls_recent": 1000,
        "api_calls_prior": 1000,
        "messages_sent": 100,
        "messages_failed": 0,
        "staff_seats": 5,
        "containers_this_month": 2,
        "storage_bytes": 1024**3,
        "limits": {"users": 50, "containers_per_month": 25, "storage_gb": 25.0},
    }
    return HealthInputs(**(base | overrides))


def _keys(factors) -> list[str]:
    return [f["key"] for f in factors]


# ---------------------------------------------------------------------------
# Health score (C-08)
# ---------------------------------------------------------------------------


class TestHealthScore:
    def test_a_busy_tenant_within_its_limits_is_fully_healthy(self):
        assert score_tenant(_inputs()) == (100, "healthy", [])

    @pytest.mark.parametrize(
        ("idle_days", "impact"),
        [(3, None), (10, -20), (45, -40)],
    )
    def test_inactivity_costs_more_the_longer_it_lasts(self, idle_days, impact):
        _, _, factors = score_tenant(_inputs(last_activity_at=NOW - timedelta(days=idle_days)))
        assert [f["impact"] for f in factors if f["key"] == "inactivity"] == ([impact] if impact else [])

    def test_never_active_is_the_largest_inactivity_penalty(self):
        score, band, factors = score_tenant(_inputs(last_activity_at=None))
        assert (score, band, factors[0]["key"], factors[0]["impact"]) == (60, "watch", "inactivity", -40)

    def test_falling_usage_is_measured_against_the_previous_fortnight(self):
        assert _keys(score_tenant(_inputs(api_calls_recent=600))[2]) == ["usage_drop"]  # -40% → -10
        sharp = score_tenant(_inputs(api_calls_recent=100))[2][0]
        assert (sharp["impact"], sharp["detail"]) == (-20, "API calls down 90% on the previous 14 days.")

    def test_a_new_tenant_has_no_usage_trend_to_judge(self):
        young = _inputs(tenant_created_at=NOW - timedelta(days=10), api_calls_recent=0, api_calls_prior=500)
        assert "usage_drop" not in _keys(score_tenant(young)[2])

    def test_message_failures_need_enough_messages_to_count(self):
        assert _keys(score_tenant(_inputs(messages_sent=2, messages_failed=3))[2]) == []
        assert [f["impact"] for f in score_tenant(_inputs(messages_sent=90, messages_failed=10))[2]] == [-10]
        assert [f["impact"] for f in score_tenant(_inputs(messages_sent=70, messages_failed=30))[2]] == [-20]

    def test_limit_pressure_names_the_tightest_limit(self):
        near = score_tenant(_inputs(staff_seats=46))[2][0]
        assert (near["impact"], near["detail"]) == (-10, "Staff seats at 92% of the plan.")
        at = score_tenant(_inputs(containers_this_month=25))[2][0]
        assert (at["impact"], at["label"]) == (-20, "At a plan limit")

    def test_unlimited_or_missing_limits_are_not_pressure(self):
        assert score_tenant(_inputs(limits={"users": 0}))[2] == []
        assert score_tenant(_inputs(limits={}))[2] == []

    def test_factors_add_up_and_the_worst_comes_first(self):
        score, band, factors = score_tenant(_inputs(last_activity_at=None, messages_sent=70, messages_failed=30, staff_seats=50))
        assert (score, band) == (20, "at_risk")
        assert factors[0]["impact"] == -40

    @pytest.mark.parametrize(
        ("score", "band"), [(100, "healthy"), (80, "healthy"), (79, "watch"), (50, "watch"), (49, "at_risk")]
    )
    def test_bands(self, score, band):
        assert band_for(score) == band


class TestBulkLimits:
    def test_four_reads_for_any_number_of_tenants(self):
        """Active versions, subscriptions, quota overrides and paid add-ons: four reads however many tenants."""
        from shared import tier_limits

        def read(_scope, sql, params):
            if "tenant_addon" in sql:  # paid add-ons (migration 101): t3 bought 2 extra seats
                return [{"tenant_id": "t3", "kind": "extra_seats", "quantity": 2}]
            if "tenant_limit_override" in sql:  # the overrides register (Phase 4c)
                return [{"tenant_id": "t2", "dimension": "users", "value": 99}]
            if "tenant_subscription" in sql:
                return []
            return [{"tier": "starter", "limits": {"users": 12}}]

        with patch("shared.db.execute_with_tenant", side_effect=read) as reads:
            limits = tier_limits.effective_limits_for([("t1", "starter"), ("t2", "starter"), ("t3", "business")])
        assert (limits["t1"]["users"], limits["t2"]["users"], limits["t3"]["users"]) == (12, 99, 22)
        assert reads.call_count == 4


class TestHealthRefresh:
    def test_each_tenant_is_scored_and_upserted_and_one_failure_does_not_stop_the_rest(self):
        from services.scheduled import tenant_metrics as tm

        row = {
            "tenant_id": TENANT,
            "subscription_tier": "starter",
            "tenant_created_at": NOW - timedelta(days=100),
            "last_activity_at": None,
            "api_calls_recent": 0,
            "api_calls_prior": 0,
            "messages_sent": 0,
            "messages_failed": 0,
            "containers_this_month": 0,
            "staff_seats": 1,
            "storage_bytes": 0,
        }
        bad = row | {"tenant_id": "bad", "api_calls_recent": "not a number"}
        writes: list[dict] = []
        with (
            patch.object(tm, "execute_with_tenant", return_value=[bad, row]),
            patch("shared.tier_limits.effective_limits_for", return_value={TENANT: {"users": 10}}),
            patch.object(tm, "execute_write_with_tenant", side_effect=lambda t, s, p=None: writes.append(p)),
        ):
            result = tm.refresh_health(NOW)
        assert result == {"health_scored": 1, "health_errors": 1}
        assert (writes[0]["tenant_id"], writes[0]["score"], writes[0]["band"]) == (TENANT, 60, "watch")
        assert json.loads(writes[0]["factors"])[0]["key"] == "inactivity"


# ---------------------------------------------------------------------------
# Tenant list (C-01, C-06)
# ---------------------------------------------------------------------------


class TestTenantListQuery:
    def _run(self, **kwargs):
        from services.tenant_management import repository as repo

        calls: list[tuple[str, dict]] = []

        def fake(_tenant, query, params=None):
            calls.append((" ".join(query.split()), params or {}))
            return [{"cnt": 1}] if "COUNT(*) AS cnt" in query and "LATERAL" not in query else []

        with patch.object(repo, "execute_with_tenant", side_effect=fake):
            repo.list_tenants(limit=10, **kwargs)
        return calls

    def test_health_and_factor_filter_the_page_and_the_total(self):
        page, count = self._run(health="at_risk", factor="limit_pressure")
        for sql, params in (page, count):
            assert "h.band = %(health)s" in sql
            assert "h.factors @> jsonb_build_array(jsonb_build_object('key', %(factor)s::text))" in sql
            assert (params["health"], params["factor"]) == ("at_risk", "limit_pressure")
        assert "LEFT JOIN tenant_health h" in count[0]

    def test_rows_carry_health_usage_and_the_export_state(self):
        sql = self._run()[0][0]
        for column in ("h.score AS health_score", "AS containers_this_month", "AS storage_bytes", "e.status AS export_status"):
            assert column in sql

    def test_the_sort_reaches_the_query_and_the_cursor(self):
        from services.tenant_management import repository as repo

        with (
            patch.object(repo, "execute_with_tenant", return_value=[{"cnt": 0}]),
            patch("shared.pagination.extract_page", return_value=([], None, False)) as extract,
        ):
            repo.list_tenants(limit=10, sort="health_score", direction="asc")
        assert extract.call_args.kwargs["sort_field"] == "health_score"


def _platform_event(method: str, path: str, query: dict | None = None) -> dict:
    return {
        "requestContext": {"requestId": "r", "http": {"method": method, "path": path}, "identity": {"sourceIp": "1.1.1.1"}},
        "headers": {},
        "body": None,
        "queryStringParameters": query or {},
        "pathParameters": {},
    }


def _call(event: dict) -> dict:
    from services.tenant_management import handler

    ctx = TenantContext(
        tenant_id="PLATFORM", user_id="s", role=UserRole.PLATFORM_ADMIN, platform_user_id="pu", platform_role="finance"
    )
    with patch("services.tenant_management.handler.get_tenant_context", return_value=ctx):
        return handler.lambda_handler(event, None)


class TestTenantListRoute:
    def test_new_parameters_pass_through(self):
        with patch("services.tenant_management.handler.service.list_tenants", return_value=([], None, False, 0)) as lt:
            resp = _call(
                _platform_event(
                    "GET",
                    "/v1/platform/tenants",
                    {"health": "watch", "factor": "inactivity", "sort": "last_activity_at", "direction": "asc"},
                )
            )
        assert resp["statusCode"] == 200
        kwargs = lt.call_args.kwargs
        assert (kwargs["health"], kwargs["factor"], kwargs["sort"], kwargs["direction"]) == (
            "watch",
            "inactivity",
            "last_activity_at",
            "asc",
        )

    @pytest.mark.parametrize("query", [{"sort": "password"}, {"health": "dying"}, {"factor": "x"}, {"direction": "up"}])
    def test_unknown_values_are_refused(self, query):
        with patch("services.tenant_management.handler.service.list_tenants") as lt:
            assert _call(_platform_event("GET", "/v1/platform/tenants", query))["statusCode"] == 422
        lt.assert_not_called()


class TestCsvExport:
    def test_a_read_only_admin_can_export_and_formulas_are_neutralised(self):
        rows = [{"company_name": '=HYPERLINK("http://x")', "slug": "evil", "id": TENANT, "users_limit": None}]
        with (
            patch("services.tenant_management.tenants.repo.list_tenants_for_export", return_value=rows) as export,
            patch("shared.tier_limits.effective_limits_for", return_value={TENANT: {"users": 10}}),
        ):
            resp = _call(_platform_event("GET", "/v1/platform/tenants/export", {"health": "at_risk"}))
        assert resp["statusCode"] == 200
        assert resp["headers"]["Content-Type"].startswith("text/csv")
        assert 'attachment; filename="shipx-tenants-' in resp["headers"]["Content-Disposition"]
        lines = resp["body"].splitlines()
        assert lines[0].startswith("Company,Slug,Tenant ID")
        assert lines[1].startswith("\"'=HYPERLINK")
        assert export.call_args.args[3] == "at_risk"

    def test_the_excel_service_still_uses_the_same_guard(self):
        from services.excel._tables import csv_safe as excel_guard
        from shared.csv_safety import csv_safe

        assert excel_guard is csv_safe


# ---------------------------------------------------------------------------
# Overview (C-07, C-09)
# ---------------------------------------------------------------------------


class TestOverview:
    def _fake(self, query, params=None):
        q = " ".join(query.split())
        if "GROUP BY metric_date" in q:
            return [
                {
                    "metric_date": date(2026, 11, 27),
                    "api_calls": 40,
                    "containers_created": 1,
                    "messages_failed": 0,
                    "active_tenants": 3,
                }
            ]
        if "AS active_tenants" in q:
            return [
                {
                    "active_tenants": 4,
                    "suspended_tenants": 1,
                    "offboarded_tenants": 0,
                    "at_risk_tenants": 2,
                    "open_leads": 1,
                    "open_approvals": 0,
                    "staff_seats": 9,
                    "containers_30d": 3,
                    "api_calls_30d": 500,
                }
            ]
        if "AS at_risk," in q or "AS limit_pressure" in q:
            return [
                {
                    "at_risk": 2,
                    "limit_pressure": 1,
                    "delivery_failures": 0,
                    "deletions_due": 1,
                    "long_suspensions": 1,
                    "pending_approvals": 0,
                    "new_leads": 1,
                }
            ]
        if "DISTINCT ON (job)" in q:
            return [{"job": "data_cleanup", "started_at": NOW}]
        if "GROUP BY metric_date" in q:
            return [
                {
                    "metric_date": date(2026, 11, 27),
                    "api_calls": 40,
                    "containers_created": 1,
                    "messages_failed": 0,
                    "active_tenants": 3,
                }
            ]
        return []

    def test_one_call_returns_kpis_the_queue_and_90_days(self):
        from services.tenant_management import overview

        with patch.object(overview, "execute_with_tenant", side_effect=lambda t, q, p=None: self._fake(q, p)):
            data = overview.get_overview(NOW)
        assert data["kpis"]["at_risk_tenants"] == 2 and data["kpis"]["failed_jobs"] == 1
        rules = {a["rule"]: a for a in data["attention"]}
        assert rules["limit_pressure"]["link"] == "/platform/tenants?factor=limit_pressure"
        assert rules["deletions_due"]["link"] == "/platform/tenants?view=offboarding"
        assert rules["failed_jobs"]["items"][0]["job"] == "data_cleanup"
        assert len(data["trends"]) == 90 and data["trends"][-1]["date"] == "2026-11-28"
        assert data["trends"][-2]["api_calls"] == 40 and data["trends"][-1]["api_calls"] == 0

    def test_the_route_needs_only_read(self):
        with patch("services.tenant_management.handler.overview.get_overview", return_value={"kpis": {}}):
            assert _call(_platform_event("GET", "/v1/platform/overview"))["statusCode"] == 200


class TestMetricSeries:
    def test_an_unknown_metric_is_refused(self):
        resp = _call(_platform_event("GET", "/v1/platform/metrics", {"metric": "customer_names"}))
        assert resp["statusCode"] == 422

    def test_one_tenant_or_every_tenant(self):
        from services.tenant_management import overview

        with patch.object(
            overview, "execute_with_tenant", return_value=[{"metric_date": date(2026, 11, 28), "value": 7}]
        ) as read:
            series = overview.get_metric_series("api_calls", 3, TENANT, NOW)
        assert [p["value"] for p in series["points"]] == [0, 0, 7]
        sql, params = read.call_args.args[1], read.call_args.args[2]
        assert "SUM(api_calls)" in sql and "tenant_id = %(tenant_id)s" in sql and params["tenant_id"] == TENANT

    @pytest.mark.parametrize("days", [0, 366])
    def test_days_are_bounded(self, days):
        from services.tenant_management import overview
        from shared.exceptions import ValidationError

        with pytest.raises(ValidationError):
            overview.get_metric_series("api_calls", days)
