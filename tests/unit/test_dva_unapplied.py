"""Every DVA transfer ends as a payment, or as a held receipt with a staff alert (journey audit CU-01).

Before this a transfer with no pending quote (a customer reusing the saved account number, or the second half of a
split payment) wrote a platform-fee ledger row and returned: no payment, no alert. A partial transfer closed the quote,
so the rest of the money was then dropped the same way. A quote's flat split stayed on the account, so later transfers
were split by the old quote's subtotal.
"""

from decimal import Decimal
from unittest.mock import patch

import pytest

from services.payment_release import service as pr_service
from shared.exceptions import BusinessRuleViolationError

D = Decimal


def _dva(**quote) -> dict:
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


class _Run:
    """Run the webhook with the repository and Paystack stubbed, recording what happened."""

    def __init__(
        self,
        balances: dict[str, str] | None = None,
        *,
        seen: bool = False,
        recorded_ngn: str = "0.00",
        statuses: dict[str, str] | None = None,
        carried_over: set[str] | None = None,
        held_returns: object = "row",
    ):
        self.balances = {k: D(v) for k, v in (balances or {}).items()}
        self.statuses = dict(statuses or {})
        self.carried_over = set(carried_over or set())
        self.seen = seen
        self.recorded_ngn = D(recorded_ngn)
        self.held_returns = {"id": "r1"} if held_returns == "row" else held_returns

    def __call__(self, dva_row: dict, extracted: dict, *, proc_side_effect=None) -> "_Run":
        def proc(**kwargs):
            if proc_side_effect is not None:
                out = proc_side_effect(**kwargs)
                if out is not None:
                    return out
            self.balances[kwargs["billing_id"]] -= kwargs["amount_ngn"]
            return {"new_payment_status": "paid"}

        def get_billing(_t: str, bid: str) -> dict | None:
            if bid not in self.balances:
                return None
            return {"id": bid, "balance_ngn": self.balances[bid], "status": self.statuses.get(bid, "unpaid")}

        cfg = (
            {"odum_subaccount_code": "ACCT_odum"}
            if dva_row.get("provider_mode") == "byo_paystack"
            else {"subaccount_code": "ACCT_tenant"}
        )
        with (
            patch.object(pr_service.repo, "record_platform_fee_ledger", return_value={"id": "l1"}),
            patch.object(pr_service.repo, "get_billing_by_id", side_effect=get_billing),
            patch.object(
                pr_service.repo,
                "get_carryover_target",
                side_effect=lambda _t, bid: (
                    {"billing_id": "b-next", "invoice_number": "INV-NEXT"} if bid in self.carried_over else None
                ),
            ),
            patch.object(pr_service, "process_webhook_payment", side_effect=proc) as self.proc,
            patch.object(pr_service.repo, "clear_customer_dva_quote") as self.clear,
            patch.object(pr_service.repo, "keep_customer_dva_quote_remaining") as self.keep,
            patch.object(pr_service.repo, "clear_customer_dva_split") as self.clear_split,
            patch.object(pr_service.repo, "dva_transfer_seen", return_value=self.seen),
            patch.object(pr_service.repo, "dva_transfer_recorded_ngn", return_value=self.recorded_ngn),
            patch.object(pr_service.repo, "insert_dva_unapplied_receipt", return_value=self.held_returns) as self.hold,
            patch.object(pr_service.repo, "get_tenant_paystack_config", return_value={"subaccount_code": "ACCT_tenant"}),
            patch("services.payment_release.paystack.get_platform_paystack_secret", return_value="sk_platform"),
            patch("services.payment_release.paystack.attach_dva_split") as self.attach,
            patch("shared.staff_notifications.notify_staff") as self.notify,
        ):
            pr_service.process_dva_webhook_payment(dva_row, extracted, tenant_paystack_cfg=cfg)
        return self

    def held(self) -> dict | None:
        return self.hold.call_args.args[1] if self.hold.called else None


class TestUnquotedTransfers:
    def test_a_transfer_with_no_quote_is_held_and_staff_are_alerted(self) -> None:
        run = _Run()(_dva(), _transfer("50000.00"))

        assert run.held()["reason"] == "no_quote"
        assert run.held()["amount_ngn"] == D("50000.00")
        run.proc.assert_not_called()
        assert {c.kwargs["target_role"] for c in run.notify.call_args_list} == {"nigeria_office_staff", "tenant_admin"}

    def test_a_second_transfer_after_the_quote_closed_is_held(self) -> None:
        """The quote closes on the first transfer; the second finds none (the split-payment case)."""
        run = _Run()(_dva(), _transfer("25000.00", tx="tx-2"))
        assert run.held()["reason"] == "no_quote"

    def test_a_redelivered_transfer_that_was_already_paid_is_not_held(self) -> None:
        run = _Run(seen=True)(_dva(), _transfer("50000.00"))
        run.hold.assert_not_called()
        run.notify.assert_not_called()

    def test_a_redelivered_hold_does_not_alert_twice(self) -> None:
        run = _Run(held_returns=None)(_dva(), _transfer("50000.00"))
        run.hold.assert_called_once()
        run.notify.assert_not_called()


class TestQuotedTransfers:
    def test_a_full_transfer_pays_the_quote_closes_it_and_routes_the_account_to_the_tenant(self) -> None:
        run = _Run({"b1": "50000.00"})(_quoted(["b1"], "50000.00"), _transfer("51000.00"))

        assert run.proc.call_args.kwargs["amount_ngn"] == D("50000.00"), "the verification fee is not invoice money"
        run.clear.assert_called_once_with("t1", "dva-1")
        run.keep.assert_not_called()
        run.attach.assert_called_once_with("sk_platform", account_number="9988776655", subaccount="ACCT_tenant")
        run.clear_split.assert_called_once_with("t1", "dva-1")
        run.hold.assert_not_called()

    def test_a_partial_transfer_is_paid_and_keeps_the_uncollected_fee_on_the_remaining_quote(self) -> None:
        run = _Run({"b1": "50000.00"})(_quoted(["b1"], "50000.00"), _transfer("30000.00"))

        assert run.proc.call_args.kwargs["amount_ngn"] == D("30000.00"), "credited in full: no fee taken on S1 partial"
        run.clear.assert_not_called()
        run.keep.assert_called_once_with("t1", "dva-1", ["b1"], D("20000.00"), fee_ngn=D("1000.00"))
        run.attach.assert_called_once()
        run.hold.assert_not_called()

    def test_a_partial_byo_transfer_strips_the_standing_split_fee_and_keeps_it_for_part_two(self) -> None:
        quote = {**_quoted(["b1"], "50000.00", fee="1200.00"), "provider_mode": "byo_paystack"}
        with patch("services.payment_release.webhook.verify_enterprise_split_settlement", return_value=(True, D("1200.00"))):
            run = _Run({"b1": "50000.00"})(quote, _transfer("30000.00"))

        assert run.proc.call_args.kwargs["amount_ngn"] == D("28800.00")
        run.keep.assert_called_once_with("t1", "dva-1", ["b1"], D("21200.00"), fee_ngn=D("1200.00"))
        run.attach.assert_not_called()

    def test_the_rest_of_a_partly_paid_quote_closes_it(self) -> None:
        quote = _dva(
            pending_billing_ids=["b1"],
            pending_verification_fee_ngn=D("1000.00"),
            pending_total_ngn=D("21000.00"),
            active_split_code=None,
        )
        run = _Run({"b1": "20000.00"})(quote, _transfer("21000.00", tx="tx-2"))

        assert run.proc.call_args.kwargs["amount_ngn"] == D("20000.00")
        run.clear.assert_called_once_with("t1", "dva-1")
        run.attach.assert_not_called(), "already routed to the tenant after the partial"
        run.hold.assert_not_called()

    def test_a_colliding_transfer_ends_applied_to_the_open_quote(self) -> None:
        """Quote B replaced quote A; a transfer for A's total still lands on the customer's invoices, not nowhere."""
        run = _Run({"b2": "80000.00"})(_quoted(["b2"], "80000.00"), _transfer("40000.00", tx="tx-a"))

        assert run.proc.call_args.kwargs["billing_id"] == "b2"
        run.hold.assert_not_called()

    def test_money_left_after_the_quoted_invoices_were_settled_elsewhere_is_held_and_clears_the_stale_quote(self) -> None:
        run = _Run({"b1": "0.00"})(_quoted(["b1"], "50000.00"), _transfer("51000.00"))

        run.proc.assert_not_called()
        assert run.held()["reason"] == "invoices_settled"
        assert run.held()["amount_ngn"] == D("50000.00")
        run.clear.assert_called_once_with("t1", "dva-1")
        run.attach.assert_called_once_with("sk_platform", account_number="9988776655", subaccount="ACCT_tenant")

    def test_cancelled_and_carried_over_invoices_are_dropped_when_keeping_a_partial_quote(self) -> None:
        def refuse_unpayable(**kwargs):
            if kwargs["billing_id"] in {"b-cancel", "b-moved"}:
                raise BusinessRuleViolationError("Cannot accept payments.", rule_id="BR-WEBHOOK-001")
            return None

        run = _Run(
            {"b-cancel": "20000.00", "b-moved": "20000.00", "b-open": "50000.00"},
            statuses={"b-cancel": "cancelled", "b-moved": "released_with_outstanding", "b-open": "unpaid"},
            carried_over={"b-moved"},
        )(
            _quoted(["b-cancel", "b-moved", "b-open"], "90000.00"),
            _transfer("50000.00"),
            proc_side_effect=refuse_unpayable,
        )

        run.keep.assert_called_once_with("t1", "dva-1", ["b-open"], D("40000.00"), fee_ngn=D("1000.00"))

    def test_a_refused_invoice_does_not_strand_the_others_and_its_share_is_held(self) -> None:
        def refuse_b1(**kwargs):
            if kwargs["billing_id"] == "b1":
                raise BusinessRuleViolationError("Billing b1 cannot accept payments (cancelled).", rule_id="BR-WEBHOOK-001")
            return None

        run = _Run({"b1": "30000.00", "b2": "20000.00"})(
            _quoted(["b1", "b2"], "50000.00"), _transfer("51000.00"), proc_side_effect=refuse_b1
        )

        assert [c.kwargs["billing_id"] for c in run.proc.call_args_list] == ["b1", "b2"], "b2 is still paid after b1 refuses"
        assert run.proc.call_args.kwargs["amount_ngn"] == D("20000.00"), "b2 gets its own balance, not b1's share"
        assert run.held()["reason"] == "invoice_not_payable"
        assert run.held()["amount_ngn"] == D("30000.00")

    def test_redelivery_after_mid_loop_crash_only_applies_the_remaining_amount(self) -> None:
        """Delivery 1 paid b1 (30k) then crashed before b2 (20k). Retry must credit b2 20k, never 50k."""
        run = _Run({"b1": "0.00", "b2": "20000.00"}, recorded_ngn="30000.00")(
            _quoted(["b1", "b2"], "50000.00"), _transfer("51000.00")
        )

        run.proc.assert_called_once()
        assert run.proc.call_args.kwargs["billing_id"] == "b2"
        assert run.proc.call_args.kwargs["amount_ngn"] == D("20000.00")
        run.hold.assert_not_called()

    def test_redelivery_after_crash_before_hold_still_holds_the_refused_share(self) -> None:
        """Delivery 1 paid b1 (30k), b2 (20k) refused, crashed before holding. Retry must still hold 20k."""

        def refuse_b2(**kwargs):
            if kwargs["billing_id"] == "b2":
                raise BusinessRuleViolationError("Billing b2 cancelled.", rule_id="BR-WEBHOOK-001")
            return None

        run = _Run({"b1": "0.00", "b2": "20000.00"}, recorded_ngn="30000.00")(
            _quoted(["b1", "b2"], "50000.00"), _transfer("51000.00"), proc_side_effect=refuse_b2
        )

        assert run.held()["reason"] == "invoice_not_payable"
        assert run.held()["amount_ngn"] == D("20000.00")

    @pytest.mark.parametrize("mode", ["byo_paystack"])
    def test_an_enterprise_account_keeps_odums_standing_split(self, mode: str) -> None:
        quote = {**_quoted(["b1"], "50000.00"), "provider_mode": mode}
        with patch("services.payment_release.webhook.verify_enterprise_split_settlement", return_value=(True, D("1000"))):
            run = _Run({"b1": "50000.00"})(quote, _transfer("51000.00"))
        run.attach.assert_not_called()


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
