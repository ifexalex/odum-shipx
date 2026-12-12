"""Real-Postgres DB tests for Finance Phase 4 (migration 117): container_cost AP & P&L."""

import uuid
from decimal import Decimal

import pytest

from shared.exceptions import SelfApprovalForbiddenError
from shared.tenant_context import TenantContext, UserRole
from tests.db.support import _make_invoice


def _ctx(world, role: UserRole, user_id: str | None = None) -> TenantContext:
    return TenantContext(tenant_id=world["tenant"], user_id=user_id or world["user"], role=role)


def _second_staff(admin, world, role: str = "finance_manager") -> str:
    uid = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant_user (id, tenant_id, email, full_name, role) VALUES (%s, %s, %s, 'FM User', %s)",
            (uid, world["tenant"], f"fm-{uid[:8]}@test.local", role),
        )
    return uid


class TestContainerCostAndPnlDb:
    def test_full_ap_lifecycle_and_container_and_portfolio_pnl(self, admin, world) -> None:
        from services.billing import container_costs

        container_id = world["containers"][0]
        _make_invoice(admin, world, total=Decimal("5000000.00"))

        fm_id = _second_staff(admin, world, "finance_manager")
        acct_ctx = _ctx(world, UserRole.ACCOUNTING_STAFF)
        fm_ctx = _ctx(world, UserRole.FINANCE_MANAGER, user_id=fm_id)

        # 1. Accounting records USD ocean freight + NGN pass-through customs duty
        freight = container_costs.create_container_cost(
            world["tenant"],
            container_id,
            container_costs.CreateContainerCostRequest(
                category="ocean_freight",
                vendor_name="Maersk Line",
                description="40ft HC Guangzhou to Apapa",
                currency="USD",
                amount_original=Decimal("1000.00"),
                fx_rate_to_ngn=Decimal("1500.0000"),
                is_pass_through_duty=False,
            ),
            ctx=acct_ctx,
        )
        assert Decimal(str(freight["amount_ngn"])) == Decimal("1500000.00")
        assert freight["status"] == "draft"

        duty = container_costs.create_container_cost(
            world["tenant"],
            container_id,
            container_costs.CreateContainerCostRequest(
                category="customs_duty",
                vendor_name="Nigeria Customs Service",
                description="Import duty assessment",
                currency="NGN",
                amount_original=Decimal("500000.00"),
                fx_rate_to_ngn=Decimal("1.0000"),
                is_pass_through_duty=True,
            ),
            ctx=acct_ctx,
        )
        assert duty["is_pass_through_duty"] is True

        # 2. Finance manager approves freight (different actor), then cannot self-pay it
        approved = container_costs.approve_container_cost(world["tenant"], container_id, str(freight["id"]), ctx=fm_ctx)
        assert approved["status"] == "approved"

        with pytest.raises(SelfApprovalForbiddenError):
            container_costs.pay_container_cost(
                world["tenant"],
                container_id,
                str(freight["id"]),
                container_costs.PayContainerCostRequest(payment_reference="FM-SELF"),
                ctx=fm_ctx,
            )

        # 3. Accounting marks approved freight paid
        paid = container_costs.pay_container_cost(
            world["tenant"],
            container_id,
            str(freight["id"]),
            container_costs.PayContainerCostRequest(payment_reference="NIP-2026-0099"),
            ctx=acct_ctx,
        )
        assert paid["status"] == "paid"

        # 4. Single-container P&L accurately computes net revenue, operating vs pass-through costs, and gross margin
        pnl = container_costs.get_container_pnl(world["tenant"], container_id)
        assert pnl["net_revenue_ngn"] == "5000000.00"
        assert pnl["total_costs_ngn"] == "2000000.00"
        assert pnl["approved_or_paid_costs_ngn"] == "1500000.00"
        assert pnl["draft_costs_ngn"] == "500000.00"
        assert pnl["pass_through_duty_ngn"] == "500000.00"
        assert pnl["operating_costs_ngn"] == "1500000.00"
        assert pnl["gross_margin_ngn"] == "3000000.00"
        assert pnl["gross_margin_pct"] == "60.00"

        # 5. Portfolio P&L matches
        portfolio = container_costs.get_portfolio_pnl(world["tenant"])
        assert portfolio["summary"]["net_revenue_ngn"] == "5000000.00"
        assert portfolio["summary"]["total_costs_ngn"] == "2000000.00"
        assert portfolio["summary"]["gross_margin_ngn"] == "3000000.00"
