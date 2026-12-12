"""Accounting Period Close, Credit/Debit Notes, Nigeria VAT/WHT & ERP Export (Finance Phase 5)."""

import calendar
import re
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from shared.audit import log_audit
from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import (
    BusinessRuleViolationError,
    ResourceNotFoundError,
    ValidationError,
)
from shared.period_lock import assert_period_open
from shared.tenant_context import UserRole

NoteType = Literal["credit_note", "debit_note"]
ErpFormat = Literal["quickbooks", "xero", "sage", "tally", "csv"]

_PERIOD_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")
_NIGERIA_VAT_RATE = Decimal("7.50")


class ClosePeriodRequest(BaseModel):
    """Optional close notes when closing an accounting month."""

    notes: str | None = Field(default=None, max_length=1000)


class ReopenPeriodRequest(BaseModel):
    """Mandatory audit reason when a Tenant Admin reopens a closed month."""

    reason: str = Field(..., min_length=5, max_length=1000)


class CreateCreditDebitNoteRequest(BaseModel):
    """Issue a sequential Credit Note or Debit Note against an invoice."""

    note_type: NoteType
    billing_id: str = Field(..., min_length=1)
    amount_ngn: Decimal = Field(..., gt=0, max_digits=14, decimal_places=2)
    reason: str = Field(..., min_length=3, max_length=1000)
    source_entity_type: str | None = Field(default="manual", max_length=40)
    source_entity_id: str | None = Field(default=None, max_length=64)


def parse_period_str(period_str: str) -> tuple[int, int, datetime, datetime]:
    """Parse ``YYYY-MM`` into ``(year, month, start_utc, end_exclusive_utc)``."""
    match = _PERIOD_RE.match((period_str or "").strip())
    if not match:
        raise ValidationError("Period must be formatted as YYYY-MM (e.g. 2026-12)")
    year = int(match.group(1))
    month = int(match.group(2))
    if year < 2020 or year > 2100:
        raise ValidationError("Period year must be between 2020 and 2100")
    start_utc = datetime(year, month, 1, tzinfo=UTC)
    if month == 12:
        end_utc = datetime(year + 1, 1, 1, tzinfo=UTC)
    else:
        end_utc = datetime(year, month + 1, 1, tzinfo=UTC)
    return year, month, start_utc, end_utc


def _period_label(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


def _period_readiness(tenant_id: str, start_utc: datetime, end_utc: datetime) -> dict[str, int]:
    """Count unresolved reconciliation items inside the target period."""
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT
            (SELECT COUNT(*) FROM payment_claim
              WHERE tenant_id = %(tid)s AND status = 'pending'
                AND created_at >= %(start)s AND created_at < %(end)s) AS pending_claims,
            (SELECT COUNT(*) FROM dva_unapplied_receipt
              WHERE tenant_id = %(tid)s AND status = 'open'
                AND created_at >= %(start)s AND created_at < %(end)s) AS open_unapplied_receipts,
            (SELECT COUNT(*) FROM payment_reversal_request
              WHERE tenant_id = %(tid)s AND status = 'pending_approval'
                AND created_at >= %(start)s AND created_at < %(end)s) AS pending_reversals,
            (SELECT COUNT(*) FROM container_cost
              WHERE tenant_id = %(tid)s AND status = 'draft'
                AND created_at >= %(start)s AND created_at < %(end)s) AS draft_container_costs
        """,
        {"tid": tenant_id, "start": start_utc, "end": end_utc},
    )
    row = rows[0] if rows else {}
    return {
        "pending_claims": int(row.get("pending_claims") or 0),
        "open_unapplied_receipts": int(row.get("open_unapplied_receipts") or 0),
        "pending_reversals": int(row.get("pending_reversals") or 0),
        "draft_container_costs": int(row.get("draft_container_costs") or 0),
    }


def list_periods(tenant_id: str, *, year: int | None = None) -> dict[str, Any]:
    """List accounting periods for a tenant, including current-month default status."""
    conditions = ["ap.tenant_id = %(tenant_id)s"]
    params: dict[str, Any] = {"tenant_id": tenant_id}
    if year is not None:
        conditions.append("ap.period_year = %(year)s")
        params["year"] = year
    where_sql = " AND ".join(conditions)
    rows = execute_with_tenant(
        tenant_id,
        f"""
        SELECT ap.id, ap.tenant_id, ap.period_year, ap.period_month, ap.status,
               ap.closed_by, cu.full_name AS closed_by_name, ap.closed_at, ap.close_notes,
               ap.reopened_by, ru.full_name AS reopened_by_name, ap.reopened_at, ap.reopen_reason,
               ap.created_at, ap.updated_at
        FROM accounting_period ap
        LEFT JOIN tenant_user cu ON cu.id = ap.closed_by AND cu.tenant_id = ap.tenant_id
        LEFT JOIN tenant_user ru ON ru.id = ap.reopened_by AND ru.tenant_id = ap.tenant_id
        WHERE {where_sql}
        ORDER BY ap.period_year DESC, ap.period_month DESC
        """,
        params,
    )
    items = [{**r, "period": _period_label(int(r["period_year"]), int(r["period_month"]))} for r in rows]
    now = datetime.now(UTC)
    current_period = _period_label(now.year, now.month)
    return {"items": items, "current_period": current_period}


def close_period(
    tenant_id: str,
    period_str: str,
    req: ClosePeriodRequest,
    *,
    ctx: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Close an accounting month (Finance Manager or Tenant Admin)."""
    year, month, start_utc, end_utc = parse_period_str(period_str)
    existing = execute_with_tenant(
        tenant_id,
        """
        SELECT id, status FROM accounting_period
        WHERE tenant_id = %s AND period_year = %s AND period_month = %s
        """,
        (tenant_id, year, month),
    )
    if existing and existing[0]["status"] == "closed":
        raise BusinessRuleViolationError(
            f"Accounting period {period_str} is already closed.",
            rule_id="PERIOD_ALREADY_CLOSED",
        )

    readiness = _period_readiness(tenant_id, start_utc, end_utc)
    notes = (req.notes or "").strip() or None
    row = execute_write_with_tenant(
        tenant_id,
        """
        INSERT INTO accounting_period (
            tenant_id, period_year, period_month, status,
            closed_by, closed_at, close_notes, updated_at
        )
        VALUES (%s, %s, %s, 'closed', %s, NOW(), %s, NOW())
        ON CONFLICT (tenant_id, period_year, period_month) DO UPDATE
        SET status = 'closed',
            closed_by = EXCLUDED.closed_by,
            closed_at = NOW(),
            close_notes = EXCLUDED.close_notes,
            updated_at = NOW()
        RETURNING *
        """,
        (tenant_id, year, month, ctx.user_id, notes),
    )
    if not row:
        raise ResourceNotFoundError("accounting_period", period_str)
    log_audit(
        tenant_id=tenant_id,
        entity_type="accounting_period",
        entity_id=str(row["id"]),
        action="close_accounting_period",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        before_state={"status": existing[0]["status"] if existing else "open", "period": period_str},
        after_state={"status": "closed", "period": period_str, "readiness": readiness},
        ip_address=ip_address,
    )
    return {**row, "period": period_str, "readiness": readiness}


def reopen_period(
    tenant_id: str,
    period_str: str,
    req: ReopenPeriodRequest,
    *,
    ctx: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Reopen a closed accounting month — Tenant Admin ONLY with mandatory audit reason."""
    ctx.assert_role(UserRole.TENANT_ADMIN)
    year, month, _, _ = parse_period_str(period_str)
    existing = execute_with_tenant(
        tenant_id,
        """
        SELECT id, status FROM accounting_period
        WHERE tenant_id = %s AND period_year = %s AND period_month = %s
        """,
        (tenant_id, year, month),
    )
    if not existing:
        raise ResourceNotFoundError("accounting_period", period_str)
    if existing[0]["status"] != "closed":
        raise BusinessRuleViolationError(
            f"Accounting period {period_str} is already open.",
            rule_id="PERIOD_ALREADY_OPEN",
        )
    reason = req.reason.strip()
    updated = execute_write_with_tenant(
        tenant_id,
        """
        UPDATE accounting_period
        SET status = 'open',
            reopened_by = %s,
            reopened_at = NOW(),
            reopen_reason = %s,
            updated_at = NOW()
        WHERE tenant_id = %s AND period_year = %s AND period_month = %s
        RETURNING *
        """,
        (ctx.user_id, reason, tenant_id, year, month),
    )
    if not updated:
        raise ResourceNotFoundError("accounting_period", period_str)
    log_audit(
        tenant_id=tenant_id,
        entity_type="accounting_period",
        entity_id=str(updated["id"]),
        action="reopen_accounting_period",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        before_state={"status": "closed", "period": period_str},
        after_state={"status": "open", "period": period_str, "reopen_reason": reason},
        ip_address=ip_address,
    )
    return {**updated, "period": period_str}


# ---------------------------------------------------------------------------
# Credit & Debit Notes
# ---------------------------------------------------------------------------


def _next_note_number(tenant_id: str, note_type: NoteType, issued_date: date) -> str:
    tenant_rows = execute_with_tenant(
        tenant_id,
        "SELECT COALESCE(UPPER(NULLIF(slug, '')), 'SHX') AS prefix FROM tenant WHERE id = %s",
        (tenant_id,),
    )
    prefix = str((tenant_rows[0] if tenant_rows else {}).get("prefix") or "SHX")[:8]
    code = "CN" if note_type == "credit_note" else "DN"
    ym = f"{issued_date.year:04d}{issued_date.month:02d}"
    like_pattern = f"{prefix}-{code}-{ym}-%"
    count_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT COUNT(*) AS cnt
        FROM credit_debit_note
        WHERE tenant_id = %s AND note_number LIKE %s
        """,
        (tenant_id, like_pattern),
    )
    seq = int((count_rows[0] if count_rows else {}).get("cnt") or 0) + 1
    return f"{prefix}-{code}-{ym}-{seq:04d}"


def list_credit_debit_notes(
    tenant_id: str,
    *,
    billing_id: str | None = None,
    note_type: str | None = None,
    period_str: str | None = None,
) -> list[dict[str, Any]]:
    """List Credit and Debit Notes for a tenant."""
    conditions = ["n.tenant_id = %(tenant_id)s"]
    params: dict[str, Any] = {"tenant_id": tenant_id}
    if billing_id:
        conditions.append("n.billing_id = %(billing_id)s")
        params["billing_id"] = billing_id
    if note_type in ("credit_note", "debit_note"):
        conditions.append("n.note_type = %(note_type)s")
        params["note_type"] = note_type
    if period_str:
        _, _, start_utc, end_utc = parse_period_str(period_str)
        conditions.append("n.issued_at >= %(start_utc)s AND n.issued_at < %(end_utc)s")
        params["start_utc"] = start_utc
        params["end_utc"] = end_utc

    where_sql = " AND ".join(conditions)
    return execute_with_tenant(
        tenant_id,
        f"""
        SELECT n.id, n.tenant_id, n.note_number, n.note_type, n.billing_id, n.customer_id,
               n.amount_ngn, n.reason, n.source_entity_type, n.source_entity_id,
               n.issued_by, u.full_name AS issued_by_name, n.issued_at, n.created_at,
               c.name AS customer_name, c.phone AS customer_phone,
               b.invoice_number, b.total_ngn AS invoice_total_ngn
        FROM credit_debit_note n
        JOIN billing b ON b.id = n.billing_id AND b.tenant_id = n.tenant_id
        JOIN customer c ON c.id = n.customer_id AND c.tenant_id = n.tenant_id
        LEFT JOIN tenant_user u ON u.id = n.issued_by AND u.tenant_id = n.tenant_id
        WHERE {where_sql}
        ORDER BY n.issued_at DESC, n.id DESC
        LIMIT 200
        """,
        params,
    )


def issue_credit_debit_note(
    tenant_id: str,
    req: CreateCreditDebitNoteRequest,
    *,
    ctx: Any,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Issue a sequential Credit Note or Debit Note against a tenant invoice."""
    now = datetime.now(UTC)
    assert_period_open(tenant_id, now)

    billing_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT b.id, b.customer_id, b.invoice_number, b.total_ngn, c.name AS customer_name
        FROM billing b
        JOIN customer c ON c.id = b.customer_id AND c.tenant_id = b.tenant_id
        WHERE b.tenant_id = %s AND b.id = %s
        """,
        (tenant_id, req.billing_id),
    )
    if not billing_rows:
        raise ResourceNotFoundError("billing", req.billing_id)
    billing = billing_rows[0]

    note_number = _next_note_number(tenant_id, req.note_type, now.date())
    created = execute_write_with_tenant(
        tenant_id,
        """
        INSERT INTO credit_debit_note (
            tenant_id, note_number, note_type, billing_id, customer_id,
            amount_ngn, reason, source_entity_type, source_entity_id, issued_by, issued_at
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW())
        RETURNING *
        """,
        (
            tenant_id,
            note_number,
            req.note_type,
            str(billing["id"]),
            str(billing["customer_id"]),
            req.amount_ngn,
            req.reason.strip(),
            req.source_entity_type,
            req.source_entity_id,
            ctx.user_id,
        ),
    )
    if not created:
        raise ResourceNotFoundError("credit_debit_note", note_number)
    log_audit(
        tenant_id=tenant_id,
        entity_type="credit_debit_note",
        entity_id=str(created["id"]),
        action="issue_credit_debit_note",
        actor_id=ctx.user_id,
        actor_role=str(ctx.role),
        after_state={
            "note_number": note_number,
            "note_type": req.note_type,
            "billing_id": str(billing["id"]),
            "amount_ngn": str(req.amount_ngn),
        },
        ip_address=ip_address,
    )
    return {
        **created,
        "invoice_number": billing["invoice_number"],
        "customer_name": billing["customer_name"],
    }


def get_credit_debit_note_for_pdf(tenant_id: str, note_id: str) -> dict[str, Any]:
    """Fetch a Credit/Debit Note with invoice, customer, and issuer metadata for PDF rendering."""
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT n.id, n.tenant_id, n.note_number, n.note_type, n.billing_id, n.customer_id,
               n.amount_ngn, n.reason, n.source_entity_type, n.issued_by, n.issued_at,
               u.full_name AS issued_by_name,
               c.name AS customer_name, c.phone AS customer_phone, c.email AS customer_email,
               b.invoice_number, b.total_ngn AS invoice_total_ngn, b.amount_paid_ngn, b.balance_ngn,
               co.container_number
        FROM credit_debit_note n
        JOIN billing b ON b.id = n.billing_id AND b.tenant_id = n.tenant_id
        JOIN customer c ON c.id = n.customer_id AND c.tenant_id = n.tenant_id
        LEFT JOIN container co ON co.id = b.container_id AND co.tenant_id = b.tenant_id
        LEFT JOIN tenant_user u ON u.id = n.issued_by AND u.tenant_id = n.tenant_id
        WHERE n.tenant_id = %s AND n.id = %s
        """,
        (tenant_id, note_id),
    )
    if not rows:
        raise ResourceNotFoundError("credit_debit_note", note_id)
    return rows[0]


# ---------------------------------------------------------------------------
# Nigeria VAT (7.5%) & WHT Summary
# ---------------------------------------------------------------------------


def get_tax_summary(tenant_id: str, period_str: str) -> dict[str, Any]:
    """Compute Nigeria VAT (7.5%) and Withholding Tax summary for ``YYYY-MM``.

    Statutory pass-through customs duties (``container_cost.is_pass_through_duty = TRUE``)
    are explicitly separated and excluded from the taxable VAT base in accordance with
    Nigerian freight forwarding disbursement rules.
    """
    year, month, start_utc, end_utc = parse_period_str(period_str)
    last_day = calendar.monthrange(year, month)[1]

    rev_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT
            COALESCE(
                SUM(CASE WHEN status NOT IN ('cancelled', 'waived') THEN total_ngn ELSE 0 END),
                0
            ) AS gross_service_revenue_ngn,
            COUNT(*) FILTER (WHERE status NOT IN ('cancelled', 'waived')) AS invoice_count
        FROM billing
        WHERE tenant_id = %s AND created_at >= %s AND created_at < %s
        """,
        (tenant_id, start_utc, end_utc),
    )
    rev = rev_rows[0] if rev_rows else {}

    note_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT
            COALESCE(SUM(CASE WHEN note_type = 'credit_note' THEN amount_ngn ELSE 0 END), 0) AS credit_notes_ngn,
            COALESCE(SUM(CASE WHEN note_type = 'debit_note' THEN amount_ngn ELSE 0 END), 0) AS debit_notes_ngn
        FROM credit_debit_note
        WHERE tenant_id = %s AND issued_at >= %s AND issued_at < %s
        """,
        (tenant_id, start_utc, end_utc),
    )
    notes = note_rows[0] if note_rows else {}

    cost_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT
            category,
            is_pass_through_duty,
            COALESCE(SUM(amount_ngn), 0) AS total_ngn,
            COALESCE(SUM(ROUND(amount_ngn * wht_rate_pct / 100.0, 2)), 0) AS wht_ngn
        FROM container_cost
        WHERE tenant_id = %s
          AND status <> 'cancelled'
          AND created_at >= %s AND created_at < %s
        GROUP BY category, is_pass_through_duty
        ORDER BY category ASC
        """,
        (tenant_id, start_utc, end_utc),
    )

    gross_rev = Decimal(str(rev.get("gross_service_revenue_ngn") or 0)).quantize(Decimal("0.01"))
    credit_notes = Decimal(str(notes.get("credit_notes_ngn") or 0)).quantize(Decimal("0.01"))
    debit_notes = Decimal(str(notes.get("debit_notes_ngn") or 0)).quantize(Decimal("0.01"))

    pass_through_duty = Decimal("0.00")
    operating_costs = Decimal("0.00")
    wht_payable = Decimal("0.00")
    wht_by_category: dict[str, Decimal] = {}

    for row in cost_rows:
        amt = Decimal(str(row.get("total_ngn") or 0)).quantize(Decimal("0.01"))
        wht = Decimal(str(row.get("wht_ngn") or 0)).quantize(Decimal("0.01"))
        if row.get("is_pass_through_duty"):
            pass_through_duty += amt
        else:
            operating_costs += amt
        wht_payable += wht
        if wht > 0:
            cat = str(row["category"])
            wht_by_category[cat] = (wht_by_category.get(cat, Decimal("0.00")) + wht).quantize(Decimal("0.01"))

    net_billed = (gross_rev - credit_notes + debit_notes).quantize(Decimal("0.01"))
    taxable_base = max(net_billed - pass_through_duty, Decimal("0.00")).quantize(Decimal("0.01"))
    output_vat = (taxable_base * _NIGERIA_VAT_RATE / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    period_rows = execute_with_tenant(
        tenant_id,
        "SELECT status FROM accounting_period WHERE tenant_id = %s AND period_year = %s AND period_month = %s",
        (tenant_id, year, month),
    )
    period_status = str(period_rows[0]["status"]) if period_rows else "open"

    return {
        "period": period_str,
        "period_start": f"{year:04d}-{month:02d}-01",
        "period_end": f"{year:04d}-{month:02d}-{last_day:02d}",
        "period_status": period_status,
        "invoice_count": int(rev.get("invoice_count") or 0),
        "gross_service_revenue_ngn": str(gross_rev),
        "credit_notes_ngn": str(credit_notes),
        "debit_notes_ngn": str(debit_notes),
        "pass_through_customs_duty_ngn": str(pass_through_duty.quantize(Decimal("0.01"))),
        "taxable_revenue_base_ngn": str(taxable_base),
        "vat_rate_pct": str(_NIGERIA_VAT_RATE),
        "output_vat_ngn": str(output_vat),
        "operating_costs_ngn": str(operating_costs.quantize(Decimal("0.01"))),
        "vendor_costs_total_ngn": str((operating_costs + pass_through_duty).quantize(Decimal("0.01"))),
        "wht_payable_ngn": str(wht_payable.quantize(Decimal("0.01"))),
        "wht_by_category": {k: str(v) for k, v in sorted(wht_by_category.items())},
    }


# ---------------------------------------------------------------------------
# 1-Click ERP Export Pack (QuickBooks / Xero / Sage / Tally / CSV)
# ---------------------------------------------------------------------------


def build_erp_journal_entries(tenant_id: str, period_str: str) -> list[dict[str, Any]]:
    """Build normalized double-entry journal lines for ``YYYY-MM``."""
    _, _, start_utc, end_utc = parse_period_str(period_str)
    entries: list[dict[str, Any]] = []

    invoices = execute_with_tenant(
        tenant_id,
        """
        SELECT b.id, b.invoice_number, b.total_ngn, b.created_at, c.name AS customer_name
        FROM billing b
        JOIN customer c ON c.id = b.customer_id AND c.tenant_id = b.tenant_id
        WHERE b.tenant_id = %s
          AND b.status NOT IN ('cancelled', 'waived')
          AND b.created_at >= %s AND b.created_at < %s
        ORDER BY b.created_at ASC, b.id ASC
        """,
        (tenant_id, start_utc, end_utc),
    )
    for inv in invoices:
        ref = str(inv.get("invoice_number") or inv["id"])
        amt = Decimal(str(inv["total_ngn"])).quantize(Decimal("0.01"))
        dt = str(inv["created_at"])[:10]
        party = str(inv.get("customer_name") or "")
        entries.append(
            {
                "journal_no": f"INV-{ref}",
                "date": dt,
                "voucher_type": "Sales",
                "account_code": "1200",
                "account_name": "Accounts Receivable",
                "debit": str(amt),
                "credit": "0.00",
                "party": party,
                "reference": ref,
                "description": f"Freight invoice {ref}",
            }
        )
        entries.append(
            {
                "journal_no": f"INV-{ref}",
                "date": dt,
                "voucher_type": "Sales",
                "account_code": "4000",
                "account_name": "Freight & Logistics Revenue",
                "debit": "0.00",
                "credit": str(amt),
                "party": party,
                "reference": ref,
                "description": f"Freight invoice {ref}",
            }
        )

    payments = execute_with_tenant(
        tenant_id,
        """
        SELECT p.id, p.amount_ngn, p.payment_method, p.reference_number, p.created_at,
               b.invoice_number, c.name AS customer_name
        FROM payment_record p
        JOIN billing b ON b.id = p.billing_id AND b.tenant_id = p.tenant_id
        JOIN customer c ON c.id = b.customer_id AND c.tenant_id = b.tenant_id
        WHERE p.tenant_id = %s
          AND p.created_at >= %s AND p.created_at < %s
        ORDER BY p.created_at ASC, p.id ASC
        """,
        (tenant_id, start_utc, end_utc),
    )
    for pay in payments:
        amt = Decimal(str(pay["amount_ngn"])).quantize(Decimal("0.01"))
        abs_amt = abs(amt)
        dt = str(pay["created_at"])[:10]
        ref = str(pay.get("reference_number") or pay.get("invoice_number") or pay["id"])
        party = str(pay.get("customer_name") or "")
        is_reversal = amt < 0
        jno = f"REV-{str(pay['id'])[:8]}" if is_reversal else f"RCP-{str(pay['id'])[:8]}"
        desc = f"{'Payment reversal' if is_reversal else 'Customer payment'} ({pay.get('payment_method')}) {ref}"
        entries.append(
            {
                "journal_no": jno,
                "date": dt,
                "voucher_type": "Journal" if is_reversal else "Receipt",
                "account_code": "1200" if is_reversal else "1010",
                "account_name": "Accounts Receivable" if is_reversal else "Bank & Cash",
                "debit": str(abs_amt),
                "credit": "0.00",
                "party": party,
                "reference": ref,
                "description": desc,
            }
        )
        entries.append(
            {
                "journal_no": jno,
                "date": dt,
                "voucher_type": "Journal" if is_reversal else "Receipt",
                "account_code": "1010" if is_reversal else "1200",
                "account_name": "Bank & Cash" if is_reversal else "Accounts Receivable",
                "debit": "0.00",
                "credit": str(abs_amt),
                "party": party,
                "reference": ref,
                "description": desc,
            }
        )

    notes = execute_with_tenant(
        tenant_id,
        """
        SELECT n.note_number, n.note_type, n.amount_ngn, n.reason, n.issued_at, c.name AS customer_name
        FROM credit_debit_note n
        JOIN customer c ON c.id = n.customer_id AND c.tenant_id = n.tenant_id
        WHERE n.tenant_id = %s
          AND n.issued_at >= %s AND n.issued_at < %s
        ORDER BY n.issued_at ASC, n.id ASC
        """,
        (tenant_id, start_utc, end_utc),
    )
    for note in notes:
        amt = Decimal(str(note["amount_ngn"])).quantize(Decimal("0.01"))
        dt = str(note["issued_at"])[:10]
        ref = str(note["note_number"])
        party = str(note.get("customer_name") or "")
        is_credit = note["note_type"] == "credit_note"
        entries.append(
            {
                "journal_no": ref,
                "date": dt,
                "voucher_type": "Credit Note" if is_credit else "Debit Note",
                "account_code": "4100" if is_credit else "1200",
                "account_name": "Sales Adjustments & Credit Notes" if is_credit else "Accounts Receivable",
                "debit": str(amt),
                "credit": "0.00",
                "party": party,
                "reference": ref,
                "description": str(note["reason"]),
            }
        )
        entries.append(
            {
                "journal_no": ref,
                "date": dt,
                "voucher_type": "Credit Note" if is_credit else "Debit Note",
                "account_code": "1200" if is_credit else "4100",
                "account_name": "Accounts Receivable" if is_credit else "Sales Adjustments & Credit Notes",
                "debit": "0.00",
                "credit": str(amt),
                "party": party,
                "reference": ref,
                "description": str(note["reason"]),
            }
        )

    costs = execute_with_tenant(
        tenant_id,
        """
        SELECT cc.id, cc.category, cc.vendor_name, cc.description, cc.amount_ngn,
               cc.is_pass_through_duty, cc.wht_rate_pct, cc.created_at, co.container_number
        FROM container_cost cc
        JOIN container co ON co.id = cc.container_id AND co.tenant_id = cc.tenant_id
        WHERE cc.tenant_id = %s
          AND cc.status IN ('approved', 'paid')
          AND cc.created_at >= %s AND cc.created_at < %s
        ORDER BY cc.created_at ASC, cc.id ASC
        """,
        (tenant_id, start_utc, end_utc),
    )
    for cost in costs:
        amt = Decimal(str(cost["amount_ngn"])).quantize(Decimal("0.01"))
        wht_pct = Decimal(str(cost.get("wht_rate_pct") or 0))
        wht = (amt * wht_pct / Decimal("100")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        net_ap = (amt - wht).quantize(Decimal("0.01"))
        dt = str(cost["created_at"])[:10]
        jno = f"AP-{str(cost['id'])[:8]}"
        ref = str(cost.get("container_number") or cost["id"])
        party = str(cost.get("vendor_name") or "")
        is_duty = bool(cost.get("is_pass_through_duty"))
        entries.append(
            {
                "journal_no": jno,
                "date": dt,
                "voucher_type": "Purchase",
                "account_code": "2150" if is_duty else "5100",
                "account_name": "Statutory Customs Pass-Through" if is_duty else "Container Operating Costs",
                "debit": str(amt),
                "credit": "0.00",
                "party": party,
                "reference": ref,
                "description": f"{cost['category']}: {cost['description']}",
            }
        )
        entries.append(
            {
                "journal_no": jno,
                "date": dt,
                "voucher_type": "Purchase",
                "account_code": "2000",
                "account_name": "Accounts Payable",
                "debit": "0.00",
                "credit": str(net_ap),
                "party": party,
                "reference": ref,
                "description": f"{cost['category']}: {cost['description']}",
            }
        )
        if wht > 0:
            entries.append(
                {
                    "journal_no": jno,
                    "date": dt,
                    "voucher_type": "Purchase",
                    "account_code": "2210",
                    "account_name": "Withholding Tax Payable",
                    "debit": "0.00",
                    "credit": str(wht),
                    "party": party,
                    "reference": ref,
                    "description": f"WHT ({wht_pct}%) on {cost['category']}",
                }
            )

    return entries
