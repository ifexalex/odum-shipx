"""Platform announcements to tenant admins (platform audit Phase 3b, C-22, PA-16).

A notice from the platform to the admins of every tenant, of the tenants on some plans, or of named tenants. It shows
in the tenant admin app from ``starts_at`` until ``expires_at`` or withdrawal, and, when ``send_email``, the 15-minute
sweep emails each targeted admin once (``emailed_at``, ``emailed_count``). Maintenance notices are announcements too,
posted by ``maintenance_windows.send_due_notices``.

Only active tenants are reached. Reads are recorded per admin in ``platform_announcement_read`` in the tenant's own
scope; the platform sees counts (admins reached, admins and tenants who read it), never who. Writes need ``settings``.
A tenant's notices are read in the platform scope but filtered to that tenant and its plan, and the targeting lists
(other tenants' ids, plans) are never returned to a tenant.
"""

import logging
from datetime import UTC, datetime
from typing import Any

from shared.app_urls import MissingBaseUrlError, app_base_url
from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError, ValidationError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.platform_mail import send_platform_email
from shared.tenant_admins import active_tenant_admins
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext

logger = logging.getLogger(__name__)

LIST_LIMIT = 50
EMAIL_TENANTS_PER_RUN = 500

# The tenants an announcement reaches: active ones it targets. ``a`` is the announcement row.
_TARGETS = """
    t.status = 'active' AND (
        a.audience = 'all'
        OR (a.audience = 'plans' AND t.subscription_tier = ANY(a.plans))
        OR (a.audience = 'tenants' AND t.id = ANY(a.tenant_ids))
    )
"""

_LIST_SQL = f"""
    SELECT a.id, a.title, a.body, a.severity, a.audience, a.plans, a.tenant_ids, a.send_email, a.starts_at,
           a.expires_at, a.status, a.maintenance_window_id, a.emailed_at, a.emailed_count, a.created_at,
           a.withdrawn_at, creator.name AS created_by_name,
           (SELECT COUNT(*) FROM tenant t WHERE {_TARGETS}) AS tenants_targeted,
           (SELECT COUNT(DISTINCT tur.tenant_user_id)
              FROM tenant t
              JOIN tenant_user_role tur ON tur.tenant_id = t.id AND tur.role = 'tenant_admin'
              JOIN tenant_user tu ON tu.id = tur.tenant_user_id AND tu.status = 'active'
             WHERE {_TARGETS}) AS admins_targeted,
           (SELECT COUNT(*) FROM platform_announcement_read r WHERE r.announcement_id = a.id) AS reads,
           (SELECT COUNT(DISTINCT r.tenant_id) FROM platform_announcement_read r WHERE r.announcement_id = a.id)
               AS tenants_read
    FROM platform_announcement a
    LEFT JOIN platform_user creator ON creator.id = a.created_by
"""

# The notices one tenant sees now: published, started, not expired, and aimed at it.
_TENANT_SQL = f"""
    SELECT a.id, a.title, a.body, a.severity, a.starts_at, a.expires_at
    FROM platform_announcement a, tenant t
    WHERE t.id = %(tenant_id)s AND {_TARGETS}
      AND a.status = 'published' AND a.starts_at <= NOW() AND (a.expires_at IS NULL OR a.expires_at > NOW())
"""


def _state(row: dict[str, Any], now: datetime) -> str:
    if row["status"] == "withdrawn":
        return "withdrawn"
    if row["expires_at"] is not None and row["expires_at"] <= now:
        return "expired"
    return "scheduled" if row["starts_at"] > now else "live"


def _view(row: dict[str, Any], now: datetime) -> dict[str, Any]:
    return {
        **row,
        "id": str(row["id"]),
        "tenant_ids": [str(t) for t in row.get("tenant_ids") or []],
        "maintenance_window_id": str(row["maintenance_window_id"]) if row.get("maintenance_window_id") else None,
        "state": _state(row, now),
    }


def list_announcements() -> list[dict[str, Any]]:
    """The newest 50, each with who it reaches and how many read it."""
    now = datetime.now(UTC)
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID, f"{_LIST_SQL} ORDER BY a.created_at DESC LIMIT %(limit)s", {"limit": LIST_LIMIT}
    )
    return [_view(r, now) for r in rows]


def _get(announcement_id: str) -> dict[str, Any]:
    rows = execute_with_tenant(PLATFORM_TENANT_ID, f"{_LIST_SQL} WHERE a.id = %(id)s", {"id": announcement_id})
    if not rows:
        raise ResourceNotFoundError("announcement", announcement_id)
    return _view(rows[0], datetime.now(UTC))


def create_announcement(ctx: TenantContext, body: Any, *, ip_address: str | None = None) -> dict[str, Any]:
    """Publish an announcement (now, or from ``starts_at``). ``body`` is a ``CreatePlatformAnnouncementRequest``.

    Raises:
        ValidationError: Named tenants that do not exist, or an expiry in the past.
    """
    now = datetime.now(UTC)
    starts_at = body.starts_at or now
    if body.expires_at is not None and body.expires_at <= max(starts_at, now):
        raise ValidationError("The expiry must be in the future and after the start", field_errors={"expires_at": "Later"})
    tenant_ids = [str(t) for t in body.tenant_ids]
    if body.audience == "tenants":
        found = execute_with_tenant(
            PLATFORM_TENANT_ID, "SELECT id FROM tenant WHERE id = ANY(%(ids)s::uuid[])", {"ids": tenant_ids}
        )
        missing = sorted(set(tenant_ids) - {str(r["id"]) for r in found})
        if missing:
            raise ValidationError("Some tenants do not exist", field_errors={"tenant_ids": ", ".join(missing)})
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        INSERT INTO platform_announcement
            (title, body, severity, audience, plans, tenant_ids, send_email, starts_at, expires_at, created_by)
        VALUES (%(title)s, %(body)s, %(severity)s, %(audience)s, %(plans)s, %(tenant_ids)s::uuid[], %(send_email)s,
                %(starts_at)s, %(expires_at)s, %(created_by)s)
        RETURNING id
        """,
        {
            "title": body.title,
            "body": body.body,
            "severity": body.severity,
            "audience": body.audience,
            "plans": list(body.plans) if body.audience == "plans" else [],
            "tenant_ids": tenant_ids if body.audience == "tenants" else [],
            "send_email": body.send_email,
            "starts_at": starts_at,
            "expires_at": body.expires_at,
            "created_by": ctx.platform_user_id,
        },
    )
    if not row:
        raise RuntimeError("platform_announcement insert returned no row")
    created = _get(str(row["id"]))
    _audit(PlatformAuditAction.ANNOUNCEMENT_PUBLISHED, ctx.user_id, created, ip_address)
    return created


def withdraw_announcement(ctx: TenantContext, announcement_id: str, *, ip_address: str | None = None) -> dict[str, Any]:
    """Take a published announcement down. Emails already sent stay sent.

    Raises:
        BusinessRuleViolationError: Already withdrawn (``ANNOUNCEMENT_NOT_PUBLISHED``).
    """
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE platform_announcement SET status = 'withdrawn', withdrawn_at = NOW()
        WHERE id = %(id)s AND status = 'published'
        RETURNING id
        """,
        {"id": announcement_id},
    )
    if not row:
        _get(announcement_id)
        raise BusinessRuleViolationError("This announcement is already withdrawn", rule_id="ANNOUNCEMENT_NOT_PUBLISHED")
    withdrawn = _get(announcement_id)
    _audit(PlatformAuditAction.ANNOUNCEMENT_WITHDRAWN, ctx.user_id, withdrawn, ip_address)
    return withdrawn


# ---------------------------------------------------------------------------
# Tenant side
# ---------------------------------------------------------------------------


def notices_for_tenant(ctx: TenantContext) -> list[dict[str, Any]]:
    """The notices this tenant's admin sees now, newest first, each with whether they have read it."""
    rows = execute_with_tenant(PLATFORM_TENANT_ID, f"{_TENANT_SQL} ORDER BY a.starts_at DESC", {"tenant_id": ctx.tenant_id})
    if not rows:
        return []
    read = execute_with_tenant(
        ctx.tenant_id,
        """
        SELECT announcement_id FROM platform_announcement_read
        WHERE tenant_id = %(tenant_id)s AND user_id = %(user_id)s AND announcement_id = ANY(%(ids)s::uuid[])
        """,
        {"tenant_id": ctx.tenant_id, "user_id": ctx.user_id, "ids": [str(r["id"]) for r in rows]},
    )
    read_ids = {str(r["announcement_id"]) for r in read}
    return [{**r, "id": str(r["id"]), "read": str(r["id"]) in read_ids} for r in rows]


def mark_read(ctx: TenantContext, announcement_id: str) -> dict[str, Any]:
    """Record that this admin read a notice aimed at their tenant (idempotent).

    Raises:
        ResourceNotFoundError: No such notice is live for this tenant.
    """
    visible = execute_with_tenant(
        PLATFORM_TENANT_ID, f"{_TENANT_SQL} AND a.id = %(id)s", {"tenant_id": ctx.tenant_id, "id": announcement_id}
    )
    if not visible:
        raise ResourceNotFoundError("announcement", announcement_id)
    execute_write_with_tenant(
        ctx.tenant_id,
        """
        INSERT INTO platform_announcement_read (announcement_id, tenant_id, user_id)
        VALUES (%(id)s, %(tenant_id)s, %(user_id)s)
        ON CONFLICT (announcement_id, user_id) DO NOTHING
        RETURNING announcement_id
        """,
        {"id": announcement_id, "tenant_id": ctx.tenant_id, "user_id": ctx.user_id},
    )
    return {"id": announcement_id, "read": True}


# ---------------------------------------------------------------------------
# Email sweep (platform_approvals job, every 15 minutes)
# ---------------------------------------------------------------------------


def send_due_emails() -> dict[str, int]:
    """Email every live announcement marked ``send_email`` that has not been emailed, to each targeted admin, once."""
    due = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT id FROM platform_announcement
        WHERE status = 'published' AND send_email AND emailed_at IS NULL AND starts_at <= NOW()
          AND (expires_at IS NULL OR expires_at > NOW())
        ORDER BY starts_at
        """,
    )
    announcements = emails = failed = 0
    for item in due:
        announcement_id = str(item["id"])
        claimed = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            """
            UPDATE platform_announcement SET emailed_at = NOW()
            WHERE id = %(id)s AND emailed_at IS NULL
            RETURNING id, title, body
            """,
            {"id": announcement_id},
        )
        if not claimed:
            continue  # another run took it
        sent = 0
        try:
            tenants = execute_with_tenant(
                PLATFORM_TENANT_ID,
                f"SELECT t.id FROM platform_announcement a, tenant t WHERE a.id = %(id)s AND {_TARGETS} LIMIT %(limit)s",
                {"id": announcement_id, "limit": EMAIL_TENANTS_PER_RUN},
            )
            text = _email_text(str(claimed["title"]), str(claimed["body"]))
            for tenant in tenants:
                for admin in active_tenant_admins(str(tenant["id"]), scope=PLATFORM_TENANT_ID):
                    if send_platform_email(admin["email"], f"ShipX: {claimed['title']}", text):
                        sent += 1
            announcements += 1
        except Exception:
            logger.exception("Announcement email failed for %s", announcement_id)
            failed += 1
        emails += sent
        execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            "UPDATE platform_announcement SET emailed_count = %(count)s WHERE id = %(id)s RETURNING id",
            {"id": announcement_id, "count": sent},
        )
    return {"announcements_emailed": announcements, "announcement_emails": emails, "announcement_email_failures": failed}


def _email_text(title: str, body: str) -> str:
    try:
        link = f"\n\nOpen ShipX: {app_base_url()}/admin"
    except MissingBaseUrlError:
        link = ""
    return f"{title}\n\n{body}{link}\n\nYou receive this as an administrator of your company's ShipX account."


def _audit(action: PlatformAuditAction, actor_id: str | None, row: dict[str, Any], ip: str | None) -> None:
    try:
        insert_platform_audit(
            action=action,
            actor_id=actor_id,
            target_tenant_id=None,
            details={
                "announcement_id": row["id"],
                "title": row["title"],
                "audience": row["audience"],
                "plans": row.get("plans") or [],
                "tenants": len(row.get("tenant_ids") or []),
                "send_email": row["send_email"],
            },
            ip_address=ip,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for an announcement: %s", type(exc).__name__)
