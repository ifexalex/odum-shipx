"""Data requests across tenants, in one list (platform audit Phase 5b, C-33, PA-18).

Everything ShipX did, or will do, with a person's or a tenant's data on request, from the records that already exist:

==================== =================================================== ===========================================
Kind                 Source                                              Status
==================== =================================================== ===========================================
``customer_export``  a tenant's ``audit_log``: customer ``EXPORT``        completed (exports run on request)
``customer_erasure`` a tenant's ``audit_log``: customer ``DELETE`` with  completed
                     ``after_state.anonymised``
``tenant_export``    ``tenant_offboarding_export``                       pending, running, completed, failed,
                                                                         cancelled
``tenant_deletion``  an offboarded tenant's ``deletion_scheduled_at``;   scheduled (``due_at``), then completed
                     then the ``TENANT_DATA_DELETED`` platform audit row
==================== =================================================== ===========================================

A row names the tenant, the subject by id only (a customer id or tenant id, never a name or email), who asked (an id
and role) and when. Customer rows go with their tenant's data when it is deleted; the deletion row stays. Reads need
``read``; at most ``LIMIT`` rows, newest first, so a date range narrows a long history.
"""

from datetime import date
from typing import Any

from shared.db import execute_with_tenant
from shared.tenant_context import PLATFORM_TENANT_ID

LIMIT = 500
KINDS = ("customer_export", "customer_erasure", "tenant_export", "tenant_deletion")

# One row shape for every source; module constants only are spliced in, and every value is a parameter.
_REQUESTS_SQL = """
    SELECT 'customer_export' AS kind, a.tenant_id, a.entity_id::text AS subject_id, a.created_at AS requested_at,
           a.created_at AS completed_at, NULL::timestamptz AS due_at, 'completed' AS status,
           a.actor_id::text AS actor_ref, a.actor_role
    FROM audit_log a WHERE a.entity_type = 'customer' AND a.action = 'EXPORT'
    UNION ALL
    SELECT 'customer_erasure', a.tenant_id, a.entity_id::text, a.created_at, a.created_at, NULL, 'completed',
           a.actor_id::text, a.actor_role
    FROM audit_log a
    WHERE a.entity_type = 'customer' AND a.action = 'DELETE' AND (a.after_state ->> 'anonymised') = 'true'
    UNION ALL
    SELECT 'tenant_export', x.tenant_id, x.tenant_id::text, x.requested_at, x.completed_at, NULL, x.status,
           x.requested_by, NULL
    FROM tenant_offboarding_export x
    UNION ALL
    SELECT 'tenant_deletion', t.id, t.id::text, t.offboarded_at, NULL, t.deletion_scheduled_at, 'scheduled', NULL, NULL
    FROM tenant t WHERE t.status = 'offboarded' AND t.deletion_scheduled_at IS NOT NULL
    UNION ALL
    SELECT 'tenant_deletion', NULL, pal.details ->> 'tenant_id', pal.created_at, pal.created_at, NULL, 'completed',
           NULL, 'scheduler'
    FROM platform_audit_log pal WHERE pal.action = 'TENANT_DATA_DELETED'
"""


def list_requests(
    *,
    kind: str | None = None,
    tenant_id: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
) -> dict[str, Any]:
    """Data requests across tenants, newest first, with counts per kind for the same filters.

    Returns:
        ``{"requests": [...], "counts": {kind: n}, "limit": LIMIT}``.
    """
    conditions = ""
    params: dict[str, Any] = {"limit": LIMIT}
    if kind:
        conditions += " AND r.kind = %(kind)s"
        params["kind"] = kind
    if tenant_id:
        conditions += " AND (r.tenant_id = %(tenant_id)s OR r.subject_id = %(tenant_id_text)s)"
        params["tenant_id"] = tenant_id
        params["tenant_id_text"] = tenant_id
    if date_from:
        conditions += " AND r.requested_at >= %(date_from)s"
        params["date_from"] = date_from
    if date_to:
        conditions += " AND r.requested_at < %(date_to)s::date + 1"
        params["date_to"] = date_to
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"""
        SELECT r.*, t.company_name AS tenant_name
        FROM ({_REQUESTS_SQL}) r
        LEFT JOIN tenant t ON t.id = r.tenant_id
        WHERE 1=1{conditions}
        ORDER BY r.requested_at DESC NULLS LAST
        LIMIT %(limit)s
        """,
        params,
    )
    count_conditions = conditions.replace(" AND r.kind = %(kind)s", "")
    counts = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"SELECT r.kind, COUNT(*) AS n FROM ({_REQUESTS_SQL}) r WHERE 1=1{count_conditions} GROUP BY r.kind",
        {k: v for k, v in params.items() if k not in ("kind", "limit")},
    )
    by_kind = {row["kind"]: int(row["n"]) for row in counts}
    return {
        "requests": [{**row, "tenant_id": str(row["tenant_id"]) if row.get("tenant_id") else None} for row in rows],
        "counts": {k: by_kind.get(k, 0) for k in KINDS},
        "limit": LIMIT,
    }
