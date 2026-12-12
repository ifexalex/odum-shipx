"""Every DVA transfer ends on the customer's invoices, or held with a staff alert (journey audit CU-01, JD-1).

Phase 0 stopped transfers vanishing: one with no pending quote, or the rest of a partial one, wrote a fee ledger row
and returned. Phase 1a decides where that money goes (owner decision JD-1): the customer's oldest unpaid invoices, with
the standard verification fee taken as if the transfer had been quoted and billed to the tenant (the whole transfer
settled to the tenant's subaccount); what is left over becomes credit; with nothing to pay, it is held.

The repository is replaced by a small in-memory ledger so redelivery and crash recovery are exercised for real.
"""

from decimal import Decimal
from typing import Any
from unittest.mock import patch

import pytest

from services.payment_release import service as pr_service
from shared.exceptions import BusinessRuleViolationError

D = Decimal


def _dva(**quote: Any) -> dict:
    return {
        "id": "dva-1",
        "tenant_id": "t1",
        "customer_id": "cust-1",
        "provider_mode": "odum_managed",
        "account_number": "9988776655",
        "active_split_code": "SPL_quote",
        "pending_verification_fee_ngn": None,
        "pending_total_ngn": None,
        "pending_billing_ids": [],
        **quote,
    }


def _quoted(billing_ids: list[str], subtotal: str, fee: str = "1000.00") -> dict:
    return _dva(
        pending_billing_ids=billing_ids,
        pending_verification_fee_ngn=D(fee),
        pending_total_ngn=D(subtotal) + D(fee),
    )


def _transfer(amount: str, tx: str = "tx-1") -> dict:
    return {"amount_ngn": D(amount), "gateway_transaction_id": tx, "payment_reference": f"ref-{tx}", "split_data": {}}


class _Books:
    """An in-memory tenant: invoices (oldest first), payments by gateway id, held receipts and the fee ledger."""

    def __init__(
        self,
        invoices: dict[str, str] | None = None,
        *,
        refuse: set[str] | None = None,
        statuses: dict[str, str] | None = None,
        carried_over: set[str] | None = None,
    ) -> None:
        self.balances = {k: D(v) for k, v in (invoices or {}).items()}
        self.refuse = refuse or set()
        self.statuses = dict(statuses or {})
        self.carried_over = set(carried_over or set())
        self.crash_on: str | None = None
        self.payments: dict[str, dict] = {}
        self.held: dict[str, dict] = {}
        self.ledger: dict[str, dict] = {}

    # -- the fakes ---------------------------------------------------------------------------------------------
    def pay(self, **kw: Any) -> dict | None:
        bid, tx, amount = kw["billing_id"], kw["gateway_transaction_id"], kw["amount_ngn"]
        if bid in self.refuse:
            raise BusinessRuleViolationError(f"Billing {bid} cannot accept payments (cancelled).", rule_id="BR-WEBHOOK-001")
        if bid == self.crash_on:
            raise RuntimeError("database went away")
        if tx in self.payments:
            return None
        before = self.balances[bid]
        self.balances[bid] = before - amount
        self.payments[tx] = {**kw}
        return {
            "billing_id": bid,
            "invoice_number": f"INV-{bid}",
            "amount_ngn": amount,
            "overpayment_ngn": max(D("0"), amount - max(before, D("0"))),
            "new_payment_status": "paid" if self.balances[bid] <= 0 else "partially_paid",
        }

    def recorded(self, _tenant: str, tx: str) -> Decimal:
        paid = sum((p["amount_ngn"] for k, p in self.payments.items() if k.split(":")[0] == tx), D("0"))
        return paid + sum((h["amount_ngn"] for k, h in self.held.items() if k == tx), D("0"))

    def hold(self, _tenant: str, data: dict) -> dict | None:
        if data["gateway_transaction_id"] in self.held:
            return None
        self.held[data["gateway_transaction_id"]] = data
        return {"id": "r1"}

    def write_ledger(self, data: dict) -> dict | None:
        if data["gateway_transaction_id"] in self.ledger:
            return None
        self.ledger[data["gateway_transaction_id"]] = data
        return data

    def payable(self, _tenant: str, _customer: str) -> list[dict]:
        return [
            {"id": bid, "invoice_number": f"INV-{bid}", "balance_ngn": bal}
            for bid, bal in self.balances.items()
            if bal > 0 and bid not in self.refuse
        ]

    # -- running the webhook -----------------------------------------------------------------------------------
    def deliver(self, dva_row: dict, extracted: dict, *, byo_split_ok: bool = True) -> "_Books":
        def get_billing(_t: str, bid: str) -> dict | None:
            if bid not in self.balances:
                return None
            return {"id": bid, "balance_ngn": self.balances[bid], "status": self.statuses.get(bid, "unpaid")}

        with (
            patch.object(pr_service.repo, "get_fee_ledger_for_transfer", side_effect=lambda tx: self.ledger.get(tx)),
            patch.object(pr_service.repo, "record_platform_fee_ledger", side_effect=self.write_ledger),
            patch.object(pr_service.repo, "dva_transfer_recorded_ngn", side_effect=self.recorded),
            patch.object(pr_service.repo, "dva_transfer_seen", side_effect=lambda t, tx: self.recorded(t, tx) > 0),
            patch.object(pr_service.repo, "list_payable_invoices_oldest_first", side_effect=self.payable),
            patch.object(pr_service.repo, "get_billing_by_id", side_effect=get_billing),
            patch.object(
                pr_service.repo,
                "get_carryover_target",
                side_effect=lambda _t, bid: (
                    {"billing_id": "b-next", "invoice_number": "INV-NEXT"} if bid in self.carried_over else None
                ),
            ),
            patch.object(pr_service, "process_webhook_payment", side_effect=self.pay) as self.proc,
            patch.object(pr_service.repo, "insert_dva_unapplied_receipt", side_effect=self.hold),
            patch.object(pr_service.repo, "clear_customer_dva_quote") as self.clear,
            patch.object(pr_service.repo, "keep_customer_dva_quote_remaining") as self.keep,
            patch.object(pr_service.repo, "clear_customer_dva_split") as self.clear_split,
            patch.object(pr_service.repo, "get_tenant_paystack_config", return_value={"subaccount_code": "ACCT_tenant"}),
            patch("services.payment_release.paystack.get_platform_paystack_secret", return_value="sk_platform"),
            patch("services.payment_release.paystack.get_odum_settlement_bank", return_value="058"),
            patch("services.payment_release.paystack.attach_dva_split") as self.attach,
            patch(
                "services.payment_release.webhook.verify_enterprise_split_settlement",
                side_effect=lambda _s, expected_subaccount_code, expected_fee_ngn: (
                    byo_split_ok,
                    expected_fee_ngn if byo_split_ok else D("0"),
                ),
            ),
            patch("shared.staff_notifications.notify_staff") as self.hold_alert,
            patch.object(pr_service, "notify_staff") as self.staff,
            patch.object(pr_service, "_notify_customer") as self.customer,
        ):
            pr_service.process_dva_webhook_payment(
                dva_row, extracted, tenant_paystack_cfg={"subaccount_code": "ACCT_tenant", "odum_subaccount_code": "ACCT_odum"}
            )
        return self

    # -- what happened -----------------------------------------------------------------------------------------
    def paid(self) -> list[tuple[str, Decimal]]:
        return [(p["billing_id"], p["amount_ngn"]) for p in self.payments.values()]

    def staff_events(self) -> list[str]:
        return [c.kwargs["event_type"] for c in self.staff.call_args_list]


class TestUnquotedTransfersPayTheOldestInvoices:
    def test_the_fee_is_taken_and_billed_to_the_tenant(self) -> None:
        books = _Books({"b1": "80000.00"}).deliver(_dva(), _transfer("51000.00"))

        assert books.paid() == [("b1", D("50000.00"))], "₦51,000 is ₦50,000 + the 2% fee, as a quote would have charged"
        ledger = books.ledger["tx-1"]
        assert (ledger["status"], ledger["expected_fee_ngn"], ledger["collected_fee_ngn"]) == (
            "billed_to_tenant",
            D("1000.00"),
            D("0.00"),
        )
        assert ledger["customer_credit_ngn"] == D("50000.00")
        assert books.held == {}

    def test_the_oldest_invoice_is_paid_first(self) -> None:
        books = _Books({"old": "20000.00", "new": "40000.00"}).deliver(_dva(), _transfer("51000.00"))
        assert books.paid() == [("old", D("20000.00")), ("new", D("30000.00"))]

    def test_one_receipt_names_every_invoice_and_the_fee(self) -> None:
        books = _Books({"old": "20000.00", "new": "40000.00"}).deliver(_dva(), _transfer("51000.00"))

        books.customer.assert_called_once()
        data = books.customer.call_args.args[4]
        assert data["amount_ngn"] == "50,000.00"
        assert data["invoices"] == "INV-old, INV-new"
        assert data["verification_fee_ngn"] == "1,000.00"
        assert "online_payment_received" in books.staff_events()

    def test_what_is_left_after_every_invoice_becomes_credit_and_staff_are_told(self) -> None:
        books = _Books({"b1": "10000.00"}).deliver(_dva(), _transfer("51000.00"))

        assert books.paid() == [("b1", D("50000.00"))], "the last invoice takes the rest"
        assert books.proc.call_args.kwargs["overpayment_choice"] == "credit_next_shipment"
        assert "dva_transfer_credit" in books.staff_events()
        assert books.held == {}

    def test_with_nothing_to_pay_the_whole_transfer_is_held_with_no_fee(self) -> None:
        books = _Books({}).deliver(_dva(), _transfer("51000.00"))

        assert books.held["tx-1"]["reason"] == "no_open_invoice"
        assert books.held["tx-1"]["amount_ngn"] == D("51000.00")
        assert books.ledger["tx-1"]["expected_fee_ngn"] == D("0.00"), "no fee on money that paid nothing"
        assert {c.kwargs["target_role"] for c in books.hold_alert.call_args_list} == {
            "accounting_staff",
            "finance_manager",
            "tenant_admin",
        }
        books.customer.assert_not_called()

    def test_a_transfer_in_dust_band_above_fee_is_held_below_fee_without_billing_tenant(self) -> None:
        """₦501.00 on S1 (min fee ₦500) leaves ₦1.00 dust — must be held as below_fee, not silently dropped + billed."""
        books = _Books({"b1": "80000.00"}).deliver(_dva(), _transfer("501.00"))

        assert books.held["tx-1"]["reason"] == "below_fee"
        assert books.held["tx-1"]["amount_ngn"] == D("501.00")
        assert books.ledger["tx-1"]["status"] == "collected"
        assert books.ledger["tx-1"]["expected_fee_ngn"] == D("0.00")
        assert books.paid() == []

    def test_byo_no_open_invoice_deducts_verified_standing_split_fee_from_held_amount(self) -> None:
        books = _Books({}).deliver({**_dva(), "provider_mode": "byo_paystack"}, _transfer("10000.00"))

        assert books.held["tx-1"]["reason"] == "no_open_invoice"
        assert books.held["tx-1"]["amount_ngn"] == D("8800.00")
        assert books.ledger["tx-1"]["collected_fee_ngn"] == D("1200.00")

    def test_a_transfer_no_larger_than_the_fee_is_held(self) -> None:
        books = _Books({"b1": "80000.00"}).deliver(_dva(), _transfer("400.00"))

        assert books.held["tx-1"]["reason"] == "below_fee"
        assert books.paid() == []

    def test_an_invoice_cancelled_after_it_was_listed_is_skipped(self) -> None:
        books = _Books({"b1": "30000.00", "b2": "80000.00"})
        listed = books.payable("t1", "cust-1")
        books.refuse = {"b1"}
        books.payable = lambda *_: listed  # type: ignore[method-assign]
        books.deliver(_dva(), _transfer("51000.00"))

        assert books.paid() == [("b2", D("50000.00"))]
        assert books.held == {}

    def test_an_enterprise_account_takes_its_flat_fee_by_odums_standing_split(self) -> None:
        books = _Books({"b1": "80000.00"}).deliver({**_dva(), "provider_mode": "byo_paystack"}, _transfer("51000.00"))

        assert books.paid() == [("b1", D("49800.00"))], "₦1,200 flat fee"
        assert (books.ledger["tx-1"]["status"], books.ledger["tx-1"]["collected_fee_ngn"]) == ("collected", D("1200.00"))


class TestRedelivery:
    def test_a_redelivered_transfer_does_nothing(self) -> None:
        books = _Books({"b1": "80000.00"}).deliver(_dva(), _transfer("51000.00"))
        books.deliver(_dva(), _transfer("51000.00"))

        assert books.paid() == [("b1", D("50000.00"))]
        books.customer.assert_not_called()
        books.staff.assert_not_called()

    def test_a_redelivery_after_a_crash_finishes_the_job_with_the_first_credit(self) -> None:
        books = _Books({"old": "20000.00", "new": "40000.00"})
        books.crash_on = "new"
        with pytest.raises(RuntimeError):
            books.deliver(_dva(), _transfer("51000.00"))
        assert books.paid() == [("old", D("20000.00"))]

        books.crash_on = None
        books.deliver(_dva(), _transfer("51000.00"))

        assert books.paid() == [("old", D("20000.00")), ("new", D("30000.00"))], "no second fee, no second payment"

    def test_a_held_transfer_is_held_once(self) -> None:
        books = _Books({}).deliver(_dva(), _transfer("51000.00"))
        books.deliver(_dva(), _transfer("51000.00"))
        assert len(books.held) == 1
        books.hold_alert.assert_not_called()

    def test_crash_before_hold_preserves_below_fee_hold_reason_on_redelivery(self) -> None:
        """Ledger written for below_fee, process crashed before insert_dva_unapplied_receipt; retry must still hold."""
        books = _Books({"b1": "80000.00"})
        books.ledger["tx-1"] = {
            "gateway_transaction_id": "tx-1",
            "customer_credit_ngn": D("400.00"),
            "expected_fee_ngn": D("0.00"),
            "collected_fee_ngn": D("0.00"),
            "status": "collected",
            "notes": "Unquoted DVA transfer held: below_fee",
        }
        books.deliver(_dva(), _transfer("400.00"))
        assert books.paid() == []
        assert books.held["tx-1"]["reason"] == "below_fee"
        assert books.held["tx-1"]["amount_ngn"] == D("400.00")

    def test_a_transfer_recorded_before_migration_108_is_left_alone_once_seen(self) -> None:
        books = _Books({"b1": "80000.00"})
        books.ledger["tx-1"] = {"gateway_transaction_id": "tx-1", "customer_credit_ngn": None, "status": "collected"}
        books.held["tx-1"] = {"amount_ngn": D("51000.00"), "gateway_transaction_id": "tx-1"}
        books.deliver(_dva(), _transfer("51000.00"))
        assert books.paid() == []


class TestQuotedTransfers:
    def test_a_full_transfer_pays_the_quote_closes_it_and_routes_the_account_to_the_tenant(self) -> None:
        books = _Books({"b1": "50000.00"}).deliver(_quoted(["b1"], "50000.00"), _transfer("51000.00"))

        assert books.paid() == [("b1", D("50000.00"))], "the verification fee is not invoice money"
        books.clear.assert_called_once_with("t1", "dva-1")
        books.keep.assert_not_called()
        books.attach.assert_called_once_with("sk_platform", account_number="9988776655", subaccount="ACCT_tenant")
        books.clear_split.assert_called_once_with("t1", "dva-1")
        assert books.held == {}
        assert books.ledger["tx-1"]["status"] == "collected"

    def test_a_bundle_pays_each_invoice_under_its_own_payment_id(self) -> None:
        books = _Books({"b1": "100000.00", "b2": "50000.00"}).deliver(
            _quoted(["b1", "b2"], "150000.00", "2000.00"), _transfer("152000.00")
        )

        assert books.paid() == [("b1", D("100000.00")), ("b2", D("50000.00"))]
        assert list(books.payments) == ["tx-1", "tx-1:1"], "a redelivery meets the same ids"
        assert books.ledger["tx-1"]["collected_fee_ngn"] == D("2000.00")

    def test_a_partial_transfer_is_paid_and_the_quote_stays_open_for_the_rest(self) -> None:
        books = _Books({"b1": "50000.00"}).deliver(_quoted(["b1"], "50000.00"), _transfer("30000.00"))

        assert books.paid() == [("b1", D("30000.00"))], "credited in full: no fee on a partial"
        assert books.ledger["tx-1"]["collected_fee_ngn"] == D("0.00"), "a partial transfer never overstates the fee"
        books.clear.assert_not_called()
        books.keep.assert_called_once_with("t1", "dva-1", ["b1"], D("20000.00"), fee_ngn=D("1000.00"))
        books.attach.assert_called_once()

    def test_part_two_of_s1_partial_bills_the_carried_fee_even_when_split_already_detached(self) -> None:
        quote = _dva(
            pending_billing_ids=["b1"],
            pending_verification_fee_ngn=D("1000.00"),
            pending_total_ngn=D("21000.00"),
            active_split_code=None,
        )
        books = _Books({"b1": "20000.00"}).deliver(quote, _transfer("21000.00", tx="tx-2"))

        assert books.paid() == [("b1", D("20000.00"))]
        assert books.ledger["tx-2"]["status"] == "billed_to_tenant"
        assert books.ledger["tx-2"]["expected_fee_ngn"] == D("1000.00")
        books.clear.assert_called_once_with("t1", "dva-1")

    def test_s1_flat_split_over_transfer_caps_credit_at_tenant_settled_share_and_alerts(self) -> None:
        """Paystack S1 flat split caps tenant at ₦50k and sends ₦31k to ODUM; must NOT credit/release b2!"""
        transfer = {
            **_transfer("81000.00"),
            "split_data": {
                "shares": {
                    "integration": 3100000,
                    "subaccounts": [{"subaccount_code": "ACCT_tenant", "amount": 5000000}],
                }
            },
        }
        with patch.object(pr_service.repo, "insert_platform_audit_alert") as alert:
            books = _Books({"b1": "50000.00", "b2": "30000.00"}).deliver(_quoted(["b1"], "50000.00"), transfer)

        assert books.paid() == [("b1", D("50000.00"))], "b2 must not be paid with money settled to ODUM"
        assert books.held == {}
        assert books.ledger["tx-1"]["collected_fee_ngn"] == D("31000.00")
        alert.assert_called_once()
        assert alert.call_args.kwargs["action"] == "ODUM_MANAGED_DVA_SPLIT_OVERFLOW"
        assert "dva_split_overflow" in books.staff_events()

    def test_stale_quote_is_cleared_and_split_detached_even_when_quoted_invoice_already_settled(self) -> None:
        books = _Books({"b1": "0.00"}).deliver(_quoted(["b1"], "50000.00"), _transfer("51000.00"))

        assert books.held["tx-1"]["reason"] == "no_open_invoice"
        books.clear.assert_called_once_with("t1", "dva-1")
        books.attach.assert_called_once_with("sk_platform", account_number="9988776655", subaccount="ACCT_tenant")

    def test_a_partial_byo_transfer_strips_the_standing_split_fee(self) -> None:
        quote = {**_quoted(["b1"], "50000.00", fee="1200.00"), "provider_mode": "byo_paystack"}
        books = _Books({"b1": "50000.00"}).deliver(quote, _transfer("30000.00"))

        assert books.paid() == [("b1", D("28800.00"))]
        books.attach.assert_not_called()

    def test_the_rest_of_a_partly_paid_quote_closes_it(self) -> None:
        quote = _dva(
            pending_billing_ids=["b1"],
            pending_verification_fee_ngn=D("0"),
            pending_total_ngn=D("20000.00"),
            active_split_code=None,
        )
        books = _Books({"b1": "20000.00"}).deliver(quote, _transfer("20000.00", tx="tx-2"))

        assert books.paid() == [("b1", D("20000.00"))]
        books.clear.assert_called_once_with("t1", "dva-1")
        books.attach.assert_not_called()

    def test_change_under_a_naira_rides_on_the_last_quoted_invoice(self) -> None:
        books = _Books({"b1": "50000.00", "other": "9000.00"}).deliver(_quoted(["b1"], "50000.00"), _transfer("51000.50"))
        assert books.paid() == [("b1", D("50000.50"))], "no ₦0.50 payment on another invoice"

    def test_money_the_quote_cannot_use_goes_to_the_oldest_other_invoice(self) -> None:
        """The quoted invoice was settled some other way meanwhile."""
        books = _Books({"b1": "0.00", "other": "80000.00"}).deliver(_quoted(["b1"], "50000.00"), _transfer("51000.00"))

        assert books.paid() == [("other", D("50000.00"))]
        assert books.held == {}

    def test_money_the_quote_cannot_use_with_nothing_else_owed_is_held(self) -> None:
        books = _Books({"b1": "0.00"}).deliver(_quoted(["b1"], "50000.00"), _transfer("51000.00"))

        assert books.held["tx-1"]["reason"] == "no_open_invoice"
        assert books.held["tx-1"]["amount_ngn"] == D("50000.00")

    def test_a_refused_quoted_invoice_does_not_strand_the_others(self) -> None:
        books = _Books({"b1": "30000.00", "b2": "20000.00"}, refuse={"b1"})
        books.deliver(_quoted(["b1", "b2"], "50000.00"), _transfer("51000.00"))

        assert books.paid() == [("b2", D("20000.00"))], "b2 gets its own balance, not b1's share"
        assert books.held["tx-1"]["reason"] == "invoice_not_payable"
        assert books.held["tx-1"]["amount_ngn"] == D("30000.00")

    def test_an_enterprise_account_keeps_odums_standing_split(self) -> None:
        books = _Books({"b1": "50000.00"}).deliver(
            {**_quoted(["b1"], "50000.00"), "provider_mode": "byo_paystack"}, _transfer("51000.00")
        )
        books.attach.assert_not_called()

    def test_a_tampered_enterprise_split_holds_back_the_release_note(self) -> None:
        books = _Books({"b1": "50000.00"})
        with patch.object(pr_service, "report_split_tampering") as tamper:
            books.deliver(
                {**_quoted(["b1"], "50000.00"), "provider_mode": "byo_paystack"}, _transfer("51000.00"), byo_split_ok=False
            )
        tamper.assert_called_once()
        assert books.proc.call_args.kwargs["suppress_auto_release"] is True
        assert books.ledger["tx-1"]["status"] == "split_tampered"


def test_a_failed_reroute_does_not_fail_the_payment_and_records_metric() -> None:
    """The money already arrived; Paystack being down must not turn the webhook into an error."""
    with (
        patch.object(pr_service.repo, "get_tenant_paystack_config", return_value={"subaccount_code": "ACCT_tenant"}),
        patch("services.payment_release.paystack.get_platform_paystack_secret", return_value="sk_platform"),
        patch("services.payment_release.paystack.attach_dva_split", side_effect=RuntimeError("paystack down")) as attach,
        patch.object(pr_service.repo, "clear_customer_dva_split") as clear_split,
        patch("shared.observability.record_failure") as rec_fail,
    ):
        pr_service._route_dva_to_tenant("t1", _quoted(["b1"], "50000.00"))
    attach.assert_called_once()
    clear_split.assert_not_called(), "the split is still attached, so it is not forgotten"
    rec_fail.assert_called_once_with("dva_split_detach")
