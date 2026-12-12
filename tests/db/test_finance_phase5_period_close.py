"""Real-Postgres DB tests for Finance Phase 5: Period Close, Credit/Debit Notes, VAT/WHT & ERP Journals."""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import patch

import pytest

from services.billing import container_costs, period_close
from shared.exceptions import BusinessRuleViolationError
from shared.tenant_context import TenantContext, UserRole
from tests.db.support import _make_invoice


def test_period_close_lock_notes_tax_summary_and_balanced_erp_journals(admin, world) -> None:
    """Verify period close lock, admin reopen, sequential notes, VAT excluding pass-through duty, and balanced ERP lines."""
    tid = world["tenant"]
    fm_id = world["user"]
    container_id = world["containers"][0]
    admin_id = str(uuid.uuid4())

    now = datetime.now(UTC)
    current_ym = f"{now.year:04d}-{now.month:02d}"

    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant_user (id, tenant_id, email, full_name, role) VALUES (%s, %s, %s, 'Admin', 'tenant_admin')",
            (admin_id, tid, f"adm-{tid[:8]}@example.test"),
        )
    billing_id = _make_invoice(admin, world, total=Decimal("3000000.00"))

    fm_ctx = TenantContext(tenant_id=tid, user_id=fm_id, role=UserRole.FINANCE_MANAGER)
    admin_ctx = TenantContext(tenant_id=tid, user_id=admin_id, role=UserRole.TENANT_ADMIN)

    with patch("services.billing.container_costs.log_audit"), patch("services.billing.period_close.log_audit"):
        # 1. Record one pass-through customs duty (₦500,000, 0% WHT) and one clearing cost (₦200,000, 5% WHT)
        duty = container_costs.create_container_cost(
            tid,
            container_id,
            container_costs.CreateContainerCostRequest(
                category="customs_duty",
                vendor_name="Nigeria Customs Service",
                description="Statutory import duty",
                currency="NGN",
                amount_original=Decimal("500000.00"),
                is_pass_through_duty=True,
                wht_rate_pct=Decimal("0"),
            ),
            ctx=fm_ctx,
        )
        clearing = container_costs.create_container_cost(
            tid,
            container_id,
            container_costs.CreateContainerCostRequest(
                category="clearing_agent",
                vendor_name="Apapa Clearing Ltd",
                description="Clearing service fee",
                currency="NGN",
                amount_original=Decimal("200000.00"),
                is_pass_through_duty=False,
                wht_rate_pct=Decimal("5.00"),
            ),
            ctx=fm_ctx,
        )
        container_costs.approve_container_cost(tid, container_id, str(duty["id"]), ctx=admin_ctx)
        container_costs.approve_container_cost(tid, container_id, str(clearing["id"]), ctx=admin_ctx)

        # 2. Issue a sequential Credit Note (₦100,000)
        cn = period_close.issue_credit_debit_note(
            tid,
            period_close.CreateCreditDebitNoteRequest(
                note_type="credit_note",
                billing_id=billing_id,
                amount_ngn=Decimal("100000.00"),
                reason="CBM over-measurement credit",
            ),
            ctx=fm_ctx,
        )
        assert "-CN-" in cn["note_number"]
        assert cn["note_number"].endswith("-0001")

        # 3. Verify Nigeria VAT & WHT summary:
        # Gross revenue = 3,000,000; Credit note = 100,000; Pass-through duty = 500,000 (excluded from VAT base)
        # Taxable base = 3,000,000 - 100,000 - 500,000 = 2,400,000; Output VAT @ 7.5% = 180,000.00
        # WHT payable = 5% of 200,000 = 10,000.00
        tax = period_close.get_tax_summary(tid, current_ym)
        assert tax["gross_service_revenue_ngn"] == "3000000.00"
        assert tax["credit_notes_ngn"] == "100000.00"
        assert tax["pass_through_customs_duty_ngn"] == "500000.00"
        assert tax["taxable_revenue_base_ngn"] == "2400000.00"
        assert tax["output_vat_ngn"] == "180000.00"
        assert tax["wht_payable_ngn"] == "10000.00"

        # 4. Verify ERP double-entry journal lines balance (sum debits == sum credits)
        journal = period_close.build_erp_journal_entries(tid, current_ym)
        assert len(journal) >= 6
        total_debits = sum(Decimal(r["debit"]) for r in journal)
        total_credits = sum(Decimal(r["credit"]) for r in journal)
        assert total_debits == total_credits
        assert total_debits > 0

        # 5. Close period as Finance Manager — subsequent writes MUST fail with ACCOUNTING_PERIOD_CLOSED
        closed = period_close.close_period(tid, current_ym, period_close.ClosePeriodRequest(notes="Month reconciled"), ctx=fm_ctx)
        assert closed["status"] == "closed"

        with pytest.raises(BusinessRuleViolationError) as exc:
            period_close.issue_credit_debit_note(
                tid,
                period_close.CreateCreditDebitNoteRequest(
                    note_type="debit_note",
                    billing_id=billing_id,
                    amount_ngn=Decimal("25000.00"),
                    reason="Should be blocked by closed period",
                ),
                ctx=admin_ctx,
            )
        assert exc.value.rule_id == "ACCOUNTING_PERIOD_CLOSED"

        with pytest.raises(BusinessRuleViolationError) as exc2:
            container_costs.create_container_cost(
                tid,
                container_id,
                container_costs.CreateContainerCostRequest(
                    category="haulage",
                    vendor_name="Trucking Co",
                    description="Should also be blocked",
                    currency="NGN",
                    amount_original=Decimal("50000.00"),
                ),
                ctx=admin_ctx,
            )
        assert exc2.value.rule_id == "ACCOUNTING_PERIOD_CLOSED"

        # 6. Tenant Admin reopens period with audit reason -> writes succeed again!
        reopened = period_close.reopen_period(
            tid,
            current_ym,
            period_close.ReopenPeriodRequest(reason="Late clearing receipt adjustment"),
            ctx=admin_ctx,
        )
        assert reopened["status"] == "open"

        dn = period_close.issue_credit_debit_note(
            tid,
            period_close.CreateCreditDebitNoteRequest(
                note_type="debit_note",
                billing_id=billing_id,
                amount_ngn=Decimal("25000.00"),
                reason="Post-reopen debit adjustment",
            ),
            ctx=fm_ctx,
        )
        assert "-DN-" in dn["note_number"]

        # 7. Exercise every read SQL query against real Postgres (column names + joins)
        listed_periods = period_close.list_periods(tid)
        assert any(p["period"] == current_ym and p["status"] == "open" for p in listed_periods["items"])
        listed_notes = period_close.list_credit_debit_notes(tid, period_str=current_ym)
        assert len(listed_notes) == 2
        pdf_note = period_close.get_credit_debit_note_for_pdf(tid, str(cn["id"]))
        assert pdf_note["note_number"] == cn["note_number"]
