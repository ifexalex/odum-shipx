"""Tenant 360: one tenant, one page (platform audit Phase 2b, C-10, fixes PA-17).

``get_summary`` feeds the page header and its Overview tab in one call: the tenant with its seats, usage and health
(with the factors that lowered the score), its primary contact, its open suspension, the issues that need a platform
admin, a lifecycle timeline, and counts for the Support tab. ``list_impersonation_sessions`` is the Support tab's
history of support sessions. Platform metadata and counts only, never a tenant's customer records.

Subscription, MRR and renewal date join the header in Phase 4.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from shared.db import execute_with_tenant
from shared.exceptions import ResourceNotFoundError
from shared.platform_audit import PlatformAuditAction
from shared.tenant_context import PLATFORM_TENANT_ID

from . import repository as repo
from . import suspensions
from .tenants import attach_users_limit

TIMELINE_LIMIT = 25
#: A trial ending within this many days is a warning, not just information (the same window as the Overview's).
TRIAL_ENDING_DAYS = 7

#: The audit actions that make up a tenant's lifecycle timeline.
LIFECYCLE_ACTIONS: tuple[str, ...] = (
    PlatformAuditAction.TENANT_CREATED,
    PlatformAuditAction.TENANT_UPDATED,
    PlatformAuditAction.TENANT_SUSPENSION_SCHEDULED,
    PlatformAuditAction.TENANT_SUSPENSION_CANCELLED,
    PlatformAuditAction.TENANT_SUSPENDED,
    PlatformAuditAction.TENANT_ACTIVATED,
    PlatformAuditAction.TENANT_OFFBOARDED,
    PlatformAuditAction.TENANT_REACTIVATED,
    PlatformAuditAction.QUOTA_OVERRIDE_SET,
    PlatformAuditAction.QUOTA_OVERRIDE_CLEARED,
    # Trials and dunning (Phase 4b); reminders stay in the audit log, not the timeline.
    PlatformAuditAction.TRIAL_EXTENDED,
    PlatformAuditAction.TRIAL_EXPIRED,
    PlatformAuditAction.TRIAL_CONVERTED,
    PlatformAuditAction.NON_PAYMENT_SUSPENSION_PROPOSED,
)

_TIMELINE_SQL = """
    SELECT pal.id, pal.action, pal.created_at, pal.details, pal.before_state, pal.after_state,
           pu.name AS actor_name
    FROM platform_audit_log pal
    LEFT JOIN platform_user pu
        ON pu.subject = pal.actor_id::text OR pal.actor_id::text = ANY(pu.previous_subjects)
    WHERE pal.target_tenant_id = %(tenant_id)s AND pal.action = ANY(%(actions)s)
    ORDER BY pal.created_at DESC
    LIMIT %(limit)s
"""

_COUNTS_SQL = """
    SELECT
        (SELECT COUNT(*) FROM tenant_note WHERE tenant_id = %(tenant_id)s) AS notes,
        (SELECT COUNT(*) FROM tenant_contact WHERE tenant_id = %(tenant_id)s) AS contacts,
        (SELECT COUNT(*) FROM impersonation_session WHERE target_tenant_id = %(tenant_id)s) AS impersonation_sessions,
        (SELECT COUNT(*) FROM platform_approval
          WHERE target_tenant_id = %(tenant_id)s AND status IN ('pending', 'scheduled')) AS open_approvals
"""

_PRIMARY_CONTACT_SQL = """
    SELECT id, name, role, email, phone FROM tenant_contact
    WHERE tenant_id = %(tenant_id)s AND is_primary
    LIMIT 1
"""

_SESSIONS_SQL = """
    SELECT s.id, s.started_at, s.expires_at, s.ended_at, s.end_reason, s.read_only, s.target_role, s.reason,
           s.ticket_ref, pu.name AS admin_name, ender.name AS ended_by_name
    FROM impersonation_session s
    LEFT JOIN platform_user pu
        ON pu.subject = s.platform_admin_id OR s.platform_admin_id = ANY(pu.previous_subjects)
    LEFT JOIN platform_user ender ON ender.id = s.ended_by
    WHERE s.target_tenant_id = %(tenant_id)s
    ORDER BY s.started_at DESC
    LIMIT %(limit)s
"""


def get_summary(tenant_id: str) -> dict[str, Any]:
    """The Tenant 360 header and Overview tab in one call.

    Raises:
        ResourceNotFoundError: No such tenant.
    """
    row = repo.get_tenant_with_metrics(tenant_id)
    if row is None:
        raise ResourceNotFoundError("tenant", tenant_id)
    attach_users_limit([row])

    params = {"tenant_id": tenant_id}
    counts = {k: int(v or 0) for k, v in execute_with_tenant(PLATFORM_TENANT_ID, _COUNTS_SQL, params)[0].items()}
    contacts = execute_with_tenant(PLATFORM_TENANT_ID, _PRIMARY_CONTACT_SQL, params)
    suspension = suspensions.get_open_suspension(tenant_id)
    timeline = execute_with_tenant(
        PLATFORM_TENANT_ID,
        _TIMELINE_SQL,
        {**params, "actions": [str(a) for a in LIFECYCLE_ACTIONS], "limit": TIMELINE_LIMIT},
    )

    health = None
    if row.get("health_score") is not None:
        health = {
            "score": int(row["health_score"]),
            "band": row["health_band"],
            "factors": row.get("health_factors") or [],
            "computed_at": row.get("health_computed_at"),
        }

    return {
        "tenant": _tenant_fields(row),
        "health": health,
        "usage": {
            "staff_seats": int(row.get("user_count") or 0),
            "seat_limit": row.get("users_limit"),
            "containers_this_month": int(row.get("containers_this_month") or 0),
            "storage_bytes": int(row.get("storage_bytes") or 0),
            "last_activity_at": row.get("last_activity_at"),
        },
        "primary_contact": _primary_contact(row, contacts[0] if contacts else None),
        "suspension": suspension,
        "open_issues": _open_issues(row, suspension, counts),
        "timeline": [_timeline_entry(t) for t in timeline],
        "counts": counts,
    }


def list_impersonation_sessions(tenant_id: str, limit: int = 50) -> list[dict[str, Any]]:
    """The tenant's support sessions, newest first, each with the platform admin's name and whether it is live."""
    if repo.get_tenant_by_id(tenant_id) is None:
        raise ResourceNotFoundError("tenant", tenant_id)
    moment = datetime.now(UTC)
    rows = execute_with_tenant(PLATFORM_TENANT_ID, _SESSIONS_SQL, {"tenant_id": tenant_id, "limit": limit})
    return [
        {
            "id": str(r["id"]),
            "admin_name": r.get("admin_name"),
            "started_at": r["started_at"],
            "expires_at": r["expires_at"],
            "ended_at": r.get("ended_at"),
            "end_reason": r.get("end_reason"),
            "read_only": bool(r.get("read_only", True)),
            "target_role": r.get("target_role"),
            # Why it was opened and who closed it (platform audit Phase 3c); NULL for sessions from before.
            "reason": r.get("reason"),
            "ticket_ref": r.get("ticket_ref"),
            "ended_by_name": r.get("ended_by_name"),
            "active": r.get("ended_at") is None and r["expires_at"] > moment,
        }
        for r in rows
    ]


_TENANT_KEYS = (
    "id",
    "company_name",
    "slug",
    "status",
    "subscription_tier",
    "primary_contact_email",
    "primary_contact_phone",
    "created_at",
    "updated_at",
    "offboarded_at",
    "reactivated_at",
    "deletion_scheduled_at",
    "export_status",
)


def _tenant_fields(row: dict[str, Any]) -> dict[str, Any]:
    return {k: row.get(k) for k in _TENANT_KEYS}


def _primary_contact(tenant: dict[str, Any], contact: dict[str, Any] | None) -> dict[str, Any] | None:
    """The contact marked primary; failing that, the address on the tenant record."""
    if contact:
        return {
            "id": str(contact["id"]),
            "name": contact["name"],
            "role": contact["role"],
            "email": contact.get("email"),
            "phone": contact.get("phone"),
            "source": "contact",
        }
    if tenant.get("primary_contact_email") or tenant.get("primary_contact_phone"):
        return {
            "id": None,
            "name": None,
            "role": None,
            "email": tenant.get("primary_contact_email"),
            "phone": tenant.get("primary_contact_phone"),
            "source": "tenant",
        }
    return None


def _open_issues(tenant: dict[str, Any], suspension: dict[str, Any] | None, counts: dict[str, int]) -> list[dict[str, Any]]:
    """What about this tenant needs a platform admin, most serious first. Health factors are listed with the score."""
    issues: list[dict[str, Any]] = []
    if suspension and suspension["status"] == "active":
        issues.append(
            {
                "kind": "suspended",
                "severity": "error",
                "label": f"Suspended: {suspension['category_label']}",
                "at": suspension.get("started_at"),
            }
        )
    if suspension and suspension["status"] == "scheduled":
        issues.append(
            {
                "kind": "suspension_scheduled",
                "severity": "warning",
                "label": f"Suspension scheduled: {suspension['category_label']}",
                "at": suspension["effective_at"],
            }
        )
    if tenant.get("status") == "offboarded" and tenant.get("deletion_scheduled_at"):
        export_status = tenant.get("export_status")
        issues.append(
            {
                "kind": "deletion_scheduled",
                "severity": "error" if export_status != "completed" else "warning",
                "label": "Data deletion scheduled"
                + ("" if export_status == "completed" else "; the data export is not ready yet"),
                "at": tenant["deletion_scheduled_at"],
            }
        )
    if counts.get("open_approvals"):
        issues.append(
            {
                "kind": "open_approvals",
                "severity": "info",
                "label": f"{counts['open_approvals']} request(s) waiting for a second admin",
                "at": None,
            }
        )
    overdue = int(tenant.get("overdue_invoices") or 0)
    if overdue:  # Phase 4b, C-14
        issues.append(
            {
                "kind": "overdue_invoices",
                "severity": "error",
                "label": f"{overdue} overdue {'invoice' if overdue == 1 else 'invoices'}",
                "at": None,
            }
        )
    trial_ends = tenant.get("trial_ends_at")
    if tenant.get("subscription_status") == "trialing" and trial_ends is not None:  # Phase 4b, C-04
        soon = trial_ends <= datetime.now(UTC) + timedelta(days=TRIAL_ENDING_DAYS)
        issues.append({"kind": "trial", "severity": "warning" if soon else "info", "label": "Trial ends", "at": trial_ends})
    seat_limit = tenant.get("users_limit")
    seats = int(tenant.get("user_count") or 0)
    if isinstance(seat_limit, int) and not isinstance(seat_limit, bool) and 0 < seat_limit <= seats:
        issues.append(
            {
                "kind": "seat_limit",
                "severity": "warning",
                "label": f"All {seat_limit} staff seats are in use",
                "at": None,
            }
        )
    return issues


def _timeline_entry(row: dict[str, Any]) -> dict[str, Any]:
    details = row.get("details") or {}
    return {
        "id": str(row["id"]),
        "action": row["action"],
        "at": row["created_at"],
        "actor_name": row.get("actor_name"),
        # Only what the timeline shows; the full row is in the audit log.
        "category": details.get("category") if isinstance(details, dict) else None,
        "effective_at": details.get("effective_at") if isinstance(details, dict) else None,
    }
