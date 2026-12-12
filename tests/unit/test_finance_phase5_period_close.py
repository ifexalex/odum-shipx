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
