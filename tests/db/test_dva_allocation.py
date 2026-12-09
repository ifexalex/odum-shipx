"""Unquoted DVA transfers against real Postgres, as the application role (journey audit Phase 1a, JD-1; NS-03).

Covers the SQL the unit tests stub: which invoices a transfer may pay and in what order, how much of a transfer is
already accounted for, the credit stored on the fee ledger, the overpayment refund's default choice, the monthly
``dva_fee`` charge, and a full delivery and redelivery through ``process_dva_webhook_payment`` with only Paystack and
messages stubbed. Also the credit exposure, which counted a released-on-credit debt twice (NS-03).
"""

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import patch

import pytest

from tests.db.support import _rows

pytestmark = pytest.mark.db

D = Decimal


def _invoice(admin, world, *, total: str, billed: str, status: str = "unpaid", container: int = 0, customer: int = 0) -> str:
    billing_id = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO billing (id, tenant_id, customer_id, container_id, invoice_number, cbm_rate_usd, exchange_rate_ngn, "
            "total_ngn, status, billed_at) VALUES (%s, %s, %s, %s, %s, 1, 1, %s, %s, %s)",
            (
                billing_id,
                world["tenant"],
                world["customers"][customer],
                world["containers"][container],
                f"INV-{billing_id[:6]}",
                total,
                status,
                billed,
            ),
        )
    return billing_id


def _carryover(admin, world, source: str, *, target: str | None, amount: str) -> None:
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO carryover_ledger (tenant_id, customer_id, source_billing_id, target_billing_id, carryover_amount_ngn, "
            "status, applied_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                world["tenant"],
                world["customers"][0],
                source,
                target,
                amount,
                "applied" if target else "outstanding",
                datetime.now(UTC) if target else None,
            ),
        )


@pytest.fixture
def dva(admin, world) -> dict:
    dva_id = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO customer_virtual_account (id, tenant_id, customer_id, provider_mode, paystack_customer_code, "
            "account_number, account_name, bank_name, bank_slug) "
            "VALUES (%s, %s, %s, 'odum_managed', 'CUS_y', %s, 'SHIPX / TEST', 'Wema Bank', 'wema-bank')",
            (dva_id, world["tenant"], world["customers"][0], f"98{dva_id.replace('-', '')[:8]}"),
        )
    return {
        "id": dva_id,
        "tenant_id": world["tenant"],
        "customer_id": world["customers"][0],
        "provider_mode": "odum_managed",
        "account_number": "9800000000",
        "active_split_code": None,
        "pending_billing_ids": [],
    }


class TestPayableInvoices:
    def test_oldest_first_leaving_out_what_cannot_be_paid(self, admin, world):
        from services.payment_release import repository as repo

        newest = _invoice(admin, world, total="30000", billed="2026-12-05", container=1)
        oldest = _invoice(admin, world, total="10000", billed="2026-11-01", container=2)
        _invoice(admin, world, total="9000", billed="2026-10-01", status="cancelled", container=3)
        _invoice(admin, world, total="9000", billed="2026-10-02", status="paid", container=4)
        moved = _invoice(admin, world, total="5000", billed="2026-10-03", status="released_with_outstanding", container=5)
        _carryover(admin, world, moved, target=newest, amount="5000")
        disputed = _invoice(admin, world, total="7000", billed="2026-10-04", container=6)
        with admin.cursor() as cur:
            cur.execute(
                "INSERT INTO cbm_dispute (tenant_id, billing_id, customer_id, disputed_cbm, status) VALUES (%s, %s, %s, 1.5, 'investigating')",
                (world["tenant"], disputed, world["customers"][0]),
            )
        _invoice(admin, world, total="4000", billed="2026-09-01", customer=1, container=7)  # someone else's

        rows = repo.list_payable_invoices_oldest_first(world["tenant"], world["customers"][0])

        assert [r["id"] for r in rows] == [oldest, newest]


class TestTransferBookkeeping:
    def test_what_a_transfer_already_paid_and_held_is_summed(self, admin, world, dva):
        from services.payment_release import repository as repo

        one = _invoice(admin, world, total="10000", billed="2026-11-01", container=1)
        two = _invoice(admin, world, total="10000", billed="2026-11-02", container=2)
        with admin.cursor() as cur:
            for bid, tx in ((one, "tx-9"), (two, f"tx-9:{two}"), (two, "tx-90")):
                cur.execute(
                    "INSERT INTO payment_record (tenant_id, billing_id, amount_ngn, payment_method, payment_date, "
                    "gateway_transaction_id) VALUES (%s, %s, 3000, 'paystack', CURRENT_DATE, %s)",
                    (world["tenant"], bid, tx),
                )
        repo.insert_dva_unapplied_receipt(
            world["tenant"],
            {
                "customer_id": world["customers"][0],
                "virtual_account_id": dva["id"],
                "gateway_transaction_id": "tx-9",
                "payment_reference": "ref",
                "amount_ngn": D("500"),
                "reason": "no_open_invoice",
                "detail": "test",
            },
        )
        assert repo.dva_transfer_recorded_ngn(world["tenant"], "tx-9") == D("6500.00"), "tx-90 is another transfer"

    def test_the_credit_is_stored_on_the_fee_ledger(self, world):
        from services.payment_release import repository as repo

        tx = f"tx-{uuid.uuid4()}"
        repo.record_platform_fee_ledger(
            {
                "tenant_id": world["tenant"],
                "billing_id": None,
                "gateway_transaction_id": tx,
                "provider_mode": "odum_managed",
                "invoice_amount_ngn": D("51000"),
                "expected_fee_ngn": D("1000"),
                "collected_fee_ngn": D("0"),
                "paystack_subaccount_code": None,
                "status": "billed_to_tenant",
                "notes": None,
                "customer_credit_ngn": D("50000"),
            }
        )
        row = repo.get_fee_ledger_for_transfer(tx)
        assert (row["status"], row["customer_credit_ngn"], row["expected_fee_ngn"]) == (
            "billed_to_tenant",
            D("50000.00"),
            D("1000.00"),
        )

    def test_an_overpayment_refund_can_default_to_credit(self, admin, world):
        from services.payment_release import repository as repo

        billing_id = _invoice(admin, world, total="10000", billed="2026-11-01", container=1)
        recorded = repo.record_payment(
            world["tenant"],
            billing_id,
            D("15000"),
            {"payment_method": "paystack", "payment_date": date.today(), "recorded_by": None},
            tolerance=D("0.01"),
            gateway_transaction_id=f"tx-{uuid.uuid4()}",
            overpayment_choice="credit_next_shipment",
        )
        assert recorded.overpayment_ngn == D("5000.00")
        assert _rows(
            admin, "SELECT amount_ngn, status, customer_choice FROM refund_request WHERE billing_id = %s", (billing_id,)
        ) == [(D("5000.00"), "pending_review", "credit_next_shipment")]

    def test_same_transfer_cannot_pay_same_invoice_twice_under_different_suffixes(self, admin, world):
        from services.payment_release import repository as repo

        billing_id = _invoice(admin, world, total="50000", billed="2026-11-01", container=1)
        tx = f"tx-race-{uuid.uuid4().hex[:8]}"
        first = repo.record_payment(
            world["tenant"],
            billing_id,
            D("20000"),
            {"payment_method": "paystack", "payment_date": date.today(), "recorded_by": None},
            tolerance=D("0.01"),
            gateway_transaction_id=f"{tx}:1",
        )
        second = repo.record_payment(
            world["tenant"],
            billing_id,
            D("20000"),
            {"payment_method": "paystack", "payment_date": date.today(), "recorded_by": None},
            tolerance=D("0.01"),
            gateway_transaction_id=f"{tx}:{billing_id}",
        )
        assert first is not None
        assert second is None
        assert _rows(admin, "SELECT amount_paid_ngn FROM billing WHERE id = %s", (billing_id,)) == [(D("20000.00"),)]

    def test_dva_fee_usage_charge_does_not_leak_into_message_overage_summary(self, admin, world):
        from services.tenant_management import usage_billing

        with admin.cursor() as cur:
            cur.execute(
                "INSERT INTO usage_charge (tenant_id, kind, month, quantity, unit_price_minor, amount_minor) "
                "VALUES (%s, 'dva_fee', '2026-11-01', 2, 0, 200000)",
                (world["tenant"],),
            )
        try:
            view = usage_billing.summary(world["tenant"], "starter")
            assert view["pending_overage_minor"] == 0
            assert view["pending_dva_fees_minor"] == 200000
        finally:
            with admin.cursor() as cur:
                cur.execute("DELETE FROM usage_charge WHERE tenant_id = %s", (world["tenant"],))


class TestUnquotedTransferEndToEnd:
    def test_it_pays_the_oldest_invoices_and_a_redelivery_does_nothing(self, admin, world, dva):
        from services.payment_release import service

        oldest = _invoice(admin, world, total="20000", billed="2026-11-01", container=1)
        newer = _invoice(admin, world, total="40000", billed="2026-11-20", container=2)
        tx = f"tx-{uuid.uuid4()}"
        transfer = {"amount_ngn": D("51000.00"), "gateway_transaction_id": tx, "payment_reference": "ref-e2e", "split_data": {}}

        with (
            patch.object(service, "_notify_customer") as customer,
            patch.object(service, "notify_staff"),
            patch.object(service, "publish_event"),
        ):
            service.process_dva_webhook_payment(dva, transfer, tenant_paystack_cfg={"subaccount_code": "ACCT_t"})
            service.process_dva_webhook_payment(dva, transfer, tenant_paystack_cfg={"subaccount_code": "ACCT_t"})

        assert _rows(
            admin,
            "SELECT id::text, amount_paid_ngn, status FROM billing WHERE id IN (%s, %s) ORDER BY billed_at",
            (oldest, newer),
        ) == [
            (oldest, D("20000.00"), "paid"),
            (newer, D("30000.00"), "partially_paid"),
        ]
        ledger = _rows(
            admin,
            "SELECT status, expected_fee_ngn, customer_credit_ngn FROM platform_fee_ledger WHERE gateway_transaction_id = %s",
            (tx,),
        )
        assert ledger == [("billed_to_tenant", D("1000.00"), D("50000.00"))]
        customer.assert_called_once()


class TestDvaFeeCharge:
    def test_a_months_billed_fees_become_one_charge_once(self, admin, world):
        from services.tenant_management import usage_billing

        with admin.cursor() as cur:
            for fee, when in (("1000", "2026-11-03"), ("500", "2026-11-28"), ("700", "2026-12-01"), ("900", "2026-11-10")):
                cur.execute(
                    "INSERT INTO platform_fee_ledger (tenant_id, gateway_transaction_id, provider_mode, invoice_amount_ngn, "
                    "expected_fee_ngn, collected_fee_ngn, status, created_at) VALUES (%s, %s, 'odum_managed', 50000, %s, %s, %s, %s)",
                    (
                        world["tenant"],
                        f"tx-{uuid.uuid4()}",
                        fee,
                        "900" if fee == "900" else "0",
                        "collected" if fee == "900" else "billed_to_tenant",
                        f"{when}T12:00:00Z",
                    ),
                )
        usage_billing.close_dva_fees(date(2026, 12, 2))
        usage_billing.close_dva_fees(date(2026, 12, 2))

        assert _rows(
            admin, "SELECT kind, month, quantity, amount_minor FROM usage_charge WHERE tenant_id = %s", (world["tenant"],)
        ) == [("dva_fee", date(2026, 11, 1), 2, 150000)], "November's two billed fees; not December's, not a collected one"
        with admin.cursor() as cur:
            cur.execute("DELETE FROM usage_charge WHERE tenant_id = %s", (world["tenant"],))
            cur.execute("DELETE FROM platform_fee_ledger WHERE tenant_id = %s", (world["tenant"],))


class TestCreditExposure:
    def test_a_released_on_credit_debt_counts_once_before_and_after_its_carryover_is_applied(self, admin, world):
        from shared.credit_exposure import customer_credit_exposure

        source = _invoice(admin, world, total="30000", billed="2026-11-01", status="released_with_outstanding", container=1)
        _carryover(admin, world, source, target=None, amount="30000")

        before = customer_credit_exposure(world["tenant"], world["customers"][0])
        assert sum(before.values()) == D("30000.00")

        target = _invoice(admin, world, total="80000", billed="2026-12-01", container=2)  # 50,000 + the 30,000 carried
        with admin.cursor() as cur:
            cur.execute(
                "UPDATE carryover_ledger SET status = 'applied', target_billing_id = %s, applied_at = now() "
                "WHERE source_billing_id = %s RETURNING id",
                (target, source),
            )
        after = customer_credit_exposure(world["tenant"], world["customers"][0])
        assert after == {"unpaid_billing_ngn": D("80000.00"), "active_carryover_ngn": D("0")}
