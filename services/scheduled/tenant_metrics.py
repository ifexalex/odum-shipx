"""Daily tenant metrics (``tenant_metrics_daily``, platform audit Phase 1c, decision D7).

One row per tenant per UTC day, counts only. What each column means:

* ``customers_total``: customers created by the end of the day and not erased; ``customers_new``: created that day.
* ``containers_created``: containers created that day; ``containers_processed``: the metered ``containers_processed``.
* ``api_calls``: the metered API calls that day; ``storage_bytes``: metered storage up to the end of the day.
* ``{sms,whatsapp,email}_sent`` / ``_failed``: notifications logged that day by channel (sent, delivered and read
  count as sent).
* ``staff_seats``: staff seats in use when the row was computed (``shared/seats.py``).
* ``last_activity_at``: the tenant's newest audit-log entry by the end of the day.

The hourly usage job refreshes yesterday's and today's rows for every active or suspended tenant (an upsert, so it is
idempotent), and prunes ``job_run`` rows older than 180 days. ``scripts/backfill_tenant_metrics.py`` fills earlier
days from history. Each tenant's figures are read in that tenant's own RLS scope.
"""

import logging
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from shared.db import execute_with_tenant, execute_write_with_tenant, execute_write_with_tenant_many
from shared.seats import staff_seat_condition
from shared.tenant_context import PLATFORM_TENANT_ID

logger = logging.getLogger(__name__)

JOB_RUN_RETENTION_DAYS = 180
_SENT = "('sent', 'delivered', 'read')"

# Module constants only are spliced in (the seat rule and the sent statuses); every value is a parameter.
_COMPUTE_SQL = f"""
    SELECT
        (SELECT COUNT(*) FROM customer
          WHERE tenant_id = %(tenant_id)s AND created_at < %(end)s AND anonymised_at IS NULL) AS customers_total,
        (SELECT COUNT(*) FROM customer
          WHERE tenant_id = %(tenant_id)s AND created_at >= %(start)s AND created_at < %(end)s) AS customers_new,
        (SELECT COUNT(*) FROM container
          WHERE tenant_id = %(tenant_id)s AND created_at >= %(start)s AND created_at < %(end)s) AS containers_created,
        (SELECT COALESCE(SUM(value), 0) FROM usage_record
          WHERE tenant_id = %(tenant_id)s AND metric_type = 'containers_processed' AND period_start = %(day)s)
          AS containers_processed,
        (SELECT COALESCE(SUM(value), 0) FROM usage_record
          WHERE tenant_id = %(tenant_id)s AND metric_type = 'api_calls' AND period_start = %(day)s) AS api_calls,
        (SELECT COALESCE(SUM(value), 0) FROM usage_record
          WHERE tenant_id = %(tenant_id)s AND metric_type = 'storage_bytes' AND period_start <= %(day)s) AS storage_bytes,
        n.sms_sent, n.sms_failed, n.whatsapp_sent, n.whatsapp_failed, n.email_sent, n.email_failed,
        (SELECT COUNT(*) FROM tenant_user
          WHERE tenant_id = %(tenant_id)s AND {staff_seat_condition("tenant_user")}) AS staff_seats,
        (SELECT MAX(created_at) FROM audit_log
          WHERE tenant_id = %(tenant_id)s AND created_at < %(end)s) AS last_activity_at
    FROM (
        SELECT
            COUNT(*) FILTER (WHERE channel = 'sms' AND status IN {_SENT})      AS sms_sent,
            COUNT(*) FILTER (WHERE channel = 'sms' AND status = 'failed')      AS sms_failed,
            COUNT(*) FILTER (WHERE channel = 'whatsapp' AND status IN {_SENT}) AS whatsapp_sent,
            COUNT(*) FILTER (WHERE channel = 'whatsapp' AND status = 'failed') AS whatsapp_failed,
            COUNT(*) FILTER (WHERE channel = 'email' AND status IN {_SENT})    AS email_sent,
            COUNT(*) FILTER (WHERE channel = 'email' AND status = 'failed')    AS email_failed
        FROM notification_log
        WHERE tenant_id = %(tenant_id)s AND created_at >= %(start)s AND created_at < %(end)s
    ) n
"""

_COLUMNS = (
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
    "last_activity_at",
)

_UPSERT_SQL = f"""
    INSERT INTO tenant_metrics_daily (tenant_id, metric_date, {", ".join(_COLUMNS)}, computed_at)
    VALUES (%(tenant_id)s, %(day)s, {", ".join(f"%({c})s" for c in _COLUMNS)}, NOW())
    ON CONFLICT (tenant_id, metric_date) DO UPDATE SET
        {", ".join(f"{c} = EXCLUDED.{c}" for c in _COLUMNS)}, computed_at = NOW()
    RETURNING tenant_id
"""


def _bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=UTC)
    return start, start + timedelta(days=1)


def compute_day(tenant_id: str, day: date) -> dict[str, Any]:
    """Read one tenant's figures for one UTC day, in the tenant's own scope."""
    start, end = _bounds(day)
    rows = execute_with_tenant(tenant_id, _COMPUTE_SQL, {"tenant_id": tenant_id, "day": day, "start": start, "end": end})
    row = rows[0] if rows else {}
    figures: dict[str, Any] = {c: row.get(c) for c in _COLUMNS}
    for column in _COLUMNS:
        if column != "last_activity_at":
            figures[column] = int(figures[column] or 0)
    return figures


def store_day(tenant_id: str, day: date, figures: dict[str, Any]) -> None:
    """Upsert one tenant-day row."""
    execute_write_with_tenant(PLATFORM_TENANT_ID, _UPSERT_SQL, {"tenant_id": tenant_id, "day": day, **figures})


def tracked_tenants() -> list[str]:
    """Tenants whose metrics are kept: active and suspended (an offboarded tenant's history stays until deletion)."""
    rows = execute_with_tenant(PLATFORM_TENANT_ID, "SELECT id FROM tenant WHERE status IN ('active', 'suspended')")
    return [str(r["id"]) for r in rows]


def refresh(days: list[date]) -> dict[str, int]:
    """Compute and store ``days`` for every tracked tenant; one tenant's failure does not stop the rest."""
    rows = errors = 0
    for tenant_id in tracked_tenants():
        for day in days:
            try:
                store_day(tenant_id, day, compute_day(tenant_id, day))
                rows += 1
            except Exception:
                logger.exception("Tenant metrics failed for tenant %s on %s", tenant_id, day)
                errors += 1
    return {"metric_rows": rows, "metric_errors": errors}


def refresh_recent(now: datetime | None = None) -> dict[str, int]:
    """Yesterday (now complete) and today (so far): what the hourly job keeps current."""
    today = (now or datetime.now(UTC)).date()
    return refresh([today - timedelta(days=1), today])


def backfill(days: int, now: datetime | None = None) -> dict[str, int]:
    """Fill the last ``days`` complete days (oldest first). Re-running overwrites with the same figures."""
    today = (now or datetime.now(UTC)).date()
    return refresh([today - timedelta(days=n) for n in range(days, 0, -1)])


def prune_job_runs() -> int:
    """Delete ``job_run`` rows older than the retention window; return how many."""
    deleted = execute_write_with_tenant_many(
        PLATFORM_TENANT_ID,
        "DELETE FROM job_run WHERE started_at < NOW() - make_interval(days => %(days)s) RETURNING id",
        {"days": JOB_RUN_RETENTION_DAYS},
    )
    return len(deleted)


# ---------------------------------------------------------------------------
# Tenant health (platform audit Phase 2a, C-08; scoring in shared/tenant_health.py)
# ---------------------------------------------------------------------------

_HEALTH_INPUTS_SQL = """
    SELECT
        t.id AS tenant_id, t.subscription_tier, t.created_at AS tenant_created_at,
        MAX(m.last_activity_at) AS last_activity_at,
        COALESCE(SUM(m.api_calls) FILTER (WHERE m.metric_date > %(today)s - 14), 0) AS api_calls_recent,
        COALESCE(SUM(m.api_calls) FILTER (WHERE m.metric_date <= %(today)s - 14 AND m.metric_date > %(today)s - 28), 0)
            AS api_calls_prior,
        COALESCE(SUM(m.sms_sent + m.whatsapp_sent + m.email_sent) FILTER (WHERE m.metric_date > %(today)s - 14), 0)
            AS messages_sent,
        COALESCE(SUM(m.sms_failed + m.whatsapp_failed + m.email_failed) FILTER (WHERE m.metric_date > %(today)s - 14), 0)
            AS messages_failed,
        COALESCE(SUM(m.containers_created) FILTER (WHERE m.metric_date >= date_trunc('month', %(today)s)::date), 0)
            AS containers_this_month,
        COALESCE((ARRAY_AGG(m.staff_seats ORDER BY m.metric_date DESC))[1], 0) AS staff_seats,
        COALESCE((ARRAY_AGG(m.storage_bytes ORDER BY m.metric_date DESC))[1], 0) AS storage_bytes
    FROM tenant t
    LEFT JOIN tenant_metrics_daily m ON m.tenant_id = t.id AND m.metric_date > %(today)s - 28
    WHERE t.status IN ('active', 'suspended')
    GROUP BY t.id, t.subscription_tier, t.created_at
"""

_HEALTH_UPSERT_SQL = """
    INSERT INTO tenant_health (tenant_id, score, band, factors, computed_at)
    VALUES (%(tenant_id)s, %(score)s, %(band)s, %(factors)s::jsonb, NOW())
    ON CONFLICT (tenant_id) DO UPDATE SET
        score = EXCLUDED.score, band = EXCLUDED.band, factors = EXCLUDED.factors, computed_at = NOW()
    RETURNING tenant_id
"""


def refresh_health(now: datetime | None = None) -> dict[str, int]:
    """Score every active or suspended tenant from its last 28 days of metrics and its effective limits."""
    import json

    from shared.tenant_health import HealthInputs, score_tenant
    from shared.tier_limits import effective_limits_for

    moment = now or datetime.now(UTC)
    rows = execute_with_tenant(PLATFORM_TENANT_ID, _HEALTH_INPUTS_SQL, {"today": moment.date()})
    limits = effective_limits_for([(str(r["tenant_id"]), str(r["subscription_tier"] or "")) for r in rows])
    scored = errors = 0
    for row in rows:
        tenant_id = str(row["tenant_id"])
        try:
            score, band, factors = score_tenant(
                HealthInputs(
                    now=moment,
                    tenant_created_at=row["tenant_created_at"],
                    last_activity_at=row["last_activity_at"],
                    api_calls_recent=int(row["api_calls_recent"]),
                    api_calls_prior=int(row["api_calls_prior"]),
                    messages_sent=int(row["messages_sent"]),
                    messages_failed=int(row["messages_failed"]),
                    staff_seats=int(row["staff_seats"]),
                    containers_this_month=int(row["containers_this_month"]),
                    storage_bytes=int(row["storage_bytes"]),
                    limits=limits.get(tenant_id, {}),
                )
            )
            execute_write_with_tenant(
                PLATFORM_TENANT_ID,
                _HEALTH_UPSERT_SQL,
                {"tenant_id": tenant_id, "score": score, "band": band, "factors": json.dumps(factors)},
            )
            scored += 1
        except Exception:
            logger.exception("Tenant health failed for tenant %s", tenant_id)
            errors += 1
    return {"health_scored": scored, "health_errors": errors}
