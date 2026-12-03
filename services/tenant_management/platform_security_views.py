"""The platform console's Security area reads (platform audit Phase 5a, C-31, C-32).

* **Audit log export** (``export_audit_csv``): the platform audit log for the filters on screen as CSV, up to 10,000
  rows, with spreadsheet formulas neutralised (``shared/csv_safety``). Exporting is itself recorded in the audit log
  (``PLATFORM_AUDIT_EXPORTED``, with the filters), since the file leaves the console.
* **Security events** (``list_events``, ``summary``): the refusals and support sessions ``shared/security_events``
  records, newest first, filterable by kind, tenant and date; and the counts per kind for the last 24 hours and
  7 days, with the client addresses refused most often by rate limits in the last 24 hours.

Reads need ``read``. Counts, ids and addresses only.
"""

import csv
import io
import json
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

from shared.csv_safety import csv_safe
from shared.db import execute_with_tenant
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.security_events import KINDS
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext

from . import repository as repo

logger = logging.getLogger(__name__)

EXPORT_CAP = 10_000
TOP_ADDRESSES = 5

_AUDIT_COLUMNS: tuple[tuple[str, str], ...] = (
    ("created_at", "When (UTC)"),
    ("action", "Action"),
    ("target_tenant_name", "Tenant"),
    ("target_tenant_id", "Tenant ID"),
    ("actor_name", "Actor"),
    ("actor_role", "Actor role"),
    ("actor_id", "Actor ID"),
    ("ip_address", "IP address"),
    ("request_id", "Request ID"),
    ("details", "Details"),
    ("before_state", "Before"),
    ("after_state", "After"),
)


def _cell(value: Any) -> Any:
    if isinstance(value, dict | list):
        return json.dumps(value, sort_keys=True, default=str)
    return value


def export_audit_csv(ctx: TenantContext, filters: dict[str, Any], *, ip_address: str | None = None) -> str:
    """The platform audit log for ``filters`` (``target_tenant_id``, ``action``, ``actor_user_id``, ``date_from``,
    ``date_to``, ``q``) as CSV, newest first, at most ``EXPORT_CAP`` rows; the export is audited."""
    rows = repo.list_platform_audit_for_export(
        filters.get("target_tenant_id"),
        filters.get("action"),
        filters.get("actor_user_id"),
        filters.get("date_from"),
        filters.get("date_to"),
        filters.get("q"),
        EXPORT_CAP,
    )
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([label for _, label in _AUDIT_COLUMNS])
    for row in rows:
        writer.writerow([csv_safe(_cell(row.get(key))) for key, _ in _AUDIT_COLUMNS])
    try:
        insert_platform_audit(
            action=PlatformAuditAction.PLATFORM_AUDIT_EXPORTED,
            actor_id=ctx.user_id,
            target_tenant_id=filters.get("target_tenant_id"),
            details={
                "filters": {k: str(v) for k, v in filters.items() if v},
                "rows": len(rows),
                "capped": len(rows) >= EXPORT_CAP,
            },
            ip_address=ip_address,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for the audit export: %s", type(exc).__name__)
    return buffer.getvalue()


# ---------------------------------------------------------------------------
# Security events
# ---------------------------------------------------------------------------

_EVENTS_INNER = """
    SELECT se.id, se.occurred_at, se.kind, se.tenant_id, t.company_name AS tenant_name, se.actor_ref,
           pu.name AS actor_name, se.ip_address, se.request_id, se.detail
    FROM security_event se
    LEFT JOIN tenant t ON t.id = se.tenant_id
    LEFT JOIN platform_user pu ON pu.subject = se.actor_ref OR se.actor_ref = ANY(pu.previous_subjects)
"""


def _event_filters(
    kind: str | None, tenant_id: str | None, date_from: date | None, date_to: date | None, ip_address: str | None
) -> tuple[str, dict[str, Any]]:
    conditions = ""
    params: dict[str, Any] = {}
    if kind:
        conditions += " AND se.kind = %(kind)s"
        params["kind"] = kind
    if tenant_id:
        conditions += " AND se.tenant_id = %(tenant_id)s"
        params["tenant_id"] = tenant_id
    if date_from:
        conditions += " AND se.occurred_at >= %(date_from)s"
        params["date_from"] = date_from
    if date_to:
        conditions += " AND se.occurred_at < %(date_to)s::date + 1"
        params["date_to"] = date_to
    if ip_address:
        conditions += " AND se.ip_address = %(ip_address)s"
        params["ip_address"] = ip_address
    return conditions, params


def list_events(
    *,
    limit: int = 50,
    cursor: dict[str, Any] | None = None,
    kind: str | None = None,
    tenant_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    ip_address: str | None = None,
) -> tuple[list[dict[str, Any]], str | None, bool]:
    """One page of security events, newest first."""
    from shared.pagination import build_paginated_query, extract_page

    conditions, params = _event_filters(kind, tenant_id, date_from, date_to, ip_address)
    base = f"SELECT * FROM ({_EVENTS_INNER} WHERE 1=1{conditions}) AS paged WHERE 1=1"
    query, query_params = build_paginated_query(base, cursor, limit, sort_field="occurred_at")
    query_params.update(params)
    rows = execute_with_tenant(PLATFORM_TENANT_ID, query, query_params)
    page, next_cursor, has_more = extract_page(rows, limit, sort_field="occurred_at")
    for row in page:
        row["id"] = str(row["id"])
        row["tenant_id"] = str(row["tenant_id"]) if row.get("tenant_id") else None
    return page, next_cursor, has_more


def summary(now: datetime | None = None) -> dict[str, Any]:
    """Counts per kind for the last 24 hours and 7 days, and the addresses rate limits refused most in 24 hours."""
    moment = now or datetime.now(UTC)
    day, week = moment - timedelta(hours=24), moment - timedelta(days=7)
    counts = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT kind, COUNT(*) FILTER (WHERE occurred_at >= %(day)s) AS last_24h, COUNT(*) AS last_7d
        FROM security_event WHERE occurred_at >= %(week)s
        GROUP BY kind
        """,
        {"day": day, "week": week},
    )
    by_kind = {row["kind"]: row for row in counts}
    addresses = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT ip_address, COUNT(*) AS events
        FROM security_event
        WHERE kind = 'rate_limited' AND ip_address IS NOT NULL AND occurred_at >= %(day)s
        GROUP BY ip_address ORDER BY events DESC, ip_address LIMIT %(limit)s
        """,
        {"day": day, "limit": TOP_ADDRESSES},
    )
    return {
        "as_of": moment.isoformat(),
        "kinds": [
            {
                "kind": kind,
                "last_24h": int(by_kind.get(kind, {}).get("last_24h") or 0),
                "last_7d": int(by_kind.get(kind, {}).get("last_7d") or 0),
            }
            for kind in sorted(KINDS)
        ],
        "top_rate_limited_addresses": [{"ip_address": r["ip_address"], "events": int(r["events"])} for r in addresses],
    }
