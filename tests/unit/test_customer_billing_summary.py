"""Customer billing totals count only what is owed, once (journey audit CU-03).

Covers the per-invoice ``amount_due_ngn``, ``GET /v1/billing/summary`` (scoping and wire shape) and the receivables
exposure that used to count an invoice released on credit twice. The SQL itself runs against Postgres in
``tests/db/test_customer_billing_summary.py``.
"""

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import patch

import pytest

from shared.exceptions import ValidationError
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
CUSTOMER_ID = "cccccccc-cccc-cccc-cccc-cccccccccccc"


def _ctx(role: UserRole, user_id: str = "user-1") -> TenantContext:
    return TenantContext(tenant_id=TENANT_ID, user_id=user_id, role=role)


class TestAmountDue:
    """``amount_due_ngn``: the balance when the invoice is owed in its own right, else 0."""

    @pytest.mark.parametrize("status", ["unpaid", "partially_paid", "released_with_outstanding"])
    def test_an_owed_invoice_is_due_its_balance(self, status: str) -> None:
        from services.billing.service import _amount_due

        assert _amount_due({"status": status, "balance_ngn": Decimal("4500.50")}) == Decimal("4500.50")

    @pytest.mark.parametrize("status", ["cancelled", "waived", "paid", "overpaid"])
    def test_an_invoice_that_owes_nothing_is_due_zero(self, status: str) -> None:
        """A cancelled or waived invoice keeps its balance (a generated column), but nothing is due on it."""
        from services.billing.service import _amount_due

        assert _amount_due({"status": status, "balance_ngn": Decimal("4500")}) == Decimal("0")

    def test_a_carried_over_invoice_is_due_zero(self) -> None:
        """The debt is owed on the invoice it moved to (CU-08), so paying it here is refused."""
        from services.billing.service import _amount_due

        row = {"status": "released_with_outstanding", "balance_ngn": Decimal("5000"), "carried_over_to_billing_id": "b2"}
        assert _amount_due(row) == Decimal("0")

    def test_a_negative_balance_is_due_zero(self) -> None:
        from services.billing.service import _amount_due

        assert _amount_due({"status": "partially_paid", "balance_ngn": Decimal("-10")}) == Decimal("0")


class TestSummaryScoping:
    _ROW = {
        "invoice_count": 3,
        "open_invoice_count": 1,
        "settled_invoice_count": 2,
        "total_billed_ngn": Decimal("30000.00"),
        "total_paid_ngn": Decimal("12000.00"),
        "amount_due_ngn": Decimal("18000.00"),
    }

    def test_a_customer_gets_their_own_totals_whatever_they_pass(self) -> None:
        from services.billing import service

        with (
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": CUSTOMER_ID}),
            patch.object(service.repo, "get_customer_billing_summary", return_value=self._ROW) as summary,
        ):
            result = service.get_customer_billing_summary(TENANT_ID, _ctx(UserRole.CUSTOMER), "someone-else")

        summary.assert_called_once_with(TENANT_ID, CUSTOMER_ID)
        assert result == {
            "invoice_count": 3,
            "open_invoice_count": 1,
            "settled_invoice_count": 2,
            "total_billed_ngn": "30000.00",
            "total_paid_ngn": "12000.00",
            "amount_due_ngn": "18000.00",
        }

    def test_a_customer_with_no_profile_gets_zeroes(self) -> None:
        from services.billing import service

        with (
            patch.object(service.repo, "get_customer_by_user_id", return_value=None),
            patch.object(service.repo, "get_customer_billing_summary") as summary,
        ):
            result = service.get_customer_billing_summary(TENANT_ID, _ctx(UserRole.CUSTOMER))

        summary.assert_not_called()
        assert result["amount_due_ngn"] == "0" and result["invoice_count"] == 0

    def test_staff_name_the_customer(self) -> None:
        from services.billing import service

        with patch.object(service.repo, "get_customer_billing_summary", return_value=self._ROW) as summary:
            service.get_customer_billing_summary(TENANT_ID, _ctx(UserRole.NIGERIA_OFFICE_STAFF), CUSTOMER_ID)
        summary.assert_called_once_with(TENANT_ID, CUSTOMER_ID)

    def test_staff_without_a_customer_are_refused(self) -> None:
        from services.billing import service

        with pytest.raises(ValidationError):
            service.get_customer_billing_summary(TENANT_ID, _ctx(UserRole.TENANT_ADMIN))

    def test_staff_with_invalid_customer_id_uuid_are_refused_422(self) -> None:
        from services.billing import service

        with pytest.raises(ValidationError):
            service.get_customer_billing_summary(TENANT_ID, _ctx(UserRole.TENANT_ADMIN), "not-a-uuid")

    def test_the_route_serves_the_summary(self) -> None:
        from services.billing import handler

        event = {
            "requestContext": {"http": {"method": "GET", "path": "/v1/billing/summary"}},
            "queryStringParameters": {"customer_id": CUSTOMER_ID},
        }
        with (
            patch("services.billing.handler.get_tenant_context", return_value=_ctx(UserRole.NIGERIA_OFFICE_STAFF)),
            patch("services.billing.handler.record_usage"),
            patch("services.billing.service.repo.get_customer_billing_summary", return_value=self._ROW) as summary,
        ):
            resp = handler.lambda_handler(event, None)

        assert resp["statusCode"] == 200
        summary.assert_called_once_with(TENANT_ID, CUSTOMER_ID)
        assert json.loads(resp["body"])["data"]["amount_due_ngn"] == "18000.00"


class TestReceivablesExposure:
    def test_an_invoice_released_on_credit_is_counted_once_against_the_limit(self) -> None:
        """Its balance and its outstanding carryover are one debt: 5,000 owed, not 10,000 (limit 8,000)."""
        from services.billing import receivables

        invoice = {
            "id": "b1",
            "customer_id": CUSTOMER_ID,
            "invoice_number": "INV-1",
            "balance_ngn": Decimal("5000"),
            "total_ngn": Decimal("5000"),
            "amount_paid_ngn": Decimal("0"),
            "status": "released_with_outstanding",
            "created_at": datetime(2026, 12, 1, tzinfo=UTC),
            "customer_name": "C",
            "customer_phone": None,
            "credit_limit_ngn": Decimal("8000"),
            "credit_terms_days": 30,
            "debt_on_credit": True,
        }
        credit = {"customer_id": CUSTOMER_ID, "credit_count": 1, "credit_amount_ngn": Decimal("5000"), "earliest_due_date": None}
        with (
            patch("services.billing.receivables.execute_with_tenant", side_effect=[[invoice], [credit], []]),
            patch("services.billing.receivables.resolve_policy_for_date", return_value={}),
        ):
            result = receivables.get_receivables(TENANT_ID, as_of_date=date(2026, 12, 8))

        (debtor,) = result["debtors"]
        assert debtor["total_owed_ngn"] == "5000"
        assert debtor["over_limit"] is False
