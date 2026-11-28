"""Customer statement PDF (TC-07) and Receivables Excel/CSV export (TC-06)."""

from __future__ import annotations

from decimal import Decimal
from io import BytesIO
from typing import Any

from . import pdf_theme as t
from ._tables import Column


def generate_statement_pdf(
    brand: t.Brand,
    statement: dict[str, Any],
) -> BytesIO:
    """Render a customer's running-balance statement in the shared PDF document theme."""
    customer = statement.get("customer") or {}
    summary = statement.get("summary") or {}
    entries = statement.get("entries") or []
    credit_summary = customer.get("credit_summary") or {}

    closing = Decimal(str(summary.get("closing_balance_ngn") or "0"))
    facts: list[tuple[str, str]] = [
        ("Customer", str(customer.get("name") or t.MISSING)),
        ("Phone", str(customer.get("phone") or t.MISSING)),
        ("Email", str(customer.get("email") or t.MISSING)),
    ]
    if credit_summary.get("effective_credit_limit_ngn") is not None:
        facts.append(("Credit limit", t.money(credit_summary["effective_credit_limit_ngn"])))
        facts.append(("Payment terms", f"{credit_summary.get('effective_credit_terms_days', 14)} days"))

    rows: list[list[str]] = []
    for entry in entries:
        debit = Decimal(str(entry.get("debit_ngn") or "0"))
        credit = Decimal(str(entry.get("credit_ngn") or "0"))
        rows.append(
            [
                t.day(entry.get("date")),
                str(entry.get("reference") or t.MISSING),
                str(entry.get("description") or entry.get("type") or ""),
                t.money(debit) if debit > 0 else "—",
                t.money(credit) if credit > 0 else "—",
                t.money(entry.get("running_balance_ngn")),
            ]
        )

    body = [
        t.facts_grid(facts),
        *t.section("Account activity"),
        t.DataTable(
            [
                t.Column("Date", 1.2),
                t.Column("Reference", 1.5),
                t.Column("Description", 2.9),
                t.Column("Debit", 1.2, "right"),
                t.Column("Credit", 1.2, "right"),
                t.Column("Balance", 1.3, "right"),
            ],
            rows or [["—", "—", "No billing activity recorded yet", "—", "—", t.money(0)]],
            brand=brand.color,
        ).build(),
        t.summary_lines(
            [
                ("Total invoiced", t.money(summary.get("total_invoiced_ngn") or 0)),
                ("Total paid", t.money(summary.get("total_paid_ngn") or 0)),
                ("Credits applied", t.money(summary.get("total_credits_ngn") or 0)),
                ("Closing balance", t.money(closing)),
            ],
            emphasise=("Closing balance",),
            alarm=("Closing balance",) if closing > 0 else (),
        ),
    ]

    ref = str(customer.get("name") or customer.get("id") or "Statement")
    return t.render(brand, "Customer statement", ref, body)


RECEIVABLES_COLUMNS: tuple[Column, ...] = (
    Column("customer_name", "Customer", "text"),
    Column("customer_phone", "Phone", "text"),
    Column("total_owed_ngn", "Total Owed (NGN)", "money"),
    Column("invoice_count", "Open Invoices", "integer"),
    Column("oldest_invoice_date", "Oldest Invoice", "date"),
    Column("oldest_days_overdue", "Oldest Age (Days)", "integer"),
    Column("goods_on_credit_count", "Credit Releases", "integer"),
    Column("earliest_credit_due_date", "Earliest Credit Due", "date"),
    Column("last_payment_at", "Last Payment", "date"),
    Column("effective_credit_limit_ngn", "Credit Limit (NGN)", "money"),
)
