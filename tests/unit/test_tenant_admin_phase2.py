"""Unit tests for Tenant Admin Console Phase 2 (TC-06 through TC-10).

Covers:
  - TC-06: Receivables ageing buckets (0-30, 31-60, 61-90, 90+) and debtors matching open invoice totals.
  - TC-07: Customer running-balance statement & PDF rendering in pdf_theme.
  - TC-08 & TC-09: Dedicated Admin Dashboard KPIs, 12-week trend, and all attention rules.
  - TC-10: Customer internal notes CRUD and authorization (author or tenant_admin delete).
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import patch

import pytest

from shared.exceptions import InsufficientPermissionsError
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "11111111-1111-1111-1111-111111111111"
ADMIN_ID = "22222222-2222-2222-2222-222222222222"
STAFF_ID = "33333333-3333-3333-3333-333333333333"
OTHER_STAFF_ID = "66666666-6666-6666-6666-666666666666"
CUSTOMER_ID = "44444444-4444-4444-4444-444444444444"


def _ctx(role: UserRole, user_id: str = ADMIN_ID) -> TenantContext:
    return TenantContext(
        tenant_id=TENANT_ID,
        user_id=user_id,
        role=role,
        roles=frozenset({role}),
    )


class TestTC06Receivables:
    def test_ageing_buckets_sum_to_open_invoice_totals(self) -> None:
        from services.billing import receivables

        today = date(2026, 11, 28)
        invoices = [
            {
                "id": "b1",
                "customer_id": CUSTOMER_ID,
                "invoice_number": "INV-1",
                "balance_ngn": Decimal("100000"),
                "total_ngn": Decimal("100000"),
                "amount_paid_ngn": Decimal("0"),
                "status": "unpaid",
                "created_at": datetime(2026, 11, 18, tzinfo=UTC),  # 10 days -> 0_30
                "customer_name": "Ibrahim Musa",
                "customer_phone": "+2348011111111",
                "credit_limit_ngn": Decimal("250000"),
                "credit_terms_days": 14,
            },
            {
                "id": "b2",
                "customer_id": CUSTOMER_ID,
                "invoice_number": "INV-2",
                "balance_ngn": Decimal("200000"),
                "total_ngn": Decimal("250000"),
                "amount_paid_ngn": Decimal("50000"),
                "status": "partially_paid",
                "created_at": datetime(2026, 10, 10, tzinfo=UTC),  # 49 days -> 31_60
                "customer_name": "Ibrahim Musa",
                "customer_phone": "+2348011111111",
                "credit_limit_ngn": Decimal("250000"),
                "credit_terms_days": 14,
            },
            {
                "id": "b3",
                "customer_id": "55555555-5555-5555-5555-555555555555",
                "invoice_number": "INV-3",
                "balance_ngn": Decimal("350000"),
                "total_ngn": Decimal("350000"),
                "amount_paid_ngn": Decimal("0"),
                "status": "released_with_outstanding",
                "created_at": datetime(2026, 8, 1, tzinfo=UTC),  # 119 days -> 90_plus
                "customer_name": "Ngozi Adeyemi",
                "customer_phone": "+2348022222222",
                "credit_limit_ngn": None,
                "credit_terms_days": None,
            },
        ]
        credits = [
            {
                "customer_id": "55555555-5555-5555-5555-555555555555",
                "credit_count": 1,
                "credit_amount_ngn": Decimal("350000"),
                "earliest_due_date": date(2026, 11, 1),
            }
        ]
        payments = [
            {"customer_id": CUSTOMER_ID, "last_payment_at": datetime(2026, 10, 15, tzinfo=UTC)},
        ]

        with (
            patch("services.billing.receivables.execute_with_tenant", side_effect=[invoices, credits, payments]),
            patch(
                "services.billing.receivables.resolve_policy_for_date",
                return_value={"default_credit_limit_ngn": 0, "default_credit_terms_days": 14},
            ),
        ):
            res = receivables.get_receivables(TENANT_ID, as_of_date=today)

        assert Decimal(res["total_outstanding_ngn"]) == Decimal("650000")
        bucket_sum = sum((Decimal(b["amount_ngn"]) for b in res["buckets"]), Decimal("0"))
        assert bucket_sum == Decimal("650000")
        by_key = {b["key"]: b for b in res["buckets"]}
        assert Decimal(by_key["0_30"]["amount_ngn"]) == Decimal("100000")
        assert Decimal(by_key["31_60"]["amount_ngn"]) == Decimal("200000")
        assert Decimal(by_key["61_90"]["amount_ngn"]) == Decimal("0")
        assert Decimal(by_key["90_plus"]["amount_ngn"]) == Decimal("350000")

        # Highest debtor first
        assert res["debtors"][0]["customer_name"] == "Ngozi Adeyemi"
        assert res["debtors"][0]["past_due_credit"] is True
        assert res["debtors"][1]["customer_name"] == "Ibrahim Musa"
        assert res["debtors"][1]["over_limit"] is True  # 300k > 250k limit


class TestTC07CustomerStatement:
    def test_running_balance_reconciles_invoices_payments_and_credits(self) -> None:
        from services.excel.export_statement_pdf import generate_statement_pdf
        from services.excel.pdf_theme import Brand
        from services.tenant_management import statement

        cust = {
            "id": CUSTOMER_ID,
            "name": "Ibrahim Musa",
            "email": "ibrahim@example.com",
            "phone": "+2348011111111",
            "credit_summary": {"effective_credit_limit_ngn": "500000", "effective_credit_terms_days": 14},
        }
        billings = [
            {
                "id": "b1",
                "invoice_number": "INV-001",
                "total_ngn": Decimal("200000"),
                "amount_paid_ngn": Decimal("120000"),
                "credits_applied_ngn": Decimal("20000"),
                "balance_ngn": Decimal("60000"),
                "status": "partially_paid",
                "created_at": datetime(2026, 11, 1, tzinfo=UTC),
                "container_number": "ACME001",
            }
        ]
        payments = [
            {
                "id": "p1",
                "billing_id": "b1",
                "amount_ngn": Decimal("120000"),
                "payment_method": "bank_transfer",
                "reference_number": "REF-1",
                "receipt_number": "RCP-001",
                "created_at": datetime(2026, 11, 5, tzinfo=UTC),
                "invoice_number": "INV-001",
            }
        ]
        credits = [
            {
                "id": "cr1",
                "billing_id": "b1",
                "amount_ngn": Decimal("20000"),
                "created_at": datetime(2026, 11, 6, tzinfo=UTC),
                "invoice_number": "INV-001",
            }
        ]
        refunds: list[dict[str, Any]] = []

        with (
            patch.object(statement.cust_service, "get_customer", return_value=cust),
            patch(
                "services.tenant_management.statement.execute_with_tenant",
                side_effect=[billings, payments, credits, refunds],
            ),
        ):
            res = statement.get_customer_statement(TENANT_ID, CUSTOMER_ID)

        assert res["summary"]["closing_balance_ngn"] == "60000"
        assert res["summary"]["open_invoice_balance_ngn"] == "60000"
        assert [e["running_balance_ngn"] for e in res["entries"]] == ["200000", "80000", "60000"]

        # PDF generation produces a valid PDF stream
        pdf_buf = generate_statement_pdf(Brand(name="Acme Freight", color="#1a3a5c"), res)
        assert pdf_buf.getvalue().startswith(b"%PDF")


class TestTC08AndTC09AdminDashboard:
    def test_attention_rules_fire_and_weekly_trend_has_12_weeks(self) -> None:
        from services.tenant_management import dashboard

        db_side_effects = [
            [
                {
                    "billed_this_month_ngn": Decimal("1200000"),
                    "outstanding_ngn": Decimal("450000"),
                    "overdue_30d_ngn": Decimal("200000"),
                    "overdue_30d_count": 2,
                }
            ],
            [{"collected_this_month_ngn": Decimal("800000")}],
            [{"active": 42}],
            [{"open_claims": 1}],
            [],  # billed_weeks
            [],  # collected_weeks
            [{"cnt": 1, "total_ngn": Decimal("150000")}],  # past credit
            [{"cnt": 2}],  # disputes near SLA
            [{"cnt": 3}],  # pending staff invites
        ]
        with (
            patch("services.tenant_management.dashboard.execute_with_tenant", side_effect=db_side_effects),
            patch.object(
                dashboard.tenant_approvals,
                "get_tenant_approvals",
                return_value={"counts": {"total": 3, "credit_release": 1, "refund": 1, "claim": 1, "announcement": 0}},
            ),
            patch(
                "services.tenant_management.dashboard.get_effective_dollar_rate",
                return_value={"rate": Decimal("1600"), "rate_source": "last_known"},
            ),
            patch.object(
                dashboard.platform_service,
                "get_tenant_quota",
                return_value={"limits": {"users": {"used": 9, "max": 10}, "containers_per_month": {"used": 2, "max": 20}}},
            ),
        ):
            res = dashboard.get_admin_dashboard(TENANT_ID, actor_id=ADMIN_ID)

        assert res["kpis"]["approvals_waiting"] == 3
        assert res["kpis"]["active_customers"] == 42
        assert len(res["weekly_trend"]) == 12
        codes = {a["code"] for a in res["attention"]}
        assert {
            "overdue_invoices",
            "credit_due_passed",
            "disputes_near_sla",
            "stale_fx_rate",
            "plan_limit_users",
            "pending_staff_invites",
            "open_claims",
        } <= codes


class TestTC10CustomerNotes:
    def test_delete_note_allows_author_or_admin_and_blocks_other_staff(self) -> None:
        from services.tenant_management import statement

        note_row = {"id": "n1", "author_id": STAFF_ID}
        with patch("services.tenant_management.statement.execute_with_tenant", return_value=[note_row]):
            with pytest.raises(InsufficientPermissionsError):
                statement.delete_customer_note(
                    TENANT_ID, CUSTOMER_ID, "n1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF, OTHER_STAFF_ID)
                )

        with (
            patch("services.tenant_management.statement.execute_with_tenant", return_value=[note_row]),
            patch("services.tenant_management.statement.execute_write_with_tenant", return_value={"id": "n1"}),
            patch("services.tenant_management.statement.log_audit") as mock_audit,
        ):
            statement.delete_customer_note(TENANT_ID, CUSTOMER_ID, "n1", ctx=_ctx(UserRole.TENANT_ADMIN, ADMIN_ID))
        mock_audit.assert_called_once()

    def test_handler_routes_for_receivables_statement_dashboard_and_notes(self) -> None:
        from services.billing import handler as billing_handler
        from services.excel import handler as excel_handler
        from services.tenant_management import handler as tm_handler

        admin_ctx = _ctx(UserRole.TENANT_ADMIN)
        with (
            patch("services.billing.handler.get_tenant_context", return_value=admin_ctx),
            patch("services.billing.handler.record_usage"),
            patch("shared.tier_limits.get_tenant_tier", return_value="enterprise"),
            patch("services.billing.receivables.get_receivables", return_value={"buckets": [], "debtors": []}),
        ):
            r_rec = billing_handler.lambda_handler(
                {"requestContext": {"http": {"method": "GET", "path": "/v1/billing/receivables"}}}, {}
            )
        assert r_rec["statusCode"] == 200

        with (
            patch("services.excel.handler.get_tenant_context", return_value=admin_ctx),
            patch("services.excel.handler.record_usage"),
            patch("shared.tier_limits.get_tenant_tier", return_value="enterprise"),
            patch("services.excel.service.export_customer_statement_pdf", return_value={"download_url": "https://x"}),
            patch("services.excel.service.export_receivables_list", return_value={"download_url": "https://y"}),
        ):
            r_pdf = excel_handler.lambda_handler(
                {"requestContext": {"http": {"method": "GET", "path": f"/v1/customers/{CUSTOMER_ID}/statement/pdf"}}}, {}
            )
            r_exp = excel_handler.lambda_handler(
                {"requestContext": {"http": {"method": "GET", "path": "/v1/billing/receivables/export"}}}, {}
            )
        assert r_pdf["statusCode"] == 200
        assert r_exp["statusCode"] == 200

        with (
            patch("services.tenant_management.handler.get_tenant_context", return_value=admin_ctx),
            patch("services.tenant_management.handler.check_idempotency", return_value=None),
            patch("services.tenant_management.handler.store_idempotency"),
            patch("services.tenant_management.handler.record_usage"),
            patch("shared.tier_limits.get_tenant_tier", return_value="enterprise"),
            patch("services.tenant_management.service.get_admin_dashboard", return_value={"kpis": {}}),
            patch("services.tenant_management.service.get_customer_statement", return_value={"entries": []}),
            patch("services.tenant_management.service.list_customer_notes", return_value=[]),
            patch("services.tenant_management.service.create_customer_note", return_value={"id": "n1", "body": "Hi"}),
            patch("services.tenant_management.service.delete_customer_note", return_value=None),
        ):
            r_dash = tm_handler.lambda_handler(
                {"requestContext": {"http": {"method": "GET", "path": "/v1/tenant/dashboard"}}}, {}
            )
            r_stmt = tm_handler.lambda_handler(
                {"requestContext": {"http": {"method": "GET", "path": f"/v1/customers/{CUSTOMER_ID}/statement"}}}, {}
            )
            r_notes = tm_handler.lambda_handler(
                {"requestContext": {"http": {"method": "GET", "path": f"/v1/customers/{CUSTOMER_ID}/notes"}}}, {}
            )
            r_add = tm_handler.lambda_handler(
                {
                    "requestContext": {"http": {"method": "POST", "path": f"/v1/customers/{CUSTOMER_ID}/notes"}},
                    "body": '{"body":"Promised payment Friday"}',
                },
                {},
            )
            r_del = tm_handler.lambda_handler(
                {"requestContext": {"http": {"method": "DELETE", "path": f"/v1/customers/{CUSTOMER_ID}/notes/n1"}}},
                {},
            )
        assert r_dash["statusCode"] == 200
        assert r_stmt["statusCode"] == 200
        assert r_notes["statusCode"] == 200
        assert r_add["statusCode"] == 201
        assert r_del["statusCode"] == 204
