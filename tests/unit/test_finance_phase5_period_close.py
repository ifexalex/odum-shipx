"""Unit tests for Finance Phase 5: Period Close, Credit/Debit Notes, VAT/WHT & ERP Export."""

import json
from datetime import date
from decimal import Decimal
from unittest.mock import patch

import pytest

from shared.exceptions import BusinessRuleViolationError
from shared.http_routing import resolve_service
from shared.period_lock import _is_period_closed, assert_period_open

TENANT_ID = "10000000-0000-0000-0000-000000000001"
ACCT_ID = "10000000-0000-0000-0000-000000000016"
FM_ID = "10000000-0000-0000-0000-000000000017"
ADMIN_ID = "10000000-0000-0000-0000-000000000011"
NOTE_ID = "91000000-0000-0000-0000-000000000001"


def _event(
    method: str,
    path: str,
    *,
    role: str = "accounting_staff",
    user_id: str = ACCT_ID,
    body: dict | None = None,
    query: dict[str, str] | None = None,
) -> dict:
    return {
        "requestContext": {
            "requestId": "req-p5-001",
            "http": {"method": method, "path": path},
            "authorizer": {
                "claims": {
                    "sub": user_id,
                    "custom:tenant_id": TENANT_ID,
                    "cognito:groups": f"{TENANT_ID}:{role}",
                }
            },
            "identity": {"sourceIp": "127.0.0.1"},
        },
        "body": json.dumps(body) if body is not None else None,
        "queryStringParameters": query or {},
    }


class TestPhase5RoutingAndRbac:
    def test_http_routing_maps_phase5_paths(self) -> None:
        assert resolve_service("/v1/finance/periods") == "billing"
        assert resolve_service("/v1/finance/periods/2026-12/close") == "billing"
        assert resolve_service("/v1/finance/periods/2026-12/reopen") == "billing"
        assert resolve_service("/v1/finance/notes") == "billing"
        assert resolve_service("/v1/finance/tax-summary") == "billing"
        assert resolve_service(f"/v1/finance/notes/{NOTE_ID}/pdf") == "excel"
        assert resolve_service("/v1/finance/erp-export") == "excel"

    def test_ops_roles_forbidden_on_phase5_routes(self, monkeypatch) -> None:
        from services.billing import handler as billing_handler
        from services.excel import handler as excel_handler

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda _t: None)
        with patch("shared.metering.record_usage"):
            for role in ("nigeria_office_staff", "china_office_staff", "warehouse_attendant", "customer"):
                assert billing_handler.lambda_handler(_event("GET", "/v1/finance/periods", role=role), {})["statusCode"] == 403
                assert (
                    billing_handler.lambda_handler(_event("GET", "/v1/finance/tax-summary", role=role), {})["statusCode"] == 403
                )
                assert billing_handler.lambda_handler(_event("GET", "/v1/finance/notes", role=role), {})["statusCode"] == 403
                assert excel_handler.lambda_handler(_event("GET", "/v1/finance/erp-export", role=role), {})["statusCode"] == 403

    def test_accounting_cannot_close_period_and_finance_manager_cannot_reopen(self, monkeypatch) -> None:
        from services.billing import handler as billing_handler

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda _t: None)
        with patch("shared.metering.record_usage"):
            # Accounting staff cannot close a period
            r1 = billing_handler.lambda_handler(
                _event("POST", "/v1/finance/periods/2026-12/close", role="accounting_staff", body={}),
                {},
            )
            assert r1["statusCode"] == 403

            # Finance manager CANNOT reopen a closed period (Tenant Admin governance boundary)
            r2 = billing_handler.lambda_handler(
                _event(
                    "POST",
                    "/v1/finance/periods/2026-12/reopen",
                    role="finance_manager",
                    user_id=FM_ID,
                    body={"reason": "Want to unlock"},
                ),
                {},
            )
            assert r2["statusCode"] == 403


class TestPeriodLockGuard:
    def test_is_period_closed_reads_db_status(self) -> None:
        with patch("shared.period_lock.execute_with_tenant", return_value=[{"status": "closed"}]):
            assert _is_period_closed(TENANT_ID, 2026, 11) is True
        with patch("shared.period_lock.execute_with_tenant", return_value=[{"status": "open"}]):
            assert _is_period_closed(TENANT_ID, 2026, 11) is False
        with patch("shared.period_lock.execute_with_tenant", return_value=[]):
            assert _is_period_closed(TENANT_ID, 2026, 11) is False

    def test_assert_period_open_raises_when_closed(self, monkeypatch) -> None:
        monkeypatch.setattr("shared.period_lock._is_period_closed", lambda _tid, _y, _m: True)
        with pytest.raises(BusinessRuleViolationError) as exc:
            assert_period_open(TENANT_ID, date(2026, 11, 15))
        assert exc.value.rule_id == "ACCOUNTING_PERIOD_CLOSED"


class TestCreditDebitNotePdf:
    def test_generates_valid_pdf_bytes(self) -> None:
        from services.excel.export_credit_debit_note_pdf import generate_credit_debit_note_pdf
        from services.excel.pdf_theme import Brand

        brand = Brand(name="Acme Logistics", address="Apapa, Lagos", phone="+2348000000000", email="fin@acme.test")
        buf = generate_credit_debit_note_pdf(
            brand,
            {
                "note_number": "ACME-CN-202612-0001",
                "note_type": "credit_note",
                "amount_ngn": Decimal("75000.00"),
                "reason": "CBM over-measurement correction",
                "customer_name": "Adaeze Okonkwo",
                "customer_phone": "+2348011111111",
                "invoice_number": "INV-2026-001",
                "container_number": "MSCU1234567",
                "invoice_total_ngn": Decimal("400000.00"),
                "balance_ngn": Decimal("0.00"),
                "issued_by_name": "Kemi Finance",
                "issued_at": "2026-12-12T10:00:00Z",
            },
        )
        raw = buf.getvalue()
        assert raw.startswith(b"%PDF-")
        assert len(raw) > 1000


class TestPeriodCloseServiceUnitCoverage:
    def test_period_lifecycle_tax_summary_and_erp_formats(self) -> None:
        from services.billing import period_close
        from shared.tenant_context import TenantContext, UserRole

        fm_ctx = TenantContext(tenant_id=TENANT_ID, user_id=FM_ID, role=UserRole.FINANCE_MANAGER)
        admin_ctx = TenantContext(tenant_id=TENANT_ID, user_id=ADMIN_ID, role=UserRole.TENANT_ADMIN)

        with patch.object(
            period_close,
            "execute_with_tenant",
            return_value=[{"id": "p1", "period_year": 2026, "period_month": 11, "status": "closed"}],
        ):
            listed = period_close.list_periods(TENANT_ID, year=2026)
            assert listed["items"][0]["period"] == "2026-11"

        with (
            patch.object(
                period_close,
                "execute_with_tenant",
                side_effect=[
                    [],
                    [{"pending_claims": 0, "open_unapplied_receipts": 0, "pending_reversals": 0, "draft_container_costs": 0}],
                ],
            ),
            patch.object(period_close, "execute_write_with_tenant", return_value={"id": "p1", "status": "closed"}),
            patch.object(period_close, "log_audit"),
        ):
            closed = period_close.close_period(TENANT_ID, "2026-11", period_close.ClosePeriodRequest(notes="Done"), ctx=fm_ctx)
            assert closed["status"] == "closed"

        with (
            patch.object(period_close, "execute_with_tenant", return_value=[{"id": "p1", "status": "closed"}]),
            patch.object(period_close, "execute_write_with_tenant", return_value={"id": "p1", "status": "open"}),
            patch.object(period_close, "log_audit"),
        ):
            reopened = period_close.reopen_period(
                TENANT_ID, "2026-11", period_close.ReopenPeriodRequest(reason="Late clearing receipt"), ctx=admin_ctx
            )
            assert reopened["status"] == "open"

        with patch.object(
            period_close,
            "execute_with_tenant",
            side_effect=[
                [{"gross_service_revenue_ngn": Decimal("2000000"), "invoice_count": 4}],
                [{"credit_notes_ngn": Decimal("100000"), "debit_notes_ngn": Decimal("0")}],
                [
                    {
                        "category": "customs_duty",
                        "is_pass_through_duty": True,
                        "total_ngn": Decimal("400000"),
                        "wht_ngn": Decimal("0"),
                    },
                    {
                        "category": "clearing_agent",
                        "is_pass_through_duty": False,
                        "total_ngn": Decimal("200000"),
                        "wht_ngn": Decimal("10000"),
                    },
                ],
                [{"status": "open"}],
            ],
        ):
            tax = period_close.get_tax_summary(TENANT_ID, "2026-12")
            assert tax["taxable_revenue_base_ngn"] == "1500000.00"
            assert tax["output_vat_ngn"] == "112500.00"
            assert tax["wht_payable_ngn"] == "10000.00"

        with patch.object(
            period_close,
            "execute_with_tenant",
            side_effect=[
                [
                    {
                        "id": "b1",
                        "invoice_number": "INV-1",
                        "total_ngn": Decimal("500000"),
                        "created_at": "2026-12-01",
                        "customer_name": "Ada",
                    }
                ],
                [
                    {
                        "id": "p1",
                        "amount_ngn": Decimal("500000"),
                        "payment_method": "bank_transfer",
                        "reference_number": "REF-1",
                        "created_at": "2026-12-02",
                        "invoice_number": "INV-1",
                        "customer_name": "Ada",
                    }
                ],
                [
                    {
                        "note_number": "ACME-CN-202612-0001",
                        "note_type": "credit_note",
                        "amount_ngn": Decimal("50000"),
                        "reason": "Adjustment",
                        "issued_at": "2026-12-03",
                        "customer_name": "Ada",
                    }
                ],
                [
                    {
                        "id": "c1",
                        "category": "clearing_agent",
                        "vendor_name": "Apapa Ltd",
                        "description": "Clearing",
                        "amount_ngn": Decimal("100000"),
                        "is_pass_through_duty": False,
                        "wht_rate_pct": Decimal("5"),
                        "created_at": "2026-12-04",
                        "container_number": "MSCU1",
                    }
                ],
            ],
        ):
            journal = period_close.build_erp_journal_entries(TENANT_ID, "2026-12")
            assert sum(Decimal(r["debit"]) for r in journal) == sum(Decimal(r["credit"]) for r in journal)
