"""A card or DVA payment that pays an invoice issues its release note and sends a receipt (journey audit CU-04, JD-2).

Before, ``process_webhook_payment`` recorded the money and stopped: no release note (a staff-confirmed payment issues
one), no receipt, no word to staff, while the page promised "automatic QR release note delivery".
"""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from services.payment_release import service as pr_service

D = Decimal


def _pay(status: str = "paid", *, suppress: bool = False, notify: bool = True, auto_issue=(None, "not_at_warehouse"), **kw):
    recorded = SimpleNamespace(
        payment={"id": "pay-1", "created_at": "2026-12-08T00:00:00Z"},
        billing={"id": "b1", "status": status, "balance_ngn": D("0.00") if status != "partially_paid" else D("500.00")},
        overpayment_ngn=D("0.00"),
    )
    billing = {"id": "b1", "customer_id": "c1", "invoice_number": "INV-0001", "status": "unpaid", "balance_ngn": D("1000.00")}
    with (
        patch.object(pr_service.repo, "get_billing_by_id", return_value=billing),
        patch.object(pr_service.repo, "record_payment", return_value=recorded) as record,
        patch.object(pr_service, "publish_event"),
        patch.object(pr_service, "log_audit"),
        patch.object(pr_service, "_auto_issue_release_note", return_value=auto_issue) as issue,
        patch.object(pr_service, "_notify_customer") as customer,
        patch.object(pr_service, "notify_staff") as staff,
    ):
        result = pr_service.process_webhook_payment(
            tenant_id="t1",
            billing_id="b1",
            amount_ngn=D("1000.00"),
            payment_method="paystack",
            payment_reference="ref-1",
            gateway_transaction_id="tx-1",
            suppress_auto_release=suppress,
            notify=notify,
            **kw,
        )
    return SimpleNamespace(result=result, record=record, issue=issue, customer=customer, staff=staff)


def _events(run) -> list[str]:
    return [c.kwargs["event_type"] for c in run.staff.call_args_list]


class TestReleaseNote:
    def test_a_paid_invoice_issues_its_release_note_as_the_system(self) -> None:
        run = _pay(auto_issue=({"id": "rn-1", "release_note_number": "RN-1"}, None))

        args = run.issue.call_args.args
        assert (args[0], args[1], args[2], args[3]) == ("t1", "b1", None, pr_service.SYSTEM_ACTOR)
        assert run.result["auto_release_note"] == {"id": "rn-1", "release_note_number": "RN-1"}
        assert "release_note_needs_staff" not in _events(run)

    def test_a_part_payment_issues_nothing(self) -> None:
        run = _pay("partially_paid")
        run.issue.assert_not_called()

    def test_a_payment_whose_split_did_not_settle_issues_nothing(self) -> None:
        run = _pay(suppress=True)
        run.issue.assert_not_called()

    def test_staff_are_asked_when_the_note_could_not_be_issued(self) -> None:
        run = _pay(auto_issue=(None, "failed"))

        call = next(c for c in run.staff.call_args_list if c.kwargs["event_type"] == "release_note_needs_staff")
        assert call.kwargs["target_role"] == "nigeria_office_staff"
        assert "INV-0001" in call.kwargs["title"]

    @pytest.mark.parametrize("reason", ["not_at_warehouse", "nothing_to_release", "not_paid"])
    def test_staff_are_not_asked_when_there_is_nothing_for_them_to_do(self, reason: str) -> None:
        run = _pay(auto_issue=(None, reason))
        assert "release_note_needs_staff" not in _events(run)


class TestReceipt:
    def test_the_customer_gets_a_receipt_and_staff_are_told(self) -> None:
        run = _pay()

        event, data = run.customer.call_args.args[2], run.customer.call_args.args[4]
        assert event == "payment_claim_confirmed", "reuses the approved WhatsApp template"
        assert (data["amount_ngn"], data["invoices"]) == ("1,000.00", "INV-0001")
        assert "online_payment_received" in _events(run)

    def test_a_dva_part_sends_no_receipt_of_its_own(self) -> None:
        """A transfer spread over several invoices sends one receipt for all of them (process_dva_webhook_payment)."""
        run = _pay(notify=False)
        run.customer.assert_not_called()
        assert "online_payment_received" not in _events(run)

    def test_a_duplicate_delivery_does_nothing(self) -> None:
        with (
            patch.object(
                pr_service.repo, "get_billing_by_id", return_value={"id": "b1", "customer_id": "c1", "status": "unpaid"}
            ),
            patch.object(pr_service.repo, "record_payment", return_value=None),
            patch.object(pr_service, "_auto_issue_release_note") as issue,
            patch.object(pr_service, "_notify_customer") as customer,
        ):
            result = pr_service.process_webhook_payment("t1", "b1", D("1000"), "paystack", "ref-1", "tx-1")
        assert result is None
        issue.assert_not_called()
        customer.assert_not_called()


def test_an_overpayment_choice_reaches_the_refund() -> None:
    run = _pay(overpayment_choice="credit_next_shipment")
    assert run.record.call_args.kwargs["overpayment_choice"] == "credit_next_shipment"


class TestAutoIssueReasons:
    def _issue(
        self,
        billing: dict | None,
        *,
        released: int = 0,
        expired_picked: int = 0,
        has_expired_unreissued: bool = False,
    ):
        with (
            patch.object(pr_service.repo, "get_billing_by_id", return_value=billing),
            patch.object(pr_service.repo, "has_unreissued_expired_release_note", return_value=has_expired_unreissued),
            patch.object(pr_service.repo, "get_active_release_note_total_cartons", return_value=released),
            patch.object(pr_service.repo, "get_expired_picked_up_cartons", return_value=expired_picked),
            patch.object(pr_service.repo, "get_approved_carton_tags_for_billing", return_value=[]),
            patch.object(pr_service.repo, "get_active_release_note_carton_tags", return_value=[]),
            patch.object(pr_service, "generate_release_note", return_value={"id": "rn-1"}) as gen,
        ):
            out = pr_service._auto_issue_release_note("t1", "b1", None, pr_service.SYSTEM_ACTOR)
        return out, gen

    def _billing(self, **kw) -> dict:
        return {
            "id": "b1",
            "customer_id": "c1",
            "container_id": "k1",
            "status": "paid",
            "container_status": "at_warehouse",
            "total_cartons": 5,
            **kw,
        }

    def test_goods_not_at_the_warehouse_wait(self) -> None:
        assert self._issue(self._billing(container_status="cleared"))[0] == (None, "not_at_warehouse")

    def test_every_carton_already_released(self) -> None:
        assert self._issue(self._billing(), released=5)[0] == (None, "nothing_to_release")

    def test_an_unpaid_invoice(self) -> None:
        assert self._issue(self._billing(status="partially_paid"))[0] == (None, "not_paid")

    def test_the_note_is_issued_for_the_remaining_cartons(self) -> None:
        (note, reason), gen = self._issue(self._billing(), released=2)
        assert (note["id"], reason) == ("rn-1", None)
        assert gen.call_args.kwargs["req"].packages_released == 3
        assert gen.call_args.kwargs["ctx"] is pr_service.SYSTEM_ACTOR

    def test_expired_unreissued_note_asks_staff_instead_of_over_releasing(self) -> None:
        (note, reason), gen = self._issue(self._billing(), has_expired_unreissued=True)
        assert (note, reason) == (None, "expired_note_needs_reissue")
        gen.assert_not_called()

    def test_expired_picked_up_cartons_are_not_re_released(self) -> None:
        (note, reason), gen = self._issue(self._billing(), released=1, expired_picked=2)
        assert (note["id"], reason) == ("rn-1", None)
        assert gen.call_args.kwargs["req"].packages_released == 2

    def test_a_failure_is_reported_not_raised(self) -> None:
        with (
            patch.object(pr_service.repo, "get_billing_by_id", side_effect=RuntimeError("db")),
        ):
            assert pr_service._auto_issue_release_note("t1", "b1", None, pr_service.SYSTEM_ACTOR) == (None, "failed")


def test_deferred_auto_release_issues_notes_on_warehouse_arrival_and_skips_tampered() -> None:
    paid_rows = [
        {"id": "b-ok", "invoice_number": "INV-1", "status": "paid"},
        {"id": "b-tamper", "invoice_number": "INV-2", "status": "paid"},
        {"id": "b-expired", "invoice_number": "INV-3", "status": "paid"},
    ]
    with (
        patch.object(pr_service.repo, "list_paid_billings_for_container", return_value=paid_rows),
        patch.object(
            pr_service.repo,
            "has_split_tampered_ledger_for_billing",
            side_effect=lambda _t, bid: bid == "b-tamper",
        ),
        patch.object(
            pr_service,
            "_auto_issue_release_note",
            side_effect=[({"id": "rn-ok"}, None), (None, "expired_note_needs_reissue")],
        ) as issue,
        patch.object(pr_service, "notify_staff") as staff,
    ):
        issued = pr_service.auto_issue_release_notes_for_container("t1", "k1", request_id="req-1")

    assert issued == [{"id": "rn-ok"}]
    assert [c.args[1] for c in issue.call_args_list] == ["b-ok", "b-expired"]
    assert staff.call_args.kwargs["event_type"] == "release_note_needs_staff"
    assert "INV-3" in staff.call_args.kwargs["title"]


def test_the_system_actor_never_authorises_credit() -> None:
    assert pr_service.SYSTEM_ACTOR.role == "system"
    assert pr_service.SYSTEM_ACTOR.has_role("tenant_admin") is False
