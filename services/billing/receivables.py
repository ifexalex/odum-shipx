"""Receivables ageing and debtor ledger (Tenant Admin Phase 2, TC-06).

Computes:
  - Ageing buckets (``0_30``, ``31_60``, ``61_90``, ``90_plus`` days) over every
    open invoice (``status NOT IN ('cancelled', 'waived', 'paid', 'overpaid')``
    with ``balance_ngn > 0.01``), so bucket totals always sum to total open
    receivables. An invoice whose debt an applied carryover moved onto another
    invoice is left out: that debt is aged on the other invoice (CU-03).
  - Per-customer debtor list: total owed, open invoice count, oldest open
    invoice date & age in days, goods out on credit (active/expired credit
    release notes & earliest debt due date), last confirmed payment date, and
    standing against the customer's effective credit limit.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from shared.credit_exposure import debt_moved_sql
from shared.db import execute_with_tenant
from shared.tenant_policies import resolve_policy_for_date


def _iso(val: Any) -> str | None:
    if val is None:
        return None
    return val.isoformat() if hasattr(val, "isoformat") else str(val)


def get_receivables(tenant_id: str, *, as_of_date: date | None = None) -> dict[str, Any]:
    """Return receivables ageing buckets and per-customer debtors for a tenant."""
    today = as_of_date or datetime.now(UTC).date()

    # 1. Open invoices (exact same predicate as billing stats so totals match)
    invoice_rows = execute_with_tenant(
        tenant_id,
        f"""
        SELECT b.id,
               b.customer_id,
               b.invoice_number,
               b.balance_ngn,
               b.total_ngn,
               b.amount_paid_ngn,
               b.status,
               b.created_at,
               c.name AS customer_name,
               c.phone AS customer_phone,
               c.credit_limit_ngn,
               c.credit_terms_days,
               EXISTS (
                   SELECT 1 FROM carryover_ledger co
                   WHERE co.tenant_id = b.tenant_id AND co.source_billing_id = b.id AND co.status = 'outstanding'
               ) AS debt_on_credit
        FROM billing b
        JOIN customer c ON c.id = b.customer_id AND c.tenant_id = b.tenant_id
        WHERE b.tenant_id = %s
          AND b.status NOT IN ('cancelled', 'waived', 'paid', 'overpaid')
          AND b.balance_ngn > 0.01
          AND NOT {debt_moved_sql("b")}
        ORDER BY b.created_at ASC
        """,
        (tenant_id,),
    )

    # 2. Active goods out on credit + earliest debt due date per customer
    credit_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT cl.customer_id,
               COUNT(*) AS credit_count,
               COALESCE(SUM(cl.carryover_amount_ngn), 0) AS credit_amount_ngn,
               MIN(cl.due_date) AS earliest_due_date
        FROM carryover_ledger cl
        WHERE cl.tenant_id = %s
          AND cl.status = 'outstanding'
        GROUP BY cl.customer_id
        """,
        (tenant_id,),
    )
    credit_by_customer = {str(r["customer_id"]): r for r in credit_rows}

    # 3. Last confirmed payment per customer
    payment_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT b.customer_id,
               MAX(pr.created_at) AS last_payment_at
        FROM payment_record pr
        JOIN billing b ON b.id = pr.billing_id AND b.tenant_id = pr.tenant_id
        WHERE pr.tenant_id = %s
        GROUP BY b.customer_id
        """,
        (tenant_id,),
    )
    last_payment_by_customer = {str(r["customer_id"]): r["last_payment_at"] for r in payment_rows}

    defaults = resolve_policy_for_date(tenant_id, "credit_defaults", as_of_date=today)
    default_limit = Decimal(str(defaults.get("default_credit_limit_ngn", 0)))

    buckets: dict[str, dict[str, Any]] = {
        "0_30": {"key": "0_30", "label": "0–30 days", "amount_ngn": Decimal("0"), "invoice_count": 0},
        "31_60": {"key": "31_60", "label": "31–60 days", "amount_ngn": Decimal("0"), "invoice_count": 0},
        "61_90": {"key": "61_90", "label": "61–90 days", "amount_ngn": Decimal("0"), "invoice_count": 0},
        "90_plus": {"key": "90_plus", "label": "Over 90 days", "amount_ngn": Decimal("0"), "invoice_count": 0},
    }

    debtors_map: dict[str, dict[str, Any]] = {}
    total_outstanding = Decimal("0")

    for inv in invoice_rows:
        balance = Decimal(str(inv.get("balance_ngn") or "0"))
        created_raw = inv["created_at"]
        created_date = created_raw.date() if hasattr(created_raw, "date") else date.fromisoformat(str(created_raw)[:10])
        age_days = max((today - created_date).days, 0)

        if age_days <= 30:
            bucket_key = "0_30"
        elif age_days <= 60:
            bucket_key = "31_60"
        elif age_days <= 90:
            bucket_key = "61_90"
        else:
            bucket_key = "90_plus"

        buckets[bucket_key]["amount_ngn"] += balance
        buckets[bucket_key]["invoice_count"] += 1
        total_outstanding += balance

        cid = str(inv["customer_id"])
        entry = debtors_map.get(cid)
        if entry is None:
            raw_limit = inv.get("credit_limit_ngn")
            eff_limit = Decimal(str(raw_limit)) if raw_limit is not None else default_limit
            cred = credit_by_customer.get(cid)
            due_date = cred.get("earliest_due_date") if cred else None
            due_parsed = (
                due_date if isinstance(due_date, date) else (date.fromisoformat(str(due_date)[:10]) if due_date else None)
            )
            entry = {
                "customer_id": cid,
                "customer_name": inv.get("customer_name") or "Unknown",
                "customer_phone": inv.get("customer_phone"),
                "total_owed_ngn": Decimal("0"),
                # Owed on invoices released on credit: the same debt as their outstanding carryover.
                "owed_on_credit_ngn": Decimal("0"),
                "invoice_count": 0,
                "oldest_invoice_date": created_date,
                "oldest_days_overdue": age_days,
                "goods_on_credit_count": int(cred["credit_count"]) if cred else 0,
                "credit_carryover_ngn": Decimal(str(cred["credit_amount_ngn"])) if cred else Decimal("0"),
                "earliest_credit_due_date": due_parsed,
                "past_due_credit": bool(due_parsed and due_parsed < today),
                "last_payment_at": last_payment_by_customer.get(cid),
                "effective_credit_limit_ngn": eff_limit,
                "over_limit": False,
            }
            debtors_map[cid] = entry
            entry = debtors_map[cid]

        entry["total_owed_ngn"] += balance
        if inv.get("debt_on_credit"):
            entry["owed_on_credit_ngn"] += balance
        entry["invoice_count"] += 1
        if created_date < entry["oldest_invoice_date"]:
            entry["oldest_invoice_date"] = created_date
            entry["oldest_days_overdue"] = age_days

    debtors_list: list[dict[str, Any]] = []
    for entry in debtors_map.values():
        # Each debt once (as ``shared.credit_exposure``): an invoice released on credit is counted as its carryover.
        total_exposure = entry["total_owed_ngn"] - entry["owed_on_credit_ngn"] + entry["credit_carryover_ngn"]
        entry["over_limit"] = total_exposure > entry["effective_credit_limit_ngn"]
        debtors_list.append(
            {
                "customer_id": entry["customer_id"],
                "customer_name": entry["customer_name"],
                "customer_phone": entry["customer_phone"],
                "total_owed_ngn": str(entry["total_owed_ngn"]),
                "invoice_count": entry["invoice_count"],
                "oldest_invoice_date": _iso(entry["oldest_invoice_date"]),
                "oldest_days_overdue": entry["oldest_days_overdue"],
                "goods_on_credit_count": entry["goods_on_credit_count"],
                "credit_carryover_ngn": str(entry["credit_carryover_ngn"]),
                "earliest_credit_due_date": _iso(entry["earliest_credit_due_date"]),
                "past_due_credit": entry["past_due_credit"],
                "last_payment_at": _iso(entry["last_payment_at"]),
                "effective_credit_limit_ngn": str(entry["effective_credit_limit_ngn"]),
                "over_limit": entry["over_limit"],
            }
        )

    # Highest owed first, then oldest invoice first
    debtors_list.sort(key=lambda d: (-Decimal(d["total_owed_ngn"]), -d["oldest_days_overdue"]))

    return {
        "as_of_date": today.isoformat(),
        "total_outstanding_ngn": str(total_outstanding),
        "total_invoices": len(invoice_rows),
        "total_debtors": len(debtors_list),
        "buckets": [
            {
                "key": b["key"],
                "label": b["label"],
                "amount_ngn": str(b["amount_ngn"]),
                "invoice_count": b["invoice_count"],
            }
            for b in buckets.values()
        ],
        "debtors": debtors_list,
    }
