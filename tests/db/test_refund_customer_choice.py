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
        """A carried-over invoice is counted once (on its target), never on both source and target (NS-03)."""
        from services.billing import repository as billing_repo
        from services.refunds import repository as repo
        from tests.db.support import INVOICE_PREFIX, _invoice_data

        source = _make_invoice(admin, world, total="40000.00")
        target_row, created = billing_repo.create_invoice(
            world["tenant"],
            _invoice_data(world["tenant"], world["customers"][0], world["containers"][1], total="90000.00"),
            INVOICE_PREFIX,
            [],
            [],
        )
        assert created
        target = str(target_row["id"])
        with admin.cursor() as cur:
            cur.execute("UPDATE billing SET status = 'released_with_outstanding' WHERE id = %s", (source,))
            cur.execute(
                """
                INSERT INTO carryover_ledger (
                    id, tenant_id, customer_id, source_billing_id, target_billing_id,
                    carryover_amount_ngn, status, applied_at
                ) VALUES (%s, %s, %s, %s, %s, 40000.00, 'applied', NOW())
                """,
                (str(uuid.uuid4()), world["tenant"], world["customers"][0], source, target),
            )
        # Without debt_moved_sql exclusion this would double-count 40,000 + 90,000 = 130,000.
        assert repo.get_unpaid_billing_totals_for_customer(world["tenant"], world["customers"][0]) == Decimal("90000.00")


class TestApprovedRejectionRestoresBilling:
    def test_rejecting_approved_overpayment_refund_reopens_overpaid_invoice(self, admin, world) -> None:
        from services.refunds import repository as repo

        billing_id = _make_invoice(admin, world, total="50000.00")
        with admin.cursor() as cur:
            cur.execute("UPDATE billing SET amount_paid_ngn = 62500.00, status = 'overpaid' WHERE id = %s", (billing_id,))
        refund_id = _refund(admin, world, billing_id, status="pending_approval")

        approved = repo.approve_refund_and_adjust_billing(
            world["tenant"],
            refund_id,
            "approved",
            extra={"customer_choice": "immediate_refund", "amount_approved_ngn": Decimal("12500.00")},
            billing_id=billing_id,
            reduction_ngn=Decimal("12500.00"),
        )
        assert approved["status"] == "approved"
        assert Decimal(str(approved["settled_billing_ngn"])) == Decimal("12500.00")
        b_after_approve = repo.get_billing_by_id(world["tenant"], billing_id)
        assert b_after_approve is not None
        assert b_after_approve["status"] == "paid"
        assert Decimal(str(b_after_approve["amount_paid_ngn"])) == Decimal("50000.00")

        rejected = repo.reject_refund_and_restore_billing(
            world["tenant"],
            refund_id,
            extra={"rejection_reason": "Replaced before payout"},
            expected_status="approved",
            billing_id=billing_id,
            restore_ngn=Decimal(str(approved["settled_billing_ngn"])),
        )
        assert rejected["status"] == "rejected"
        assert Decimal(str(rejected["settled_billing_ngn"])) == Decimal("0")
        b_after_reject = repo.get_billing_by_id(world["tenant"], billing_id)
        assert b_after_reject is not None
        assert b_after_reject["status"] == "overpaid"
        assert Decimal(str(b_after_reject["amount_paid_ngn"])) == Decimal("62500.00")


class TestStaffBankDetailsUpdate:
    def test_updates_encrypted_bank_details_on_approved_refund_and_blocks_processed(self, admin, world) -> None:
        from services.refunds import repository as repo

        refund_id = _refund(admin, world, _make_invoice(admin, world), status="approved")
        with patch.object(repo, "encrypt_field", side_effect=lambda v: None if v is None else f"enc:{v}"):
            # Without reset_approval=True, an approved refund is locked against silent bank edits (G2).
            assert (
                repo.update_refund_bank_details(
                    world["tenant"],
                    refund_id,
                    bank_name="GTBank",
                    account_number="9876543210",
                    account_name="Ngozi Adeyemi",
                )
                == {}
            )
            # With reset_approval=True (FM/TA), bank details update and status atomically resets to pending_approval.
            updated = repo.update_refund_bank_details(
                world["tenant"],
                refund_id,
                bank_name="GTBank",
                account_number="9876543210",
                account_name="Ngozi Adeyemi",
                reset_approval=True,
            )
        assert updated["bank_name"] == "GTBank"
        assert updated["status"] == "pending_approval"
        with admin.cursor() as cur:
            cur.execute("SELECT account_number, account_name FROM refund_request WHERE id = %s", (refund_id,))
            stored = cur.fetchone()
        assert stored[0] == "enc:9876543210" and stored[1] == "enc:Ngozi Adeyemi"

        repo.update_refund_status(world["tenant"], refund_id, "approved", expected_status="pending_approval")
        repo.update_refund_status(world["tenant"], refund_id, "processed", expected_status="approved")
        assert (
            repo.update_refund_bank_details(
                world["tenant"],
                refund_id,
                bank_name="Access Bank",
                account_number="1111111111",
                account_name="Other",
                reset_approval=True,
            )
            == {}
        )


class TestUnquotedDvaSurplusLock:
    def test_explicit_overpayment_choice_stamps_customer_choice_at(self, admin, world) -> None:
        from services.payment_release import repository as pay_repo

        billing_id = _make_invoice(admin, world, total="50000.00")
        recorded = pay_repo.record_payment(
            world["tenant"],
            billing_id,
            Decimal("60000.00"),
            {"payment_method": "bank_transfer", "reference_number": "dva-surplus-1", "payment_date": "2026-12-09"},
            tolerance=Decimal("0.01"),
            gateway_transaction_id="dva-surplus-tx-1",
            overpayment_choice="credit_next_shipment",
        )
        assert recorded is not None and recorded.overpayment_refund_id is not None
        with admin.cursor() as cur:
            cur.execute(
                "SELECT customer_choice, customer_choice_at FROM refund_request WHERE id = %s",
                (recorded.overpayment_refund_id,),
            )
            row = cur.fetchone()
        assert row[0] == "credit_next_shipment" and row[1] is not None
