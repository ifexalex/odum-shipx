"""Tenant subscriptions, subscription invoices and revenue (platform audit Phase 4a, C-13, PA-15; decisions D1, D10).

* **Subscription**: each tenant has one (``tenant_subscription``): the plan version it is on and its status:
  ``trialing`` until ``trial_ends_at`` (Phase 4b; ``trials.py``), ``active`` (paid), ``expired`` (a trial that ended or
  was cancelled without converting) or ``cancelled``. It follows the tenant: created with it (as a trial when asked),
  moved to the tier's active version when its plan changes, cancelled when it is offboarded and reactivated with it. The
  hourly usage job adds any that are missing (tenants made by scripts).
* **Invoices** are issued automatically each period in naira and paid through ODUM's Paystack (``invoicing.py``,
  migration 099; this superseded decision D1 on 2026-12-06), or ~~raised outside ShipX and recorded here (D1)~~ recorded
  here by an admin when paid outside Paystack: number, period, amount in the currency actually billed,
  due date; then marked paid (with the date and a reference) or voided. Overdue means issued and past its due date. The
  tenant sees its own on its Plan page. Overdue invoices are chased by ``dunning.py`` (Phase 4b); paying or voiding the
  last one stops the chase.
* **Revenue** (``revenue_summary``): MRR is the monthly-equivalent list price of every active subscription (an annual
  price counts a twelfth), per currency; ARR is twelve times MRR. Trials pay nothing and count in neither. Churn
  over the last 30 days is the subscriptions
  cancelled in the window over those active at its start (active now plus cancelled in the window), with the MRR they
  took. Counts and amounts only.

Writes need ``plans``; the finance role reads.
"""

import logging
from calendar import monthrange
from datetime import UTC, date, datetime, timedelta
from typing import Any

from shared.db import execute_with_tenant, execute_write_with_tenant, execute_write_with_tenant_many
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError, ValidationError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext

logger = logging.getLogger(__name__)

CHURN_DAYS = 30


# ---------------------------------------------------------------------------
# Keeping each tenant's subscription in step
# ---------------------------------------------------------------------------


def ensure_subscription(tenant_id: str, tier: str, trial_days: int | None = None) -> None:
    """Give a tenant a subscription on the tier's active version if it has none (a new tenant).

    Args:
        tenant_id: The tenant.
        tier: Its plan.
        trial_days: Start it as a trial ending this many days from now (Phase 4b); None for a paid subscription.
    """
    execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        INSERT INTO tenant_subscription (tenant_id, plan_version_id, status, trial_ends_at)
        SELECT %(tenant_id)s, id,
               CASE WHEN %(trial_days)s::int IS NULL THEN 'active' ELSE 'trialing' END,
               CASE WHEN %(trial_days)s::int IS NULL THEN NULL ELSE NOW() + make_interval(days => %(trial_days)s::int) END
        FROM plan_version WHERE tier = %(tier)s AND status = 'active'
        ON CONFLICT (tenant_id) DO NOTHING
        RETURNING tenant_id
        """,
        {"tenant_id": tenant_id, "tier": tier, "trial_days": trial_days},
    )


def change_tier(tenant_id: str, tier: str) -> None:
    """Move a tenant's subscription to the active version of ``tier`` (its plan was changed)."""
    moved = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_subscription SET updated_at = NOW(),
               plan_version_id = (SELECT id FROM plan_version WHERE tier = %(tier)s AND status = 'active')
        WHERE tenant_id = %(tenant_id)s
        RETURNING tenant_id
        """,
        {"tenant_id": tenant_id, "tier": tier},
    )
    if not moved:
        ensure_subscription(tenant_id, tier)


def cancel(tenant_id: str, reason: str) -> None:
    """Cancel a tenant's subscription (offboarding). A trial ends as ``expired``: it never paid, so it is not churn."""
    execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_subscription
        SET status = CASE WHEN status = 'trialing' THEN 'expired' ELSE 'cancelled' END,
            cancelled_at = NOW(), cancel_reason = %(reason)s, updated_at = NOW()
        WHERE tenant_id = %(tenant_id)s AND status IN ('active', 'trialing')
        RETURNING tenant_id
        """,
        {"tenant_id": tenant_id, "reason": reason[:200]},
    )


def reactivate(tenant_id: str, tier: str) -> None:
    """Restart a cancelled or expired subscription, paid, on the tier's active version (the tenant was reactivated)."""
    restarted = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_subscription SET status = 'active', cancelled_at = NULL, cancel_reason = NULL, started_at = NOW(),
               updated_at = NOW(),
               plan_version_id = (SELECT id FROM plan_version WHERE tier = %(tier)s AND status = 'active')
        WHERE tenant_id = %(tenant_id)s AND status IN ('cancelled', 'expired')
        RETURNING tenant_id
        """,
        {"tenant_id": tenant_id, "tier": tier},
    )
    if not restarted:
        ensure_subscription(tenant_id, tier)


def ensure_all() -> int:
    """Hourly: add the missing subscription of every tenant that has none; return how many were added."""
    added = execute_write_with_tenant_many(
        PLATFORM_TENANT_ID,
        """
        INSERT INTO tenant_subscription (tenant_id, plan_version_id, status, started_at, cancelled_at, cancel_reason)
        SELECT t.id, pv.id,
               CASE WHEN t.status = 'offboarded' THEN 'cancelled' ELSE 'active' END,
               t.created_at,
               CASE WHEN t.status = 'offboarded' THEN COALESCE(t.offboarded_at, NOW()) END,
               CASE WHEN t.status = 'offboarded' THEN 'offboarded' END
        FROM tenant t
        JOIN plan_version pv ON pv.tier = COALESCE(t.subscription_tier, 'starter') AND pv.status = 'active'
        WHERE NOT EXISTS (SELECT 1 FROM tenant_subscription ts WHERE ts.tenant_id = t.id)
        RETURNING tenant_id
        """,
        {},
    )
    return len(added)


def safely(step: str, run: Any, *args: Any) -> None:
    """Run a subscription step after a tenant change; a failure is logged, never undoes the change (the hourly sweep
    and the next change repair it)."""
    try:
        run(*args)
    except Exception as exc:
        logger.warning("Subscription %s failed: %s", step, type(exc).__name__)


# ---------------------------------------------------------------------------
# Reading a subscription
# ---------------------------------------------------------------------------

_SUBSCRIPTION_SQL = """
    SELECT ts.tenant_id, ts.status, ts.started_at, ts.cancelled_at, ts.cancel_reason, ts.trial_ends_at,
           ts.trial_reminders_sent, ts.converted_at,
           pv.id AS plan_version_id, pv.tier, pv.version, pv.name AS plan_name, pv.price_minor, pv.price_ngn_minor,
           pv.currency,
           pv.billing_cycle, pv.limits, pv.features, pv.status AS version_status,
           (SELECT version FROM plan_version a WHERE a.tier = pv.tier AND a.status = 'active') AS current_version
    FROM tenant_subscription ts JOIN plan_version pv ON pv.id = ts.plan_version_id
    WHERE ts.tenant_id = %(tenant_id)s
"""


def _next_renewal(started_at: datetime, cycle: str, today: date) -> date:
    """The next anniversary of ``started_at`` after today, monthly or yearly."""
    day = started_at.day
    if cycle == "annual":
        year = today.year if (today.month, today.day) < (started_at.month, day) else today.year + 1
        return date(year, started_at.month, min(day, monthrange(year, started_at.month)[1]))
    year, month = today.year, today.month
    candidate = date(year, month, min(day, monthrange(year, month)[1]))
    if candidate <= today:
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
        candidate = date(year, month, min(day, monthrange(year, month)[1]))
    return candidate


def monthly_minor(price_minor: int, cycle: str) -> int:
    """A price as a monthly amount in minor units (an annual price counts a twelfth, rounded to the minor unit)."""
    return round(price_minor / 12) if cycle == "annual" else int(price_minor)


def get_subscription(tenant_id: str) -> dict[str, Any] | None:
    """The tenant's subscription with its plan version, renewal date and monthly amount; None if it has none."""
    rows = execute_with_tenant(PLATFORM_TENANT_ID, _SUBSCRIPTION_SQL, {"tenant_id": tenant_id})
    if not rows:
        return None
    row = rows[0]
    active = row["status"] == "active"
    return {
        **{k: v for k, v in row.items() if k not in ("tenant_id", "plan_version_id")},
        "tenant_id": str(row["tenant_id"]),
        "plan_version_id": str(row["plan_version_id"]),
        "currency": str(row["currency"]).strip(),
        "on_current_version": row["version"] == row["current_version"],
        "renews_on": _next_renewal(row["started_at"], row["billing_cycle"], datetime.now(UTC).date()).isoformat()
        if active
        else None,
        "monthly_amount_minor": monthly_minor(int(row["price_minor"]), row["billing_cycle"]) if active else 0,
    }


# ---------------------------------------------------------------------------
# Invoices
# ---------------------------------------------------------------------------

_INVOICE_COLUMNS = """
    i.id, i.tenant_id, i.number, i.period_start, i.period_end, i.amount_minor, i.currency, i.status, i.issued_at,
    i.due_at, i.paid_at, i.payment_reference, i.notes, i.created_at, i.dunning_stage, i.dunning_last_at,
    i.dunning_approval_id, i.source, i.plan_version_id, i.line_items
"""


def _invoice_view(row: dict[str, Any], today: date) -> dict[str, Any]:
    state = row["status"]
    overdue = state == "issued" and row["due_at"] < today
    return {
        **row,
        "id": str(row["id"]),
        "tenant_id": str(row["tenant_id"]),
        "currency": str(row["currency"]).strip(),
        "state": "overdue" if overdue else state,
        "days_overdue": (today - row["due_at"]).days if overdue else 0,
        "dunning_approval_id": str(row["dunning_approval_id"]) if row.get("dunning_approval_id") else None,
        "plan_version_id": str(row["plan_version_id"]) if row.get("plan_version_id") else None,
        # Online payment is offered for an open naira invoice (invoicing.start_payment, migration 099).
        "payable_online": state == "issued" and str(row["currency"]).strip() == "NGN",
    }


def list_invoices(tenant_id: str, *, scope: str = PLATFORM_TENANT_ID) -> list[dict[str, Any]]:
    """A tenant's subscription invoices, newest first. ``scope`` is the tenant itself for its own Plan page."""
    today = datetime.now(UTC).date()
    rows = execute_with_tenant(
        scope,
        f"SELECT {_INVOICE_COLUMNS} FROM subscription_invoice i WHERE i.tenant_id = %(tenant_id)s "
        "ORDER BY i.issued_at DESC, i.number DESC",
        {"tenant_id": tenant_id},
    )
    return [_invoice_view(r, today) for r in rows]


def _get_invoice(tenant_id: str, invoice_id: str) -> dict[str, Any]:
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"SELECT {_INVOICE_COLUMNS} FROM subscription_invoice i WHERE i.id = %(id)s AND i.tenant_id = %(tenant_id)s",
        {"id": invoice_id, "tenant_id": tenant_id},
    )
    if not rows:
        raise ResourceNotFoundError("invoice", invoice_id)
    return _invoice_view(rows[0], datetime.now(UTC).date())


def record_invoice(ctx: TenantContext, tenant_id: str, body: Any, *, ip_address: str | None = None) -> dict[str, Any]:
    """Record an invoice raised outside ShipX. ``body`` is a ``RecordSubscriptionInvoiceRequest``.

    Raises:
        ResourceNotFoundError: No such tenant.
        ValidationError: The period or due date is out of order.
    """
    from .tenants import get_tenant

    get_tenant(tenant_id)
    issued = body.issued_at or datetime.now(UTC).date()
    if body.period_end < body.period_start:
        raise ValidationError("The period ends before it starts", field_errors={"period_end": "On or after the start"})
    if body.due_at < issued:
        raise ValidationError("The due date is before the issue date", field_errors={"due_at": "On or after the issue date"})
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        INSERT INTO subscription_invoice
            (tenant_id, number, period_start, period_end, amount_minor, currency, issued_at, due_at, notes, created_by)
        VALUES (%(tenant_id)s,
                'SX-' || to_char(%(issued_at)s::date, 'YYYY') || '-'
                    || lpad(nextval('subscription_invoice_number_seq')::text, 5, '0'),
                %(period_start)s, %(period_end)s, %(amount_minor)s, %(currency)s, %(issued_at)s, %(due_at)s, %(notes)s,
                %(created_by)s)
        RETURNING id
        """,
        {
            "tenant_id": tenant_id,
            "period_start": body.period_start,
            "period_end": body.period_end,
            "amount_minor": body.amount_minor,
            "currency": body.currency,
            "issued_at": issued,
            "due_at": body.due_at,
            "notes": body.notes,
            "created_by": ctx.platform_user_id,
        },
    )
    if not row:
        raise RuntimeError("subscription_invoice insert returned no row")
    invoice = _get_invoice(tenant_id, str(row["id"]))
    _audit(PlatformAuditAction.SUBSCRIPTION_INVOICE_RECORDED, ctx.user_id, invoice, ip_address)
    return invoice


def mark_paid(ctx: TenantContext, tenant_id: str, invoice_id: str, body: Any, *, ip_address: str | None = None) -> dict[str, Any]:
    """Mark an issued invoice paid, with the date and optional reference. ``body`` is a ``MarkInvoicePaidRequest``.

    Raises:
        BusinessRuleViolationError: It is not issued (``INVOICE_NOT_OPEN``).
    """
    paid_at = body.paid_at or datetime.now(UTC).date()
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE subscription_invoice SET status = 'paid', paid_at = %(paid_at)s, payment_reference = %(reference)s,
               updated_at = NOW()
        WHERE id = %(id)s AND tenant_id = %(tenant_id)s AND status = 'issued'
        RETURNING id
        """,
        {"id": invoice_id, "tenant_id": tenant_id, "paid_at": paid_at, "reference": body.payment_reference},
    )
    if not row:
        _get_invoice(tenant_id, invoice_id)
        raise BusinessRuleViolationError("Only an issued invoice can be marked paid", rule_id="INVOICE_NOT_OPEN")
    invoice = _get_invoice(tenant_id, invoice_id)
    _audit(PlatformAuditAction.SUBSCRIPTION_INVOICE_PAID, ctx.user_id, invoice, ip_address)
    # A purchase invoice paid outside Paystack still delivers its credits or add-on (migrations 100, 101).
    from .invoicing import fulfil_purchase_safely

    fulfil_purchase_safely(invoice_id)
    return {**invoice, "dunning": _settle_dunning(ctx, tenant_id, ip_address)}


def void_invoice(ctx: TenantContext, tenant_id: str, invoice_id: str, *, ip_address: str | None = None) -> dict[str, Any]:
    """Void an issued invoice (raised in error).

    Raises:
        BusinessRuleViolationError: It is not issued (``INVOICE_NOT_OPEN``).
    """
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE subscription_invoice SET status = 'void', updated_at = NOW()
        WHERE id = %(id)s AND tenant_id = %(tenant_id)s AND status = 'issued'
        RETURNING id
        """,
        {"id": invoice_id, "tenant_id": tenant_id},
    )
    if not row:
        _get_invoice(tenant_id, invoice_id)
        raise BusinessRuleViolationError("Only an issued invoice can be voided", rule_id="INVOICE_NOT_OPEN")
    invoice = _get_invoice(tenant_id, invoice_id)
    _audit(PlatformAuditAction.SUBSCRIPTION_INVOICE_VOIDED, ctx.user_id, invoice, ip_address)
    try:
        from .addons import void_pending

        void_pending(invoice_id)  # an add-on waiting for this invoice will never start (migration 101)
    except Exception as exc:
        logger.warning("Voiding the pending add-on of invoice %s failed: %s", invoice_id, type(exc).__name__)
    return {**invoice, "dunning": _settle_dunning(ctx, tenant_id, ip_address)}


def _settle_dunning(ctx: TenantContext, tenant_id: str, ip_address: str | None) -> dict[str, Any] | None:
    """Stop chasing a tenant whose last overdue invoice was just paid or voided (``dunning.settle``); None when that
    failed, which never undoes the payment."""
    from .dunning import settle

    try:
        return settle(tenant_id, actor_id=ctx.user_id, platform_user_id=ctx.platform_user_id, ip_address=ip_address)
    except Exception as exc:
        logger.warning("Dunning settle failed for tenant %s: %s", tenant_id, type(exc).__name__)
        return None


def _audit(action: PlatformAuditAction, actor_id: str | None, invoice: dict[str, Any], ip: str | None) -> None:
    try:
        insert_platform_audit(
            action=action,
            actor_id=actor_id,
            target_tenant_id=invoice["tenant_id"],
            details={
                "invoice": invoice["number"],
                "amount_minor": invoice["amount_minor"],
                "currency": invoice["currency"],
                "status": invoice["status"],
            },
            ip_address=ip,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for an invoice: %s", type(exc).__name__)


# ---------------------------------------------------------------------------
# Revenue
# ---------------------------------------------------------------------------

_ACTIVE_SQL = """
    SELECT pv.tier, pv.name, pv.version, pv.price_minor, pv.currency, pv.billing_cycle, COUNT(*) AS subscriptions
    FROM tenant_subscription ts
    JOIN plan_version pv ON pv.id = ts.plan_version_id
    JOIN tenant t ON t.id = ts.tenant_id
    WHERE ts.status = 'active' AND t.status <> 'offboarded'
    GROUP BY pv.tier, pv.name, pv.version, pv.price_minor, pv.currency, pv.billing_cycle
"""

_CHURNED_SQL = """
    SELECT pv.price_minor, pv.currency, pv.billing_cycle, COUNT(*) AS subscriptions
    FROM tenant_subscription ts JOIN plan_version pv ON pv.id = ts.plan_version_id
    WHERE ts.status = 'cancelled' AND ts.cancelled_at >= %(since)s
    GROUP BY pv.price_minor, pv.currency, pv.billing_cycle
"""

_OPEN_INVOICES_SQL = """
    SELECT currency, COUNT(*) AS invoices, SUM(amount_minor) AS amount_minor,
           COUNT(*) FILTER (WHERE due_at < CURRENT_DATE) AS overdue, SUM(amount_minor) FILTER (WHERE due_at < CURRENT_DATE)
               AS overdue_minor
    FROM subscription_invoice WHERE status = 'issued' GROUP BY currency
"""

_RECENT_INVOICES_SQL = f"""
    SELECT {_INVOICE_COLUMNS}, t.company_name
    FROM subscription_invoice i JOIN tenant t ON t.id = i.tenant_id
    ORDER BY i.created_at DESC LIMIT 20
"""


# Every overdue invoice of a tenant still on the platform, oldest due first, with the state of its dunning proposal.
_PAST_DUE_SQL = f"""
    SELECT {_INVOICE_COLUMNS}, t.company_name, t.slug, t.status AS tenant_status, pa.status AS proposal_status
    FROM subscription_invoice i
    JOIN tenant t ON t.id = i.tenant_id
    LEFT JOIN platform_approval pa ON pa.id = i.dunning_approval_id
    WHERE i.status = 'issued' AND i.due_at < %(today)s AND t.status <> 'offboarded'
    ORDER BY i.due_at, i.number
    LIMIT 200
"""

# Trials running now, and those that ended unconverted in the churn window, soonest ending first.
_TRIALS_SQL = """
    SELECT ts.tenant_id, ts.status, ts.trial_ends_at, ts.trial_reminders_sent, t.company_name, t.slug,
           t.status AS tenant_status, pv.tier, pv.name AS plan_name
    FROM tenant_subscription ts
    JOIN tenant t ON t.id = ts.tenant_id
    JOIN plan_version pv ON pv.id = ts.plan_version_id
    WHERE (ts.status = 'trialing' OR (ts.status = 'expired' AND ts.cancelled_at >= %(since)s))
      AND t.status <> 'offboarded'
    ORDER BY ts.status DESC, ts.trial_ends_at
    LIMIT 200
"""


def _add(totals: dict[str, int], currency: str, amount: int) -> None:
    key = currency.strip()
    totals[key] = totals.get(key, 0) + amount


def revenue_summary(now: datetime | None = None) -> dict[str, Any]:
    """MRR, ARR, subscriptions by plan, 30-day churn and open invoices, per currency where amounts are involved."""
    moment = now or datetime.now(UTC)
    since = moment - timedelta(days=CHURN_DAYS)
    active = execute_with_tenant(PLATFORM_TENANT_ID, _ACTIVE_SQL)
    churned = execute_with_tenant(PLATFORM_TENANT_ID, _CHURNED_SQL, {"since": since})
    open_invoices = execute_with_tenant(PLATFORM_TENANT_ID, _OPEN_INVOICES_SQL)
    recent = execute_with_tenant(PLATFORM_TENANT_ID, _RECENT_INVOICES_SQL)
    past_due = execute_with_tenant(PLATFORM_TENANT_ID, _PAST_DUE_SQL, {"today": moment.date()})
    trials = execute_with_tenant(PLATFORM_TENANT_ID, _TRIALS_SQL, {"since": since})

    mrr: dict[str, int] = {}
    by_plan: list[dict[str, Any]] = []
    active_count = 0
    for row in active:
        count = int(row["subscriptions"])
        monthly = monthly_minor(int(row["price_minor"]), row["billing_cycle"]) * count
        _add(mrr, row["currency"], monthly)
        active_count += count
        by_plan.append(
            {
                "tier": row["tier"],
                "name": row["name"],
                "version": row["version"],
                "price_minor": int(row["price_minor"]),
                "currency": str(row["currency"]).strip(),
                "billing_cycle": row["billing_cycle"],
                "subscriptions": count,
                "mrr_minor": monthly,
            }
        )

    churned_mrr: dict[str, int] = {}
    churned_count = 0
    for row in churned:
        count = int(row["subscriptions"])
        churned_count += count
        _add(churned_mrr, row["currency"], monthly_minor(int(row["price_minor"]), row["billing_cycle"]) * count)
    at_start = active_count + churned_count

    today = moment.date()
    return {
        "as_of": moment.isoformat(),
        "mrr_minor": mrr,
        "arr_minor": {currency: amount * 12 for currency, amount in mrr.items()},
        "active_subscriptions": active_count,
        "by_plan": sorted(by_plan, key=lambda p: (p["tier"], -int(p["version"]))),
        "churn": {
            "days": CHURN_DAYS,
            "cancelled": churned_count,
            "rate": round(churned_count / at_start * 100, 2) if at_start else None,
            "mrr_minor": churned_mrr,
        },
        "open_invoices": [
            {
                "currency": str(r["currency"]).strip(),
                "invoices": int(r["invoices"]),
                "amount_minor": int(r["amount_minor"] or 0),
                "overdue": int(r["overdue"] or 0),
                "overdue_minor": int(r["overdue_minor"] or 0),
            }
            for r in open_invoices
        ],
        "recent_invoices": [{**_invoice_view(r, today), "company_name": r["company_name"]} for r in recent],
        "past_due": [
            {
                **_invoice_view(r, today),
                "company_name": r["company_name"],
                "slug": r["slug"],
                "tenant_status": r["tenant_status"],
                "proposal_status": r.get("proposal_status"),
            }
            for r in past_due
        ],
        "trialing": sum(1 for r in trials if r["status"] == "trialing"),
        "trials": [
            {
                "tenant_id": str(r["tenant_id"]),
                "company_name": r["company_name"],
                "slug": r["slug"],
                "tenant_status": r["tenant_status"],
                "tier": r["tier"],
                "plan_name": r["plan_name"],
                "status": r["status"],
                "trial_ends_at": r["trial_ends_at"],
                "reminders_sent": int(r["trial_reminders_sent"]),
            }
            for r in trials
        ],
    }
