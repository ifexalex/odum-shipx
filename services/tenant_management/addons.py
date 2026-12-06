"""Paid add-ons: extra containers this month, extra seats each month (migration 101; cost and monetization analysis).

* **Offers** (``PRICES_MINOR``): extra containers at ₦18,000 (Starter) or ₦14,000 (Business) each, for the current
  calendar month; extra seats at ₦10,000 each a month on Business, at most ``MAX_EXTRA_SEATS`` in all (the bridge to
  Enterprise). Enterprise terms are agreed and set as a limit override by a platform admin, so nothing is offered
  self-serve there.
* **Buying** (``buy``): one statement raises a ``purchase`` invoice and a ``pending_payment`` add-on tied to it. It is
  paid like any other invoice. ``fulfil`` (from the payment paths, once) makes it ``active`` from that day: containers
  until the month's end, seats until cancelled. A voided invoice voids its pending add-on.
* **Limits**: an active add-on adds its quantity to its dimension on top of the plan limit or override
  (``shared.tier_limits``: ``users`` for seats, ``containers_per_month`` for containers).
* **Renewal**: active seats bought before a billing period are a line item on that period's invoice
  (``renewal_lines``). ``cancel`` ends seats at the end of the current billing period; no refund. ``end_lapsed`` marks
  add-ons past their end as ``ended``.
"""

import json
import logging
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from shared.db import execute_with_tenant, execute_write_with_tenant, execute_write_with_tenant_many
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.tenant_context import PLATFORM_TENANT_ID

logger = logging.getLogger(__name__)

PRICES_MINOR: dict[str, dict[str, int]] = {
    "extra_containers": {"starter": 1_800_000, "business": 1_400_000},
    "extra_seats": {"business": 1_000_000},
}
RECURRING = {"extra_containers": False, "extra_seats": True}
DIMENSION = {"extra_containers": "containers_per_month", "extra_seats": "users"}
MAX_EXTRA_SEATS = 5
MAX_EXTRA_CONTAINERS = 50
_LABEL = {"extra_containers": "extra containers this month", "extra_seats": "extra staff seats a month"}
_DUE_DAYS = 7


def offers(tier: str) -> list[dict[str, Any]]:
    """The add-ons a tier can buy, with unit price, whether they renew, and the most that can be bought at once."""
    return [
        {
            "kind": kind,
            "unit_price_minor": prices[tier],
            "recurring": RECURRING[kind],
            "dimension": DIMENSION[kind],
            "max_quantity": MAX_EXTRA_SEATS if kind == "extra_seats" else MAX_EXTRA_CONTAINERS,
            "currency": "NGN",
        }
        for kind, prices in PRICES_MINOR.items()
        if tier in prices
    ]


def _month_end(day: date) -> date:
    return day.replace(day=monthrange(day.year, day.month)[1])


def _naira(minor: int) -> str:
    return f"₦{Decimal(minor) / 100:,.2f}"


_BUY_SQL = """
    WITH inv AS (
        INSERT INTO subscription_invoice
            (tenant_id, number, period_start, period_end, amount_minor, currency, issued_at, due_at, source, line_items)
        VALUES (%(tenant_id)s,
                'SX-' || to_char(%(today)s::date, 'YYYY') || '-'
                    || lpad(nextval('subscription_invoice_number_seq')::text, 5, '0'),
                %(today)s, %(period_end)s, %(amount)s, 'NGN', %(today)s, %(due_at)s, 'purchase', %(line_items)s::jsonb)
        RETURNING id, number
    ),
    addon AS (
        INSERT INTO tenant_addon (tenant_id, kind, quantity, unit_price_minor, recurring, subscription_invoice_id)
        SELECT %(tenant_id)s, %(kind)s, %(quantity)s, %(unit_price)s, %(recurring)s, inv.id FROM inv
        RETURNING id
    )
    SELECT inv.id::text AS invoice_id, inv.number, (SELECT id::text FROM addon) AS addon_id FROM inv
"""


def buy(tenant_id: str, kind: str, quantity: int, *, tier: str) -> dict[str, Any]:
    """Raise the purchase invoice for an add-on; it starts when the invoice is paid.

    Raises:
        BusinessRuleViolationError: Not offered on this plan (``ADDON_NOT_OFFERED``) or over the most allowed
            (``ADDON_LIMIT_REACHED``).
    """
    price = PRICES_MINOR.get(kind, {}).get(tier)
    if price is None:
        raise BusinessRuleViolationError(
            "This add-on is not available on your plan. Ask ShipX about your options.", rule_id="ADDON_NOT_OFFERED"
        )
    limit = MAX_EXTRA_SEATS if kind == "extra_seats" else MAX_EXTRA_CONTAINERS
    held = _held(tenant_id, kind) if kind == "extra_seats" else 0
    if quantity < 1 or held + quantity > limit:
        raise BusinessRuleViolationError(
            f"You can have at most {limit} {_LABEL[kind]}; you have {held}.", rule_id="ADDON_LIMIT_REACHED"
        )
    today = datetime.now(UTC).date()
    amount = quantity * price
    line = {
        "kind": kind,
        "description": f"{quantity} {_LABEL[kind]} at {_naira(price)}",
        "quantity": quantity,
        "amount_minor": amount,
    }
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        _BUY_SQL,
        {
            "tenant_id": tenant_id,
            "today": today,
            "period_end": _month_end(today),
            "amount": amount,
            "due_at": today + timedelta(days=_DUE_DAYS),
            "line_items": json.dumps([line]),
            "kind": kind,
            "quantity": quantity,
            "unit_price": price,
            "recurring": RECURRING[kind],
        },
    )
    if not row:
        raise RuntimeError("add-on purchase insert returned no row")
    _audit(
        tenant_id, {"invoice": row["number"], "source": "purchase", "addon": kind, "quantity": quantity, "amount_minor": amount}
    )
    return {
        "invoice_id": row["invoice_id"],
        "number": row["number"],
        "addon_id": row["addon_id"],
        "amount_minor": amount,
        "currency": "NGN",
    }


def _held(tenant_id: str, kind: str) -> int:
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT COALESCE(SUM(quantity), 0) AS held FROM tenant_addon
        WHERE tenant_id = %s AND kind = %s AND status IN ('pending_payment', 'active')
          AND (ends_on IS NULL OR ends_on >= CURRENT_DATE)
        """,
        (tenant_id, kind),
    )
    return int(rows[0]["held"]) if rows else 0


def fulfil(invoice_id: str) -> int:
    """Start the add-on a paid purchase invoice bought, once; return how many started (0 or 1)."""
    today = datetime.now(UTC).date()
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_addon
        SET status = 'active', starts_on = %(today)s, updated_at = NOW(),
            ends_on = CASE WHEN recurring THEN NULL ELSE %(month_end)s::date END
        WHERE subscription_invoice_id = %(invoice_id)s AND status = 'pending_payment'
          AND EXISTS (SELECT 1 FROM subscription_invoice i WHERE i.id = %(invoice_id)s AND i.status = 'paid')
        RETURNING id
        """,
        {"invoice_id": invoice_id, "today": today, "month_end": _month_end(today)},
    )
    return 1 if row else 0


def void_pending(invoice_id: str) -> None:
    """A voided purchase invoice voids the add-on still waiting for it."""
    execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        "UPDATE tenant_addon SET status = 'void', updated_at = NOW() "
        "WHERE subscription_invoice_id = %s AND status = 'pending_payment' RETURNING id",
        (invoice_id,),
    )


def renewal_lines(tenant_id: str, period_start: date) -> list[dict[str, Any]]:
    """Invoice lines for recurring add-ons bought before ``period_start`` and still running at it."""
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT kind, SUM(quantity) AS quantity, unit_price_minor FROM tenant_addon
        WHERE tenant_id = %s AND status = 'active' AND recurring AND starts_on < %s AND (ends_on IS NULL OR ends_on >= %s)
        GROUP BY kind, unit_price_minor ORDER BY kind
        """,
        (tenant_id, period_start, period_start),
    )
    return [
        {
            "kind": r["kind"],
            "description": f"{int(r['quantity'])} {_LABEL[r['kind']]} at {_naira(int(r['unit_price_minor']))}",
            "quantity": int(r["quantity"]),
            "amount_minor": int(r["quantity"]) * int(r["unit_price_minor"]),
        }
        for r in rows
    ]


def cancel(tenant_id: str, addon_id: str) -> dict[str, Any]:
    """End recurring seats at the end of the current billing period (no refund).

    Raises:
        ResourceNotFoundError: Not this tenant's active recurring add-on.
    """
    from .invoicing import current_period

    sub = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT COALESCE(ts.converted_at, ts.started_at)::date AS anchor, pv.billing_cycle
        FROM tenant_subscription ts JOIN plan_version pv ON pv.id = ts.plan_version_id WHERE ts.tenant_id = %s
        """,
        (tenant_id,),
    )
    today = datetime.now(UTC).date()
    ends_on = current_period(sub[0]["anchor"], str(sub[0]["billing_cycle"]), today)[1] if sub else _month_end(today)
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_addon SET ends_on = %(ends_on)s, updated_at = NOW()
        WHERE id = %(id)s AND tenant_id = %(tenant_id)s AND status = 'active' AND recurring AND ends_on IS NULL
        RETURNING id::text AS id, kind, quantity, ends_on
        """,
        {"id": addon_id, "tenant_id": tenant_id, "ends_on": ends_on},
    )
    if not row:
        raise ResourceNotFoundError("addon", addon_id)
    _audit(
        tenant_id,
        {"addon": row["kind"], "quantity": row["quantity"], "ends_on": ends_on.isoformat()},
        action=PlatformAuditAction.TENANT_ADDON_CANCELLED,
    )
    return {**row, "ends_on": ends_on.isoformat()}


def end_lapsed(today: date | None = None) -> int:
    """Mark add-ons past their end as ``ended``; return how many."""
    today = today or datetime.now(UTC).date()
    rows = execute_write_with_tenant_many(
        PLATFORM_TENANT_ID,
        "UPDATE tenant_addon SET status = 'ended', updated_at = NOW() WHERE status = 'active' AND ends_on < %s RETURNING id",
        (today,),
    )
    return len(rows)


def summary(tenant_id: str, tier: str) -> dict[str, Any]:
    """What the Plan page shows: the offers for the tier and the tenant's add-ons that are pending or running."""
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT id::text AS id, kind, quantity, unit_price_minor, recurring, status, starts_on, ends_on
        FROM tenant_addon WHERE tenant_id = %s AND status IN ('pending_payment', 'active')
          AND (ends_on IS NULL OR ends_on >= CURRENT_DATE)
        ORDER BY created_at
        """,
        (tenant_id,),
    )
    held = [
        {
            **r,
            "starts_on": r["starts_on"].isoformat() if r["starts_on"] else None,
            "ends_on": r["ends_on"].isoformat() if r["ends_on"] else None,
        }
        for r in rows
    ]
    return {"offers": offers(tier), "held": held}


def _audit(
    tenant_id: str, details: dict[str, Any], *, action: PlatformAuditAction = PlatformAuditAction.SUBSCRIPTION_INVOICE_ISSUED
) -> None:
    try:
        insert_platform_audit(action=action, actor_id=None, target_tenant_id=tenant_id, details=details)
    except Exception as exc:
        logger.warning("Platform audit insert failed for an add-on: %s", type(exc).__name__)
