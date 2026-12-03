"""The platform Overview: what needs a platform admin today, in one call (platform audit Phase 2a, C-07, C-09).

``get_overview`` returns the KPI strip, the needs-attention queue (each rule with its count and the console link to the
filtered list behind it) and 90 days of platform-wide trends from ``tenant_metrics_daily``. Aggregates only: counts and
tenant metadata, never a tenant's customer records. ``get_metric_series`` serves one metric over time, platform-wide or
for one tenant (Tenant 360 in Phase 2b).

Overdue invoices and trials ending joined the queue in Phase 4b (C-04, C-14).
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any

from shared.db import execute_with_tenant
from shared.exceptions import ValidationError
from shared.seats import staff_seat_condition
from shared.tenant_context import PLATFORM_TENANT_ID

TREND_DAYS = 90
DELETION_WINDOW_DAYS = 14
LONG_SUSPENSION_DAYS = 30
TRIAL_ENDING_DAYS = 7

# Numeric tenant_metrics_daily columns that can be charted.
SERIES_METRICS = frozenset(
    {
        "customers_total",
        "customers_new",
        "containers_created",
        "containers_processed",
        "api_calls",
        "storage_bytes",
        "sms_sent",
        "sms_failed",
        "whatsapp_sent",
        "whatsapp_failed",
        "email_sent",
        "email_failed",
        "staff_seats",
    }
)

# Module constants only are spliced into these statements; every value is a parameter.
_KPI_SQL = f"""
    SELECT
        (SELECT COUNT(*) FROM tenant WHERE status = 'active') AS active_tenants,
        (SELECT COUNT(*) FROM tenant WHERE status = 'suspended') AS suspended_tenants,
        (SELECT COUNT(*) FROM tenant WHERE status = 'offboarded') AS offboarded_tenants,
        (SELECT COUNT(*) FROM tenant_health h JOIN tenant t ON t.id = h.tenant_id
          WHERE h.band = 'at_risk' AND t.status IN ('active', 'suspended')) AS at_risk_tenants,
        (SELECT COUNT(*) FROM tenant_onboarding_request WHERE status IN ('new', 'contacted', 'approved')) AS open_leads,
        (SELECT COUNT(*) FROM platform_approval WHERE status IN ('pending', 'scheduled')) AS open_approvals,
        (SELECT COUNT(*) FROM tenant_user WHERE {staff_seat_condition("tenant_user")}) AS staff_seats,
        (SELECT COALESCE(SUM(containers_created), 0) FROM tenant_metrics_daily
          WHERE metric_date > %(today)s - 30) AS containers_30d,
        (SELECT COALESCE(SUM(api_calls), 0) FROM tenant_metrics_daily WHERE metric_date > %(today)s - 30) AS api_calls_30d
"""

_ATTENTION_SQL = """
    SELECT
        (SELECT COUNT(*) FROM tenant_health h JOIN tenant t ON t.id = h.tenant_id
          WHERE h.band = 'at_risk' AND t.status IN ('active', 'suspended')) AS at_risk,
        (SELECT COUNT(*) FROM tenant_health h JOIN tenant t ON t.id = h.tenant_id
          WHERE h.factors @> '[{"key": "limit_pressure"}]' AND t.status = 'active') AS limit_pressure,
        (SELECT COUNT(*) FROM tenant_health h JOIN tenant t ON t.id = h.tenant_id
          WHERE h.factors @> '[{"key": "delivery_failures"}]' AND t.status = 'active') AS delivery_failures,
        (SELECT COUNT(*) FROM tenant
          WHERE status = 'offboarded' AND deletion_scheduled_at IS NOT NULL
            AND deletion_scheduled_at <= %(now)s + make_interval(days => %(deletion_days)s)) AS deletions_due,
        (SELECT COUNT(*) FROM tenant t
          WHERE t.status = 'suspended'
            AND COALESCE(
                  (SELECT MAX(pal.created_at) FROM platform_audit_log pal
                    WHERE pal.target_tenant_id = t.id AND pal.action = 'TENANT_SUSPENDED'),
                  t.updated_at) <= %(now)s - make_interval(days => %(suspension_days)s)) AS long_suspensions,
        (SELECT COUNT(*) FROM platform_approval WHERE status = 'pending') AS pending_approvals,
        (SELECT COUNT(*) FROM tenant_onboarding_request WHERE status = 'new') AS new_leads,
        (SELECT COUNT(DISTINCT i.tenant_id) FROM subscription_invoice i JOIN tenant t ON t.id = i.tenant_id
          WHERE i.status = 'issued' AND i.due_at < %(now)s::date AND t.status <> 'offboarded') AS overdue_invoices,
        (SELECT COUNT(*) FROM tenant_subscription ts JOIN tenant t ON t.id = ts.tenant_id
          WHERE ts.status = 'trialing' AND t.status = 'active'
            AND ts.trial_ends_at <= %(now)s + make_interval(days => %(trial_days)s)) AS trials_ending
"""

# The latest run of each job, where it failed.
_FAILED_JOBS_SQL = """
    SELECT job, started_at FROM (
        SELECT DISTINCT ON (job) job, status, started_at FROM job_run ORDER BY job, started_at DESC
    ) latest
    WHERE status = 'failed'
    ORDER BY job
"""

_TRENDS_SQL = """
    SELECT metric_date,
           SUM(api_calls) AS api_calls,
           SUM(containers_created) AS containers_created,
           SUM(sms_failed + whatsapp_failed + email_failed) AS messages_failed,
           COUNT(*) FILTER (WHERE api_calls > 0) AS active_tenants
    FROM tenant_metrics_daily
    WHERE metric_date > %(today)s - %(days)s
    GROUP BY metric_date
"""

# (rule, label, console link). Links open the filtered list behind each count.
_ATTENTION_RULES: tuple[tuple[str, str, str], ...] = (
    ("at_risk", "Tenants at risk", "/platform/tenants?health=at_risk"),
    ("limit_pressure", "Tenants at 90% or more of a plan limit", "/platform/tenants?factor=limit_pressure"),
    ("delivery_failures", "Tenants with failing messages", "/platform/tenants?factor=delivery_failures"),
    ("deletions_due", f"Deletions due within {DELETION_WINDOW_DAYS} days", "/platform/tenants?view=offboarding"),
    ("long_suspensions", f"Suspended for over {LONG_SUSPENSION_DAYS} days", "/platform/tenants?status=suspended"),
    ("pending_approvals", "Requests waiting for a second admin", "/platform/approvals"),
    ("new_leads", "New onboarding requests", "/platform/onboarding-requests"),
    ("overdue_invoices", "Tenants with an overdue invoice", "/platform/tenants?view=past_due"),
    ("trials_ending", f"Trials ending within {TRIAL_ENDING_DAYS} days", "/platform/tenants?view=trial"),
)


def _ints(row: dict[str, Any]) -> dict[str, int]:
    return {k: int(v or 0) for k, v in row.items()}


def _date_range(today: date, days: int) -> list[date]:
    return [today - timedelta(days=n) for n in range(days - 1, -1, -1)]


def get_overview(now: datetime | None = None) -> dict[str, Any]:
    """KPI strip, needs-attention queue and 90-day trends for the platform Overview."""
    moment = now or datetime.now(UTC)
    today = moment.date()

    kpis = _ints(execute_with_tenant(PLATFORM_TENANT_ID, _KPI_SQL, {"today": today})[0])
    counts = _ints(
        execute_with_tenant(
            PLATFORM_TENANT_ID,
            _ATTENTION_SQL,
            {
                "now": moment,
                "deletion_days": DELETION_WINDOW_DAYS,
                "suspension_days": LONG_SUSPENSION_DAYS,
                "trial_days": TRIAL_ENDING_DAYS,
            },
        )[0]
    )
    failed_jobs = execute_with_tenant(PLATFORM_TENANT_ID, _FAILED_JOBS_SQL)
    kpis["failed_jobs"] = len(failed_jobs)

    attention: list[dict[str, Any]] = [
        {"rule": rule, "label": label, "count": counts.get(rule, 0), "link": link} for rule, label, link in _ATTENTION_RULES
    ]
    attention.append(
        {
            "rule": "failed_jobs",
            "label": "Scheduled jobs whose last run failed",
            "count": len(failed_jobs),
            "link": "/platform/operations/jobs",  # Operations → Scheduled jobs (Phase 3a)
            "items": [{"job": r["job"], "started_at": r["started_at"]} for r in failed_jobs],
        }
    )

    by_day = {
        r["metric_date"]: r for r in execute_with_tenant(PLATFORM_TENANT_ID, _TRENDS_SQL, {"today": today, "days": TREND_DAYS})
    }
    trends = []
    for day in _date_range(today, TREND_DAYS):
        row = by_day.get(day, {})
        trends.append(
            {
                "date": day.isoformat(),
                "api_calls": int(row.get("api_calls") or 0),
                "containers_created": int(row.get("containers_created") or 0),
                "messages_failed": int(row.get("messages_failed") or 0),
                "active_tenants": int(row.get("active_tenants") or 0),
            }
        )

    return {"generated_at": moment.isoformat(), "kpis": kpis, "attention": attention, "trends": trends}


def get_metric_series(metric: str, days: int, tenant_id: str | None = None, now: datetime | None = None) -> dict[str, Any]:
    """One metric per day for the last ``days`` days, summed across tenants or for one tenant.

    Raises:
        ValidationError: Unknown metric, or ``days`` outside 1–365.
    """
    if metric not in SERIES_METRICS:
        raise ValidationError(f"Unknown metric: {metric}", field_errors={"metric": "Not a tenant metric"})
    if not 1 <= days <= 365:
        raise ValidationError("days must be between 1 and 365", field_errors={"days": "1–365"})
    today = (now or datetime.now(UTC)).date()
    # ``metric`` is checked against SERIES_METRICS above, so the column name spliced in is one of a fixed set.
    tenant_clause = " AND tenant_id = %(tenant_id)s" if tenant_id else ""
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"""
        SELECT metric_date, SUM({metric}) AS value FROM tenant_metrics_daily
        WHERE metric_date > %(today)s - %(days)s{tenant_clause}
        GROUP BY metric_date
        """,
        {"today": today, "days": days, "tenant_id": tenant_id},
    )
    by_day = {r["metric_date"]: int(r["value"] or 0) for r in rows}
    return {
        "metric": metric,
        "tenant_id": tenant_id,
        "points": [{"date": d.isoformat(), "value": by_day.get(d, 0)} for d in _date_range(today, days)],
    }
