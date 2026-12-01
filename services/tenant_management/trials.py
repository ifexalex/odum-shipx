"""Trials (platform audit Phase 4b, C-04, PA-18; decision D8).

A tenant can start on a trial: its subscription is ``trialing`` until ``trial_ends_at`` (``ensure_subscription`` with
``trial_days``; the console fills the days from the ``default_trial_days`` setting). The trial lives on the
subscription, so a tenant on trial is an ``active`` tenant everywhere else.

The hourly ``subscription_billing`` job (``run``):

* emails the tenant's admins (and its primary contact) 7 days and 1 day before the end, each once
  (``trial_reminders_sent``);
* when the end passes, marks the subscription ``expired`` and suspends the tenant with the ``trial_ended`` category.
  The tenant's data is kept; its admins are told it is suspended and why. A tenant already suspended for another
  reason is only marked expired: lifting that suspension later is a person's decision.

A platform admin (``plans``) can **convert** a trial, running or expired, to a paid subscription (billing starts that
day), or **extend** it to a new end date with a reason. Either one lifts a ``trial_ended`` suspension.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError, ValidationError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.tenant_admins import email_tenant_admins
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext

from .models import SuspensionCategory

logger = logging.getLogger(__name__)

#: Reminder n goes when the end is this close: 7 days, then 1 day.
REMINDER_LEADS: tuple[timedelta, ...] = (timedelta(days=7), timedelta(days=1))
#: An extended trial must end at least this far ahead, and at most ``MAX_TRIAL_DAYS`` ahead.
MIN_EXTENSION = timedelta(hours=1)
MAX_TRIAL_DAYS = 365
_BATCH = 200

_TRIAL_SQL = """
    SELECT ts.tenant_id, ts.status, ts.trial_ends_at, ts.trial_reminders_sent, t.company_name, t.slug,
           t.status AS tenant_status, t.primary_contact_email, pv.name AS plan_name
    FROM tenant_subscription ts
    JOIN tenant t ON t.id = ts.tenant_id
    JOIN plan_version pv ON pv.id = ts.plan_version_id
"""


def _reminders_due(ends_at: datetime, now: datetime) -> int:
    """How many reminders should have gone by ``now`` for a trial ending at ``ends_at`` (0, 1 or 2)."""
    left = ends_at - now
    return sum(1 for lead in REMINDER_LEADS if left <= lead)


def _format_day(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%d %b %Y")


def _load(tenant_id: str) -> dict[str, Any]:
    rows = execute_with_tenant(PLATFORM_TENANT_ID, f"{_TRIAL_SQL} WHERE ts.tenant_id = %(id)s", {"id": tenant_id})
    if not rows:
        raise ResourceNotFoundError("subscription", tenant_id)
    row = rows[0]
    if row["status"] not in ("trialing", "expired"):
        raise BusinessRuleViolationError("This tenant is not on a trial", rule_id="NOT_A_TRIAL")
    if row["tenant_status"] == "offboarded":
        raise BusinessRuleViolationError("The tenant is offboarded; reactivate it instead", rule_id="TRIAL_TENANT_OFFBOARDED")
    return row


# ---------------------------------------------------------------------------
# Convert and extend (platform admin)
# ---------------------------------------------------------------------------


def convert(ctx: TenantContext, tenant_id: str, note: str | None = None, *, ip_address: str | None = None) -> dict[str, Any]:
    """Make a running or expired trial a paid subscription from today; lift a ``trial_ended`` suspension.

    Raises:
        BusinessRuleViolationError: Not a trial (``NOT_A_TRIAL``), or the tenant is offboarded.
    """
    row = _load(tenant_id)
    updated = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_subscription
        SET status = 'active', converted_at = NOW(), started_at = NOW(), cancelled_at = NULL, cancel_reason = NULL,
            updated_at = NOW()
        WHERE tenant_id = %(id)s AND status = %(status)s
        RETURNING tenant_id
        """,
        {"id": tenant_id, "status": row["status"]},
    )
    if updated is None:
        raise BusinessRuleViolationError("The trial changed while converting; try again", rule_id="TRIAL_CHANGED")
    lifted = _lift_trial_suspension(ctx, tenant_id, ip_address) if row["status"] == "expired" else False
    _audit(
        PlatformAuditAction.TRIAL_CONVERTED,
        ctx.user_id,
        tenant_id,
        ip_address,
        details={"note": note, "trial_ends_at": row["trial_ends_at"], "suspension_lifted": lifted},
        before={"subscription": row["status"]},
        after={"subscription": "active"},
    )
    return _subscription(tenant_id)


def extend(
    ctx: TenantContext,
    tenant_id: str,
    ends_at: datetime,
    reason: str,
    *,
    ip_address: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Move a trial's end to ``ends_at``; an expired trial runs again and its ``trial_ended`` suspension is lifted.

    Reminders whose time has already come for the new date count as sent, so none goes twice in a row.

    Raises:
        ValidationError: ``ends_at`` is less than an hour or more than ``MAX_TRIAL_DAYS`` ahead.
        BusinessRuleViolationError: Not a trial, or the tenant is offboarded.
    """
    moment = now or datetime.now(UTC)
    if ends_at < moment + MIN_EXTENSION or ends_at > moment + timedelta(days=MAX_TRIAL_DAYS):
        raise ValidationError(
            f"The trial must end between an hour and {MAX_TRIAL_DAYS} days from now",
            field_errors={"trial_ends_at": f"Within {MAX_TRIAL_DAYS} days"},
        )
    row = _load(tenant_id)
    updated = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_subscription
        SET status = 'trialing', trial_ends_at = %(ends_at)s, trial_reminders_sent = %(sent)s, cancelled_at = NULL,
            cancel_reason = NULL, updated_at = NOW()
        WHERE tenant_id = %(id)s AND status = %(status)s
        RETURNING tenant_id
        """,
        {"id": tenant_id, "status": row["status"], "ends_at": ends_at, "sent": _reminders_due(ends_at, moment)},
    )
    if updated is None:
        raise BusinessRuleViolationError("The trial changed while extending it; try again", rule_id="TRIAL_CHANGED")
    lifted = _lift_trial_suspension(ctx, tenant_id, ip_address) if row["status"] == "expired" else False
    _audit(
        PlatformAuditAction.TRIAL_EXTENDED,
        ctx.user_id,
        tenant_id,
        ip_address,
        details={"reason": reason, "suspension_lifted": lifted},
        before={"subscription": row["status"], "trial_ends_at": row["trial_ends_at"]},
        after={"subscription": "trialing", "trial_ends_at": ends_at},
    )
    return _subscription(tenant_id)


def _lift_trial_suspension(ctx: TenantContext, tenant_id: str, ip_address: str | None) -> bool:
    """Lift the tenant's suspension if (and only if) it is the one a trial's end applied."""
    from . import suspensions

    open_suspension = suspensions.get_open_suspension(tenant_id)
    if not open_suspension or open_suspension["category"] != SuspensionCategory.trial_ended:
        return False
    if open_suspension["status"] == "scheduled":
        suspensions.cancel_scheduled_suspension(tenant_id, ctx.user_id, ip_address, platform_user_id=ctx.platform_user_id)
    else:
        suspensions.activate_tenant(tenant_id, ctx.user_id, ip_address, platform_user_id=ctx.platform_user_id)
    return True


def _subscription(tenant_id: str) -> dict[str, Any]:
    from .subscriptions import get_subscription

    return get_subscription(tenant_id) or {}


# ---------------------------------------------------------------------------
# The hourly run: reminders and expiry
# ---------------------------------------------------------------------------


def run(now: datetime | None = None) -> dict[str, int]:
    """Send the trial reminders that are due and expire the trials that have ended.

    Each tenant is handled on its own, so one failure never blocks the rest; a failed one is retried next hour.

    Returns:
        ``{"trial_reminders", "trials_expired", "trial_failures"}`` counts.
    """
    moment = now or datetime.now(UTC)
    counts = {"trial_reminders": 0, "trials_expired": 0, "trial_failures": 0}
    upcoming = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"""{_TRIAL_SQL}
        WHERE ts.status = 'trialing' AND ts.trial_ends_at > %(now)s AND ts.trial_ends_at <= %(horizon)s
          AND ts.trial_reminders_sent < %(max)s AND t.status = 'active'
        ORDER BY ts.trial_ends_at LIMIT %(limit)s
        """,
        {"now": moment, "horizon": moment + REMINDER_LEADS[0], "max": len(REMINDER_LEADS), "limit": _BATCH},
    )
    for row in upcoming:
        try:
            if _remind(row, moment):
                counts["trial_reminders"] += 1
        except Exception as exc:
            counts["trial_failures"] += 1
            logger.warning("Trial reminder failed for tenant %s: %s", row["tenant_id"], type(exc).__name__)

    ended = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"{_TRIAL_SQL} WHERE ts.status = 'trialing' AND ts.trial_ends_at <= %(now)s ORDER BY ts.trial_ends_at LIMIT %(limit)s",
        {"now": moment, "limit": _BATCH},
    )
    for row in ended:
        try:
            if _expire(row, moment):
                counts["trials_expired"] += 1
        except Exception as exc:
            counts["trial_failures"] += 1
            logger.warning("Trial expiry failed for tenant %s: %s", row["tenant_id"], type(exc).__name__)
    return counts


def _remind(row: dict[str, Any], moment: datetime) -> bool:
    target = _reminders_due(row["trial_ends_at"], moment)
    tenant_id = str(row["tenant_id"])
    claimed = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_subscription SET trial_reminders_sent = %(target)s, updated_at = NOW()
        WHERE tenant_id = %(id)s AND status = 'trialing' AND trial_reminders_sent < %(target)s
        RETURNING tenant_id
        """,
        {"id": tenant_id, "target": target},
    )
    if claimed is None:  # sent by a concurrent run, or the trial changed since it was listed
        return False
    company = row["company_name"] or "your company"
    day = _format_day(row["trial_ends_at"])
    sent = email_tenant_admins(
        {"id": tenant_id, "primary_contact_email": row["primary_contact_email"]},
        f"ShipX: {company}'s trial ends on {day}",
        f"{company}'s ShipX trial on the {row['plan_name']} plan ends on {day}.\n\n"
        "To keep using ShipX after that, contact ShipX to move to a paid plan. If the trial ends first, your team "
        "will not be able to sign in until it does; your data is kept.",
        scope=PLATFORM_TENANT_ID,
        include_primary_contact=True,
    )
    _audit(
        PlatformAuditAction.TRIAL_REMINDER_SENT,
        None,
        tenant_id,
        None,
        details={"reminder": target, "trial_ends_at": row["trial_ends_at"], "emails_sent": sent},
    )
    return True


def _expire(row: dict[str, Any], moment: datetime) -> bool:
    tenant_id = str(row["tenant_id"])
    claimed = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_subscription
        SET status = 'expired', cancelled_at = %(now)s, cancel_reason = 'trial_ended', updated_at = NOW()
        WHERE tenant_id = %(id)s AND status = 'trialing' AND trial_ends_at <= %(now)s
        RETURNING tenant_id
        """,
        {"id": tenant_id, "now": moment},
    )
    if claimed is None:
        return False
    suspended = False
    if row["tenant_status"] == "active":
        from . import suspensions

        try:
            suspensions.suspend_tenant(
                tenant_id,
                f"Trial ended on {_format_day(row['trial_ends_at'])} without moving to a paid plan",
                None,
                category=SuspensionCategory.trial_ended,
                now=moment,
            )
            suspended = True
        except BusinessRuleViolationError as exc:  # e.g. another suspension is scheduled: that one stands
            logger.info("Trial of tenant %s expired without a suspension: %s", tenant_id, exc.message)
        except Exception:
            # Put the trial back so the next run retries the whole expiry.
            execute_write_with_tenant(
                PLATFORM_TENANT_ID,
                """
                UPDATE tenant_subscription SET status = 'trialing', cancelled_at = NULL, cancel_reason = NULL
                WHERE tenant_id = %(id)s AND status = 'expired'
                RETURNING tenant_id
                """,
                {"id": tenant_id},
            )
            raise
    _audit(
        PlatformAuditAction.TRIAL_EXPIRED,
        None,
        tenant_id,
        None,
        details={"trial_ends_at": row["trial_ends_at"], "suspended": suspended},
        before={"subscription": "trialing"},
        after={"subscription": "expired"},
    )
    return True


def _audit(
    action: PlatformAuditAction,
    actor_id: str | None,
    tenant_id: str,
    ip_address: str | None,
    *,
    details: dict[str, Any],
    before: dict[str, Any] | None = None,
    after: dict[str, Any] | None = None,
) -> None:
    try:
        insert_platform_audit(
            action=action,
            actor_id=actor_id,
            target_tenant_id=tenant_id,
            details=details,
            ip_address=ip_address,
            before_state=before,
            after_state=after,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for %s: %s", action, type(exc).__name__)
