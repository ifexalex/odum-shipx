"""Unit tests for Tier 2 Finance Phase 2: reconciliation, unapplied DVA, exports & reversals."""

import json
from contextlib import contextmanager
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from shared.exceptions import (
    BusinessRuleViolationError,
    DuplicateResourceError,
    IllegalTransitionError,
    SelfApprovalForbiddenError,
)
from shared.http_routing import resolve_service
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "10000000-0000-0000-0000-000000000001"
ACCT_ID = "10000000-0000-0000-0000-000000000016"
FM_ID = "10000000-0000-0000-0000-000000000017"
ADMIN_ID = "10000000-0000-0000-0000-000000000011"
BILLING_ID = "20000000-0000-0000-0000-000000000001"
CUSTOMER_ID = "30000000-0000-0000-0000-000000000001"
OTHER_CUSTOMER_ID = "30000000-0000-0000-0000-000000000002"
RECEIPT_ID = "40000000-0000-0000-0000-000000000001"
PAYMENT_ID = "50000000-0000-0000-0000-000000000001"
REVERSAL_ID = "60000000-0000-0000-0000-000000000001"


@contextmanager
def _noop_tx(_tenant_id: str):
    yield MagicMock()


def _event(
    method: str,
    path: str,
    *,
    role: str = "accounting_staff",
    user_id: str = ACCT_ID,
    body: dict | None = None,
    query: dict | None = None,
) -> dict:
    return {
        "requestContext": {
            "requestId": "req-p2-001",
            "http": {"method": method, "path": path},
            "authorizer": {
                "claims": {
                    "sub": user_id,
                    "custom:tenant_id": TENANT_ID,
                    "cognito:groups": f"{TENANT_ID}:{role}",
                }
            },
            "identity": {"sourceIp": "127.0.0.1"},
        },
        "body": json.dumps(body) if body is not None else None,
        "queryStringParameters": query or {},
    }


def _ctx(role: UserRole, user_id: str = ACCT_ID) -> TenantContext:
    return TenantContext(tenant_id=TENANT_ID, user_id=user_id, role=role)


class TestPhase2Routing:
    def test_http_routing_maps_phase2_paths(self) -> None:
        assert resolve_service("/v1/payments/claims") == "payment_release"
        assert resolve_service("/v1/payments/unapplied-receipts") == "payment_release"
        assert resolve_service(f"/v1/payments/unapplied-receipts/{RECEIPT_ID}/allocate") == "payment_release"
        assert resolve_service(f"/v1/payments/unapplied-receipts/{RECEIPT_ID}/refund") == "payment_release"
        assert resolve_service(f"/v1/payments/unapplied-receipts/{RECEIPT_ID}/dismiss") == "payment_release"
        assert resolve_service(f"/v1/payments/{PAYMENT_ID}/reversal-requests") == "payment_release"
        assert resolve_service("/v1/payments/reversal-requests") == "payment_release"
        assert resolve_service(f"/v1/payments/reversal-requests/{REVERSAL_ID}/approve") == "payment_release"
        assert resolve_service(f"/v1/payments/reversal-requests/{REVERSAL_ID}/reject") == "payment_release"
        assert resolve_service("/v1/billing/payments/export") == "excel"
        assert resolve_service("/v1/refunds/payout-batch/export") == "excel"


class TestCrossInvoicePaymentClaims:
    def test_accounting_lists_cross_invoice_claims(self, monkeypatch) -> None:
        from services.payment_release import handler

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda _t: None)
        with (
            patch("services.payment_release.handler.reconciliation.list_all_payment_claims") as mock_list,
            patch("shared.metering.record_usage"),
        ):
            mock_list.return_value = ([{"id": "c-1", "status": "pending"}], None, False)
            resp = handler.lambda_handler(_event("GET", "/v1/payments/claims", query={"status": "pending"}), {})

        assert resp["statusCode"] == 200
        body = json.loads(resp["body"])
        assert len(body["data"]) == 1
        mock_list.assert_called_once_with(TENANT_ID, {"status": "pending"}, 50, None)

    def test_nigeria_office_staff_forbidden_on_claims_queue(self, monkeypatch) -> None:
        from services.payment_release import handler

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda _t: None)
        with patch("shared.metering.record_usage"):
            resp = handler.lambda_handler(
                _event("GET", "/v1/payments/claims", role="nigeria_office_staff"),
                {},
            )
        assert resp["statusCode"] == 403


class TestUnappliedReceipts:
    def test_nigeria_office_staff_forbidden_on_unapplied_receipts(self, monkeypatch) -> None:
        from services.payment_release import handler

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda _t: None)
        with patch("shared.metering.record_usage"):
            resp = handler.lambda_handler(
                _event("GET", "/v1/payments/unapplied-receipts", role="nigeria_office_staff"),
                {},
            )
        assert resp["statusCode"] == 403

    def test_accounting_cannot_dismiss_unapplied_receipt(self, monkeypatch) -> None:
        from services.payment_release import handler

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda _t: None)
        with patch("shared.metering.record_usage"):
            resp = handler.lambda_handler(
                _event(
                    "PATCH",
                    f"/v1/payments/unapplied-receipts/{RECEIPT_ID}/dismiss",
                    role="accounting_staff",
                    body={"reason": "Duplicate bank alert verified"},
                ),
                {},
            )
        assert resp["statusCode"] == 403

    def test_finance_manager_can_dismiss_unapplied_receipt(self, monkeypatch) -> None:
        from services.payment_release import handler

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda _t: None)
        with (
            patch("services.payment_release.handler.reconciliation.dismiss_unapplied_receipt") as mock_dismiss,
            patch("shared.metering.record_usage"),
        ):
            mock_dismiss.return_value = {"id": RECEIPT_ID, "status": "dismissed"}
            resp = handler.lambda_handler(
                _event(
                    "PATCH",
                    f"/v1/payments/unapplied-receipts/{RECEIPT_ID}/dismiss",
                    role="finance_manager",
                    user_id=FM_ID,
                    body={"reason": "Duplicate transfer alert confirmed with bank"},
                ),
                {},
            )
        assert resp["statusCode"] == 200
        assert json.loads(resp["body"])["data"]["status"] == "dismissed"

    def test_allocate_rejects_customer_mismatch(self) -> None:
        from services.payment_release import reconciliation
        from services.payment_release.models import AllocateUnappliedReceiptRequest

        receipt = {"id": RECEIPT_ID, "customer_id": CUSTOMER_ID, "status": "open", "amount_ngn": Decimal("50000")}
        other_billing = {"id": BILLING_ID, "customer_id": OTHER_CUSTOMER_ID, "status": "unpaid"}

        with (
            patch.object(reconciliation.repo, "get_dva_unapplied_receipt_by_id", return_value=receipt),
            patch.object(reconciliation.repo, "get_billing_by_id", return_value=other_billing),
        ):
            with pytest.raises(BusinessRuleViolationError) as exc:
                reconciliation.allocate_unapplied_receipt(
                    TENANT_ID,
                    RECEIPT_ID,
                    AllocateUnappliedReceiptRequest(billing_id=BILLING_ID),
                    ctx=_ctx(UserRole.ACCOUNTING_STAFF),
                )
        assert exc.value.rule_id == "CUSTOMER_MISMATCH"

    def test_allocate_rejects_already_resolved_receipt(self) -> None:
        from services.payment_release import reconciliation
        from services.payment_release.models import AllocateUnappliedReceiptRequest

        receipt = {"id": RECEIPT_ID, "customer_id": CUSTOMER_ID, "status": "allocated", "amount_ngn": Decimal("50000")}
        with patch.object(reconciliation.repo, "get_dva_unapplied_receipt_by_id", return_value=receipt):
            with pytest.raises(IllegalTransitionError):
                reconciliation.allocate_unapplied_receipt(
                    TENANT_ID,
                    RECEIPT_ID,
                    AllocateUnappliedReceiptRequest(billing_id=BILLING_ID),
                    ctx=_ctx(UserRole.ACCOUNTING_STAFF),
                )

    def test_allocate_records_payment_and_marks_allocated(self) -> None:
        from services.payment_release import reconciliation
        from services.payment_release.models import AllocateUnappliedReceiptRequest

        receipt = {
            "id": RECEIPT_ID,
            "customer_id": CUSTOMER_ID,
            "status": "open",
            "amount_ngn": Decimal("50000.00"),
            "gateway_transaction_id": "tx-12345",
            "payment_reference": "DVA-REF-1",
        }
        billing = {"id": BILLING_ID, "customer_id": CUSTOMER_ID, "invoice_number": "ACME-INV-001", "status": "unpaid"}
        payment_result = {"payment_id": PAYMENT_ID, "new_payment_status": "paid"}

        with (
            patch.object(reconciliation.repo, "get_dva_unapplied_receipt_by_id", return_value=receipt),
            patch.object(reconciliation.repo, "get_billing_by_id", return_value=billing),
            patch.object(reconciliation.repo, "get_tenant_short", return_value="ACME"),
            patch.object(reconciliation, "tenant_transaction", _noop_tx),
            patch.object(reconciliation.repo, "lock_dva_unapplied_receipt", return_value=receipt),
            patch.object(reconciliation.payment_service, "confirm_payment", return_value=payment_result) as mock_pay,
            patch.object(
                reconciliation.repo,
                "resolve_dva_unapplied_receipt",
                return_value={**receipt, "status": "allocated", "allocated_payment_id": PAYMENT_ID},
            ) as mock_resolve,
            patch.object(reconciliation, "publish_event"),
            patch.object(reconciliation, "log_audit") as mock_audit,
            patch.object(reconciliation, "notify_customer"),
        ):
            res = reconciliation.allocate_unapplied_receipt(
                TENANT_ID,
                RECEIPT_ID,
                AllocateUnappliedReceiptRequest(billing_id=BILLING_ID, notes="Customer confirmed transfer"),
                ctx=_ctx(UserRole.ACCOUNTING_STAFF),
            )

        assert res["receipt"]["status"] == "allocated"
        assert res["payment"]["payment_id"] == PAYMENT_ID
        mock_pay.assert_called_once()
        mock_resolve.assert_called_once()
        mock_audit.assert_called_once()

    def test_refund_unapplied_receipt_opens_awaiting_customer_refund(self) -> None:
        from services.payment_release import reconciliation
        from services.payment_release.models import RefundUnappliedReceiptRequest

        receipt = {
            "id": RECEIPT_ID,
            "customer_id": CUSTOMER_ID,
            "status": "open",
            "amount_ngn": Decimal("35000.00"),
            "gateway_transaction_id": "tx-999",
            "payment_reference": "DVA-999",
        }
        refund_row = {"id": "70000000-0000-0000-0000-000000000001", "status": "pending_review"}

        with (
            patch.object(reconciliation.repo, "get_dva_unapplied_receipt_by_id", return_value=receipt),
            patch.object(reconciliation, "tenant_transaction", _noop_tx),
            patch.object(reconciliation.repo, "lock_dva_unapplied_receipt", return_value=receipt),
            patch.object(reconciliation.repo, "create_unapplied_refund_request", return_value=refund_row) as mock_ref,
            patch.object(
                reconciliation.repo,
                "resolve_dva_unapplied_receipt",
                return_value={**receipt, "status": "refunded", "refund_request_id": refund_row["id"]},
            ),
            patch.object(reconciliation, "log_audit"),
            patch.object(reconciliation, "notify_customer"),
        ):
            res = reconciliation.refund_unapplied_receipt(
                TENANT_ID,
                RECEIPT_ID,
                RefundUnappliedReceiptRequest(notes="No open invoice"),
                ctx=_ctx(UserRole.ACCOUNTING_STAFF),
            )

        assert res["receipt"]["status"] == "refunded"
        assert res["refund_request"]["id"] == refund_row["id"]
        mock_ref.assert_called_once()


class TestPaymentReversals:
    def test_request_reversal_rejects_negative_or_reversal_row(self) -> None:
        from services.payment_release import reconciliation
        from services.payment_release.models import CreatePaymentReversalRequest

        neg_payment = {
            "id": PAYMENT_ID,
            "billing_id": BILLING_ID,
            "amount_ngn": Decimal("-10000.00"),
            "reversal_of_payment_id": "orig-1",
        }
        with patch.object(reconciliation.repo, "get_payment_record_by_id", return_value=neg_payment):
            with pytest.raises(BusinessRuleViolationError) as exc:
                reconciliation.request_payment_reversal(
                    TENANT_ID,
                    PAYMENT_ID,
                    CreatePaymentReversalRequest(reason="Duplicate entry posted"),
                    ctx=_ctx(UserRole.ACCOUNTING_STAFF),
                )
        assert exc.value.rule_id == "PAYMENT_NOT_REVERSIBLE"

    def test_request_reversal_rejects_duplicate_open_request(self) -> None:
        from services.payment_release import reconciliation
        from services.payment_release.models import CreatePaymentReversalRequest

        pos_payment = {
            "id": PAYMENT_ID,
            "billing_id": BILLING_ID,
            "amount_ngn": Decimal("25000.00"),
            "reversal_of_payment_id": None,
        }
        with (
            patch.object(reconciliation.repo, "get_payment_record_by_id", return_value=pos_payment),
            patch.object(reconciliation.repo, "has_open_or_approved_reversal", return_value=True),
        ):
            with pytest.raises(DuplicateResourceError):
                reconciliation.request_payment_reversal(
                    TENANT_ID,
                    PAYMENT_ID,
                    CreatePaymentReversalRequest(reason="Duplicate entry posted"),
                    ctx=_ctx(UserRole.ACCOUNTING_STAFF),
                )

    def test_finance_manager_cannot_self_approve_own_reversal(self) -> None:
        from services.payment_release import reconciliation

        existing = {
            "id": REVERSAL_ID,
            "payment_record_id": PAYMENT_ID,
            "billing_id": BILLING_ID,
            "status": "pending_approval",
            "requested_by": FM_ID,
        }
        with patch.object(reconciliation.repo, "get_payment_reversal_request_by_id", return_value=existing):
            with pytest.raises(SelfApprovalForbiddenError):
                reconciliation.approve_payment_reversal(
                    TENANT_ID,
                    REVERSAL_ID,
                    ctx=_ctx(UserRole.FINANCE_MANAGER, user_id=FM_ID),
                )

    def test_tenant_admin_can_approve_own_reversal_small_team_override(self) -> None:
        from services.payment_release import reconciliation

        existing = {
            "id": REVERSAL_ID,
            "payment_record_id": PAYMENT_ID,
            "billing_id": BILLING_ID,
            "status": "pending_approval",
            "requested_by": ADMIN_ID,
        }
        approved_payload = {
            "reversal": {**existing, "status": "approved"},
            "reversing_payment": {"id": "rev-pay-1", "amount_ngn": Decimal("-25000.00")},
            "billing": {"id": BILLING_ID, "status": "unpaid", "amount_paid_ngn": "0.00", "balance_ngn": "25000.00"},
        }
        with (
            patch.object(reconciliation.repo, "get_payment_reversal_request_by_id", return_value=existing),
            patch.object(reconciliation.repo, "approve_payment_reversal_atomic", return_value=approved_payload),
            patch.object(reconciliation, "log_audit"),
        ):
            res = reconciliation.approve_payment_reversal(
                TENANT_ID,
                REVERSAL_ID,
                ctx=_ctx(UserRole.TENANT_ADMIN, user_id=ADMIN_ID),
            )
        assert res["reversal"]["status"] == "approved"
        assert res["billing"]["status"] == "unpaid"

    def test_accounting_staff_cannot_approve_or_reject_reversal(self, monkeypatch) -> None:
        from services.payment_release import handler

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda _t: None)
        with patch("shared.metering.record_usage"):
            resp_app = handler.lambda_handler(
                _event("PATCH", f"/v1/payments/reversal-requests/{REVERSAL_ID}/approve", role="accounting_staff"),
                {},
            )
            resp_rej = handler.lambda_handler(
                _event(
                    "PATCH",
                    f"/v1/payments/reversal-requests/{REVERSAL_ID}/reject",
                    role="accounting_staff",
                    body={"rejection_reason": "Payment verified on statement"},
                ),
                {},
            )
        assert resp_app["statusCode"] == 403
        assert resp_rej["statusCode"] == 403


class TestPhase2Exports:
    def test_cashbook_export_allowed_for_accounting_forbidden_for_nigeria(self, monkeypatch) -> None:
        from services.excel import handler

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda _t: None)
        with (
            patch("services.excel.handler.service.export_cashbook_payments") as mock_exp,
            patch("shared.metering.record_usage"),
        ):
            mock_exp.return_value = {"filename": "cashbook.xlsx", "download_url": "https://s3/cashbook.xlsx", "row_count": 3}
            ok = handler.lambda_handler(
                _event("GET", "/v1/billing/payments/export", role="accounting_staff", query={"format": "csv"}),
                {},
            )
            denied = handler.lambda_handler(
                _event("GET", "/v1/billing/payments/export", role="nigeria_office_staff"),
                {},
            )
        assert ok["statusCode"] == 200
        assert denied["statusCode"] == 403
        mock_exp.assert_called_once()

    def test_payout_batch_export_defaults_to_csv_and_blocks_nigeria(self, monkeypatch) -> None:
        from services.excel import handler

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda _t: None)
        with (
            patch("services.excel.handler.service.export_refund_payout_batch") as mock_exp,
            patch("shared.metering.record_usage"),
        ):
            mock_exp.return_value = {
                "filename": "refund_payout_batch.csv",
                "download_url": "https://s3/refund_payout_batch.csv",
                "row_count": 2,
            }
            ok = handler.lambda_handler(
                _event("GET", "/v1/refunds/payout-batch/export", role="finance_manager", user_id=FM_ID),
                {},
            )
            denied = handler.lambda_handler(
                _event("GET", "/v1/refunds/payout-batch/export", role="nigeria_office_staff"),
                {},
            )
        assert ok["statusCode"] == 200
        assert denied["statusCode"] == 403
        assert mock_exp.call_args.kwargs["fmt"] == "csv"


class TestReconciliationServiceAndHandlerCoverage:
    def test_list_helpers_and_dismiss_and_request_and_reject_reversal(self) -> None:
        from services.payment_release import reconciliation
        from services.payment_release.models import (
            CreatePaymentReversalRequest,
            DismissUnappliedReceiptRequest,
            RejectPaymentReversalRequest,
        )

        with patch.object(reconciliation.repo, "list_all_payment_claims", return_value=([], None, False)) as m1:
            assert reconciliation.list_all_payment_claims(TENANT_ID, {"status": "pending"}, 25, None) == ([], None, False)
            m1.assert_called_once()

        with patch.object(reconciliation.repo, "list_dva_unapplied_receipts", return_value=([], None, False)) as m2:
            assert reconciliation.list_unapplied_receipts(TENANT_ID, {"status": "open"}, 25, None) == ([], None, False)
            m2.assert_called_once()

        with patch.object(reconciliation.repo, "list_payment_reversal_requests", return_value=([], None, False)) as m3:
            assert reconciliation.list_payment_reversals(TENANT_ID, {"status": "pending_approval"}, 25, None) == ([], None, False)
            m3.assert_called_once()

        open_receipt = {"id": RECEIPT_ID, "status": "open", "amount_ngn": Decimal("10000.00")}
        with (
            patch.object(reconciliation.repo, "get_dva_unapplied_receipt_by_id", return_value=open_receipt),
            patch.object(
                reconciliation.repo, "resolve_dva_unapplied_receipt", return_value={**open_receipt, "status": "dismissed"}
            ),
            patch.object(reconciliation, "log_audit"),
        ):
            dismissed = reconciliation.dismiss_unapplied_receipt(
                TENANT_ID,
                RECEIPT_ID,
                DismissUnappliedReceiptRequest(reason="Duplicate bank alert verified"),
                ctx=_ctx(UserRole.FINANCE_MANAGER, user_id=FM_ID),
            )
            assert dismissed["status"] == "dismissed"

        pos_payment = {
            "id": PAYMENT_ID,
            "billing_id": BILLING_ID,
            "amount_ngn": Decimal("25000.00"),
            "reversal_of_payment_id": None,
        }
        with (
            patch.object(reconciliation.repo, "get_payment_record_by_id", return_value=pos_payment),
            patch.object(reconciliation.repo, "has_open_or_approved_reversal", return_value=False),
            patch.object(
                reconciliation.repo,
                "create_payment_reversal_request",
                return_value={"id": REVERSAL_ID, "status": "pending_approval", "amount_ngn": Decimal("25000.00")},
            ),
            patch.object(reconciliation, "log_audit"),
            patch.object(reconciliation, "notify_staff"),
        ):
            req_row = reconciliation.request_payment_reversal(
                TENANT_ID,
                PAYMENT_ID,
                CreatePaymentReversalRequest(reason="Duplicate payment posted"),
                ctx=_ctx(UserRole.ACCOUNTING_STAFF),
            )
            assert req_row["status"] == "pending_approval"

        pending_rev = {"id": REVERSAL_ID, "payment_record_id": PAYMENT_ID, "billing_id": BILLING_ID, "status": "pending_approval"}
        with (
            patch.object(reconciliation.repo, "get_payment_reversal_request_by_id", return_value=pending_rev),
            patch.object(
                reconciliation.repo,
                "reject_payment_reversal_request",
                return_value={**pending_rev, "status": "rejected"},
            ),
            patch.object(reconciliation, "log_audit"),
        ):
            rejected = reconciliation.reject_payment_reversal(
                TENANT_ID,
                REVERSAL_ID,
                RejectPaymentReversalRequest(rejection_reason="Verified against bank statement"),
                ctx=_ctx(UserRole.FINANCE_MANAGER, user_id=FM_ID),
            )
            assert rejected["status"] == "rejected"

    def test_handler_dispatches_all_phase2_routes(self, monkeypatch) -> None:
        from services.payment_release import handler

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda _t: None)
        with (
            patch("shared.metering.record_usage"),
            patch.object(handler.reconciliation, "list_unapplied_receipts", return_value=([], None, False)),
            patch.object(handler.reconciliation, "allocate_unapplied_receipt", return_value={"receipt": {"status": "allocated"}}),
            patch.object(handler.reconciliation, "refund_unapplied_receipt", return_value={"receipt": {"status": "refunded"}}),
            patch.object(handler.reconciliation, "request_payment_reversal", return_value={"id": REVERSAL_ID}),
            patch.object(handler.reconciliation, "list_payment_reversals", return_value=([], None, False)),
            patch.object(handler.reconciliation, "approve_payment_reversal", return_value={"reversal": {"status": "approved"}}),
            patch.object(handler.reconciliation, "reject_payment_reversal", return_value={"status": "rejected"}),
        ):
            assert handler.lambda_handler(_event("GET", "/v1/payments/unapplied-receipts"), {})["statusCode"] == 200
            assert (
                handler.lambda_handler(
                    _event("POST", f"/v1/payments/unapplied-receipts/{RECEIPT_ID}/allocate", body={"billing_id": BILLING_ID}),
                    {},
                )["statusCode"]
                == 200
            )
            assert (
                handler.lambda_handler(
                    _event("POST", f"/v1/payments/unapplied-receipts/{RECEIPT_ID}/refund", body={"notes": "Refund"}),
                    {},
                )["statusCode"]
                == 200
            )
            assert (
                handler.lambda_handler(
                    _event("POST", f"/v1/payments/{PAYMENT_ID}/reversal-requests", body={"reason": "Duplicate transfer"}),
                    {},
                )["statusCode"]
                == 201
            )
            assert handler.lambda_handler(_event("GET", "/v1/payments/reversal-requests"), {})["statusCode"] == 200
            assert (
                handler.lambda_handler(
                    _event(
                        "PATCH", f"/v1/payments/reversal-requests/{REVERSAL_ID}/approve", role="finance_manager", user_id=FM_ID
                    ),
                    {},
                )["statusCode"]
                == 200
            )
            assert (
                handler.lambda_handler(
                    _event(
                        "PATCH",
                        f"/v1/payments/reversal-requests/{REVERSAL_ID}/reject",
                        role="finance_manager",
                        user_id=FM_ID,
                        body={"rejection_reason": "Valid receipt"},
                    ),
                    {},
                )["statusCode"]
                == 200
            )
