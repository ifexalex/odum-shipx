"""Daily notification delivery counts (``notification_delivery_daily``, platform audit Phase 3a, C-19).

For each tenant and UTC day: how many notifications were logged, by channel, provider, status and failure reason.
The Delivery view in the platform console reads these counts; it never reads ``notification_log``, whose rows hold
message bodies, recipient names and masked contacts.

Each tenant's log is read in that tenant's own RLS scope, then the counts are written in the platform scope. A failure
reason keeps the provider's wording (``Meta 131026: Message undeliverable``) with anything shaped like a phone number
or an email address replaced, because provider errors can echo the recipient. Reasons are kept for ``failed`` and
``suppressed`` rows only.

The hourly usage job refreshes yesterday and today for every tracked tenant, like ``tenant_metrics``. A refresh
replaces the tenant-day: rows that no longer occur are deleted.
"""

import json
import logging
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta

from shared.db import execute_with_tenant, execute_write_with_tenant_many
from shared.redaction import redact_contacts
from shared.tenant_context import PLATFORM_TENANT_ID

from .tenant_metrics import tracked_tenants

logger = logging.getLogger(__name__)

_REASON_STATUSES = ("failed", "suppressed")

_COUNT_SQL = """
    SELECT channel, COALESCE(provider, '') AS provider, status, COALESCE(error_detail, '') AS reason, COUNT(*) AS count
    FROM notification_log
    WHERE tenant_id = %(tenant_id)s AND created_at >= %(start)s AND created_at < %(end)s
    GROUP BY 1, 2, 3, 4
"""

_UPSERT_SQL = """
    INSERT INTO notification_delivery_daily (tenant_id, metric_date, channel, provider, status, reason, count, computed_at)
    SELECT %(tenant_id)s, %(day)s, r.channel, r.provider, r.status, r.reason, r.count, %(stamp)s
    FROM jsonb_to_recordset(%(rows)s::jsonb) AS r(channel TEXT, provider TEXT, status TEXT, reason TEXT, count INTEGER)
    ON CONFLICT (tenant_id, metric_date, channel, provider, status, reason) DO UPDATE SET
        count = EXCLUDED.count, computed_at = EXCLUDED.computed_at
    RETURNING tenant_id
"""

_PRUNE_SQL = """
    DELETE FROM notification_delivery_daily
    WHERE tenant_id = %(tenant_id)s AND metric_date = %(day)s AND computed_at < %(stamp)s
    RETURNING tenant_id
"""


def compute_day(tenant_id: str, day: date) -> list[dict[str, object]]:
    """One tenant-day's counts, read in the tenant's own scope, with reasons redacted and merged."""
    start = datetime.combine(day, time.min, tzinfo=UTC)
    rows = execute_with_tenant(tenant_id, _COUNT_SQL, {"tenant_id": tenant_id, "start": start, "end": start + timedelta(days=1)})
    merged: Counter[tuple[str, str, str, str]] = Counter()
    for row in rows:
        status = str(row["status"])
        reason = redact_contacts(str(row["reason"])) if status in _REASON_STATUSES else ""
        merged[(str(row["channel"]), str(row["provider"]), status, reason)] += int(row["count"])
    return [
        {"channel": channel, "provider": provider, "status": status, "reason": reason, "count": count}
        for (channel, provider, status, reason), count in sorted(merged.items())
    ]


def store_day(tenant_id: str, day: date, counts: list[dict[str, object]], stamp: datetime) -> None:
    """Replace one tenant-day: upsert ``counts``, then delete the rows this refresh did not write."""
    params = {"tenant_id": tenant_id, "day": day, "stamp": stamp}
    if counts:
        execute_write_with_tenant_many(PLATFORM_TENANT_ID, _UPSERT_SQL, {**params, "rows": json.dumps(counts)})
    execute_write_with_tenant_many(PLATFORM_TENANT_ID, _PRUNE_SQL, params)


def refresh(days: list[date], now: datetime | None = None) -> dict[str, int]:
    """Refresh ``days`` for every tracked tenant; one tenant's failure does not stop the rest."""
    stamp = now or datetime.now(UTC)
    refreshed = errors = 0
    for tenant_id in tracked_tenants():
        for day in days:
            try:
                store_day(tenant_id, day, compute_day(tenant_id, day), stamp)
                refreshed += 1
            except Exception:
                logger.exception("Delivery counts failed for tenant %s on %s", tenant_id, day)
                errors += 1
    return {"delivery_days": refreshed, "delivery_errors": errors}


def refresh_recent(now: datetime | None = None) -> dict[str, int]:
    """Yesterday (now complete) and today (so far): what the hourly job keeps current."""
    moment = now or datetime.now(UTC)
    today = moment.date()
    return refresh([today - timedelta(days=1), today], moment)
