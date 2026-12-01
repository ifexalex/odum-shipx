"""Scheduled maintenance windows (platform audit Phase 3b, C-21, decisions D4 and D9).

A window pauses ShipX for every tenant between ``starts_at`` and ``ends_at``: ``read_only`` (the default; reads keep
working) or ``full``. ``shared/maintenance.py`` decides from the times whether one is in force, so it starts and ends
on time by itself. The emergency switch (the ``maintenance_mode`` setting) stays for the unplanned case.

* **Scheduling** needs ``settings``, step-up and a second admin: it is the ``maintenance_window`` two-person action
  (a sole admin types ``maintenance``). The executor inserts the window; the database refuses one that overlaps
  another live window.
* **Notice**: ``notice_hours`` before the start (default 24, 0 for none), the 15-minute sweep posts a platform
  announcement to every tenant admin, in the app and by email, and records ``notice_sent_at``.
* **Calling it off**: cancel before it starts, or end it early (``ends_at`` becomes now). Both make ShipX less
  restricted, so they need ``settings`` only, and both are audited. Its notice is withdrawn or expires with it.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError, ValidationError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext

from . import approvals

logger = logging.getLogger(__name__)

MAX_DURATION = timedelta(hours=72)
START_GRACE = timedelta(minutes=5)  # a start this far in the past means "now"
LIST_PAST = 20

_COLUMNS = """
    mw.id, mw.starts_at, mw.ends_at, mw.mode, mw.message, mw.status, mw.notice_hours, mw.notice_sent_at,
    mw.created_at, mw.ended_early_at, mw.cancelled_at, creator.name AS created_by_name, ender.name AS ended_by_name
"""
_FROM = """
    FROM maintenance_window mw
    LEFT JOIN platform_user creator ON creator.id = mw.created_by
    LEFT JOIN platform_user ender ON ender.id = mw.ended_by
"""


def _state(row: dict[str, Any], now: datetime) -> str:
    if row["status"] == "cancelled":
        return "cancelled"
    if row["ends_at"] <= now:
        return "finished"
    return "in_progress" if row["starts_at"] <= now else "upcoming"


def _view(row: dict[str, Any], now: datetime) -> dict[str, Any]:
    return {**row, "id": str(row["id"]), "state": _state(row, now)}


def list_windows() -> dict[str, Any]:
    """Live windows (in progress and upcoming) and the last 20 finished or cancelled ones."""
    now = datetime.now(UTC)
    live = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"SELECT {_COLUMNS} {_FROM} WHERE mw.status = 'scheduled' AND mw.ends_at > NOW() ORDER BY mw.starts_at",
    )
    past = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"""
        SELECT {_COLUMNS} {_FROM}
        WHERE mw.status = 'cancelled' OR mw.ends_at <= NOW()
        ORDER BY mw.starts_at DESC LIMIT %(limit)s
        """,
        {"limit": LIST_PAST},
    )
    return {"windows": [_view(r, now) for r in live], "past": [_view(r, now) for r in past]}


def _get(window_id: str) -> dict[str, Any]:
    rows = execute_with_tenant(PLATFORM_TENANT_ID, f"SELECT {_COLUMNS} {_FROM} WHERE mw.id = %(id)s", {"id": window_id})
    if not rows:
        raise ResourceNotFoundError("maintenance window", window_id)
    return rows[0]


def _check_times(starts_at: datetime, ends_at: datetime, now: datetime) -> None:
    if starts_at < now - START_GRACE:
        raise ValidationError("The start is in the past", field_errors={"starts_at": "Must be now or later"})
    if ends_at <= starts_at:
        raise ValidationError("The end must be after the start", field_errors={"ends_at": "After the start"})
    if ends_at - starts_at > MAX_DURATION:
        raise ValidationError("A window can last at most 72 hours", field_errors={"ends_at": "At most 72 hours"})


def _assert_no_overlap(starts_at: datetime, ends_at: datetime) -> None:
    clash = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT id FROM maintenance_window
        WHERE status = 'scheduled' AND tstzrange(starts_at, ends_at) && tstzrange(%(starts_at)s, %(ends_at)s)
        LIMIT 1
        """,
        {"starts_at": starts_at, "ends_at": ends_at},
    )
    if clash:
        raise BusinessRuleViolationError("This overlaps another maintenance window", rule_id="MAINTENANCE_WINDOW_OVERLAP")


def _summary(mode: str, starts_at: datetime, ends_at: datetime) -> str:
    kind = "Full maintenance" if mode == "full" else "Read-only maintenance"
    return f"{kind} {starts_at:%d %b %Y %H:%M} to {ends_at:%d %b %H:%M} UTC"


def request_window(
    ctx: TenantContext,
    *,
    starts_at: datetime,
    ends_at: datetime,
    mode: str,
    message: str,
    notice_hours: int,
    confirm: str | None,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Ask to schedule a window; a second admin approves (decision D4). Returns the protected outcome.

    Raises:
        ValidationError: The times are in the past, out of order or longer than 72 hours.
        BusinessRuleViolationError: It overlaps another live window (``MAINTENANCE_WINDOW_OVERLAP``).
    """
    _check_times(starts_at, ends_at, datetime.now(UTC))
    _assert_no_overlap(starts_at, ends_at)
    summary = _summary(mode, starts_at, ends_at)
    protected = approvals.ProtectedAction(
        action=approvals.ApprovalAction.MAINTENANCE_WINDOW,
        target_label=f"window:{starts_at.isoformat()}",
        summary=summary,
        confirm_text="maintenance",
        payload={
            "starts_at": starts_at.isoformat(),
            "ends_at": ends_at.isoformat(),
            "mode": mode,
            "message": message,
            "notice_hours": notice_hours,
            "requested_by": ctx.platform_user_id,
        },
        reason=message,
    )
    return approvals.request_protected_action(ctx, protected, confirm=confirm, ip_address=ip_address)


def execute_window(payload: dict[str, Any], actor_id: str, ip_address: str | None) -> dict[str, Any]:
    """Insert the approved window (the executor). Refuses one already over, or one that now overlaps another.

    Raises:
        BusinessRuleViolationError: ``MAINTENANCE_WINDOW_OVER`` or ``MAINTENANCE_WINDOW_OVERLAP``.
    """
    import psycopg2.errors

    from shared.auth import evict_maintenance_cache

    starts_at = datetime.fromisoformat(str(payload["starts_at"]))
    ends_at = datetime.fromisoformat(str(payload["ends_at"]))
    if ends_at <= datetime.now(UTC):
        raise BusinessRuleViolationError("This window was already over when it was approved", rule_id="MAINTENANCE_WINDOW_OVER")
    try:
        row = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            """
            INSERT INTO maintenance_window (starts_at, ends_at, mode, message, notice_hours, created_by)
            VALUES (%(starts_at)s, %(ends_at)s, %(mode)s, %(message)s, %(notice_hours)s, %(created_by)s)
            RETURNING id
            """,
            {
                "starts_at": starts_at,
                "ends_at": ends_at,
                "mode": payload["mode"],
                "message": payload["message"],
                "notice_hours": int(payload["notice_hours"]),
                "created_by": payload.get("requested_by"),
            },
        )
    except psycopg2.errors.ExclusionViolation as exc:  # ty: ignore[missing-attribute]
        raise BusinessRuleViolationError(
            "This overlaps another maintenance window", rule_id="MAINTENANCE_WINDOW_OVERLAP"
        ) from exc
    if not row:
        raise RuntimeError("maintenance_window insert returned no row")
    evict_maintenance_cache()
    window = _get(str(row["id"]))
    _audit(PlatformAuditAction.MAINTENANCE_WINDOW_SCHEDULED, actor_id, window, ip_address)
    return _view(window, datetime.now(UTC))


def cancel_window(ctx: TenantContext, window_id: str, *, ip_address: str | None = None) -> dict[str, Any]:
    """Call off a window that has not started. Its notice, if sent, is withdrawn.

    Raises:
        BusinessRuleViolationError: It has started, finished or was cancelled (``MAINTENANCE_WINDOW_NOT_UPCOMING``).
    """
    from shared.auth import evict_maintenance_cache

    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE maintenance_window SET status = 'cancelled', cancelled_at = NOW(), ended_by = %(by)s
        WHERE id = %(id)s AND status = 'scheduled' AND starts_at > NOW()
        RETURNING id
        """,
        {"id": window_id, "by": ctx.platform_user_id},
    )
    if not row:
        _get(window_id)  # 404 when it does not exist
        raise BusinessRuleViolationError(
            "Only a window that has not started can be cancelled", rule_id="MAINTENANCE_WINDOW_NOT_UPCOMING"
        )
    execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE platform_announcement SET status = 'withdrawn', withdrawn_at = NOW()
        WHERE maintenance_window_id = %(id)s AND status = 'published'
        RETURNING id
        """,
        {"id": window_id},
    )
    evict_maintenance_cache()
    window = _get(window_id)
    _audit(PlatformAuditAction.MAINTENANCE_WINDOW_CANCELLED, ctx.user_id, window, ip_address)
    return _view(window, datetime.now(UTC))


def end_window(ctx: TenantContext, window_id: str, *, ip_address: str | None = None) -> dict[str, Any]:
    """End a window in progress now. Its notice expires with it.

    Raises:
        BusinessRuleViolationError: It is not in progress (``MAINTENANCE_WINDOW_NOT_IN_PROGRESS``).
    """
    from shared.auth import evict_maintenance_cache

    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE maintenance_window SET ends_at = NOW(), ended_early_at = NOW(), ended_by = %(by)s
        WHERE id = %(id)s AND status = 'scheduled' AND starts_at <= NOW() AND ends_at > NOW()
        RETURNING id
        """,
        {"id": window_id, "by": ctx.platform_user_id},
    )
    if not row:
        _get(window_id)
        raise BusinessRuleViolationError("Only a window in progress can be ended", rule_id="MAINTENANCE_WINDOW_NOT_IN_PROGRESS")
    execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE platform_announcement SET expires_at = GREATEST(NOW(), starts_at + INTERVAL '1 second')
        WHERE maintenance_window_id = %(id)s AND status = 'published'
        RETURNING id
        """,
        {"id": window_id},
    )
    evict_maintenance_cache()
    window = _get(window_id)
    _audit(PlatformAuditAction.MAINTENANCE_WINDOW_ENDED, ctx.user_id, window, ip_address)
    return _view(window, datetime.now(UTC))


def _notice_body(window: dict[str, Any]) -> tuple[str, str]:
    full = window["mode"] == "full"
    title = f"Scheduled maintenance on {window['starts_at']:%d %b %Y}"
    effect = (
        "ShipX will be unavailable to your staff and customers."
        if full
        else "ShipX stays open for viewing, but nothing can be created or changed."
    )
    body = f"From {window['starts_at']:%d %b %Y %H:%M} to {window['ends_at']:%d %b %Y %H:%M} UTC. {effect}\n\n{window['message']}"
    return title, body


def send_due_notices(now: datetime | None = None) -> dict[str, int]:
    """Sweep: post the advance notice of every window whose notice time has come (once each)."""
    moment = now or datetime.now(UTC)
    due = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT id FROM maintenance_window
        WHERE status = 'scheduled' AND notice_sent_at IS NULL AND notice_hours > 0 AND ends_at > %(now)s
          AND starts_at - make_interval(hours => notice_hours) <= %(now)s
        """,
        {"now": moment},
    )
    sent = failed = 0
    for item in due:
        window_id = str(item["id"])
        try:
            claimed = execute_write_with_tenant(
                PLATFORM_TENANT_ID,
                "UPDATE maintenance_window SET notice_sent_at = NOW() WHERE id = %(id)s AND notice_sent_at IS NULL RETURNING id",
                {"id": window_id},
            )
            if not claimed:
                continue
            window = _get(window_id)
            title, body = _notice_body(window)
            execute_write_with_tenant(
                PLATFORM_TENANT_ID,
                """
                INSERT INTO platform_announcement
                    (title, body, severity, audience, send_email, starts_at, expires_at, maintenance_window_id)
                VALUES (%(title)s, %(body)s, %(severity)s, 'all', TRUE, NOW(), %(expires_at)s, %(id)s)
                RETURNING id
                """,
                {
                    "title": title,
                    "body": body,
                    "severity": "critical" if window["mode"] == "full" else "warning",
                    "expires_at": window["ends_at"],
                    "id": window_id,
                },
            )
            sent += 1
        except Exception:
            logger.exception("Maintenance notice failed for window %s", window_id)
            failed += 1
    return {"notices_sent": sent, "notices_failed": failed}


def _audit(action: PlatformAuditAction, actor_id: str | None, window: dict[str, Any], ip: str | None) -> None:
    try:
        insert_platform_audit(
            action=action,
            actor_id=actor_id,
            target_tenant_id=None,
            details={
                "window_id": str(window["id"]),
                "mode": window["mode"],
                "starts_at": str(window["starts_at"]),
                "ends_at": str(window["ends_at"]),
            },
            ip_address=ip,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for a maintenance window: %s", type(exc).__name__)
