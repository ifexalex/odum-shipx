"""The DVA webhook's bookkeeping SQL, against real Postgres as the application role (journey audit CU-01).

The service tests stub the repository; this checks the queries themselves: a held transfer is unique per transfer
(a redelivered webhook holds nothing twice), "seen" matches a multi-invoice payment's ``<id>:<n>`` parts, and a partly
paid quote is kept open for what is still owed, with no fee.
"""

import uuid
from decimal import Decimal

import pytest

from tests.db.support import _make_invoice, _rows

pytestmark = pytest.mark.db


@pytest.fixture
def dva(admin, world) -> str:
    dva_id = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO customer_virtual_account (id, tenant_id, customer_id, provider_mode, paystack_customer_code, "
            "account_number, account_name, bank_name, bank_slug, active_split_code, pending_billing_ids, "
            "pending_invoice_subtotal_ngn, pending_verification_fee_ngn, pending_total_ngn) "
            "VALUES (%s, %s, %s, 'odum_managed', 'CUS_x', %s, 'SHIPX / TEST', 'Wema Bank', 'wema-bank', 'SPL_q', "
            "'[\"b\"]'::jsonb, 50000, 1000, 51000)",
            (dva_id, world["tenant"], world["customers"][0], f"99{dva_id.replace('-', '')[:8]}"),
        )
    return dva_id


def _hold(world, dva_id: str, tx: str, amount: str = "50000.00"):
    from services.payment_release import repository as repo

    return repo.insert_dva_unapplied_receipt(
        world["tenant"],
        {
            "customer_id": world["customers"][0],
            "virtual_account_id": dva_id,
            "gateway_transaction_id": tx,
            "payment_reference": f"ref-{tx}",
            "amount_ngn": Decimal(amount),
            "reason": "no_quote",
            "detail": "test",
        },
    )


class TestUnappliedReceipts:
    def test_a_redelivered_transfer_is_held_once(self, admin, world, dva):
        assert _hold(world, dva, "tx-1") is not None
        assert _hold(world, dva, "tx-1") is None
        assert _rows(admin, "SELECT COUNT(*) FROM dva_unapplied_receipt WHERE tenant_id = %s", (world["tenant"],))[0][0] == 1

    def test_a_held_transfer_counts_as_seen(self, world, dva):
        from services.payment_release import repository as repo

        assert repo.dva_transfer_seen(world["tenant"], "tx-2") is False
        _hold(world, dva, "tx-2")
        assert repo.dva_transfer_seen(world["tenant"], "tx-2") is True

    def test_a_payment_on_the_second_invoice_of_a_bundle_counts_as_seen(self, admin, world):
        from services.payment_release import repository as repo

        billing_id = _make_invoice(admin, world)
        with admin.cursor() as cur:
            cur.execute(
                "INSERT INTO payment_record (tenant_id, billing_id, amount_ngn, payment_method, payment_date, "
                "gateway_transaction_id) VALUES (%s, %s, 1000, 'paystack', CURRENT_DATE, 'tx-3:1')",
                (world["tenant"], billing_id),
            )
        assert repo.dva_transfer_seen(world["tenant"], "tx-3") is True
        assert repo.dva_transfer_seen(world["tenant"], "tx-30") is False

    def test_recorded_ngn_sums_payments_and_held_receipts(self, admin, world, dva):
        from services.payment_release import repository as repo

        billing_id = _make_invoice(admin, world)
        with admin.cursor() as cur:
            cur.execute(
                "INSERT INTO payment_record (tenant_id, billing_id, amount_ngn, payment_method, payment_date, "
                "gateway_transaction_id) VALUES (%s, %s, 30000, 'paystack', CURRENT_DATE, 'tx-sum')",
                (world["tenant"], billing_id),
            )
        _hold(world, dva, "tx-sum", amount="20000.00")
        assert repo.dva_transfer_recorded_ngn(world["tenant"], "tx-sum") == Decimal("50000.00")

    def test_logistics_app_can_delete_every_tenant_table_for_offboarding(self, admin):
        """Regression guard: data_cleanup._delete_tenant deletes every TENANT_TABLES table as logistics_app."""
        from shared.tenant_data import TENANT_TABLES

        missing = [
            entry.name
            for entry in TENANT_TABLES
            if not _rows(admin, "SELECT has_table_privilege('logistics_app', %s, 'DELETE')", (entry.name,))[0][0]
        ]
        assert missing == [], f"logistics_app lacks DELETE on TENANT_TABLES: {missing}"


class TestQuoteBookkeeping:
    def test_a_partly_paid_quote_stays_open_for_the_rest_with_optional_fee(self, admin, world, dva):
        from services.payment_release import repository as repo

        repo.keep_customer_dva_quote_remaining(world["tenant"], dva, ["b"], Decimal("20000.00"), fee_ngn=Decimal("1000.00"))

        row = _rows(
            admin,
            "SELECT pending_billing_ids, pending_invoice_subtotal_ngn, pending_verification_fee_ngn, pending_total_ngn "
            "FROM customer_virtual_account WHERE id = %s",
            (dva,),
        )[0]
        assert row == (["b"], Decimal("20000.00"), Decimal("1000.00"), Decimal("21000.00"))

    def test_routing_back_to_the_tenant_forgets_the_quote_split(self, admin, world, dva):
        from services.payment_release import repository as repo

        repo.clear_customer_dva_split(world["tenant"], dva)
        assert _rows(admin, "SELECT active_split_code FROM customer_virtual_account WHERE id = %s", (dva,))[0][0] is None

    def test_partially_paid_carried_over_invoice_refuses_direct_payment(self, admin, world):
        from services.billing import repository as billing_repo
        from services.payment_release import repository as repo
        from services.payment_release.repository import BillingNotPayableError
        from tests.db.support import INVOICE_PREFIX, _invoice_data

        source_id = _make_invoice(admin, world)
        target_inv, created = billing_repo.create_invoice(
            world["tenant"],
            _invoice_data(world["tenant"], world["customers"][0], world["containers"][1], "100000.00"),
            INVOICE_PREFIX,
            [],
            [],
        )
        assert created
        target_id = str(target_inv["id"])
        with admin.cursor() as cur:
            cur.execute("UPDATE billing SET status = 'partially_paid' WHERE id = %s", (source_id,))
            cur.execute(
                "INSERT INTO carryover_ledger (tenant_id, customer_id, source_billing_id, target_billing_id, "
                "carryover_amount_ngn, status) VALUES (%s, %s, %s, %s, 5000, 'applied')",
                (world["tenant"], world["customers"][0], source_id, target_id),
            )
        with pytest.raises(BillingNotPayableError) as exc:
            repo.record_payment(
                world["tenant"],
                source_id,
                Decimal("5000.00"),
                {"payment_method": "cash", "payment_date": "2026-12-08"},
                Decimal("0.01"),
            )
        assert exc.value.reason == "carryover_already_applied"
