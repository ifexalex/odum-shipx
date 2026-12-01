"""Structured tenant suspension (platform audit Phase 2b, C-05, fixes PA-18).

A suspension has a reason category, a reason, and when it takes effect. ``effective_at`` in the future schedules it (a
grace period): the tenant keeps working until then, its admins are told when it will happen, and the 15-minute
``platform_approvals`` job applies it when due (``apply_due``). A scheduled suspension can be cancelled until then.
Lifting a suspension ends its row; offboarding ends or cancels whichever row is open. Each tenant has at most one open
(scheduled or active) suspension, enforced by ``uq_tenant_suspension_open``.

Every step writes a platform audit row. Notices go to the tenant's active admins by email and to its primary contact
through the ``tenant_suspended`` template, unless the admin turned ``notify_tenant`` off (a security case, say). The
reason is internal: notices name the category and the date, never the reason text.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg2.errors

from shared.db import execute_with_tenant, execute_write_with_tenant, tenant_transaction
from shared.events import publish_event
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError, ValidationError
from shared.platform_audit import PlatformAuditAction
from shared.platform_mail import send_platform_email
from shared.tenant_admins import active_tenant_admins
from shared.tenant_context import PLATFORM_TENANT_ID

from . import repository as repo
from .models import SuspensionCategory

logger = logging.getLogger(__name__)

#: How far ahead a suspension can be scheduled.
MAX_SCHEDULE_DAYS = 90
#: A start time this close to now counts as now: the request is not a schedule.
_SCHEDULE_THRESHOLD = timedelta(minutes=1)
#: Due suspensions applied per job run; the rest wait 15 minutes for the next run.
_APPLY_BATCH = 100

CATEGORY_LABELS: dict[str, str] = {
    SuspensionCategory.non_payment: "Non-payment",
    SuspensionCategory.abuse: "Abuse or misuse",
    SuspensionCategory.security: "Security",
    SuspensionCategory.tenant_request: "Requested by the tenant",
    SuspensionCategory.other: "Other",
}

_SELECT_SQL = """
    SELECT s.*, req.name AS requested_by_name, ender.name AS ended_by_name
    FROM tenant_suspension s
    LEFT JOIN platform_user req ON req.id = s.requested_by
    LEFT JOIN platform_user ender ON ender.id = s.ended_by
"""


def _public(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "id": str(row["id"]),
        "tenant_id": str(row["tenant_id"]),
        "category": row["category"],
        "category_label": CATEGORY_LABELS.get(row["category"], row["category"]),
        "reason": row["reason"],
        "status": row["status"],
        "effective_at": row["effective_at"],
        "notify_tenant": bool(row["notify_tenant"]),
        "requested_by_name": row.get("requested_by_name"),
        "requested_at": row["requested_at"],
        "started_at": row.get("started_at"),
        "ended_at": row.get("ended_at"),
        "ended_by_name": row.get("ended_by_name"),
        "end_reason": row.get("end_reason"),
    }


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def get_open_suspension(tenant_id: str) -> dict[str, Any] | None:
    """The tenant's scheduled or active suspension, or ``None``."""
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"{_SELECT_SQL} WHERE s.tenant_id = %(tenant_id)s AND s.status IN ('scheduled', 'active') LIMIT 1",
        {"tenant_id": tenant_id},
    )
    return _public(rows[0]) if rows else None


def _get_suspension(suspension_id: str) -> dict[str, Any] | None:
    rows = execute_with_tenant(PLATFORM_TENANT_ID, f"{_SELECT_SQL} WHERE s.id = %(id)s", {"id": suspension_id})
    return _public(rows[0]) if rows else None


def list_suspensions(tenant_id: str, limit: int = 20) -> list[dict[str, Any]]:
    """The tenant's suspensions, newest first."""
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"{_SELECT_SQL} WHERE s.tenant_id = %(tenant_id)s ORDER BY s.requested_at DESC, s.effective_at DESC LIMIT %(limit)s",
        {"tenant_id": tenant_id, "limit": limit},
    )
    return [p for p in (_public(r) for r in rows) if p is not None]


# ---------------------------------------------------------------------------
# Suspend, cancel, lift
# ---------------------------------------------------------------------------


def suspend_tenant(
    tenant_id: str,
    reason: str,
    actor_id: str | None,
    ip_address: str | None = None,
    *,
    category: str = SuspensionCategory.other,
    effective_at: datetime | None = None,
    notify_tenant: bool = True,
    platform_user_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Suspend an active tenant now, or schedule it for ``effective_at``.

    Returns:
        ``{"tenant": <tenant row>, "suspension": <suspension>}``. A scheduled suspension leaves the tenant active.

    Raises:
        BusinessRuleViolationError: The tenant is not active, or already has a suspension scheduled.
        ValidationError: ``effective_at`` is more than ``MAX_SCHEDULE_DAYS`` ahead.
    """
    moment = now or datetime.now(UTC)
    existing = repo.get_tenant_by_id(tenant_id)
    if not existing:
        raise ResourceNotFoundError("tenant", tenant_id)
    if existing["status"] != "active":
        raise BusinessRuleViolationError(f"Cannot suspend tenant with status '{existing['status']}'")
    if effective_at is not None and effective_at > moment + timedelta(days=MAX_SCHEDULE_DAYS):
        raise ValidationError(
            f"A suspension can be scheduled at most {MAX_SCHEDULE_DAYS} days ahead",
            field_errors={"effective_at": f"Within {MAX_SCHEDULE_DAYS} days"},
        )
    scheduled = effective_at is not None and effective_at > moment + _SCHEDULE_THRESHOLD

    try:
        with tenant_transaction(PLATFORM_TENANT_ID):
            row = execute_write_with_tenant(
                PLATFORM_TENANT_ID,
                """
                INSERT INTO tenant_suspension
                    (tenant_id, category, reason, status, effective_at, notify_tenant, requested_by, started_at)
                VALUES (%(tenant_id)s, %(category)s, %(reason)s, %(status)s, %(effective_at)s, %(notify)s,
                        %(requested_by)s, %(started_at)s)
                RETURNING *
                """,
                {
                    "tenant_id": tenant_id,
                    "category": str(category),
                    "reason": reason,
                    "status": "scheduled" if scheduled else "active",
                    "effective_at": effective_at if scheduled else moment,
                    "notify": notify_tenant,
                    "requested_by": platform_user_id,
                    "started_at": None if scheduled else moment,
                },
            )
            if row is None:
                raise RuntimeError("tenant_suspension insert returned no row")
            updated = existing if scheduled else _mark_tenant_suspended(tenant_id)
    except psycopg2.errors.UniqueViolation as exc:  # ty: ignore[missing-attribute]
        raise BusinessRuleViolationError(
            "This tenant already has a suspension scheduled. Cancel it before suspending again."
        ) from exc

    if scheduled:
        _audit(
            PlatformAuditAction.TENANT_SUSPENSION_SCHEDULED,
            actor_id,
            tenant_id,
            row,
            ip_address,
            after_state={"suspension": "scheduled", "effective_at": row["effective_at"]},
        )
        if notify_tenant:
            _email_admins(existing, _scheduled_notice(existing, row))
    else:
        _after_suspended(existing, row, actor_id, ip_address)
    return {"tenant": updated, "suspension": _get_suspension(str(row["id"])) or _public(row)}


def cancel_scheduled_suspension(
    tenant_id: str,
    actor_id: str | None,
    ip_address: str | None = None,
    *,
    platform_user_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Cancel the tenant's scheduled suspension before it starts.

    Raises:
        ResourceNotFoundError: The tenant has no scheduled suspension.
    """
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_suspension
        SET status = 'cancelled', ended_at = %(now)s, ended_by = %(by)s, end_reason = 'cancelled'
        WHERE tenant_id = %(tenant_id)s AND status = 'scheduled'
        RETURNING *
        """,
        {"tenant_id": tenant_id, "now": now or datetime.now(UTC), "by": platform_user_id},
    )
    if row is None:
        raise ResourceNotFoundError("scheduled suspension", tenant_id)
    _audit(
        PlatformAuditAction.TENANT_SUSPENSION_CANCELLED,
        actor_id,
        tenant_id,
        row,
        ip_address,
        before_state={"suspension": "scheduled", "effective_at": row["effective_at"]},
        after_state={"suspension": "cancelled"},
    )
    if row["notify_tenant"]:
        tenant = repo.get_tenant_by_id(tenant_id)
        if tenant:
            company = tenant.get("company_name") or "your company"
            _email_admins(
                tenant,
                (
                    f"ShipX: {company}'s account will not be suspended",
                    f"The suspension of {company}'s ShipX account planned for {_format_when(row['effective_at'])} "
                    "has been cancelled. Nothing changes for your team.",
                ),
            )
    return _public(row) or {}


def activate_tenant(
    tenant_id: str,
    actor_id: str | None,
    ip_address: str | None = None,
    *,
    platform_user_id: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Lift a suspension: the tenant is active again and its open suspension row ends as ``lifted``."""
    existing = repo.get_tenant_by_id(tenant_id)
    if not existing:
        raise ResourceNotFoundError("tenant", tenant_id)
    if existing["status"] == "active":
        raise BusinessRuleViolationError("Tenant is already active")
    if existing["status"] == "offboarded":
        raise BusinessRuleViolationError("Cannot reactivate an offboarded tenant")
    moment = now or datetime.now(UTC)
    with tenant_transaction(PLATFORM_TENANT_ID):
        updated = repo.set_tenant_status(tenant_id, "active")
        if updated is None:
            raise RuntimeError("set_tenant_status returned None unexpectedly")
        ended = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            """
            UPDATE tenant_suspension
            SET status = 'ended', ended_at = %(now)s, ended_by = %(by)s, end_reason = 'lifted'
            WHERE tenant_id = %(tenant_id)s AND status = 'active'
            RETURNING id
            """,
            {"tenant_id": tenant_id, "now": moment, "by": platform_user_id},
        )

    _evict_status_cache(tenant_id)
    try:
        repo.insert_platform_audit(
            action=PlatformAuditAction.TENANT_ACTIVATED,
            actor_id=actor_id,
            target_tenant_id=tenant_id,
            details={"suspension_id": str(ended["id"])} if ended else None,
            ip_address=ip_address,
            before_state={"status": existing["status"]},
            after_state={"status": "active"},
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed: %s", type(exc).__name__)
    return updated


def close_for_offboarding(tenant_id: str, now: datetime | None = None) -> None:
    """End or cancel the tenant's open suspension as it is offboarded. Joins the caller's transaction."""
    execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_suspension
        SET status = CASE WHEN status = 'active' THEN 'ended' ELSE 'cancelled' END,
            ended_at = %(now)s, end_reason = 'offboarded'
        WHERE tenant_id = %(tenant_id)s AND status IN ('scheduled', 'active')
        RETURNING id
        """,
        {"tenant_id": tenant_id, "now": now or datetime.now(UTC)},
    )


# ---------------------------------------------------------------------------
# The timer: apply suspensions whose time has come
# ---------------------------------------------------------------------------


def apply_due(now: datetime | None = None) -> dict[str, int]:
    """Apply every scheduled suspension that is due (called every 15 minutes by ``platform_approvals``).

    A suspension whose tenant is no longer active (lifted, offboarded) is cancelled instead. Each one runs in its own
    transaction, so one failure never blocks the rest; it is retried on the next run.

    Returns:
        ``{"applied", "cancelled", "failed"}`` counts.
    """
    moment = now or datetime.now(UTC)
    due = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT id FROM tenant_suspension
        WHERE status = 'scheduled' AND effective_at <= %(now)s
        ORDER BY effective_at
        LIMIT %(limit)s
        """,
        {"now": moment, "limit": _APPLY_BATCH},
    )
    counts = {"applied": 0, "cancelled": 0, "failed": 0}
    for item in due:
        try:
            outcome = _apply_one(str(item["id"]), moment)
        except Exception as exc:
            counts["failed"] += 1
            logger.warning("Scheduled suspension %s could not be applied: %s", item["id"], type(exc).__name__)
            continue
        if outcome:
            counts[outcome] += 1
    return counts


def _apply_one(suspension_id: str, moment: datetime) -> str | None:
    with tenant_transaction(PLATFORM_TENANT_ID):
        row = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            """
            UPDATE tenant_suspension SET status = 'active', started_at = %(now)s
            WHERE id = %(id)s AND status = 'scheduled'
            RETURNING *
            """,
            {"id": suspension_id, "now": moment},
        )
        if row is None:  # cancelled, or taken by a concurrent run, since it was listed
            return None
        tenant_id = str(row["tenant_id"])
        existing = repo.get_tenant_by_id(tenant_id)
        updated = _mark_tenant_suspended(tenant_id) if existing and existing["status"] == "active" else None
        if updated is None:
            execute_write_with_tenant(
                PLATFORM_TENANT_ID,
                """
                UPDATE tenant_suspension
                SET status = 'cancelled', started_at = NULL, ended_at = %(now)s, end_reason = 'tenant_not_active'
                WHERE id = %(id)s
                RETURNING id
                """,
                {"id": suspension_id, "now": moment},
            )
    if updated is None or existing is None:
        logger.info("Scheduled suspension %s cancelled: tenant %s is no longer active", suspension_id, row["tenant_id"])
        return "cancelled"
    _after_suspended(existing, row, None, None)
    return "applied"


# ---------------------------------------------------------------------------
# Effects of a suspension taking hold
# ---------------------------------------------------------------------------


def _mark_tenant_suspended(tenant_id: str) -> dict[str, Any]:
    updated = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant SET status = 'suspended', updated_at = NOW()
        WHERE id = %(id)s AND status = 'active'
        RETURNING *
        """,
        {"id": tenant_id},
    )
    if updated is None:
        raise BusinessRuleViolationError("The tenant is no longer active")
    return updated


def _after_suspended(existing: dict[str, Any], row: dict[str, Any], actor_id: str | None, ip_address: str | None) -> None:
    """Block the tenant at once, end support sessions, publish, audit and notify. None of it fails the suspension."""
    tenant_id = str(existing["id"])
    _evict_status_cache(tenant_id)
    try:
        from . import impersonation

        impersonation.end_all_sessions_for_tenant(tenant_id, end_reason="tenant_suspended")
    except Exception as exc:
        logger.warning("Impersonation session termination failed for tenant %s: %s", tenant_id, type(exc).__name__)
    try:
        publish_event(
            source="logistics.tenant_management",
            detail_type="TenantSuspended",
            tenant_id=PLATFORM_TENANT_ID,
            payload={"tenant_id": tenant_id, "category": row["category"], "suspension_id": str(row["id"])},
        )
    except Exception as exc:
        logger.warning("TenantSuspended event publish failed: %s", type(exc).__name__)
    _audit(
        PlatformAuditAction.TENANT_SUSPENDED,
        actor_id,
        tenant_id,
        row,
        ip_address,
        before_state={"status": existing["status"]},
        after_state={"status": "suspended"},
    )
    if not row["notify_tenant"]:
        return
    category_label = CATEGORY_LABELS.get(row["category"], row["category"])
    # The primary contact's notice (SMS / WhatsApp / email template). Its {reason} is the category, never the
    # internal reason text.
    try:
        from shared.notifications import enqueue_notifications

        if existing.get("primary_contact_email") or existing.get("primary_contact_phone"):
            enqueue_notifications(
                tenant_id=tenant_id,
                event_type="tenant_suspended",
                recipient={
                    "phone": existing.get("primary_contact_phone") or "",
                    "email": existing.get("primary_contact_email") or "",
                    "whatsapp": "",
                    "name": existing.get("company_name") or "",
                },
                template_data={"reason": category_label},
            )
    except Exception as exc:
        logger.warning("tenant_suspended notification failed for tenant %s: %s", tenant_id, type(exc).__name__)
    company = existing.get("company_name") or "your company"
    _email_admins(
        existing,
        (
            f"ShipX: {company}'s account is suspended",
            f"{company}'s ShipX account was suspended on {_format_when(row['started_at'] or row['effective_at'])}.\n"
            f"Reason: {category_label}.\n\n"
            "Your team cannot sign in or use ShipX until the suspension is lifted. Reply to this email or contact "
            "ShipX support to resolve it.",
        ),
    )


def _scheduled_notice(tenant: dict[str, Any], row: dict[str, Any]) -> tuple[str, str]:
    company = tenant.get("company_name") or "your company"
    when = _format_when(row["effective_at"])
    category_label = CATEGORY_LABELS.get(row["category"], row["category"])
    return (
        f"ShipX: {company}'s account will be suspended on {when}",
        f"{company}'s ShipX account is due to be suspended on {when}.\n"
        f"Reason: {category_label}.\n\n"
        "Until then your team can keep working as usual. Contact ShipX support before that date to resolve it; if it "
        "is resolved, the suspension is cancelled and you will be told.",
    )


def _email_admins(tenant: dict[str, Any], notice: tuple[str, str]) -> int:
    """Email the tenant's active admins, skipping the primary contact address (it has the template notice). Never
    raises; returns how many were sent."""
    subject, body = notice
    try:
        admins = active_tenant_admins(str(tenant["id"]), scope=PLATFORM_TENANT_ID)
    except Exception as exc:
        logger.warning("Could not list admins of tenant %s: %s", tenant["id"], type(exc).__name__)
        return 0
    skip = (tenant.get("primary_contact_email") or "").strip().lower()
    sent = 0
    for admin in admins:
        email = (admin.get("email") or "").strip()
        if not email or email.lower() == skip:
            continue
        name = admin.get("full_name") or "there"
        if send_platform_email(email, subject, f"Hello {name},\n\n{body}\n\nShipX"):
            sent += 1
    return sent


def _format_when(value: datetime | str | None) -> str:
    if value is None:
        return "an unknown date"
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    return moment.astimezone(UTC).strftime("%d %b %Y, %H:%M UTC")


def _evict_status_cache(tenant_id: str) -> None:
    try:
        from shared.auth import _tenant_status_cache

        _tenant_status_cache.delete(tenant_id)
    except Exception as exc:
        logger.warning("Cache eviction failed for tenant %s: %s", tenant_id, type(exc).__name__)


def _audit(
    action: PlatformAuditAction,
    actor_id: str | None,
    tenant_id: str,
    row: dict[str, Any],
    ip_address: str | None,
    *,
    before_state: dict[str, Any] | None = None,
    after_state: dict[str, Any] | None = None,
) -> None:
    details = {
        "suspension_id": str(row["id"]),
        "category": row["category"],
        "reason": row["reason"],
        "effective_at": row["effective_at"],
        "notify_tenant": bool(row["notify_tenant"]),
    }
    try:
        repo.insert_platform_audit(
            action=action,
            actor_id=actor_id,
            target_tenant_id=tenant_id,
            details=details,
            ip_address=ip_address,
            before_state=before_state,
            after_state=after_state,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed: %s", type(exc).__name__)
