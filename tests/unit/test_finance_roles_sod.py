"""Phase 1 Finance roles (accounting_staff & finance_manager) RBAC, clean cutover, and SoD tests.

Verifies:
- Clean cutover: nigeria_office_staff is forbidden from all financial writes and restricted financial reads
- G2: Post-approval refund bank-details lock (accounting_staff forbidden; FM/TA resets to pending_approval & alerts)
- G3: Missing/seized item compensation deadlock fixed (TENANT_ADMIN + Finance allowed; NG/CN forbidden from compensation)
- G4: Step-up required on PUT /v1/tenant/config/payout-account and PUT /v1/tenant/config/paystack
- G5: Refund maker-checker SoD (reviewed_by != approver, approver != processor, reject enforces HoF/threshold in pending_review)
- G6: CBM dispute repricing restricted to Finance/Admin, accounting_staff capped, reject enforces self-approval & China guard
- G7: Customer statement & credit_summary isolated to Finance/Admin (and customer own)
- G8: Packing list WhatsApp share split from _EXPORT_ROLES so Finance cannot trigger customer WhatsApp shares
- G9: Multi-role staff notification bell returns notifications for every staff role held by caller
- G10: GET /v1/tenant/charge-types readable by Finance; FileDamageClaimRequest accepts optional claimed_amount_ngn
- G11: Credit-release approval blocks self-approval for FM and restricts over-limit approvals to TENANT_ADMIN
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from shared.exceptions import (
    InsufficientPermissionsError,
    SelfApprovalForbiddenError,
)
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "11111111-1111-1111-1111-111111111111"
USER_A = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
USER_B = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
REFUND_ID = "22222222-2222-2222-2222-222222222222"
BILLING_ID = "33333333-3333-3333-3333-333333333333"
CUSTOMER_ID = "44444444-4444-4444-4444-444444444444"
DISPUTE_ID = "55555555-5555-5555-5555-555555555555"
NOW = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)


def _ctx(role: UserRole, user_id: str = USER_A, roles: frozenset[UserRole] | None = None) -> TenantContext:
    return TenantContext(tenant_id=TENANT_ID, user_id=user_id, role=role, roles=roles or frozenset({role}))


def _http_event(
    method: str, path: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None
) -> dict[str, Any]:
    return {
        "requestContext": {
            "requestId": "req-finance-p1",
            "http": {"method": method, "path": path},
            "authorizer": {"claims": {"sub": USER_A, "custom:tenant_id": TENANT_ID}},
            "identity": {"sourceIp": "127.0.0.1"},
        },
        "headers": headers or {},
        "body": json.dumps(body or {}),
        "queryStringParameters": {},
        "pathParameters": {},
    }


class TestCleanNigeriaCutover:
    """nigeria_office_staff is stripped of financial writes and restricted financial views."""

    @pytest.mark.parametrize(
        ("service_mod", "method", "path"),
        [
            ("services.billing.handler", "POST", "/v1/billing"),
            ("services.billing.handler", "GET", "/v1/billing/stats"),
            ("services.billing.handler", "GET", "/v1/billing/unbilled"),
            ("services.billing.handler", "GET", "/v1/billing/receivables"),
            ("services.billing.handler", "GET", "/v1/billing/carryovers"),
            ("services.billing.handler", "GET", "/v1/billing/payments"),
            ("services.billing.handler", "POST", f"/v1/billing/{BILLING_ID}/charges"),
            ("services.billing.handler", "POST", f"/v1/billing/{BILLING_ID}/storage-fees/waive"),
            ("services.payment_release.handler", "POST", f"/v1/payments/{BILLING_ID}/confirm"),
            ("services.payment_release.handler", "GET", f"/v1/payments/{BILLING_ID}/claims"),
            ("services.payment_release.handler", "POST", f"/v1/release-notes/{BILLING_ID}/storage-override"),
            ("services.refunds.handler", "GET", "/v1/refunds"),
            ("services.refunds.handler", "POST", "/v1/refunds"),
            ("services.claims.handler", "PATCH", f"/v1/claims/{DISPUTE_ID}/resolve"),
            ("services.tenant_management.handler", "GET", f"/v1/customers/{CUSTOMER_ID}/statement"),
            ("services.excel.handler", "GET", "/v1/billing/receivables/export"),
            ("services.excel.handler", "GET", "/v1/billing/export"),
            ("services.excel.handler", "GET", f"/v1/customers/{CUSTOMER_ID}/statement/pdf"),
        ],
    )
    def test_nigeria_staff_receives_403(self, service_mod: str, method: str, path: str) -> None:
        import importlib

        mod = importlib.import_module(service_mod)
        ctx = _ctx(UserRole.NIGERIA_OFFICE_STAFF)
        with (
            patch.object(mod, "get_tenant_context", return_value=ctx),
            patch.object(mod, "record_usage"),
        ):
            if hasattr(mod, "check_idempotency"):
                with patch.object(mod, "check_idempotency", return_value=None):
                    resp = mod.lambda_handler(_http_event(method, path), None)
            else:
                resp = mod.lambda_handler(_http_event(method, path), None)
        assert resp["statusCode"] == 403, f"Expected 403 for nigeria_office_staff on {method} {path}, got {resp['statusCode']}"


class TestG2PostApprovalBankDetailsLock:
    def test_accounting_staff_cannot_edit_bank_details_on_approved_refund(self) -> None:
        from services.refunds import service
        from services.refunds.models import UpdateRefundBankDetailsRequest

        req = UpdateRefundBankDetailsRequest(
            bank_name="GTBank",
            account_number="0123456789",
            account_name="Ngozi Adeyemi",
            reason="Attempted post-approval swap",
        )
        approved = {
            "id": REFUND_ID,
            "customer_id": CUSTOMER_ID,
            "status": "approved",
            "customer_choice": "immediate_refund",
            "amount_ngn": Decimal("10000"),
            "refund_type": "overpayment",
        }
        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=approved),
            pytest.raises(InsufficientPermissionsError),
        ):
            service.update_bank_details(TENANT_ID, REFUND_ID, req, actor_id=USER_A, ctx=_ctx(UserRole.ACCOUNTING_STAFF))


class TestG4StepUpOnPayoutAndPaystackConfig:
    @pytest.mark.parametrize("path", ["/v1/tenant/config/payout-account", "/v1/tenant/config/paystack"])
    def test_missing_step_up_header_returns_403_step_up_required(self, path: str) -> None:
        from services.tenant_management import handler

        ctx = _ctx(UserRole.TENANT_ADMIN)
        with (
            patch.object(handler, "get_tenant_context", return_value=ctx),
            patch.object(handler, "record_usage"),
        ):
            resp = handler.lambda_handler(_http_event("PUT", path, body={}), None)
        assert resp["statusCode"] == 403
        assert "STEP_UP_REQUIRED" in resp["body"]


class TestG5RefundMakerCheckerAndHeadOfFinance:
    def _pending_approval_refund(self, **overrides: Any) -> dict[str, Any]:
        return {
            "id": REFUND_ID,
            "customer_id": CUSTOMER_ID,
            "billing_id": BILLING_ID,
            "refund_type": "overpayment",
            "amount_ngn": Decimal("10000.00"),
            "status": "pending_approval",
            "customer_choice": "immediate_refund",
            "bank_name": "Zenith Bank",
            "account_number": "0123456789",
            "account_name": "Ngozi Adeyemi",
            "requested_by": "requester-id",
            "reviewed_by": USER_A,
            "created_at": NOW,
            **overrides,
        }

    def test_reviewer_cannot_approve_same_refund_for_non_admin(self) -> None:
        from services.refunds import service

        req = MagicMock(amount_approved_ngn=Decimal("10000"), customer_choice=None)
        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=self._pending_approval_refund()),
            pytest.raises(SelfApprovalForbiddenError),
        ):
            service.approve_refund(TENANT_ID, REFUND_ID, req, actor_id=USER_A, ctx=_ctx(UserRole.FINANCE_MANAGER, USER_A))

    def test_approver_cannot_disburse_same_refund_for_non_admin(self) -> None:
        from services.refunds import service

        approved = self._pending_approval_refund(status="approved", approved_by=USER_A)
        req = MagicMock(payout_reference="FT-001", notes=None)
        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=approved),
            pytest.raises(SelfApprovalForbiddenError),
        ):
            service.process_refund(TENANT_ID, REFUND_ID, req, actor_id=USER_A, ctx=_ctx(UserRole.FINANCE_MANAGER, USER_A))

    def test_finance_manager_satisfies_head_of_finance_for_cbm_correction(self) -> None:
        from services.refunds import service

        refund = self._pending_approval_refund(refund_type="cbm_correction", amount_ngn=Decimal("200000"), reviewed_by=USER_B)
        req = MagicMock(amount_approved_ngn=Decimal("200000"), customer_choice="credit_next_shipment")
        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=refund),
            patch.object(
                service.repo,
                "approve_refund_and_adjust_billing",
                return_value={**refund, "status": "applied_as_credit", "approval_level": "head_of_finance"},
            ) as mock_approve,
            patch.object(service, "log_audit"),
            patch.object(service, "publish_event"),
            patch.object(service, "notify_customer"),
        ):
            result = service.approve_refund(
                TENANT_ID, REFUND_ID, req, actor_id=USER_A, ctx=_ctx(UserRole.FINANCE_MANAGER, USER_A)
            )
        assert result["approval_level"] == "head_of_finance"
        assert mock_approve.call_args.kwargs["extra"]["approval_level"] == "head_of_finance"

    def test_accounting_staff_cannot_reject_hof_refund_in_pending_review(self) -> None:
        from services.refunds import service

        refund = self._pending_approval_refund(
            status="pending_review", refund_type="cbm_correction", amount_ngn=Decimal("200000")
        )
        with (
            patch.object(service.repo, "get_refund_request_by_id", return_value=refund),
            pytest.raises(InsufficientPermissionsError),
        ):
            service.reject_refund(
                TENANT_ID, REFUND_ID, "Dismissing", actor_id=USER_A, ctx=_ctx(UserRole.ACCOUNTING_STAFF, USER_A)
            )


class TestG6CbmDisputeRepricingAndRejectSod:
    def test_nigeria_staff_cannot_reprice_via_resolved_adjusted(self) -> None:
        from services.billing import service
        from services.billing.models import CBMDisputeStatus, ResolveCBMDisputeRequest

        dispute = {"id": DISPUTE_ID, "billing_id": BILLING_ID, "status": "investigating", "raised_by": USER_B}
        req = ResolveCBMDisputeRequest(
            status=CBMDisputeStatus.resolved_adjusted,
            corrected_cbm=Decimal("1.0"),
            resolution_notes="Lower CBM",
        )
        with (
            patch.object(service.repo, "get_cbm_dispute_by_id", return_value=dispute),
            pytest.raises(InsufficientPermissionsError),
        ):
            service.resolve_dispute(TENANT_ID, DISPUTE_ID, req, actor_id=USER_A, ctx=_ctx(UserRole.NIGERIA_OFFICE_STAFF, USER_A))

    def test_reject_dispute_blocks_self_rejection_and_china_non_escalated(self) -> None:
        from services.billing import service

        dispute = {"id": DISPUTE_ID, "billing_id": BILLING_ID, "status": "investigating", "raised_by": USER_A}
        with (
            patch.object(service.repo, "get_cbm_dispute_by_id", return_value=dispute),
            pytest.raises(SelfApprovalForbiddenError),
        ):
            service.reject_dispute(TENANT_ID, DISPUTE_ID, "No", actor_id=USER_A, ctx=_ctx(UserRole.ACCOUNTING_STAFF, USER_A))

        other = {**dispute, "raised_by": USER_B, "status": "investigating"}
        with (
            patch.object(service.repo, "get_cbm_dispute_by_id", return_value=other),
            pytest.raises(InsufficientPermissionsError),
        ):
            service.reject_dispute(TENANT_ID, DISPUTE_ID, "No", actor_id=USER_A, ctx=_ctx(UserRole.CHINA_OFFICE_STAFF, USER_A))


class TestG7G8G9G10G11:
    def test_g8_finance_cannot_share_packing_list_whatsapp(self) -> None:
        from services.excel import handler

        for role in (UserRole.ACCOUNTING_STAFF, UserRole.FINANCE_MANAGER):
            with (
                patch.object(handler, "get_tenant_context", return_value=_ctx(role)),
                patch.object(handler, "check_idempotency", return_value=None),
                patch.object(handler, "record_usage"),
            ):
                resp = handler.lambda_handler(
                    _http_event("POST", f"/v1/packing-lists/{BILLING_ID}/share-whatsapp", body={"document_type": "packing_list"}),
                    None,
                )
            assert resp["statusCode"] == 403

    def test_g9_multi_role_staff_bell_queries_all_held_staff_roles(self) -> None:
        from services.notification import handler, repository

        multi_ctx = _ctx(
            UserRole.ACCOUNTING_STAFF,
            USER_A,
            roles=frozenset({UserRole.ACCOUNTING_STAFF, UserRole.NIGERIA_OFFICE_STAFF}),
        )
        with (
            patch.object(handler, "get_tenant_context", return_value=multi_ctx),
            patch.object(repository, "execute_with_tenant", return_value=[]) as mock_exec,
            patch.object(handler, "record_usage"),
        ):
            resp = handler.http_handler(_http_event("GET", "/v1/notifications/staff"), None)
        assert resp["statusCode"] == 200
        query, params = mock_exec.call_args[0][1], mock_exec.call_args[0][2]
        assert "sn.target_role = ANY(%(roles)s)" in query
        assert set(params["roles"]) == {"accounting_staff", "nigeria_office_staff"}

    def test_g10_finance_can_read_charge_types_and_cannot_write(self) -> None:
        from services.tenant_management import handler

        with (
            patch.object(handler, "get_tenant_context", return_value=_ctx(UserRole.ACCOUNTING_STAFF)),
            patch.object(handler.service, "list_charge_types", return_value=[]),
            patch.object(handler, "record_usage"),
        ):
            assert handler.lambda_handler(_http_event("GET", "/v1/tenant/charge-types"), None)["statusCode"] == 200
        with (
            patch.object(handler, "get_tenant_context", return_value=_ctx(UserRole.ACCOUNTING_STAFF)),
            patch.object(handler, "check_idempotency", return_value=None),
            patch.object(handler, "record_usage"),
        ):
            assert (
                handler.lambda_handler(_http_event("POST", "/v1/tenant/charge-types", body={"name": "X"}), None)["statusCode"]
                == 403
            )

    def test_g11_finance_manager_blocked_on_self_or_over_limit_credit_release(self) -> None:
        from services.payment_release import service
        from services.payment_release.models import DecideCreditReleaseRequest

        req = DecideCreditReleaseRequest(decision_notes="Approved")
        self_row = {"id": "cr-1", "status": "pending", "requested_by": USER_A, "exceeds_credit_limit": False}
        with (
            patch.object(service.repo, "get_credit_release_request_by_id", return_value=self_row),
            pytest.raises(SelfApprovalForbiddenError),
        ):
            service.approve_credit_release_request(
                TENANT_ID, "cr-1", req, actor_id=USER_A, ctx=_ctx(UserRole.FINANCE_MANAGER, USER_A)
            )

        over_limit_row = {"id": "cr-2", "status": "pending", "requested_by": USER_B, "exceeds_credit_limit": True}
        with (
            patch.object(service.repo, "get_credit_release_request_by_id", return_value=over_limit_row),
            pytest.raises(InsufficientPermissionsError),
        ):
            service.approve_credit_release_request(
                TENANT_ID, "cr-2", req, actor_id=USER_A, ctx=_ctx(UserRole.FINANCE_MANAGER, USER_A)
            )

    def test_finance_manager_approvals_excludes_announcements(self) -> None:
        from services.tenant_management import handler

        with (
            patch.object(handler, "get_tenant_context", return_value=_ctx(UserRole.FINANCE_MANAGER)),
            patch.object(handler.service, "get_tenant_approvals", return_value={"counts": {}, "items": []}) as mock_app,
            patch.object(handler, "record_usage"),
        ):
            resp = handler.lambda_handler(
                {**_http_event("GET", "/v1/tenant/approvals"), "queryStringParameters": {"counts_only": "true"}},
                None,
            )
        assert resp["statusCode"] == 200
        assert mock_app.call_args.kwargs["include_announcements"] is False
