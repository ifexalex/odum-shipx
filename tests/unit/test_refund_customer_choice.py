"""The customer completes a refund opened for them, sees every refund, and hears each decision (journey audit Phase 1c).

CU-05 / owner decision JD-3: ``PATCH /v1/refunds/{id}/customer-choice`` takes credit or a bank account, once, while staff
have not reviewed the refund. CU-09: ``GET /v1/refunds`` serves the customer their own refunds, and approve, credit,
payout and rejection each send the customer one message. The SQL runs against Postgres in
``tests/db/test_refund_customer_choice.py``.
"""

import json
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from services.refunds import service
from services.refunds.models import CustomerRefundChoiceRequest, UpdateRefundBankDetailsRequest
from shared.exceptions import BusinessRuleViolationError, IllegalTransitionError, ResourceNotFoundError
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
CUSTOMER_ID = "cccccccc-cccc-cccc-cccc-cccccccccccc"
REFUND_UUID = "11111111-1111-1111-1111-111111111111"
BILLING_UUID = "22222222-2222-2222-2222-222222222222"
NOW = datetime(2026, 12, 8, tzinfo=UTC)


def _ctx(role: UserRole = UserRole.CUSTOMER, user_id: str = "portal-user-1") -> TenantContext:
    return TenantContext(tenant_id=TENANT_ID, user_id=user_id, role=role)


def _refund(**kwargs) -> dict:
    """An automatic overpayment refund: opened by the system, waiting for the customer."""
    return {
        "id": "refund-001",
        "tenant_id": TENANT_ID,
        "customer_id": CUSTOMER_ID,
        "billing_id": "billing-001",
        "invoice_number": "INV-0042",
        "damage_claim_id": None,
        "refund_type": "overpayment",
        "amount_ngn": Decimal("12500.00"),
        "amount_approved_ngn": None,
        "status": "pending_review",
        "customer_choice": None,
        "customer_choice_at": None,
        "requested_by": None,
        "reason": "Overpayment on INV-0042",
        "created_at": NOW,
        **kwargs,
    }


_BANK = {"bank_name": "Zenith Bank", "account_number": "0123456789", "account_name": "Ngozi Adeyemi"}


class TestChooseRefund:
    def _choose(self, req: CustomerRefundChoiceRequest, refund: dict | None = None, recorded: dict | None = None):
        refund = refund or _refund()
        with (
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": CUSTOMER_ID}),
            patch.object(service.repo, "get_refund_request_by_id", return_value=refund),
            patch.object(
                service.repo,
                "record_customer_choice",
                return_value=recorded if recorded is not None else {**refund, "customer_choice_at": NOW},
            ) as record,
            patch.object(service, "log_audit") as audit,
            patch.object(service, "notify_customer") as customer,
            patch.object(service, "notify_staff") as staff,
        ):
            result = service.choose_refund(TENANT_ID, "refund-001", req, ctx=_ctx())
        return result, record, audit, customer, staff

    def test_credit_is_stored_with_no_bank_details_and_staff_are_told(self) -> None:
        req = CustomerRefundChoiceRequest(customer_choice="credit_next_shipment")
        result, record, audit, customer, staff = self._choose(req)

        assert record.call_args.args[2] == {
            "customer_choice": "credit_next_shipment",
            "bank_name": None,
            "account_number": None,
            "account_name": None,
        }
        assert audit.call_args.kwargs["action"] == "CUSTOMER_CHOICE"
        assert audit.call_args.kwargs["after_state"] == {"customer_choice": "credit_next_shipment"}
        customer.assert_not_called()  # nothing paid out, nothing to check
        assert {c.kwargs["target_role"] for c in staff.call_args_list} == {"accounting_staff", "finance_manager"}
        assert "credit on their next invoice" in staff.call_args_list[0].kwargs["body"]
        assert result["awaiting_customer"] is False

    def test_a_bank_account_is_masked_in_the_audit_and_confirmed_to_the_customer(self) -> None:
        req = CustomerRefundChoiceRequest(customer_choice="immediate_refund", **_BANK)
        _, record, audit, customer, staff = self._choose(req)

        assert record.call_args.args[2]["account_number"] == "0123456789"  # the repository encrypts it
        after = audit.call_args.kwargs["after_state"]
        assert after == {
            "customer_choice": "immediate_refund",
            "bank_name": "Zenith Bank",
            "account_number": "***",
            "account_name": "***",
        }
        # Payout-fraud check: the customer hears, on their own channels, which account was named.
        customer.assert_called_once()
        assert customer.call_args.args[2] == "refund_bank_details_received"
        assert customer.call_args.args[4] == {"amount_ngn": "12,500.00", "bank_name": "Zenith Bank", "account_ending": "6789"}
        assert "0123456789" not in json.dumps(customer.call_args.kwargs) + json.dumps(customer.call_args.args[4])
        assert {c.kwargs["target_role"] for c in staff.call_args_list} == {"accounting_staff", "finance_manager"}

    def test_the_customer_reads_their_account_number_masked(self) -> None:
        req = CustomerRefundChoiceRequest(customer_choice="immediate_refund", **_BANK)
        recorded = {**_refund(), "customer_choice": "immediate_refund", "customer_choice_at": NOW, **_BANK}
        result, *_ = self._choose(req, recorded=recorded)
        assert result["bank_details"]["account_number"] == "******6789"

    def test_another_customers_refund_is_not_found(self) -> None:
        req = CustomerRefundChoiceRequest(customer_choice="credit_next_shipment")
        with pytest.raises(ResourceNotFoundError):
            self._choose(req, refund=_refund(customer_id="someone-else"))

    @pytest.mark.parametrize(
        "state",
        [
            {"customer_choice_at": NOW, "customer_choice": "credit_next_shipment"},  # chosen already
            {"status": "pending_approval"},  # staff reviewed it
            {"status": "applied_as_credit"},
        ],
    )
    def test_a_refund_that_no_longer_waits_for_the_customer_is_refused(self, state: dict) -> None:
        req = CustomerRefundChoiceRequest(customer_choice="credit_next_shipment")
        with pytest.raises(IllegalTransitionError):
            self._choose(req, refund=_refund(**state))

    def test_losing_a_race_with_staff_review_is_refused(self) -> None:
        req = CustomerRefundChoiceRequest(customer_choice="credit_next_shipment")
        with pytest.raises(IllegalTransitionError):
            self._choose(req, recorded={})

    def test_the_route_is_for_customers_only(self) -> None:
        from services.refunds import handler

        event = {
            "requestContext": {"http": {"method": "PATCH", "path": f"/v1/refunds/{REFUND_UUID}/customer-choice"}},
            "body": json.dumps({"customer_choice": "credit_next_shipment"}),
        }
        with (
            patch("services.refunds.handler.get_tenant_context", return_value=_ctx()),
            patch("services.refunds.handler.record_usage"),
            patch.object(service, "choose_refund", return_value={"id": REFUND_UUID}) as choose,
        ):
            resp = handler.lambda_handler(event, None)
        assert resp["statusCode"] == 200
        assert choose.call_args.args[2].customer_choice == "credit_next_shipment"

        with (
            patch("services.refunds.handler.get_tenant_context", return_value=_ctx(UserRole.NIGERIA_OFFICE_STAFF)),
            patch("services.refunds.handler.record_usage"),
        ):
            resp = handler.lambda_handler(event, None)
        assert resp["statusCode"] == 403

    def test_a_bank_refund_without_its_details_is_refused_at_the_boundary(self) -> None:
        with pytest.raises(ValueError, match="needs bank_name"):
            CustomerRefundChoiceRequest(customer_choice="immediate_refund", bank_name="Zenith Bank")
        with pytest.raises(ValueError, match="only taken for a refund to a bank"):
            CustomerRefundChoiceRequest(customer_choice="credit_next_shipment", **_BANK)


class TestCustomerRefundList:
    def test_a_customer_gets_only_their_own_refunds_in_the_customer_view(self) -> None:
        row = _refund(debt_check_notes="has a debt on INV-0040", approval_level="manager", reason="staff wrote this")
        with (
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": CUSTOMER_ID}),
            patch.object(service.repo, "list_refund_requests", return_value=([row], None, False)) as listed,
        ):
            page, _, _ = service.list_refunds(
                TENANT_ID, _ctx(), {"customer_id": "someone-else", "billing_id": "billing-001"}, 50, None
            )

        assert listed.call_args.args[1] == {"customer_id": CUSTOMER_ID, "billing_id": "billing-001"}
        (refund,) = page
        assert refund["debt_check_notes"] is None and refund["approval_level"] is None
        assert refund["reason"] is None  # staff wrote it
        assert refund["awaiting_customer"] is True

    def test_a_customer_with_no_profile_gets_nothing(self) -> None:
        with (
            patch.object(service.repo, "get_customer_by_user_id", return_value=None),
            patch.object(service.repo, "list_refund_requests") as listed,
        ):
            assert service.list_refunds(TENANT_ID, _ctx(), {}, 50, None) == ([], None, False)
        listed.assert_not_called()

    def test_staff_get_the_full_record(self) -> None:
        row = _refund(debt_check_notes="clear")
        with patch.object(service.repo, "list_refund_requests", return_value=([row], None, False)) as listed:
            page, _, _ = service.list_refunds(TENANT_ID, _ctx(UserRole.TENANT_ADMIN), {"billing_id": "b1"}, 50, None)
        assert listed.call_args.args[1] == {"billing_id": "b1"}
        assert page[0]["debt_check_notes"] == "clear"

    def test_the_list_route_serves_customers_and_passes_billing_id(self) -> None:
        from services.refunds import handler

        event = {
            "requestContext": {"http": {"method": "GET", "path": "/v1/refunds"}},
            "queryStringParameters": {"billing_id": BILLING_UUID},
        }
        with (
            patch("services.refunds.handler.get_tenant_context", return_value=_ctx()),
            patch("services.refunds.handler.record_usage"),
            patch.object(service, "list_refunds", return_value=([], None, False)) as listed,
        ):
            resp = handler.lambda_handler(event, None)
        assert resp["statusCode"] == 200
        assert listed.call_args.args[2] == {"billing_id": BILLING_UUID}

    def test_invalid_uuid_in_path_or_query_returns_422(self) -> None:
        from services.refunds import handler

        for event in (
            {"requestContext": {"http": {"method": "GET", "path": "/v1/refunds/not-a-uuid"}}},
            {
                "requestContext": {"http": {"method": "GET", "path": "/v1/refunds"}},
                "queryStringParameters": {"billing_id": "bad-billing-id"},
            },
        ):
            with (
                patch("services.refunds.handler.get_tenant_context", return_value=_ctx()),
                patch("services.refunds.handler.record_usage"),
            ):
                resp = handler.lambda_handler(event, None)
            assert resp["statusCode"] == 422

    def test_payout_notes_are_scrubbed_from_customer_view(self) -> None:
        row = _refund(status="processed", payout_reference="TRF-1", payout_notes="Internal finance note: paid from GTB ops acct")
        with (
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": CUSTOMER_ID}),
            patch.object(service.repo, "get_refund_request_by_id", return_value=row),
        ):
            viewed = service.get_refund(TENANT_ID, REFUND_UUID, _ctx())
        assert viewed["payout_notes"] is None
        assert viewed["payout_reference"] == "TRF-1"


class TestAwaitingCustomer:
    @pytest.mark.parametrize(
        ("state", "awaiting"),
        [
            ({}, True),
            ({"customer_choice_at": NOW}, False),
            ({"status": "pending_approval"}, False),
            ({"status": "rejected"}, False),
        ],
    )
    def test_only_an_unreviewed_refund_with_no_choice_waits(self, state: dict, awaiting: bool) -> None:
        assert service._fmt_refund(_refund(**state))["awaiting_customer"] is awaiting

    def test_a_customer_filing_their_own_refund_has_chosen(self) -> None:
        req = MagicMock()
        req.customer_id = ""
        req.billing_id = "billing-001"
        req.damage_claim_id = None
        req.refund_type.value = "overpayment"
        req.amount_requested_ngn = Decimal("100")
        req.customer_choice.value = "credit_next_shipment"
        req.notes = None
        req.bank_name = req.account_number = req.account_name = None
        billing = {
            "customer_id": CUSTOMER_ID,
            "status": "overpaid",
            "amount_paid_ngn": Decimal("600"),
            "total_ngn": Decimal("500"),
        }
        with (
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": CUSTOMER_ID}),
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "sum_active_refunds_for_billing", return_value=Decimal("0")),
            patch.object(service.repo, "create_refund_request", return_value=_refund(customer_choice_at=NOW)) as create,
            patch.object(service, "log_audit"),
        ):
            service.create_refund(TENANT_ID, req, actor_id="portal-user-1", ctx=_ctx())
        assert create.call_args.args[1]["customer_choice_at"] is not None

    @pytest.mark.parametrize(("choice", "waits"), [("immediate_refund", False), (None, True)])
    def test_staff_filing_with_the_customer_s_choice_records_it(self, choice: str | None, waits: bool) -> None:
        """A staff-entered account is final; a staff refund with no choice still waits for the customer."""
        req = MagicMock()
        req.customer_id = CUSTOMER_ID
        req.billing_id = "billing-001"
        req.damage_claim_id = None
        req.refund_type.value = "overpayment"
        req.amount_requested_ngn = Decimal("100")
        req.customer_choice = MagicMock(value=choice) if choice else None
        req.notes = None
        req.bank_name, req.account_number, req.account_name = ("Zenith Bank", "0123456789", "Ngozi") if choice else (None,) * 3
        billing = {
            "customer_id": CUSTOMER_ID,
            "status": "overpaid",
            "amount_paid_ngn": Decimal("600"),
            "total_ngn": Decimal("500"),
        }
        with (
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "sum_active_refunds_for_billing", return_value=Decimal("0")),
            patch.object(service.repo, "create_refund_request", return_value=_refund()) as create,
            patch.object(service, "log_audit"),
        ):
            service.create_refund(TENANT_ID, req, actor_id="staff-1", ctx=_ctx(UserRole.ACCOUNTING_STAFF, "staff-1"))
        assert (create.call_args.args[1]["customer_choice_at"] is None) is waits


class TestOutcomeNotifications:
    """CU-09: each decision sends the customer one message, in their language (the notification service picks it)."""

    def _approve(self, choice: str) -> MagicMock:
        bank_fields = _BANK if choice == "immediate_refund" else {}
        refund = _refund(status="pending_approval", customer_choice=choice, customer_choice_at=NOW, **bank_fields)
        final = "applied_as_credit" if choice == "credit_next_shipment" else "approved"
        req = MagicMock(amount_approved_ngn=Decimal("12500"), approval_level="manager", customer_choice=None)
        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=refund),
            patch.object(
                service.repo,
                "approve_refund_and_adjust_billing",
                return_value={**refund, "status": final, "amount_approved_ngn": Decimal("12500")},
            ),
            patch.object(service, "log_audit"),
            patch.object(service, "publish_event"),
            patch.object(service, "notify_customer") as customer,
        ):
            service.approve_refund(TENANT_ID, "refund-001", req, actor_id="admin-1", ctx=_ctx(UserRole.TENANT_ADMIN))
        return customer

    def test_a_bank_refund_approved(self) -> None:
        customer = self._approve("immediate_refund")
        customer.assert_called_once()
        assert customer.call_args.args[2] == "refund_approved"
        assert customer.call_args.args[4] == {"amount_ngn": "12,500.00"}
        assert customer.call_args.kwargs["entity_type"] == "refund_request"
        assert "INV-0042" in customer.call_args.kwargs["bell_body"]

    def test_a_refund_taken_as_credit(self) -> None:
        customer = self._approve("credit_next_shipment")
        assert customer.call_args.args[2] == "refund_credited"

    def test_a_payout_carries_its_transfer_reference(self) -> None:
        refund = _refund(status="approved", amount_approved_ngn=Decimal("12500"))
        req = MagicMock(payout_reference="FT26120812345", notes=None)
        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=refund),
            patch.object(
                service.repo,
                "update_refund_status",
                return_value={**refund, "status": "processed", "payout_reference": "FT26120812345"},
            ),
            patch.object(service, "log_audit"),
            patch.object(service, "publish_event"),
            patch.object(service, "notify_customer") as customer,
        ):
            service.process_refund(TENANT_ID, "refund-001", req, actor_id="admin-1", ctx=_ctx(UserRole.TENANT_ADMIN))
        assert customer.call_args.args[2] == "refund_paid"
        assert customer.call_args.args[4] == {"amount_ngn": "12,500.00", "payout_reference": "FT26120812345"}

    def test_a_rejection_carries_its_reason(self) -> None:
        refund = _refund()
        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=refund),
            patch.object(
                service.repo,
                "update_refund_status",
                return_value={**refund, "status": "rejected", "rejection_reason": "used on INV-0043"},
            ),
            patch.object(service, "log_audit"),
            patch.object(service, "notify_customer") as customer,
        ):
            service.reject_refund(
                TENANT_ID, "refund-001", "used on INV-0043", actor_id="admin-1", ctx=_ctx(UserRole.TENANT_ADMIN)
            )
        assert customer.call_args.args[2] == "refund_rejected"
        assert customer.call_args.args[4] == {"amount_ngn": "12,500.00", "reason": "used on INV-0043"}

    @pytest.mark.parametrize(("passed", "sent"), [(False, True), (True, False)])
    def test_a_failed_debt_check_rejects_and_tells_the_customer(self, passed: bool, sent: bool) -> None:
        refund = _refund(customer_choice="credit_next_shipment")
        status = "pending_approval" if passed else "rejected"
        req = MagicMock(debt_check_passed=passed, debt_check_notes="owes NGN 40,000 on INV-0040")
        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=refund),
            patch.object(service.repo, "get_outstanding_carryovers_for_customer", return_value=[]),
            patch.object(service.repo, "get_unpaid_billing_totals_for_customer", return_value=Decimal("0")),
            patch.object(
                service.repo,
                "update_refund_status",
                return_value={**refund, "status": status, "rejection_reason": None if passed else "owes NGN 40,000 on INV-0040"},
            ),
            patch.object(service, "log_audit"),
            patch.object(service, "notify_customer") as customer,
        ):
            service.accounts_review(TENANT_ID, "refund-001", req, actor_id="staff-1", ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF))
        assert customer.called is sent


class TestDebtCheck:
    def test_open_invoices_come_from_the_shared_exposure(self) -> None:
        """Each debt once: the same figure as the credit-release request (``shared.credit_exposure``)."""
        from services.refunds import repository

        with patch.object(
            repository,
            "customer_credit_exposure",
            return_value={"unpaid_billing_ngn": Decimal("7000"), "active_carryover_ngn": Decimal("5000")},
        ) as exposure:
            assert repository.get_unpaid_billing_totals_for_customer(TENANT_ID, CUSTOMER_ID) == Decimal("7000")
        exposure.assert_called_once_with(TENANT_ID, CUSTOMER_ID)


class TestRouteAccess:
    def test_staff_cannot_answer_for_the_customer(self) -> None:
        """Staff decide a refund in review. A staff caller who reaches the service has no customer record: 404."""
        with (
            patch.object(service.repo, "get_customer_by_user_id", return_value=None),
            patch.object(service.repo, "get_refund_request_by_id", return_value=_refund()),
            patch.object(service.repo, "record_customer_choice") as record,
            pytest.raises(ResourceNotFoundError),
        ):
            service.choose_refund(
                TENANT_ID,
                "refund-001",
                CustomerRefundChoiceRequest(customer_choice="credit_next_shipment"),
                ctx=_ctx(UserRole.TENANT_ADMIN, "admin-1"),
            )
        record.assert_not_called()


class TestApprovedRejectionAndBankDetailsUpdate:
    def test_rejecting_approved_overpayment_refund_restores_billing_atomically(self) -> None:
        refund = _refund(
            id=REFUND_UUID,
            status="approved",
            refund_type="overpayment",
            billing_id=BILLING_UUID,
            amount_ngn=Decimal("12500.00"),
            amount_approved_ngn=Decimal("12500.00"),
            settled_billing_ngn=Decimal("12500.00"),
        )
        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=refund),
            patch.object(
                service.repo,
                "reject_refund_and_restore_billing",
                return_value={**refund, "status": "rejected", "rejection_reason": "Wrong bank account"},
            ) as restore,
            patch.object(service, "log_audit"),
            patch.object(service, "notify_customer") as customer,
        ):
            result = service.reject_refund(
                TENANT_ID,
                REFUND_UUID,
                "Wrong bank account",
                actor_id="admin-1",
                ctx=_ctx(UserRole.TENANT_ADMIN, "admin-1"),
                request_id="req-99",
            )
        assert result["status"] == "rejected"
        restore.assert_called_once()
        assert restore.call_args.kwargs["billing_id"] == BILLING_UUID
        assert restore.call_args.kwargs["restore_ngn"] == Decimal("12500.00")
        assert customer.call_args.args[3] == "req-99"

    def test_staff_updates_bank_details_pre_payout_with_audit_and_customer_confirmation(self) -> None:
        from services.refunds import handler

        refund = _refund(id=REFUND_UUID, status="approved", customer_choice="immediate_refund", **_BANK)
        new_bank = {
            "bank_name": "GTBank",
            "account_number": "9876543210",
            "account_name": "Ngozi Adeyemi",
            "reason": "Verified customer phone request to switch closed account",
        }
        req = UpdateRefundBankDetailsRequest(**new_bank)
        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=refund),
            patch.object(
                service.repo,
                "update_refund_bank_details",
                return_value={
                    **refund,
                    "status": "pending_approval",
                    "bank_name": "GTBank",
                    "account_number": "9876543210",
                    "account_name": "Ngozi Adeyemi",
                },
            ),
            patch.object(service, "log_audit") as audit,
            patch.object(service, "notify_customer") as customer,
            patch.object(service, "notify_staff") as staff_notify,
        ):
            updated = service.update_bank_details(
                TENANT_ID,
                REFUND_UUID,
                req,
                actor_id="staff-1",
                ctx=_ctx(UserRole.FINANCE_MANAGER, "staff-1"),
                request_id="req-bank-1",
            )
        assert updated["bank_details"]["bank_name"] == "GTBank"
        assert updated["status"] == "pending_approval"
        assert audit.call_args.kwargs["action"] == "UPDATE_BANK_DETAILS"
        assert audit.call_args.kwargs["after_state"]["account_number"] == "***"
        assert audit.call_args.kwargs["after_state"]["reason"] == new_bank["reason"]
        assert audit.call_args.kwargs["after_state"]["re_approval_required"] is True
        assert {c.kwargs["target_role"] for c in staff_notify.call_args_list} == {"tenant_admin", "finance_manager"}
        customer.assert_called_once()
        assert customer.call_args.args[2] == "refund_bank_details_received"
        assert customer.call_args.args[4]["account_ending"] == "3210"
        assert "bell_title_zh" in customer.call_args.kwargs

        # Route rejects customers & nigeria_office_staff (403) and admits Finance staff (200).
        event = {
            "requestContext": {"http": {"method": "PATCH", "path": f"/v1/refunds/{REFUND_UUID}/bank-details"}},
            "body": json.dumps(new_bank),
        }
        with (
            patch("services.refunds.handler.get_tenant_context", return_value=_ctx(UserRole.CUSTOMER)),
            patch("services.refunds.handler.record_usage"),
        ):
            assert handler.lambda_handler(event, None)["statusCode"] == 403
        with (
            patch("services.refunds.handler.get_tenant_context", return_value=_ctx(UserRole.ACCOUNTING_STAFF, "staff-1")),
            patch("services.refunds.handler.record_usage"),
            patch.object(service, "update_bank_details", return_value={"id": REFUND_UUID}),
        ):
            assert handler.lambda_handler(event, None)["statusCode"] == 200

    @pytest.mark.parametrize("status", ["processed", "applied_as_credit", "rejected"])
    def test_bank_details_update_refused_in_terminal_states(self, status: str) -> None:
        req = UpdateRefundBankDetailsRequest(**_BANK, reason="Phone verified update")
        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=_refund(status=status)),
            pytest.raises(IllegalTransitionError),
        ):
            service.update_bank_details(TENANT_ID, REFUND_UUID, req, actor_id="s1", ctx=_ctx(UserRole.TENANT_ADMIN, "s1"))

    def test_bank_details_update_refused_for_credit_refund(self) -> None:
        req = UpdateRefundBankDetailsRequest(**_BANK, reason="Phone verified update")
        with (
            patch.object(
                service.repo,
                "get_refund_request_by_id",
                return_value=_refund(status="pending_review", customer_choice="credit_next_shipment"),
            ),
            pytest.raises(BusinessRuleViolationError) as exc_info,
        ):
            service.update_bank_details(TENANT_ID, REFUND_UUID, req, actor_id="s1", ctx=_ctx(UserRole.TENANT_ADMIN, "s1"))
        assert exc_info.value.rule_id == "REFUND_IS_CREDIT"


class TestCustomerOverpaymentCapPaths:
    """CU-05 Done-when coverage: overpaid, not-overpaid, and already-refunded customer invoice paths."""

    def _customer_req(self, amount: Decimal) -> MagicMock:
        req = MagicMock()
        req.customer_id = ""
        req.billing_id = BILLING_UUID
        req.damage_claim_id = None
        req.refund_type.value = "overpayment"
        req.amount_requested_ngn = amount
        req.customer_choice.value = "credit_next_shipment"
        req.notes = None
        req.bank_name = req.account_number = req.account_name = None
        return req

    @pytest.mark.parametrize(
        ("paid", "total", "existing", "requested", "allowed"),
        [
            (Decimal("60000"), Decimal("50000"), Decimal("0"), Decimal("10000"), True),  # overpaid
            (Decimal("50000"), Decimal("50000"), Decimal("0"), Decimal("1000"), False),  # not overpaid
            (Decimal("60000"), Decimal("50000"), Decimal("10000"), Decimal("1000"), False),  # already refunded
        ],
    )
    def test_overpaid_not_overpaid_and_already_refunded(
        self, paid: Decimal, total: Decimal, existing: Decimal, requested: Decimal, allowed: bool
    ) -> None:
        billing = {
            "customer_id": CUSTOMER_ID,
            "status": "overpaid" if paid > total else "paid",
            "amount_paid_ngn": paid,
            "total_ngn": total,
        }
        with (
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": CUSTOMER_ID}),
            patch.object(service.repo, "get_billing_by_id", return_value=billing),
            patch.object(service.repo, "sum_active_refunds_for_billing", return_value=existing),
            patch.object(service.repo, "create_refund_request", return_value=_refund(customer_choice_at=NOW)),
            patch.object(service, "log_audit"),
        ):
            if allowed:
                res = service.create_refund(TENANT_ID, self._customer_req(requested), actor_id="portal-user-1", ctx=_ctx())
                assert res["id"] == "refund-001"
            else:
                with pytest.raises(BusinessRuleViolationError) as exc_info:
                    service.create_refund(TENANT_ID, self._customer_req(requested), actor_id="portal-user-1", ctx=_ctx())
                assert exc_info.value.rule_id == "REFUND_EXCEEDS_OVERPAYMENT"


class TestRefundNotificationsPolish:
    def test_awaiting_choice_helper_localizes_zh_bell_and_email_field_label(self) -> None:
        from scripts.create_wa_templates import BODIES, expected_param_count, validate
        from services.notification import service as notif_service
        from shared import customer_notifications as cn

        assert notif_service._field_label("amount_ngn") == "Amount (NGN)"
        assert "refund_awaiting_choice" in BODIES
        assert expected_param_count("refund_awaiting_choice") == 2
        assert all("refund_awaiting_choice" not in p for p in validate())

        zh_customer = {
            "id": CUSTOMER_ID,
            "user_id": "portal-zh-1",
            "name": "Wei",
            "phone": "+2348000000000",
            "email": "wei@example.com",
            "whatsapp": "",
            "locale": "zh",
        }
        with (
            patch.object(cn, "get_customer_contact", return_value=zh_customer),
            patch.object(cn, "enqueue_notifications") as enq,
            patch.object(cn, "notify_staff") as bell,
        ):
            cn.notify_customer_refund_awaiting_choice(
                TENANT_ID, CUSTOMER_ID, REFUND_UUID, Decimal("12500"), about="invoice INV-1", request_id="req-zh"
            )
        assert enq.call_args.kwargs["event_type"] == "refund_awaiting_choice"
        assert enq.call_args.kwargs["locale"] == "zh"
        assert bell.call_args.kwargs["title"] == "请选择退款方式"
        assert bell.call_args.kwargs["entity_type"] == "refund_request"
        assert bell.call_args.kwargs["entity_id"] == REFUND_UUID


class TestRefundHandlerDispatchAndEdgeCases:
    def test_handler_dispatches_get_review_approve_process_and_reject(self) -> None:
        from services.refunds import handler

        staff_ctx = _ctx(UserRole.TENANT_ADMIN, "admin-1")
        cases = [
            ("GET", f"/v1/refunds/{REFUND_UUID}", None, "get_refund", {"id": REFUND_UUID}),
            (
                "PATCH",
                f"/v1/refunds/{REFUND_UUID}/review",
                {"debt_check_passed": True, "debt_check_notes": "clear"},
                "accounts_review",
                {"id": REFUND_UUID, "status": "pending_approval"},
            ),
            (
                "PATCH",
                f"/v1/refunds/{REFUND_UUID}/approve",
                {"amount_approved_ngn": "12500", "approval_level": "manager"},
                "approve_refund",
                {"id": REFUND_UUID, "status": "approved"},
            ),
            (
                "PATCH",
                f"/v1/refunds/{REFUND_UUID}/process",
                {"payout_reference": "TRF-001"},
                "process_refund",
                {"id": REFUND_UUID, "status": "processed"},
            ),
            (
                "PATCH",
                f"/v1/refunds/{REFUND_UUID}/reject",
                {"reason": "Replaced"},
                "reject_refund",
                {"id": REFUND_UUID, "status": "rejected"},
            ),
        ]
        for method, path, body, fn_name, returned in cases:
            event: dict = {"requestContext": {"http": {"method": method, "path": path}}}
            if body is not None:
                event["body"] = json.dumps(body)
            with (
                patch("services.refunds.handler.get_tenant_context", return_value=staff_ctx),
                patch("services.refunds.handler.record_usage"),
                patch.object(service, fn_name, return_value=returned) as fn,
            ):
                resp = handler.lambda_handler(event, None)
            assert resp["statusCode"] == 200
            fn.assert_called_once()

    def test_reject_without_reason_returns_422_and_unknown_route_returns_404(self) -> None:
        from services.refunds import handler

        staff_ctx = _ctx(UserRole.TENANT_ADMIN, "admin-1")
        with (
            patch("services.refunds.handler.get_tenant_context", return_value=staff_ctx),
            patch("services.refunds.handler.record_usage"),
        ):
            r_reject = handler.lambda_handler(
                {
                    "requestContext": {"http": {"method": "PATCH", "path": f"/v1/refunds/{REFUND_UUID}/reject"}},
                    "body": json.dumps({"reason": "   "}),
                },
                None,
            )
            r_missing = handler.lambda_handler(
                {"requestContext": {"http": {"method": "DELETE", "path": f"/v1/refunds/{REFUND_UUID}"}}},
                None,
            )
        assert r_reject["statusCode"] == 422
        assert r_missing["statusCode"] == 404

    def test_update_bank_details_not_found_and_race_loss(self) -> None:
        req = UpdateRefundBankDetailsRequest(**_BANK, reason="Phone verified update")
        staff_ctx = _ctx(UserRole.TENANT_ADMIN, "admin-1")
        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=None),
            pytest.raises(ResourceNotFoundError),
        ):
            service.update_bank_details(TENANT_ID, REFUND_UUID, req, actor_id="admin-1", ctx=staff_ctx)

        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=_refund(id=REFUND_UUID, status="approved")),
            patch.object(service.repo, "update_refund_bank_details", return_value={}),
            pytest.raises(IllegalTransitionError),
        ):
            service.update_bank_details(TENANT_ID, REFUND_UUID, req, actor_id="admin-1", ctx=staff_ctx)
