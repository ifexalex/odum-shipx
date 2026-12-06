"""Paid add-ons against a real database (migration 101), as the application role.

Buying raises a purchase invoice and a pending add-on in one statement; paying starts it once and it raises the limit;
extra seats renew on a later period invoice; cancelling ends them at the period's end; a voided invoice voids its
add-on; the seat cap holds.
"""

import uuid
from datetime import date
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.db


@pytest.fixture
def tenant(admin):
    """A business tenant paying since 15 Oct."""
    with admin.cursor() as cur:
        cur.execute("SELECT to_regclass('public.tenant_addon')")
        if cur.fetchone()[0] is None:
            pytest.skip("database is not migrated to 101")
        cur.execute("SELECT id FROM plan_version WHERE tier = 'business' AND status = 'active'")
        business = str(cur.fetchone()[0])
        tid = str(uuid.uuid4())
        cur.execute(
            "INSERT INTO tenant (id, company_name, primary_contact_email, subscription_tier, slug) "
            "VALUES (%s, 'Addon Ltd', 'addon@example.test', 'business', %s)",
            (tid, f"addon-{tid[:8]}"),
        )
        cur.execute(
            "INSERT INTO tenant_subscription (tenant_id, plan_version_id, status, started_at) VALUES (%s, %s, 'active', '2026-10-15')",
            (tid, business),
        )
    yield tid
    with admin.cursor() as cur:
        cur.execute("DELETE FROM tenant_addon WHERE tenant_id = %s", (tid,))
        cur.execute("DELETE FROM subscription_invoice WHERE tenant_id = %s", (tid,))
        cur.execute("DELETE FROM tenant_subscription WHERE tenant_id = %s", (tid,))
        cur.execute("UPDATE platform_audit_log SET target_tenant_id = NULL WHERE target_tenant_id = %s", (tid,))
        cur.execute("DELETE FROM tenant WHERE id = %s", (tid,))


def _pay(invoice_id: str, amount_minor: int) -> None:
    from services.tenant_management import invoicing

    charge = {
        "status": "success",
        "currency": "NGN",
        "amount": amount_minor,
        "id": 1,
        "reference": f"SUB-{invoice_id}.0123456789",
    }
    with patch.object(invoicing, "notify_staff"):
        assert invoicing.settle_payment(charge) is not None


def _users(tenant_id: str) -> int:
    from shared.tier_limits import get_effective_limits

    return int(get_effective_limits("business", tenant_id)["users"])


def test_seats_start_when_paid_and_raise_the_limit(admin, tenant):
    from services.tenant_management import addons

    before = _users(tenant)
    bought = addons.buy(tenant, "extra_seats", 3, tier="business")
    assert bought["amount_minor"] == 3 * 1_000_000
    assert _users(tenant) == before  # nothing until it is paid
    _pay(bought["invoice_id"], bought["amount_minor"])
    assert _users(tenant) == before + 3
    assert addons.fulfil(bought["invoice_id"]) == 0  # once


def test_the_seat_cap_counts_pending_and_active(admin, tenant):
    from services.tenant_management import addons
    from shared.exceptions import BusinessRuleViolationError

    addons.buy(tenant, "extra_seats", 4, tier="business")
    with pytest.raises(BusinessRuleViolationError) as exc:
        addons.buy(tenant, "extra_seats", 2, tier="business")
    assert exc.value.rule_id == "ADDON_LIMIT_REACHED"


def test_seats_renew_on_a_later_period_invoice(admin, tenant):
    from services.tenant_management import addons, invoicing

    bought = addons.buy(tenant, "extra_seats", 2, tier="business")
    _pay(bought["invoice_id"], bought["amount_minor"])
    with admin.cursor() as cur:  # bought before the 15 Jan period
        cur.execute(
            "UPDATE tenant_addon SET starts_on = '2026-12-06' WHERE subscription_invoice_id = %s", (bought["invoice_id"],)
        )
    with patch.object(invoicing, "notify_staff"):
        assert invoicing.issue_due(date(2027, 1, 15), tenant_ids=[tenant]) == 1
    with admin.cursor() as cur:
        cur.execute(
            "SELECT amount_minor, line_items FROM subscription_invoice WHERE tenant_id = %s AND source = 'auto'", (tenant,)
        )
        amount, items = cur.fetchone()
    assert [i["kind"] for i in items] == ["plan", "extra_seats"]
    assert amount == 20_000_000 + 2 * 1_000_000  # ₦200,000 + 2 × ₦10,000


def test_cancelling_ends_seats_at_the_period_end(admin, tenant):
    from services.tenant_management import addons
    from shared.exceptions import ResourceNotFoundError

    bought = addons.buy(tenant, "extra_seats", 1, tier="business")
    _pay(bought["invoice_id"], bought["amount_minor"])
    ended = addons.cancel(tenant, bought["addon_id"])
    assert date.fromisoformat(ended["ends_on"]) >= date.today()
    with pytest.raises(ResourceNotFoundError):
        addons.cancel(tenant, bought["addon_id"])  # already ending


def test_a_voided_invoice_voids_its_pending_addon(admin, tenant):
    from services.tenant_management import addons, subscriptions
    from shared.tenant_context import TenantContext, UserRole

    bought = addons.buy(tenant, "extra_containers", 2, tier="business")
    ctx = TenantContext(tenant_id="PLATFORM", user_id=str(uuid.uuid4()), role=UserRole.PLATFORM_ADMIN)
    with patch("services.tenant_management.dunning.settle", return_value={}):
        subscriptions.void_invoice(ctx, tenant, bought["invoice_id"])
    with admin.cursor() as cur:
        cur.execute("SELECT status FROM tenant_addon WHERE subscription_invoice_id = %s", (bought["invoice_id"],))
        assert cur.fetchone()[0] == "void"


def test_starter_cannot_buy_seats(admin, tenant):
    from services.tenant_management import addons
    from shared.exceptions import BusinessRuleViolationError

    with pytest.raises(BusinessRuleViolationError) as exc:
        addons.buy(tenant, "extra_seats", 1, tier="starter")
    assert exc.value.rule_id == "ADDON_NOT_OFFERED"
