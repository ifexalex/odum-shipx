"""Real-Postgres DB tests for Finance Phase 2 (migration 116): DVA unapplied receipts,
payment reversals (atomic ledger + invoice reopening + RLS + SoD), and cashbook/payout exports.
"""

from decimal import Decimal
from unittest.mock import patch

import psycopg2
import pytest

from shared.exceptions import DuplicateResourceError, SelfApprovalForbiddenError
from shared.tenant_context import TenantContext, UserRole
from tests.db.support import _make_invoice, _rows


def _pay(world, billing_id: str, amount: str) -> None:
    from datetime import date

    from services.payment_release import repository as pay_repo

    pay_repo.record_payment(
        world["tenant"],
        billing_id,
        Decimal(amount),
        {
            "payment_method": "bank_transfer",
            "reference_number": "PAY-TEST",
            "payment_date": date.today(),
            "recorded_by": world["user"],
        },
        Decimal("1.00"),
        receipt_prefix="TST-RCT-20261212",
    )


def _ctx(world, role: UserRole, user_id: str | None = None) -> TenantContext:
    return TenantContext(tenant_id=world["tenant"], user_id=user_id or world["user"], role=role)


def _second_staff(admin, world, role: str = "finance_manager") -> str:
    import uuid

    uid = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant_user (id, tenant_id, email, full_name, role) VALUES (%s, %s, %s, 'Second Finance', %s)",
            (uid, world["tenant"], f"fin-{uid[:8]}@test.local", role),
        )
    return uid


class TestPaymentReversalAtomic:
    def test_reversal_reopens_paid_invoice_and_blocks_double_reversal(self, admin, world) -> None:
        from services.payment_release import reconciliation
        from services.payment_release.models import CreatePaymentReversalRequest

        billing_id = _make_invoice(admin, world, total=Decimal("100000.00"))
        _pay(world, billing_id, "100000.00")
        [(payment_id,)] = _rows(
            admin, "SELECT id FROM payment_record WHERE tenant_id = %s AND billing_id = %s", (world["tenant"], billing_id)
        )
        [(status_before, paid_before)] = _rows(admin, "SELECT status, amount_paid_ngn FROM billing WHERE id = %s", (billing_id,))
        assert status_before == "paid" and paid_before == Decimal("100000.00")

        fm_id = _second_staff(admin, world, "finance_manager")
        acct_ctx = _ctx(world, UserRole.ACCOUNTING_STAFF)
        fm_ctx = _ctx(world, UserRole.FINANCE_MANAGER, user_id=fm_id)

        with patch.object(reconciliation, "notify_staff"):
            req = reconciliation.request_payment_reversal(
                world["tenant"],
                str(payment_id),
                CreatePaymentReversalRequest(reason="Wrong customer invoice credited"),
                ctx=acct_ctx,
            )

        # Duplicate reversal request on the same payment is blocked.
        with pytest.raises(DuplicateResourceError):
            reconciliation.request_payment_reversal(
                world["tenant"],
                str(payment_id),
                CreatePaymentReversalRequest(reason="Second attempt"),
                ctx=acct_ctx,
            )

        # Approving atomically posts negative payment_record and reopens invoice to unpaid.
        approved = reconciliation.approve_payment_reversal(world["tenant"], str(req["id"]), ctx=fm_ctx)
        assert approved["reversal"]["status"] == "approved"
        assert Decimal(str(approved["reversing_payment"]["amount_ngn"])) == Decimal("-100000.00")
        assert approved["billing"]["status"] == "unpaid"

        [(status_after, paid_after, bal_after)] = _rows(
            admin, "SELECT status, amount_paid_ngn, balance_ngn FROM billing WHERE id = %s", (billing_id,)
        )
        assert status_after == "unpaid"
        assert paid_after == Decimal("0.00")
        assert bal_after == Decimal("100000.00")

        # Ledger retains BOTH original (+100k) and reversing (-100k) rows.
        ledger_rows = _rows(
            admin,
            "SELECT amount_ngn, reversal_of_payment_id FROM payment_record WHERE billing_id = %s ORDER BY created_at ASC",
            (billing_id,),
        )
        assert len(ledger_rows) == 2
        assert ledger_rows[0][0] == Decimal("100000.00") and ledger_rows[0][1] is None
        assert ledger_rows[1][0] == Decimal("-100000.00") and str(ledger_rows[1][1]) == str(payment_id)

    def test_finance_manager_self_approval_blocked_in_db_flow(self, admin, world) -> None:
        from services.payment_release import reconciliation
        from services.payment_release.models import CreatePaymentReversalRequest

        billing_id = _make_invoice(admin, world, total=Decimal("50000.00"))
        _pay(world, billing_id, "20000.00")
        [(payment_id,)] = _rows(
            admin, "SELECT id FROM payment_record WHERE tenant_id = %s AND billing_id = %s", (world["tenant"], billing_id)
        )
        fm_id = _second_staff(admin, world, "finance_manager")
        fm_ctx = _ctx(world, UserRole.FINANCE_MANAGER, user_id=fm_id)

        with patch.object(reconciliation, "notify_staff"):
            req = reconciliation.request_payment_reversal(
                world["tenant"],
                str(payment_id),
                CreatePaymentReversalRequest(reason="Bank transfer bounced"),
                ctx=fm_ctx,
            )

        with pytest.raises(SelfApprovalForbiddenError):
            reconciliation.approve_payment_reversal(world["tenant"], str(req["id"]), ctx=fm_ctx)


class TestUnappliedReceiptAllocationAndRefund:
    def _seed_unapplied(self, admin, world, amount: Decimal = Decimal("40000.00")) -> str:
        with admin.cursor() as cur:
            cur.execute(
                """
                INSERT INTO dva_unapplied_receipt (
                    tenant_id, customer_id, gateway_transaction_id, payment_reference,
                    amount_ngn, reason, status
                ) VALUES (%s, %s, %s, 'DVA-TEST-REF', %s, 'no_quote', 'open')
                RETURNING id
                """,
                (world["tenant"], world["customers"][0], f"gw-tx-{amount}", amount),
            )
            return str(cur.fetchone()[0])

    def test_allocate_unapplied_receipt_pays_invoice_and_links_payment(self, admin, world) -> None:
        from services.payment_release import reconciliation
        from services.payment_release.models import AllocateUnappliedReceiptRequest

        billing_id = _make_invoice(admin, world, total=Decimal("40000.00"))
        receipt_id = self._seed_unapplied(admin, world, Decimal("40000.00"))

        with (
            patch.object(reconciliation, "publish_event"),
            patch.object(reconciliation, "notify_customer"),
        ):
            res = reconciliation.allocate_unapplied_receipt(
                world["tenant"],
                receipt_id,
                AllocateUnappliedReceiptRequest(billing_id=billing_id, notes="Matched transfer"),
                ctx=_ctx(world, UserRole.ACCOUNTING_STAFF),
            )

        assert res["receipt"]["status"] == "allocated"
        assert str(res["receipt"]["allocated_billing_id"]) == billing_id
        assert res["payment"]["new_payment_status"] == "paid"

        [(b_status, b_paid)] = _rows(admin, "SELECT status, amount_paid_ngn FROM billing WHERE id = %s", (billing_id,))
        assert b_status == "paid" and b_paid == Decimal("40000.00")

    def test_refund_unapplied_receipt_creates_refund_and_links_id(self, admin, world) -> None:
        from services.payment_release import reconciliation
        from services.payment_release.models import RefundUnappliedReceiptRequest

        receipt_id = self._seed_unapplied(admin, world, Decimal("25000.00"))
        with patch.object(reconciliation, "notify_customer"):
            res = reconciliation.refund_unapplied_receipt(
                world["tenant"],
                receipt_id,
                RefundUnappliedReceiptRequest(notes="Customer overpaid with no open invoice"),
                ctx=_ctx(world, UserRole.ACCOUNTING_STAFF),
            )

        assert res["receipt"]["status"] == "refunded"
        assert str(res["receipt"]["refund_request_id"]) == str(res["refund_request"]["id"])
        [(ref_amt, ref_status)] = _rows(
            admin, "SELECT amount_ngn, status FROM refund_request WHERE id = %s", (res["refund_request"]["id"],)
        )
        assert ref_amt == Decimal("25000.00") and ref_status == "pending_review"


class TestPhase2ExportQueries:
    def test_cashbook_and_payout_batch_queries_return_expected_rows(self, admin, world) -> None:
        from services.excel import repository as excel_repo
        from services.refunds import repository as refund_repo

        billing_id = _make_invoice(admin, world, total=Decimal("80000.00"))
        _pay(world, billing_id, "80000.00")

        cashbook_rows, truncated = excel_repo.get_cashbook_payments(world["tenant"], {})
        assert not truncated
        assert len(cashbook_rows) == 1
        assert cashbook_rows[0]["entry_type"] == "Receipt"
        assert Decimal(str(cashbook_rows[0]["amount_ngn"])) == Decimal("80000.00")

        with patch.object(refund_repo, "encrypt_field", side_effect=lambda v: None if v is None else f"enc:{v}"):
            refund_id = refund_repo.create_refund_request(
                world["tenant"],
                {
                    "tenant_id": world["tenant"],
                    "customer_id": world["customers"][0],
                    "billing_id": billing_id,
                    "damage_claim_id": None,
                    "refund_type": "overpayment",
                    "amount_ngn": Decimal("15000.00"),
                    "reason": "Overpayment payout test",
                    "status": "approved",
                    "customer_choice": "immediate_refund",
                    "requested_by": world["user"],
                    "bank_name": "GTBank",
                    "account_number": "0123456789",
                    "account_name": "Ngozi Adeyemi",
                },
            )["id"]

        with patch(
            "shared.encryption.decrypt_field", side_effect=lambda v: v[4:] if isinstance(v, str) and v.startswith("enc:") else v
        ):
            payout_rows, payout_trunc = excel_repo.get_approved_bank_refunds_for_payout(world["tenant"])
        assert not payout_trunc
        assert len(payout_rows) == 1
        assert str(payout_rows[0]["id"]) == str(refund_id)
        assert payout_rows[0]["account_number"] == "0123456789"
        assert payout_rows[0]["bank_name"] == "GTBank"

        # Verify payment_reversal_request enforces reason length CHECK constraint at DB level
        with pytest.raises(psycopg2.errors.CheckViolation), admin.cursor() as cur:
            cur.execute(
                """
                INSERT INTO payment_reversal_request (
                    tenant_id, payment_record_id, billing_id, amount_ngn, reason, requested_by
                ) VALUES (%s, %s, %s, 1000, 'x', %s)
                """,
                (world["tenant"], cashbook_rows[0]["id"], billing_id, world["user"]),
            )
