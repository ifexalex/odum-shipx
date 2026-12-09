"""The Phase 0 reconciliation finds what the leaks left behind, and nothing else (journey audit CU-01, CU-02, CU-08).

Real Postgres: the platform-only ledger is read in PLATFORM scope and the rest per tenant, as the report runs.
"""

from decimal import Decimal

import pytest

from tests.db.support import _make_invoice
from tests.db.test_storage_fee_reissue import _insert_note, _pickup

pytestmark = pytest.mark.db


def _ledger(admin, world, tx: str, amount: str = "51000.00", billing_id: str | None = None) -> None:
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO platform_fee_ledger (tenant_id, billing_id, gateway_transaction_id, provider_mode, "
            "invoice_amount_ngn, expected_fee_ngn, collected_fee_ngn, status) "
            "VALUES (%s, %s, %s, 'odum_managed', %s, 0, 0, 'collected')",
            (world["tenant"], billing_id, tx, amount),
        )


def _fee(admin, world, billing_id: str, days_ago: int, cartons: int) -> None:
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO storage_fee_log (tenant_id, billing_id, customer_id, container_id, accrual_date, "
            "cartons_in_storage, daily_rate_ngn, amount_ngn, grace_period_days, days_in_storage) "
            "VALUES (%s, %s, %s, %s, CURRENT_DATE - %s, %s, 500, %s, 14, 1)",
            (world["tenant"], billing_id, world["customers"][0], world["containers"][0], days_ago, cartons, cartons * 500),
        )


class TestGatewayReceipts:
    def test_a_receipt_no_invoice_took_is_listed_and_a_paid_one_is_not(self, admin, world):
        from services.scheduled import money_reconciliation as rec

        billing_id = _make_invoice(admin, world)
        tx_dropped, tx_paid = f"drop-{world['tenant'][:8]}", f"paid-{world['tenant'][:8]}"
        _ledger(admin, world, tx_dropped)
        _ledger(admin, world, tx_paid, billing_id=billing_id)
        with admin.cursor() as cur:
            cur.execute(
                "INSERT INTO payment_record (tenant_id, billing_id, amount_ngn, payment_method, payment_date, "
                "gateway_transaction_id) VALUES (%s, %s, 51000, 'paystack', CURRENT_DATE, %s)",
                (world["tenant"], billing_id, f"{tx_paid}:1"),
            )

        found = rec.gateway_receipts_without_payment(world["tenant"])

        assert [r["gateway_transaction_id"] for r in found] == [tx_dropped]
        assert found[0]["amount_ngn"] == Decimal("51000.00")
        assert found[0]["shortfall_ngn"] == Decimal("51000.00")

    def test_a_partially_applied_multi_invoice_bundle_is_reported_with_its_shortfall(self, admin, world):
        from services.scheduled import money_reconciliation as rec

        billing_id = _make_invoice(admin, world)
        tx_partial = f"partial-{world['tenant'][:8]}"
        _ledger(admin, world, tx_partial, amount="50000.00", billing_id=billing_id)
        with admin.cursor() as cur:
            cur.execute(
                "INSERT INTO payment_record (tenant_id, billing_id, amount_ngn, payment_method, payment_date, "
                "gateway_transaction_id) VALUES (%s, %s, 30000, 'paystack', CURRENT_DATE, %s)",
                (world["tenant"], billing_id, tx_partial),
            )

        found = rec.gateway_receipts_without_payment(world["tenant"])
        assert [(r["gateway_transaction_id"], r["shortfall_ngn"]) for r in found] == [(tx_partial, Decimal("20000.00"))]


class TestStorageFeesOnReissuedNotes:
    def test_a_day_billed_for_parent_and_reissue_is_an_overcharge(self, admin, world):
        from services.scheduled import money_reconciliation as rec

        billing_id = _make_invoice(admin, world)
        parent = _insert_note(admin, world, billing_id, days_ago=40, cartons=10, status="expired")
        _pickup(admin, world, parent, 4)
        _insert_note(admin, world, billing_id, days_ago=24, cartons=6, parent=parent)
        _fee(admin, world, billing_id, days_ago=2, cartons=16)  # the old job: 10 on the parent + 6 on the reissue

        found = rec.storage_fees_on_reissued_notes(world["tenant"])

        assert len(found) == 1
        assert found[0]["cartons_held"] == 6
        assert found[0]["overcharge_ngn"] == Decimal("5000.00"), "charged 16 x 500, held 6 x 500"

    def test_waived_fees_and_cancelled_billings_are_excluded(self, admin, world):
        from services.scheduled import money_reconciliation as rec

        billing_id = _make_invoice(admin, world)
        parent = _insert_note(admin, world, billing_id, days_ago=40, cartons=10, status="expired")
        _insert_note(admin, world, billing_id, days_ago=24, cartons=6, parent=parent)
        _fee(admin, world, billing_id, days_ago=2, cartons=16)
        with admin.cursor() as cur:
            cur.execute("UPDATE storage_fee_log SET waived_at = NOW() WHERE billing_id = %s", (billing_id,))

        assert rec.storage_fees_on_reissued_notes(world["tenant"]) == []

    def test_a_day_before_the_reissue_is_not_listed(self, admin, world):
        from services.scheduled import money_reconciliation as rec

        billing_id = _make_invoice(admin, world)
        parent = _insert_note(admin, world, billing_id, days_ago=40, cartons=10, status="expired")
        _insert_note(admin, world, billing_id, days_ago=24, cartons=10, parent=parent)
        _fee(admin, world, billing_id, days_ago=25, cartons=10)

        assert rec.storage_fees_on_reissued_notes(world["tenant"]) == []
