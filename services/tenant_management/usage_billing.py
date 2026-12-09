"""Message overage and credit packs (migration 100; owner's decision 2026-12-06: bill overage, never stop sending).

A tenant's WhatsApp and SMS are never held back for its quota (``messages_per_month``). Instead:

* **Month close** (``close_month``, from the hourly billing job, from the 2nd of the next month so usage has been
  aggregated): for each active subscription, messages sent in the month over the quota are covered from the tenant's
  message credits first (a ``usage`` ledger entry), and the rest become a ``message_overage`` usage charge at the tier's
  rate. Both are written in one statement, and only while the month has neither, so a month is closed exactly once.
  Trials are not charged.
* **Invoicing the charges** (``invoicing.issue_due`` attaches pending charges to the period invoice it issues, in the
  same statement; ``issue_usage_invoices`` gives a subscription not billed monthly its own ``usage`` invoice, so an
  annual plan does not carry overage for a year).
* **Credit packs** (``buy_credit_packs``): a tenant admin buys packs of ``CREDIT_PACK_SIZE`` messages at the tier rate.
  That is a ``purchase`` invoice paid like any other; the credits are granted when it is paid (``grant_purchased_credits``,
  once per invoice).

* **DVA verification fees billed to the tenant** (``close_dva_fees``, migration 108; owner decision JD-1): a bank
  transfer to an ODUM-managed DVA with no quote settles wholly to the tenant's subaccount, so ODUM's fee could not come
  out through Paystack; the webhook records it as ``billed_to_tenant`` on the fee ledger. From the 2nd of the next month
  a month's such fees become one ``dva_fee`` usage charge per tenant, invoiced like overage. Trials included: the fee is
  the customer's, not a plan charge, so it waits for the tenant's first invoice.

Rates are kobo per message: ``DEFAULT_OVERAGE_RATE_MINOR`` (₦25 Starter, ₦20 Business, ₦20 Enterprise), overridable per
tier by the ``message_overage_rates`` platform setting (an agreed Enterprise rate).
"""

import json
import logging
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from shared.db import execute_with_tenant, execute_write_with_tenant, execute_write_with_tenant_many
from shared.exceptions import BusinessRuleViolationError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.tenant_context import PLATFORM_TENANT_ID

logger = logging.getLogger(__name__)

CREDIT_PACK_SIZE = 1000
MAX_PACKS_PER_PURCHASE = 50
DEFAULT_OVERAGE_RATE_MINOR = {"starter": 2500, "business": 2000, "enterprise": 2000}
RATES_SETTING_KEY = "message_overage_rates"
_INVOICE_DUE_DAYS = 7


def overage_rate_minor(tier: str) -> int:
    """Kobo per message over the quota for ``tier``: the platform setting's figure if valid, else the default."""
    default = DEFAULT_OVERAGE_RATE_MINOR.get(tier, DEFAULT_OVERAGE_RATE_MINOR["starter"])
    try:
        rows = execute_with_tenant(PLATFORM_TENANT_ID, "SELECT value FROM platform_settings WHERE key = %s", (RATES_SETTING_KEY,))
    except Exception as exc:
        logger.warning("Overage rates setting unreadable: %s", type(exc).__name__)
        return default
    value = rows[0]["value"] if rows else None
    rate = value.get(tier) if isinstance(value, dict) else None
    return int(rate) if isinstance(rate, int) and not isinstance(rate, bool) and rate >= 0 else default


def credit_balance(tenant_id: str, *, scope: str = PLATFORM_TENANT_ID) -> int:
    """The tenant's message credits: the sum of its ledger."""
    rows = execute_with_tenant(
        scope, "SELECT COALESCE(SUM(credits), 0) AS balance FROM message_credit_ledger WHERE tenant_id = %s", (tenant_id,)
    )
    return int(rows[0]["balance"]) if rows else 0


def _month_bounds(month: date) -> tuple[date, date]:
    return month.replace(day=1), month.replace(day=monthrange(month.year, month.month)[1])


def previous_month(today: date) -> date:
    """The first day of the month before ``today``'s."""
    return (today.replace(day=1) - timedelta(days=1)).replace(day=1)


def split_overage(over: int, balance: int) -> tuple[int, int]:
    """How ``over`` messages are covered: ``(from credits, charged)``."""
    if over <= 0:
        return 0, 0
    drawn = min(max(balance, 0), over)
    return drawn, over - drawn


# Both inserts in one statement, each only while the month has neither: a month closes exactly once, and credits bought
# after a close are never drawn against a month already charged.
_CLOSE_SQL = """
    WITH closed AS (
        SELECT 1 FROM usage_charge WHERE tenant_id = %(tenant_id)s AND kind = 'message_overage' AND month = %(month)s
        UNION ALL
        SELECT 1 FROM message_credit_ledger WHERE tenant_id = %(tenant_id)s AND entry = 'usage' AND month = %(month)s
    ),
    drawn AS (
        INSERT INTO message_credit_ledger (tenant_id, entry, credits, month, note)
        SELECT %(tenant_id)s, 'usage', -%(drawn)s, %(month)s, %(note)s
        WHERE %(drawn)s > 0 AND NOT EXISTS (SELECT 1 FROM closed)
        RETURNING credits
    ),
    charged AS (
        INSERT INTO usage_charge (tenant_id, kind, month, quantity, unit_price_minor, amount_minor)
        SELECT %(tenant_id)s, 'message_overage', %(month)s, %(charged)s, %(rate)s, %(charged)s * %(rate)s
        WHERE %(charged)s > 0 AND NOT EXISTS (SELECT 1 FROM closed)
        RETURNING amount_minor
    )
    SELECT (SELECT COUNT(*) FROM drawn) AS drawn_rows, (SELECT COUNT(*) FROM charged) AS charged_rows
"""

_ACTIVE_SQL = """
    SELECT ts.tenant_id::text AS tenant_id, COALESCE(t.subscription_tier, 'starter') AS tier
    FROM tenant_subscription ts JOIN tenant t ON t.id = ts.tenant_id
    WHERE ts.status = 'active' AND t.status <> 'offboarded'
"""


def close_month(today: date | None = None, *, tenant_ids: list[str] | None = None) -> dict[str, int]:
    """Close last month's message usage for every active subscription (from the 2nd of this month).

    Returns:
        ``{"overage_months_closed", "overage_charged_messages"}``.
    """
    from services.metering import repository as metering_repo
    from shared.tier_limits import get_effective_limits

    today = today or datetime.now(UTC).date()
    if today.day < 2:
        return {"overage_months_closed": 0, "overage_charged_messages": 0}
    month = previous_month(today)
    start, end = _month_bounds(month)
    sql = _ACTIVE_SQL + (" AND ts.tenant_id = ANY(%(tenant_ids)s::uuid[])" if tenant_ids is not None else "")
    closed = charged_messages = 0
    for sub in execute_with_tenant(PLATFORM_TENANT_ID, sql, {"tenant_ids": tenant_ids}):
        tenant_id, tier = sub["tenant_id"], str(sub["tier"])
        try:
            used = metering_repo.count_messages_this_month(tenant_id, start, end)
            quota = int(get_effective_limits(tier, tenant_id).get("messages_per_month", 999999))
            drawn, charged = split_overage(used - quota, credit_balance(tenant_id))
            if not drawn and not charged:
                continue
            row = execute_write_with_tenant(
                PLATFORM_TENANT_ID,
                _CLOSE_SQL,
                {
                    "tenant_id": tenant_id,
                    "month": start,
                    "drawn": drawn,
                    "charged": charged,
                    "rate": overage_rate_minor(tier),
                    "note": f"{used} messages in {start:%b %Y}, quota {quota}",
                },
            )
        except Exception as exc:
            logger.warning("Closing %s message usage failed for tenant %s: %s", start, tenant_id, type(exc).__name__)
            continue
        if row and (row["drawn_rows"] or row["charged_rows"]):
            closed += 1
            charged_messages += charged if row["charged_rows"] else 0
    return {"overage_months_closed": closed, "overage_charged_messages": charged_messages}


# One charge per tenant for the month's billed-to-tenant fees, in one statement; the unique (tenant, kind, month) key
# makes a second run a no-op.
_CLOSE_DVA_FEES_SQL = """
    INSERT INTO usage_charge (tenant_id, kind, month, quantity, unit_price_minor, amount_minor)
    SELECT l.tenant_id, 'dva_fee', %(month)s, COUNT(*), 0, SUM(ROUND(l.expected_fee_ngn * 100))::bigint
    FROM platform_fee_ledger l
    JOIN tenant t ON t.id = l.tenant_id
    WHERE l.status = 'billed_to_tenant' AND l.expected_fee_ngn > 0 AND t.status <> 'offboarded'
      AND l.created_at >= %(start)s AND l.created_at < %(next_start)s
    GROUP BY l.tenant_id
    ON CONFLICT (tenant_id, kind, month) DO NOTHING
    RETURNING tenant_id
"""


def close_dva_fees(today: date | None = None) -> int:
    """Turn last month's billed-to-tenant DVA fees into one ``dva_fee`` usage charge per tenant (from the 2nd).

    Returns:
        How many tenants were charged by this run.
    """
    today = today or datetime.now(UTC).date()
    if today.day < 2:
        return 0
    month = previous_month(today)
    next_start = (month + timedelta(days=32)).replace(day=1)
    rows = execute_write_with_tenant_many(
        PLATFORM_TENANT_ID,
        _CLOSE_DVA_FEES_SQL,
        {
            "month": month,
            "start": datetime(month.year, month.month, 1, tzinfo=UTC),
            "next_start": datetime(next_start.year, next_start.month, 1, tzinfo=UTC),
        },
    )
    return len(rows)


def pending_charges(tenant_id: str) -> list[dict[str, Any]]:
    """The tenant's usage charges not yet on an invoice, oldest first."""
    return execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT id::text AS id, kind, month, quantity, unit_price_minor, amount_minor
        FROM usage_charge WHERE tenant_id = %s AND subscription_invoice_id IS NULL ORDER BY month
        """,
        (tenant_id,),
    )


def charge_line(charge: dict[str, Any]) -> dict[str, Any]:
    """An invoice line item for a usage charge."""
    if charge["kind"] == "dva_fee":
        transfers = int(charge["quantity"])
        description = (
            f"Verification fees on {transfers:,} bank transfer{'s' if transfers != 1 else ''} received without a quote "
            f"in {charge['month']:%b %Y}"
        )
    else:
        rate = Decimal(int(charge["unit_price_minor"])) / 100
        description = f"Messages over the quota in {charge['month']:%b %Y}: {charge['quantity']:,} at ₦{rate:,.2f}"
    return {
        "kind": charge["kind"],
        "description": description,
        "quantity": int(charge["quantity"]),
        "amount_minor": int(charge["amount_minor"]),
        "usage_charge_id": charge["id"],
    }


# An invoice and the charges it bills, in one statement: a charge is never on two invoices, nor left off the one
# that counted it.
ISSUE_WITH_CHARGES_SQL = """
    WITH inv AS (
        INSERT INTO subscription_invoice
            (tenant_id, number, period_start, period_end, amount_minor, currency, issued_at, due_at, source,
             plan_version_id, line_items)
        SELECT %(tenant_id)s,
               'SX-' || to_char(%(issued_at)s::date, 'YYYY') || '-'
                   || lpad(nextval('subscription_invoice_number_seq')::text, 5, '0'),
               %(period_start)s, %(period_end)s, %(amount_minor)s, 'NGN', %(issued_at)s, %(due_at)s, %(source)s,
               %(plan_version_id)s, %(line_items)s::jsonb
        WHERE %(guard)s
        ON CONFLICT DO NOTHING
        RETURNING id, number
    ),
    attached AS (
        UPDATE usage_charge SET subscription_invoice_id = (SELECT id FROM inv)
        WHERE id = ANY(%(charge_ids)s::uuid[]) AND subscription_invoice_id IS NULL AND EXISTS (SELECT 1 FROM inv)
        RETURNING id
    )
    SELECT inv.id::text AS id, inv.number, (SELECT COUNT(*) FROM attached) AS attached FROM inv
"""


def issue_usage_invoices(today: date | None = None, *, tenant_ids: list[str] | None = None) -> int:
    """Give each active subscription not billed monthly its own invoice for its pending usage charges."""
    today = today or datetime.now(UTC).date()
    sql = """
        SELECT ts.tenant_id::text AS tenant_id
        FROM tenant_subscription ts JOIN plan_version pv ON pv.id = ts.plan_version_id
        WHERE ts.status = 'active' AND pv.billing_cycle <> 'monthly'
          AND EXISTS (SELECT 1 FROM usage_charge u WHERE u.tenant_id = ts.tenant_id AND u.subscription_invoice_id IS NULL)
    """ + (" AND ts.tenant_id = ANY(%(tenant_ids)s::uuid[])" if tenant_ids is not None else "")
    issued = 0
    for sub in execute_with_tenant(PLATFORM_TENANT_ID, sql, {"tenant_ids": tenant_ids}):
        charges = pending_charges(sub["tenant_id"])
        if not charges:
            continue
        row = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            ISSUE_WITH_CHARGES_SQL,
            {
                "tenant_id": sub["tenant_id"],
                "issued_at": today,
                "period_start": charges[0]["month"],
                "period_end": _month_bounds(charges[-1]["month"])[1],
                "amount_minor": sum(int(c["amount_minor"]) for c in charges),
                "due_at": today + timedelta(days=_INVOICE_DUE_DAYS),
                "source": "usage",
                "plan_version_id": None,
                "line_items": json.dumps([charge_line(c) for c in charges], default=str),
                "guard": True,
                "charge_ids": [c["id"] for c in charges],
            },
        )
        if row:
            issued += 1
            _audit(sub["tenant_id"], {"invoice": row["number"], "source": "usage", "charges": int(row["attached"])})
    return issued


# ---------------------------------------------------------------------------
# Credit packs
# ---------------------------------------------------------------------------


def buy_credit_packs(tenant_id: str, packs: int, *, tier: str) -> dict[str, Any]:
    """Raise a ``purchase`` invoice for ``packs`` credit packs at the tier rate; pay it like any other invoice.

    Raises:
        BusinessRuleViolationError: ``packs`` out of range (``CREDIT_PACKS_OUT_OF_RANGE``).
    """
    if not 1 <= packs <= MAX_PACKS_PER_PURCHASE:
        raise BusinessRuleViolationError(
            f"Buy between 1 and {MAX_PACKS_PER_PURCHASE} packs at a time.", rule_id="CREDIT_PACKS_OUT_OF_RANGE"
        )
    today = datetime.now(UTC).date()
    quantity = packs * CREDIT_PACK_SIZE
    rate = overage_rate_minor(tier)
    amount = quantity * rate
    line = {
        "kind": "message_credits",
        "description": f"{quantity:,} message credits ({packs} × {CREDIT_PACK_SIZE:,}) at ₦{Decimal(rate) / 100:,.2f}",
        "quantity": quantity,
        "amount_minor": amount,
    }
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        ISSUE_WITH_CHARGES_SQL,
        {
            "tenant_id": tenant_id,
            "issued_at": today,
            "period_start": today,
            "period_end": today,
            "amount_minor": amount,
            "due_at": today + timedelta(days=_INVOICE_DUE_DAYS),
            "source": "purchase",
            "plan_version_id": None,
            "line_items": json.dumps([line]),
            "guard": True,
            "charge_ids": [],
        },
    )
    if not row:
        raise RuntimeError("credit pack invoice insert returned no row")
    _audit(tenant_id, {"invoice": row["number"], "source": "purchase", "credits": quantity, "amount_minor": amount})
    return {"invoice_id": row["id"], "number": row["number"], "amount_minor": amount, "currency": "NGN", "credits": quantity}


def grant_purchased_credits(invoice_id: str) -> int:
    """Credit a paid ``purchase`` invoice's messages to its tenant, once; return the credits granted (0 if none)."""
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT tenant_id::text AS tenant_id, source, status, line_items FROM subscription_invoice WHERE id = %s",
        (invoice_id,),
    )
    if not rows or rows[0]["source"] != "purchase" or rows[0]["status"] != "paid":
        return 0
    credits = sum(
        int(item.get("quantity") or 0)
        for item in rows[0]["line_items"] or []
        if isinstance(item, dict) and item.get("kind") == "message_credits"
    )
    if credits <= 0:
        return 0
    granted = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        INSERT INTO message_credit_ledger (tenant_id, entry, credits, subscription_invoice_id, note)
        VALUES (%s, 'purchase', %s, %s, 'Credit pack paid')
        ON CONFLICT (subscription_invoice_id) WHERE entry = 'purchase' DO NOTHING
        RETURNING credits
        """,
        (rows[0]["tenant_id"], credits, invoice_id),
    )
    return int(granted["credits"]) if granted else 0


def summary(tenant_id: str, tier: str) -> dict[str, Any]:
    """What the Plan page shows: the balance, the pack offer, the overage rate and overage not yet invoiced."""
    pending = execute_with_tenant(
        tenant_id,
        "SELECT COALESCE(SUM(amount_minor), 0) AS amount FROM usage_charge "
        "WHERE tenant_id = %s AND subscription_invoice_id IS NULL AND kind = 'message_overage'",
        (tenant_id,),
    )
    pending_dva = execute_with_tenant(
        tenant_id,
        "SELECT COALESCE(SUM(amount_minor), 0) AS amount FROM usage_charge "
        "WHERE tenant_id = %s AND subscription_invoice_id IS NULL AND kind = 'dva_fee'",
        (tenant_id,),
    )
    rate = overage_rate_minor(tier)
    return {
        "balance": credit_balance(tenant_id, scope=tenant_id),
        "pack_size": CREDIT_PACK_SIZE,
        "pack_price_minor": CREDIT_PACK_SIZE * rate,
        "overage_rate_minor": rate,
        "pending_overage_minor": int(pending[0]["amount"]) if pending else 0,
        "pending_dva_fees_minor": int(pending_dva[0]["amount"]) if pending_dva else 0,
        "currency": "NGN",
    }


def _audit(tenant_id: str, details: dict[str, Any]) -> None:
    try:
        insert_platform_audit(
            action=PlatformAuditAction.SUBSCRIPTION_INVOICE_ISSUED, actor_id=None, target_tenant_id=tenant_id, details=details
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for a usage invoice: %s", type(exc).__name__)
