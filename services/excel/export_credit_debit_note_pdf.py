"""Branded Credit Note / Debit Note PDF renderer (Finance Phase 5)."""

from decimal import Decimal
from io import BytesIO
from typing import Any

from reportlab.lib.units import cm
from reportlab.platypus import Spacer, Table

from . import pdf_theme as t
from .naira_words import naira_amount_to_words


def generate_credit_debit_note_pdf(brand: t.Brand, note: dict[str, Any]) -> BytesIO:
    """Render a sequential Credit Note or Debit Note document."""
    is_credit = note.get("note_type") == "credit_note"
    title = "Credit Note" if is_credit else "Debit Note"
    note_number = str(note.get("note_number") or note.get("id") or "")
    amount = Decimal(str(note.get("amount_ngn") or "0"))
    customer = str(note.get("customer_name") or t.MISSING)

    amount_block = Table(
        [
            [t.para("Credit amount" if is_credit else "Debit amount", "label")],
            [t.para(t.money(amount), "figure")],
            [t.para(naira_amount_to_words(amount), "small")],
        ],
        colWidths=[t.CONTENT_WIDTH],
    )
    amount_block.setStyle(
        t.TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), t.SURFACE_MUTED),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
                ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                ("TOPPADDING", (0, 0), (-1, 0), 8),
                ("BOTTOMPADDING", (0, -1), (-1, -1), 8),
                ("ALIGN", (0, 0), (-1, -1), "LEFT"),
            ]
        )
    )

    facts = [
        ("Customer", customer),
        ("Phone", str(note.get("customer_phone") or t.MISSING)),
        ("Reference invoice", str(note.get("invoice_number") or t.MISSING)),
        ("Container", str(note.get("container_number") or t.MISSING)),
        ("Source", t.humanise(note.get("source_entity_type") or "manual")),
        ("Issued by", str(note.get("issued_by_name") or t.MISSING)),
    ]

    summary = [
        ("Original invoice total", t.money(note.get("invoice_total_ngn"))),
        (f"{title} amount", t.money(amount)),
        ("Current invoice balance", t.money(note.get("balance_ngn"))),
    ]

    body = [
        amount_block,
        Spacer(1, 0.4 * cm),
        t.facts_grid(facts, columns=2),
        *t.section("Reason for adjustment"),
        t.para(str(note.get("reason") or t.MISSING), "body"),
        Spacer(1, 0.3 * cm),
        *t.section("Invoice summary"),
        t.summary_lines(summary, emphasise=(f"{title} amount",)),
        t.signature_lines(["Authorised finance signatory", "Customer acknowledgement"]),
    ]

    return t.render(
        brand,
        title,
        note_number,
        body,
        facts=[("Issued on", t.day(note.get("issued_at")))],
        subject=f"{title} {note_number} for {customer}",
    )
