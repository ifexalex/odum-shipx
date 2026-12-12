"""Unit tests for Finance Phase 4: Container Costing (Vendor AP) & Container P&L."""

import json
from decimal import Decimal
from unittest.mock import patch

import pytest

from shared.exceptions import BusinessRuleViolationError, SelfApprovalForbiddenError
from shared.http_routing import resolve_service
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "10000000-0000-0000-0000-000000000001"
ACCT_ID = "10000000-0000-0000-0000-000000000016"
FM_ID = "10000000-0000-0000-0000-000000000017"
ADMIN_ID = "10000000-0000-0000-0000-000000000011"
CONTAINER_ID = "80000000-0000-0000-0000-000000000001"
COST_ID = "90000000-0000-0000-0000-000000000001"


def _event(
    method: str,
    path: str,
    *,
    role: str = "accounting_staff",
    user_id: str = ACCT_ID,
    body: dict | None = None,
) -> dict:
    return {
        "requestContext": {
            "requestId": "req-p4-001",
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
        "queryStringParameters": {},
    }


def _ctx(role: UserRole, user_id: str = ACCT_ID) -> TenantContext:
    return TenantContext(tenant_id=TENANT_ID, user_id=user_id, role=role)


class TestPhase4RoutingAndRbac:
    def test_http_routing_maps_phase4_paths(self) -> None:
        assert resolve_service(f"/v1/containers/{CONTAINER_ID}/costs") == "billing"
        assert resolve_service(f"/v1/containers/{CONTAINER_ID}/costs/{COST_ID}/approve") == "billing"
        assert resolve_service(f"/v1/containers/{CONTAINER_ID}/costs/{COST_ID}/pay") == "billing"
        assert resolve_service(f"/v1/containers/{CONTAINER_ID}/pnl") == "billing"
        assert resolve_service("/v1/finance/pnl") == "billing"
        assert resolve_service("/v1/finance/pnl/export") == "excel"

    def test_ops_roles_forbidden_on_costs_and_pnl(self, monkeypatch) -> None:
        from services.billing import handler

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda _t: None)
        with patch("shared.metering.record_usage"):
            for role in ("nigeria_office_staff", "china_office_staff", "warehouse_attendant", "customer"):
                assert (
                    handler.lambda_handler(_event("GET", f"/v1/containers/{CONTAINER_ID}/costs", role=role), {})["statusCode"]
                    == 403
                )
                assert (
                    handler.lambda_handler(_event("GET", f"/v1/containers/{CONTAINER_ID}/pnl", role=role), {})["statusCode"]
                    == 403
                )
                assert handler.lambda_handler(_event("GET", "/v1/finance/pnl", role=role), {})["statusCode"] == 403

    def test_accounting_cannot_approve_container_cost(self, monkeypatch) -> None:
        from services.billing import handler

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda _t: None)
        with patch("shared.metering.record_usage"):
            resp = handler.lambda_handler(
                _event("POST", f"/v1/containers/{CONTAINER_ID}/costs/{COST_ID}/approve", role="accounting_staff"),
                {},
            )
        assert resp["statusCode"] == 403


class TestContainerCostSoDAndSecurity:
    def test_rejects_cross_tenant_s3_receipt_key(self) -> None:
        from services.billing import container_costs

        req = container_costs.CreateContainerCostRequest(
            category="ocean_freight",
            vendor_name="Maersk",
            description="40ft freight",
            currency="USD",
            amount_original=Decimal("2000.00"),
            fx_rate_to_ngn=Decimal("1550.0000"),
            receipt_file_key="other-tenant/container-costs/bad.pdf",
        )
        with patch.object(container_costs, "_require_container", return_value={"id": CONTAINER_ID}):
            with pytest.raises(BusinessRuleViolationError) as exc:
                container_costs.create_container_cost(TENANT_ID, CONTAINER_ID, req, ctx=_ctx(UserRole.ACCOUNTING_STAFF))
        assert exc.value.rule_id == "INVALID_S3_KEY"

    def test_finance_manager_cannot_self_approve_cost_they_created(self) -> None:
        from services.billing import container_costs

        draft_cost = {"id": COST_ID, "status": "draft", "created_by": FM_ID, "amount_ngn": Decimal("500000.00")}
        with patch.object(container_costs, "_get_cost_by_id", return_value=draft_cost):
            with pytest.raises(SelfApprovalForbiddenError):
                container_costs.approve_container_cost(
                    TENANT_ID, CONTAINER_ID, COST_ID, ctx=_ctx(UserRole.FINANCE_MANAGER, user_id=FM_ID)
                )

    def test_finance_manager_cannot_self_pay_cost_they_approved(self) -> None:
        from services.billing import container_costs

        approved_cost = {"id": COST_ID, "status": "approved", "approved_by": FM_ID, "amount_ngn": Decimal("500000.00")}
        with patch.object(container_costs, "_get_cost_by_id", return_value=approved_cost):
            with pytest.raises(SelfApprovalForbiddenError):
                container_costs.pay_container_cost(
                    TENANT_ID,
                    CONTAINER_ID,
                    COST_ID,
                    container_costs.PayContainerCostRequest(payment_reference="NIP-001"),
                    ctx=_ctx(UserRole.FINANCE_MANAGER, user_id=FM_ID),
                )

    def test_tenant_admin_can_approve_and_pay_small_team_override(self) -> None:
        from services.billing import container_costs

        approved_cost = {"id": COST_ID, "status": "approved", "approved_by": ADMIN_ID, "amount_ngn": Decimal("500000.00")}
        with (
            patch.object(container_costs, "_get_cost_by_id", return_value=approved_cost),
            patch.object(
                container_costs,
                "execute_write_with_tenant",
                return_value={**approved_cost, "status": "paid", "payment_reference": "NIP-ADMIN"},
            ),
            patch.object(container_costs, "log_audit"),
        ):
            paid = container_costs.pay_container_cost(
                TENANT_ID,
                CONTAINER_ID,
                COST_ID,
                container_costs.PayContainerCostRequest(payment_reference="NIP-ADMIN"),
                ctx=_ctx(UserRole.TENANT_ADMIN, user_id=ADMIN_ID),
            )
        assert paid["status"] == "paid"
