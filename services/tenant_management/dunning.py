"""Dunning: chasing overdue subscription invoices (platform audit Phase 4b, C-14, PA-15).

An invoice is overdue when it is still ``issued`` after its due date. The hourly ``subscription_billing`` job (``run``)
moves each overdue invoice through its stages (``subscription_invoice.dunning_stage``):

====== ========================= =====================================================================================
Stage  When                      What happens
====== ========================= =====================================================================================
1      1 day overdue             Reminder to the tenant's admins and primary contact
2      7 days overdue            Second reminder
3      14 days overdue           Final reminder: says the account may be suspended
4      21 days overdue, and the  ShipX proposes suspending the tenant for non-payment: a ``non_payment_suspension``
       final reminder at least   approval that waits for a platform admin. Nothing is suspended unless a person
       7 days old                approves it.
====== ========================= =====================================================================================

Only the latest reminder due is sent, so an invoice recorded already 20 days overdue gets the final reminder, not
three at once; the proposal still waits 7 days after it. Each stage is claimed with a guarded UPDATE, so no reminder
goes twice.

An approved proposal schedules the suspension ``GRACE_DAYS`` ahead (the tenant's admins are told the date), and it is
checked again first: if nothing is overdue any more, it does not run. A platform admin can also propose the suspension
from the Revenue page at any stage (``propose``; step-up, and a second admin approves).

When a tenant's last overdue invoice is paid or voided (``settle``), the open proposal is withdrawn and a scheduled
non-payment suspension is cancelled. A suspension already in force stays until a person lifts it.
"""

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import BusinessRuleViolationError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.tenant_admins import email_tenant_admins
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext

from .models import SuspensionCategory

logger = logging.getLogger(__name__)

#: Days overdue at which each reminder stage (1, 2, 3) is reached.
REMINDER_DAYS: tuple[int, ...] = (1, 7, 14)
#: Days overdue before a suspension is proposed, and the least time after the final reminder.
PROPOSE_DAYS = 21
PROPOSE_AFTER_FINAL = timedelta(days=7)
#: Days between an approved proposal and the suspension taking effect.
GRACE_DAYS = 3
STAGE_PROPOSED = len(REMINDER_DAYS) + 1
_BATCH = 500

_OVERDUE_SQL = """
    SELECT i.id, i.tenant_id, i.number, i.amount_minor, i.currency, i.due_at, i.dunning_stage, i.dunning_last_at,
           t.company_name, t.slug, t.status AS tenant_status, t.primary_contact_email
    FROM subscription_invoice i JOIN tenant t ON t.id = i.tenant_id
    WHERE i.status = 'issued' AND i.due_at < %(today)s AND t.status <> 'offboarded'
"""


def _amount(minor: int, currency: str) -> str:
    return f"{str(currency).strip()} {minor / 100:,.2f}"


def reminder_stage(days_overdue: int) -> int:
    """The latest reminder stage reached at ``days_overdue`` (0 before the first)."""
    return sum(1 for day in REMINDER_DAYS if days_overdue >= day)


def overdue_invoices(tenant_id: str, today: date | None = None) -> list[dict[str, Any]]:
    """The tenant's overdue invoices, oldest due first."""
    return execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"{_OVERDUE_SQL} AND i.tenant_id = %(tenant_id)s ORDER BY i.due_at, i.number",
        {"today": today or datetime.now(UTC).date(), "tenant_id": tenant_id},
    )


# ---------------------------------------------------------------------------
# The hourly run
# ---------------------------------------------------------------------------


def run(now: datetime | None = None) -> dict[str, int]:
    """Send the reminders that are due and propose the suspensions that are due.

    Returns:
        ``{"invoice_reminders", "suspensions_proposed", "dunning_failures"}`` counts.
    """
    moment = now or datetime.now(UTC)
    today = moment.date()
    counts = {"invoice_reminders": 0, "suspensions_proposed": 0, "dunning_failures": 0}
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"{_OVERDUE_SQL} AND i.dunning_stage < %(proposed)s ORDER BY i.due_at, i.number LIMIT %(limit)s",
        {"today": today, "proposed": STAGE_PROPOSED, "limit": _BATCH},
    )
    for row in rows:
        days = (today - row["due_at"]).days
        try:
            if _proposal_due(row, days, moment):
                if _propose_for(row, moment):
                    counts["suspensions_proposed"] += 1
            elif reminder_stage(days) > row["dunning_stage"] and _remind(row, reminder_stage(days), days, moment):
                counts["invoice_reminders"] += 1
        except Exception as exc:
            counts["dunning_failures"] += 1
            logger.warning("Dunning failed for invoice %s: %s", row["id"], type(exc).__name__)
    return counts


def _proposal_due(row: dict[str, Any], days: int, moment: datetime) -> bool:
    final_sent = row["dunning_stage"] == len(REMINDER_DAYS) and row["dunning_last_at"] is not None
    return days >= PROPOSE_DAYS and final_sent and row["dunning_last_at"] <= moment - PROPOSE_AFTER_FINAL


def _claim(invoice_id: str, stage: int, moment: datetime, approval_id: str | None = None) -> bool:
    """Move the invoice to ``stage`` unless it is already there (a concurrent run) or no longer issued."""
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE subscription_invoice
        SET dunning_stage = %(stage)s, dunning_last_at = %(now)s,
            dunning_approval_id = COALESCE(%(approval_id)s, dunning_approval_id), updated_at = NOW()
        WHERE id = %(id)s AND status = 'issued' AND dunning_stage < %(stage)s
        RETURNING id
        """,
        {"id": invoice_id, "stage": stage, "now": moment, "approval_id": approval_id},
    )
    return row is not None


def _remind(row: dict[str, Any], stage: int, days: int, moment: datetime) -> bool:
    invoice_id = str(row["id"])
    if not _claim(invoice_id, stage, moment):
        return False
    company = row["company_name"] or "your company"
    final = stage == len(REMINDER_DAYS)
    body = (
        f"Invoice {row['number']} for {_amount(int(row['amount_minor']), row['currency'])} was due on "
        f"{row['due_at'].strftime('%d %b %Y')} and is now {days} days overdue.\n\n"
        "Please pay it, quoting the invoice number. If you have already paid, reply with the payment reference so we "
        "can record it."
    )
    if final:
        body += f"\n\nIf it is still unpaid in {PROPOSE_AFTER_FINAL.days} days, {company}'s ShipX account may be suspended."
    subject = f"ShipX: {'final reminder, ' if final else ''}invoice {row['number']} is overdue"
    sent = email_tenant_admins(
        {"id": str(row["tenant_id"]), "primary_contact_email": row["primary_contact_email"]},
        subject,
        body,
        scope=PLATFORM_TENANT_ID,
        include_primary_contact=True,
    )
    _audit(
        PlatformAuditAction.SUBSCRIPTION_INVOICE_REMINDER_SENT,
        None,
        str(row["tenant_id"]),
        None,
        {"invoice": row["number"], "reminder": stage, "days_overdue": days, "emails_sent": sent},
    )
    return True


def _propose_for(row: dict[str, Any], moment: datetime) -> bool:
    """Propose suspending the invoice's tenant, or link the invoice to the proposal already open; True if new."""
    from . import approvals

    invoice_id = str(row["id"])
    tenant_id = str(row["tenant_id"])
    if row["tenant_status"] != "active" or _has_open_suspension(tenant_id):
        # Already suspended, or a suspension is already scheduled: nothing to propose. The stage still moves so the
        # invoice is not looked at again every hour.
        _claim(invoice_id, STAGE_PROPOSED, moment)
        return False
    overdue = overdue_invoices(tenant_id, moment.date())
    protected = _protected_action(row, overdue, f"Invoice {row['number']} is {PROPOSE_DAYS} or more days overdue")
    approval = approvals.propose(protected)
    if approval is None:
        existing = _open_proposal(tenant_id)
        _claim(invoice_id, STAGE_PROPOSED, moment, str(existing["id"]) if existing else None)
        return False
    _claim(invoice_id, STAGE_PROPOSED, moment, str(approval["id"]))
    _audit(
        PlatformAuditAction.NON_PAYMENT_SUSPENSION_PROPOSED,
        None,
        tenant_id,
        None,
        {"approval_id": str(approval["id"]), "invoices": [r["number"] for r in overdue], "by": "ShipX"},
    )
    return True


def _protected_action(tenant: dict[str, Any], overdue: list[dict[str, Any]], reason: str) -> Any:
    from .approvals import ApprovalAction, ProtectedAction

    tenant_id = str(tenant["tenant_id"] if "tenant_id" in tenant else tenant["id"])
    count = len(overdue)
    return ProtectedAction(
        action=ApprovalAction.NON_PAYMENT_SUSPENSION,
        target_label=tenant_id,
        summary=f"Suspend {tenant['company_name']} for non-payment ({count} overdue {'invoice' if count == 1 else 'invoices'})",
        confirm_text=str(tenant["slug"]),
        payload={"tenant_id": tenant_id, "invoice_ids": sorted(str(r["id"]) for r in overdue), "grace_days": GRACE_DAYS},
        target_tenant_id=tenant_id,
        reason=reason,
    )


def _has_open_suspension(tenant_id: str) -> bool:
    from .suspensions import get_open_suspension

    return get_open_suspension(tenant_id) is not None


def _open_proposal(tenant_id: str) -> dict[str, Any] | None:
    from . import platform_repository as prepo
    from .approvals import ApprovalAction

    return prepo.find_open_approval(ApprovalAction.NON_PAYMENT_SUSPENSION, tenant_id)


# ---------------------------------------------------------------------------
# A platform admin proposes it (Revenue page, Tenant 360)
# ---------------------------------------------------------------------------


def propose(
    ctx: TenantContext, tenant_id: str, reason: str | None, *, confirm: str | None, ip_address: str | None = None
) -> dict[str, Any]:
    """Ask to suspend a tenant for non-payment now, whatever stage its overdue invoices are at.

    Returns:
        The approval outcome (``pending_approval``, or ``executed`` for a sole admin who typed the slug).

    Raises:
        BusinessRuleViolationError: The tenant is not active, or has nothing overdue (``NOTHING_OVERDUE``).
    """
    from .approvals import request_protected_action
    from .tenants import get_tenant

    tenant = get_tenant(tenant_id)
    if tenant["status"] != "active":
        raise BusinessRuleViolationError(f"Cannot suspend a tenant that is {tenant['status']}")
    overdue = overdue_invoices(tenant_id)
    if not overdue:
        raise BusinessRuleViolationError("This tenant has no overdue invoice", rule_id="NOTHING_OVERDUE")
    protected = _protected_action(tenant, overdue, (reason or "").strip() or "Overdue invoices")
    outcome = request_protected_action(ctx, protected, confirm=confirm, ip_address=ip_address)
    approval_id = str(outcome["approval"]["id"])
    moment = datetime.now(UTC)
    for row in overdue:
        _claim(str(row["id"]), STAGE_PROPOSED, moment, approval_id)
    _audit(
        PlatformAuditAction.NON_PAYMENT_SUSPENSION_PROPOSED,
        ctx.user_id,
        tenant_id,
        ip_address,
        {"approval_id": approval_id, "invoices": [r["number"] for r in overdue], "outcome": outcome["outcome"]},
    )
    return outcome


# ---------------------------------------------------------------------------
# The approved action
# ---------------------------------------------------------------------------


def execute_suspension(payload: dict[str, Any], actor_id: str, ip_address: str | None) -> dict[str, Any]:
    """Schedule the non-payment suspension ``GRACE_DAYS`` from now, if the tenant still has something overdue.

    Raises:
        BusinessRuleViolationError: Nothing is overdue any more (``NOTHING_OVERDUE``); nothing is suspended.
    """
    from .suspensions import suspend_tenant

    tenant_id = str(payload["tenant_id"])
    overdue = overdue_invoices(tenant_id)
    if not overdue:
        raise BusinessRuleViolationError(
            "Nothing of this tenant's is overdue any more, so it was not suspended", rule_id="NOTHING_OVERDUE"
        )
    numbers = ", ".join(r["number"] for r in overdue)
    effective_at = datetime.now(UTC) + timedelta(days=int(payload.get("grace_days", GRACE_DAYS)))
    return suspend_tenant(
        tenant_id,
        f"Non-payment: overdue {'invoice' if len(overdue) == 1 else 'invoices'} {numbers}",
        actor_id,
        ip_address,
        category=SuspensionCategory.non_payment,
        effective_at=effective_at,
        notify_tenant=True,
    )


# ---------------------------------------------------------------------------
# Paid: stop chasing
# ---------------------------------------------------------------------------


def settle(
    tenant_id: str, *, actor_id: str | None, platform_user_id: str | None, ip_address: str | None = None
) -> dict[str, Any]:
    """After an invoice is paid or voided: if nothing else is overdue, withdraw the open proposal and cancel a scheduled
    non-payment suspension.

    Returns:
        ``{"overdue_left", "proposal_withdrawn", "suspension_cancelled", "suspended_for_non_payment"}``; the last says a
        non-payment suspension is in force and a person must lift it.
    """
    from .approvals import ApprovalAction, withdraw_open
    from .suspensions import cancel_scheduled_suspension, get_open_suspension

    left = len(overdue_invoices(tenant_id))
    result = {"overdue_left": left, "proposal_withdrawn": False, "suspension_cancelled": False}
    suspension = get_open_suspension(tenant_id)
    non_payment = suspension is not None and suspension["category"] == SuspensionCategory.non_payment
    if left == 0:
        result["proposal_withdrawn"] = (
            withdraw_open(ApprovalAction.NON_PAYMENT_SUSPENSION, tenant_id, "Nothing overdue any more") is not None
        )
        if non_payment and suspension and suspension["status"] == "scheduled":
            cancel_scheduled_suspension(tenant_id, actor_id, ip_address, platform_user_id=platform_user_id)
            result["suspension_cancelled"] = True
    result["suspended_for_non_payment"] = bool(non_payment and suspension and suspension["status"] == "active")
    return result


def _audit(
    action: PlatformAuditAction, actor_id: str | None, tenant_id: str, ip_address: str | None, details: dict[str, Any]
) -> None:
    try:
        insert_platform_audit(
            action=action, actor_id=actor_id, target_tenant_id=tenant_id, details=details, ip_address=ip_address
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for %s: %s", action, type(exc).__name__)
