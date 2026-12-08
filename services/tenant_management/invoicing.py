"""Automatic subscription invoices in naira, paid through ODUM's Paystack (migration 099; supersedes decision D1).

The owner decided on 2026-12-06 (cost and monetization analysis) that ShipX invoices its own subscriptions:

* **Issuing** (``issue_due``, hourly from the subscription billing job): every *active* subscription gets one invoice per
  billing period, the period anchored on the day it started paying (``converted_at`` for a converted trial, else
  ``started_at``) and as long as its version's cycle (a month, three months, a year). The amount is the version's naira
  price (``price_ngn_minor``, migration 096) for that cycle; the invoice is in NGN, due ``INVOICE_DUE_DAYS`` after it
  is issued, with the plan as its first line item. Only the current period is invoiced (nothing is back-billed). A period
  already covered by a manual invoice is skipped, and the unique ``(tenant_id, period_start)`` index on automatic
  invoices makes the job idempotent and stops an automatic invoice an admin voided from coming back. A version with no
  naira price is skipped and logged. Trials, expired and cancelled subscriptions and offboarded tenants are not invoiced.
  The tenant's admins get an in-app notification; overdue invoices are chased by ``dunning.py`` as before.
* **Paying** (``start_payment``): a tenant admin pays an issued naira invoice on the Plan page by Paystack checkout in
  ODUM's own account (the platform key). ODUM is the merchant here, so it bears Paystack's fee; nothing is added on top.
  The reference is ``SUB-{invoice id}.{nonce}``.
* **Settling** (``settle_payment``): from the HMAC-verified webhook (``payment_release.handler``) or the browser's
  return (``confirm_payment``, which asks Paystack directly). A successful naira charge of at least the invoice amount
  marks it paid with the reference, stops any dunning, and is audited; both paths can run, the second is a no-op.
  A charge for less is logged and leaves the invoice open.

Manual invoices (``subscriptions.record_invoice``) stay for anything paid outside Paystack.
"""

import logging
import re
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.staff_notifications import notify_staff
from shared.tenant_context import PLATFORM_TENANT_ID

from . import addons, usage_billing

logger = logging.getLogger(__name__)

INVOICE_DUE_DAYS = 7
CYCLE_MONTHS = {"monthly": 1, "quarterly": 3, "annual": 12}
REFERENCE_PREFIX = "SUB-"
_REFERENCE_RE = re.compile(r"^SUB-([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.[0-9a-f]{1,32}$")
_TOLERANCE_NGN = Decimal("1.00")


# ---------------------------------------------------------------------------
# Billing periods
# ---------------------------------------------------------------------------


def _add_months(anchor: date, months: int) -> date:
    """``anchor`` moved ``months`` months on, its day kept where the month allows (31 Jan + 1 month = 28/29 Feb)."""
    index = anchor.month - 1 + months
    year, month = anchor.year + index // 12, index % 12 + 1
    return date(year, month, min(anchor.day, monthrange(year, month)[1]))


def current_period(anchor: date, cycle: str, today: date) -> tuple[date, date]:
    """The billing period containing ``today`` for a subscription anchored on ``anchor``: ``(first day, last day)``.

    A ``today`` before the anchor is in the first period.
    """
    months = CYCLE_MONTHS.get(cycle, 1)
    if today < anchor:
        return anchor, _add_months(anchor, months) - timedelta(days=1)
    k = ((today.year - anchor.year) * 12 + today.month - anchor.month) // months
    while k > 0 and _add_months(anchor, k * months) > today:
        k -= 1
    while _add_months(anchor, (k + 1) * months) <= today:
        k += 1
    return _add_months(anchor, k * months), _add_months(anchor, (k + 1) * months) - timedelta(days=1)


# ---------------------------------------------------------------------------
# Issuing
# ---------------------------------------------------------------------------

SUBSCRIPTION_SQL = """
    SELECT ts.tenant_id::text AS tenant_id,
           COALESCE(ts.cycle_anchor, COALESCE(ts.converted_at, ts.started_at)::date) AS anchor,
           ts.billing_cycle AS pay_cycle, ts.pending_billing_cycle,
           pv.id::text AS plan_version_id, pv.name AS plan_name, pv.version, pv.billing_cycle, pv.price_ngn_minor,
           pv.price_ngn_quarterly_minor, pv.price_ngn_annual_minor
    FROM tenant_subscription ts
    JOIN plan_version pv ON pv.id = ts.plan_version_id
    JOIN tenant t ON t.id = ts.tenant_id
"""
_DUE_SQL = SUBSCRIPTION_SQL + " WHERE ts.status = 'active' AND t.status <> 'offboarded'"

_ISSUE_SQL = """
    WITH inv AS (
        INSERT INTO subscription_invoice
            (tenant_id, number, period_start, period_end, amount_minor, currency, issued_at, due_at, source,
             plan_version_id, line_items)
        SELECT %(tenant_id)s,
               'SX-' || to_char(%(issued_at)s::date, 'YYYY') || '-'
                   || lpad(nextval('subscription_invoice_number_seq')::text, 5, '0'),
               %(period_start)s, %(period_end)s, %(amount_minor)s, 'NGN', %(issued_at)s, %(due_at)s, 'auto',
               %(plan_version_id)s, %(line_items)s::jsonb
        WHERE NOT EXISTS (
            SELECT 1 FROM subscription_invoice m
            WHERE m.tenant_id = %(tenant_id)s AND m.source = 'manual' AND m.status <> 'void'
              AND m.period_start <= %(period_end)s AND m.period_end >= %(period_start)s
        )
        ON CONFLICT (tenant_id, period_start) WHERE source = 'auto' DO NOTHING
        RETURNING id, number
    ),
    -- Pending usage charges go on this invoice in the same statement (migration 100): never on two, never lost.
    attached AS (
        UPDATE usage_charge SET subscription_invoice_id = (SELECT id FROM inv)
        WHERE id = ANY(%(charge_ids)s::uuid[]) AND subscription_invoice_id IS NULL AND EXISTS (SELECT 1 FROM inv)
        RETURNING id
    )
    SELECT inv.id::text AS id, inv.number, (SELECT COUNT(*) FROM attached) AS attached FROM inv
"""


def subscription_cycle(sub: dict[str, Any]) -> str:
    """The cycle a subscription pays on: its own choice on a monthly version; a version priced per year is annual."""
    if str(sub.get("billing_cycle")) == "annual":
        return "annual"
    return str(sub.get("pay_cycle") or "monthly")


def cycle_price(sub: dict[str, Any], cycle: str) -> int | None:
    """The naira price in kobo of one ``cycle`` of the subscription's version (migration 102), or None if not offered."""
    if cycle == "quarterly":
        return sub.get("price_ngn_quarterly_minor")
    if cycle == "annual" and str(sub.get("billing_cycle")) != "annual":
        return sub.get("price_ngn_annual_minor")
    return sub.get("price_ngn_minor")


def _apply_pending_cycle(sub: dict[str, Any], today: date) -> tuple[str, date]:
    """The cycle and anchor to bill this run on. A switch the tenant asked for takes effect at the start of the first
    period not yet invoiced: that period's first day becomes the new anchor, so nothing already paid is billed again."""
    cycle, anchor = subscription_cycle(sub), sub["anchor"]
    pending = sub.get("pending_billing_cycle")
    if not pending or pending == cycle:
        return cycle, anchor
    start, _ = current_period(anchor, cycle, today)
    invoiced = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT 1 FROM subscription_invoice WHERE tenant_id = %(tenant_id)s AND source = 'auto' AND period_start = %(start)s",
        {"tenant_id": sub["tenant_id"], "start": start},
    )
    if invoiced:
        return cycle, anchor
    switched = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_subscription
        SET billing_cycle = %(cycle)s, pending_billing_cycle = NULL, cycle_anchor = %(start)s, updated_at = NOW()
        WHERE tenant_id = %(tenant_id)s AND pending_billing_cycle = %(cycle)s
        RETURNING tenant_id
        """,
        {"tenant_id": sub["tenant_id"], "cycle": pending, "start": start},
    )
    return (str(pending), start) if switched else (cycle, anchor)


def request_cycle_change(tenant_id: str, cycle: str) -> dict[str, Any]:
    """Ask to pay on ``cycle`` from the next billing period (migration 102); asking for the current cycle cancels a
    pending switch.

    Raises:
        ResourceNotFoundError: The tenant has no subscription.
        BusinessRuleViolationError: Its plan does not offer that cycle (``BILLING_CYCLE_NOT_OFFERED``).
    """
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        SUBSCRIPTION_SQL + " WHERE ts.tenant_id = %(tenant_id)s",
        {"tenant_id": tenant_id},
    )
    if not rows:
        raise ResourceNotFoundError("subscription", tenant_id)
    sub = rows[0]
    if not cycle_price(sub, cycle) or (str(sub.get("billing_cycle")) == "annual" and cycle != "annual"):
        raise BusinessRuleViolationError("Your plan cannot be paid that way.", rule_id="BILLING_CYCLE_NOT_OFFERED")
    pending = None if cycle == subscription_cycle(sub) else cycle
    execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        "UPDATE tenant_subscription SET pending_billing_cycle = %(pending)s, updated_at = NOW() "
        "WHERE tenant_id = %(tenant_id)s RETURNING tenant_id",
        {"tenant_id": tenant_id, "pending": pending},
    )
    return {"billing_cycle": subscription_cycle(sub), "pending_billing_cycle": pending}


def billing_summary(tenant_id: str) -> dict[str, Any] | None:
    """The Plan page's billing block: the cycle paid on, a pending switch, and the options with their savings."""
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID, SUBSCRIPTION_SQL + " WHERE ts.tenant_id = %(tenant_id)s", {"tenant_id": tenant_id}
    )
    if not rows:
        return None
    sub = rows[0]
    return {
        "billing_cycle": subscription_cycle(sub),
        "pending_billing_cycle": sub.get("pending_billing_cycle"),
        "options": billing_options(sub),
        "currency": "NGN",
    }


def billing_options(sub: dict[str, Any]) -> list[dict[str, Any]]:
    """The cycles a subscription can pay on, each with its price and what it saves against paying monthly."""
    if str(sub.get("billing_cycle")) == "annual":
        price = sub.get("price_ngn_minor")
        return [{"cycle": "annual", "price_minor": price, "saving_minor": 0}] if price else []
    monthly = sub.get("price_ngn_minor")
    options = []
    for cycle, months in (("monthly", 1), ("quarterly", 3), ("annual", 12)):
        price = cycle_price(sub, cycle)
        if price:
            saving = max(int(monthly) * months - int(price), 0) if monthly else 0
            options.append({"cycle": cycle, "price_minor": int(price), "saving_minor": saving})
    return options


def _naira(minor: int) -> str:
    return f"₦{Decimal(minor) / 100:,.2f}"


def issue_due(today: date | None = None, *, tenant_ids: list[str] | None = None) -> int:
    """Issue the current period's invoice for every active subscription that has none; return how many were issued.

    Args:
        today: The day to bill for (default: today, UTC).
        tenant_ids: Only these tenants (default: all).
    """
    import json

    today = today or datetime.now(UTC).date()
    issued = 0
    sql = _DUE_SQL + (" AND ts.tenant_id = ANY(%(tenant_ids)s::uuid[])" if tenant_ids is not None else "")
    for sub in execute_with_tenant(PLATFORM_TENANT_ID, sql, {"tenant_ids": tenant_ids}):
        cycle, anchor = _apply_pending_cycle(sub, today)
        price = cycle_price(sub, cycle)
        if not price:
            logger.warning(
                "Plan version %s has no naira price for %s: not invoicing tenant %s",
                sub["plan_version_id"],
                cycle,
                sub["tenant_id"],
            )
            continue
        start, end = current_period(anchor, cycle, today)
        due_at = today + timedelta(days=INVOICE_DUE_DAYS)
        paid_ahead = {"quarterly": ", a quarter paid ahead", "annual": ", a year paid ahead"}.get(cycle, "")
        description = f"{sub['plan_name']} plan (version {sub['version']}){paid_ahead}, {start:%d %b %Y} to {end:%d %b %Y}"
        # Message overage closed since the last invoice joins this one (usage_billing.py, migration 100).
        charges = usage_billing.pending_charges(sub["tenant_id"])
        lines: list[dict[str, Any]] = [{"kind": "plan", "description": description, "amount_minor": int(price)}]
        lines += [usage_billing.charge_line(c) for c in charges]
        # Recurring add-ons bought before this period renew on it (addons.py, migration 101).
        lines += addons.renewal_lines(sub["tenant_id"], start)
        total = sum(int(line["amount_minor"]) for line in lines)
        row = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            _ISSUE_SQL,
            {
                "tenant_id": sub["tenant_id"],
                "period_start": start,
                "period_end": end,
                "amount_minor": total,
                "issued_at": today,
                "due_at": due_at,
                "plan_version_id": sub["plan_version_id"],
                "line_items": json.dumps(lines),
                "charge_ids": [c["id"] for c in charges],
            },
        )
        if not row:
            continue
        if int(row["attached"]) != len(charges):
            logger.error("Invoice %s counted %s usage charges but attached %s", row["number"], len(charges), row["attached"])
        issued += 1
        price = total
        _audit(
            PlatformAuditAction.SUBSCRIPTION_INVOICE_ISSUED,
            sub["tenant_id"],
            {"invoice": row["number"], "amount_minor": total, "currency": "NGN", "period_start": start.isoformat()},
        )
        notify_staff(
            tenant_id=sub["tenant_id"],
            event_type="subscription_invoice_issued",
            entity_type="subscription_invoice",
            entity_id=row["id"],
            title=f"ShipX invoice {row['number']}: {_naira(int(price))}",
            body=(
                f"Your {sub['plan_name']} plan for {start:%d %b} to {end:%d %b %Y}. "
                f"Due {due_at:%d %b %Y}; pay it on the Plan page."
            ),
            target_role="tenant_admin",
        )
    return issued


def run() -> dict[str, int]:
    """The subscription billing job's invoicing step: close last month's message usage and billed-to-tenant DVA fees,
    then issue the period invoices (with those charges), then usage invoices for subscriptions not billed monthly."""
    closed = usage_billing.close_month()
    return {
        "addons_ended": addons.end_lapsed(),
        **closed,
        "dva_fee_months_closed": usage_billing.close_dva_fees(),
        "invoices_issued": issue_due(),
        "usage_invoices_issued": usage_billing.issue_usage_invoices(),
    }


# ---------------------------------------------------------------------------
# Paying
# ---------------------------------------------------------------------------


def _open_invoice(tenant_id: str, invoice_id: str) -> dict[str, Any]:
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT id::text AS id, tenant_id::text AS tenant_id, number, amount_minor, currency, status
        FROM subscription_invoice WHERE id = %(id)s AND tenant_id = %(tenant_id)s
        """,
        {"id": invoice_id, "tenant_id": tenant_id},
    )
    if not rows:
        raise ResourceNotFoundError("invoice", invoice_id)
    invoice = rows[0]
    if invoice["status"] != "issued":
        raise BusinessRuleViolationError("This invoice is not open for payment.", rule_id="INVOICE_NOT_OPEN")
    if str(invoice["currency"]).strip() != "NGN":
        raise BusinessRuleViolationError(
            "This invoice is not in naira, so it cannot be paid online. Pay it as the invoice says.",
            rule_id="SUBSCRIPTION_INVOICE_NOT_NAIRA",
        )
    return invoice


def _platform_secret() -> str:
    from services.payment_release import paystack

    secret = paystack.get_platform_paystack_secret()
    if not secret:
        raise BusinessRuleViolationError(
            "Online payment is not available yet. Pay by bank transfer and tell ShipX support.",
            rule_id="PLATFORM_PAYSTACK_NOT_CONFIGURED",
        )
    return secret


def start_payment(tenant_id: str, invoice_id: str, *, callback_url: str | None, request_id: str = "") -> dict[str, Any]:
    """Open a Paystack checkout in ODUM's account for an issued naira invoice of the caller's own tenant.

    Raises:
        ResourceNotFoundError: No such invoice for this tenant.
        BusinessRuleViolationError: Not open (``INVOICE_NOT_OPEN``), not in naira (``SUBSCRIPTION_INVOICE_NOT_NAIRA``), no
            platform key (``PLATFORM_PAYSTACK_NOT_CONFIGURED``), no contact email (``TENANT_EMAIL_MISSING``) or a
            ``callback_url`` that is not ours (``BR-PAY-INIT-005``).
    """
    from services.payment_release import paystack
    from shared.origin_guard import callback_url_allowed

    from .tenants import get_tenant

    invoice = _open_invoice(tenant_id, invoice_id)
    if callback_url and not callback_url_allowed(callback_url):
        raise BusinessRuleViolationError("callback_url origin is not allowed.", rule_id="BR-PAY-INIT-005")
    email = str(get_tenant(tenant_id).get("primary_contact_email") or "").strip()
    if not email:
        raise BusinessRuleViolationError(
            "Add a contact email to your company profile to pay online.", rule_id="TENANT_EMAIL_MISSING"
        )
    session = paystack.initialize_transaction(
        secret_key=_platform_secret(),
        email=email,
        amount_ngn=Decimal(int(invoice["amount_minor"])) / 100,
        billing_id=f"{REFERENCE_PREFIX}{invoice['id']}",
        callback_url=callback_url,
        tenant_id=tenant_id,
        request_id=request_id,
        metadata={"subscription_invoice_id": invoice["id"], "invoice_number": invoice["number"]},
    )
    return {**session, "invoice_number": invoice["number"]}


def invoice_id_from_reference(reference: str) -> str | None:
    """The invoice id in a ``SUB-{id}.{nonce}`` reference, or None when it is not one."""
    match = _REFERENCE_RE.match(reference or "")
    return match.group(1) if match else None


def settle_payment(data: dict[str, Any], *, ip_address: str | None = None) -> dict[str, Any] | None:
    """Mark an invoice paid from a successful, verified Paystack charge; None when it is not applied.

    Applied only to an issued invoice the reference names, for a naira amount of at least the invoice's (±₦1). A repeat
    (webhook and return both arriving) finds it already paid and is a no-op.
    """
    from services.payment_release import paystack

    reference = str(data.get("reference") or "")
    invoice_id = invoice_id_from_reference(reference)
    if invoice_id is None or data.get("status") != "success":
        return None
    amount = paystack.charge_amount_ngn(data)
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT id::text AS id, tenant_id::text AS tenant_id, number, amount_minor FROM subscription_invoice WHERE id = %(id)s",
        {"id": invoice_id},
    )
    if not rows or amount is None:
        logger.warning("Subscription payment %s not applied: no such invoice or not a naira amount", reference[:60])
        return None
    invoice = rows[0]
    due = Decimal(int(invoice["amount_minor"])) / 100
    if amount < due - _TOLERANCE_NGN:
        logger.warning(
            "Subscription payment %s for invoice %s is short (%s of %s): left open",
            reference[:60],
            invoice["number"],
            amount,
            due,
        )
        return None
    paid = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE subscription_invoice SET status = 'paid', paid_at = %(paid_at)s, payment_reference = %(reference)s,
               updated_at = NOW()
        WHERE id = %(id)s AND status = 'issued'
        RETURNING id
        """,
        {"id": invoice_id, "paid_at": datetime.now(UTC).date(), "reference": reference[:120]},
    )
    if not paid:
        return None
    tenant_id = invoice["tenant_id"]
    fulfil_purchase_safely(invoice_id)
    _audit(
        PlatformAuditAction.SUBSCRIPTION_INVOICE_PAID,
        tenant_id,
        {"invoice": invoice["number"], "amount_minor": int(invoice["amount_minor"]), "currency": "NGN", "via": "paystack"},
        ip_address=ip_address,
    )
    dunning_result: dict[str, Any] | None = None
    try:
        from .dunning import settle

        dunning_result = settle(tenant_id, actor_id=None, platform_user_id=None, ip_address=ip_address)
    except Exception as exc:
        logger.warning("Dunning settle failed for tenant %s: %s", tenant_id, type(exc).__name__)
    notify_staff(
        tenant_id=tenant_id,
        event_type="subscription_invoice_paid",
        entity_type="subscription_invoice",
        entity_id=invoice_id,
        title=f"ShipX invoice {invoice['number']} paid",
        body="Thank you. Your payment was received.",
        target_role="tenant_admin",
    )
    return {"invoice_id": invoice_id, "number": invoice["number"], "status": "paid", "dunning": dunning_result}


def confirm_payment(tenant_id: str, invoice_id: str, reference: str, *, ip_address: str | None = None) -> dict[str, Any]:
    """Settle a payment the browser returned from, by asking Paystack directly (the webhook may be late or lost).

    Raises:
        BusinessRuleViolationError: The reference is not for this invoice (``BR-PAY-VERIFY-001``).
        ResourceNotFoundError: No such invoice for this tenant.
    """
    from services.payment_release import paystack

    if invoice_id_from_reference(reference) != invoice_id:
        raise BusinessRuleViolationError("This payment reference does not belong to this invoice.", rule_id="BR-PAY-VERIFY-001")
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT status FROM subscription_invoice WHERE id = %(id)s AND tenant_id = %(tenant_id)s",
        {"id": invoice_id, "tenant_id": tenant_id},
    )
    if not rows:
        raise ResourceNotFoundError("invoice", invoice_id)
    data = paystack.verify_transaction(_platform_secret(), reference)
    if data.get("status") != "success":
        return {"gateway_status": data.get("status", "pending"), "status": rows[0]["status"]}
    settle_payment(data, ip_address=ip_address)
    after = execute_with_tenant(
        PLATFORM_TENANT_ID, "SELECT status FROM subscription_invoice WHERE id = %(id)s", {"id": invoice_id}
    )
    return {"gateway_status": "success", "status": after[0]["status"] if after else rows[0]["status"]}


def fulfil_purchase_safely(invoice_id: str) -> None:
    """Deliver what a paid purchase invoice bought, once: message credits (migration 100) and add-ons (migration 101).

    Never undoes the payment; a failure is logged loudly for a platform admin to finish by hand.
    """
    for step in (usage_billing.grant_purchased_credits, addons.fulfil):
        try:
            step(invoice_id)
        except Exception as exc:
            logger.error("Fulfilling paid invoice %s (%s) failed: %s", invoice_id, step.__name__, type(exc).__name__)


def _audit(action: PlatformAuditAction, tenant_id: str, details: dict[str, Any], *, ip_address: str | None = None) -> None:
    try:
        insert_platform_audit(action=action, actor_id=None, target_tenant_id=tenant_id, details=details, ip_address=ip_address)
    except Exception as exc:
        logger.warning("Platform audit insert failed for an automatic invoice: %s", type(exc).__name__)
