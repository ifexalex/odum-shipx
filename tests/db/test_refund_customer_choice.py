"""The customer's refund choice against real Postgres, as the application role (journey audit Phase 1c, JD-3; CU-09).

Covers the SQL the unit tests stub: the one-time choice (bank details encrypted at rest, a second answer and one after
staff review change nothing), the customer's refund list filtered by invoice, and the debt check reading the shared
exposure.
"""

import uuid
from decimal import Decimal
from unittest.mock import patch

import pytest

from tests.db.support import _make_invoice

pytestmark = pytest.mark.db


def _refund(admin, world, billing_id: str, *, status: str = "pending_review", customer: int = 0) -> str:
    refund_id = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO refund_request (id, tenant_id, customer_id, billing_id, refund_type, amount_ngn, reason, status) "
            "VALUES (%s, %s, %s, %s, 'overpayment', 12500, 'Overpayment', %s)",
            (refund_id, world["tenant"], world["customers"][customer], billing_id, status),
        )
    return refund_id


_BANK = {
    "customer_choice": "immediate_refund",
    "bank_name": "Zenith Bank",
    "account_number": "0123456789",
    "account_name": "Ngozi Adeyemi",
}


class TestRecordCustomerChoice:
    def test_the_choice_is_stored_once_with_the_account_encrypted(self, admin, world) -> None:
        from services.refunds import repository as repo

        refund_id = _refund(admin, world, _make_invoice(admin, world))

        # The repository must route both PII fields through encryption (KMS is not available here, so stand it in).
        with patch.object(repo, "encrypt_field", side_effect=lambda v: None if v is None else f"enc:{v}"):
            row = repo.record_customer_choice(world["tenant"], refund_id, _BANK)
        assert row["customer_choice"] == "immediate_refund" and row["customer_choice_at"] is not None

        with admin.cursor() as cur:
            cur.execute("SELECT account_number, account_name FROM refund_request WHERE id = %s", (refund_id,))
            stored = cur.fetchone()
        assert stored[0] == "enc:0123456789" and stored[1] == "enc:Ngozi Adeyemi"  # never the plaintext

        again = repo.record_customer_choice(world["tenant"], refund_id, {"customer_choice": "credit_next_shipment"})
        assert again == {}
        assert repo.get_refund_request_by_id(world["tenant"], refund_id)["customer_choice"] == "immediate_refund"

    def test_a_refund_staff_have_reviewed_takes_no_choice(self, admin, world) -> None:
        from services.refunds import repository as repo

        refund_id = _refund(admin, world, _make_invoice(admin, world), status="pending_approval")
        assert repo.record_customer_choice(world["tenant"], refund_id, {"customer_choice": "credit_next_shipment"}) == {}


class TestCustomerRefundList:
    def test_filtered_by_invoice_and_scoped_to_the_customer(self, admin, world) -> None:
        from services.refunds import repository as repo

        first = _make_invoice(admin, world)
        second = _make_invoice(admin, world, index=1)
        mine = _refund(admin, world, first)
        _refund(admin, world, second, customer=1)

        rows, _, _ = repo.list_refund_requests(
            world["tenant"], {"customer_id": world["customers"][0], "billing_id": first}, limit=50
        )
        assert [str(r["id"]) for r in rows] == [mine]
        assert rows[0]["customer_choice_at"] is None
        rows, _, _ = repo.list_refund_requests(world["tenant"], {"customer_id": world["customers"][0], "billing_id": second})
        assert rows == []


class TestDebtCheck:
    def test_open_invoices_are_the_shared_exposure(self, admin, world) -> None:
        from services.refunds import repository as repo

        _make_invoice(admin, world, total="40000.00")
        assert repo.get_unpaid_billing_totals_for_customer(world["tenant"], world["customers"][0]) == Decimal("40000.00")
