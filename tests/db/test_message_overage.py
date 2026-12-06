"""Message overage and credit packs against a real database (migration 100), as the application role.

A month's messages over the quota are drawn from credits first and the rest charged at the tier rate; the month closes
once, and credits bought afterwards are not drawn against it; the charge lands on the next period invoice; a credit
pack is a purchase invoice whose credits are granted once when it is paid.
"""

import uuid
from datetime import date
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.db

CLOSE_DAY = date(2026, 12, 6)  # closes November


@pytest.fixture
def tenant(admin):
    """A starter tenant paying since 15 Oct that sent 1,800 WhatsApp + 200 SMS in November (quota 1,500)."""
    with admin.cursor() as cur:
        cur.execute("SELECT to_regclass('public.usage_charge')")
        if cur.fetchone()[0] is None:
            pytest.skip("database is not migrated to 100")
        cur.execute("SELECT id FROM plan_version WHERE tier = 'starter' AND status = 'active'")
        starter = str(cur.fetchone()[0])
        tid = str(uuid.uuid4())
        cur.execute(
            "INSERT INTO tenant (id, company_name, primary_contact_email, subscription_tier, slug) "
            "VALUES (%s, 'Over Ltd', 'over@example.test', 'starter', %s)",
            (tid, f"over-{tid[:8]}"),
        )
        cur.execute(
            "INSERT INTO tenant_subscription (tenant_id, plan_version_id, status, started_at) VALUES (%s, %s, 'active', '2026-10-15')",
            (tid, starter),
        )
        cur.execute(
            "INSERT INTO usage_record (tenant_id, metric_type, value, period_start, period_end) VALUES "
            "(%s, 'whatsapp_sent', 1800, '2026-11-01', '2026-11-30'), (%s, 'sms_sent', 200, '2026-11-01', '2026-11-30')",
            (tid, tid),
        )
    yield tid
    with admin.cursor() as cur:
        cur.execute("DELETE FROM message_credit_ledger WHERE tenant_id = %s", (tid,))
        cur.execute("DELETE FROM usage_charge WHERE tenant_id = %s", (tid,))
        cur.execute("DELETE FROM subscription_invoice WHERE tenant_id = %s", (tid,))
        cur.execute("DELETE FROM usage_record WHERE tenant_id = %s", (tid,))
        cur.execute("DELETE FROM tenant_subscription WHERE tenant_id = %s", (tid,))
        cur.execute("UPDATE platform_audit_log SET target_tenant_id = NULL WHERE target_tenant_id = %s", (tid,))
        cur.execute("DELETE FROM tenant WHERE id = %s", (tid,))


def _grant(admin, tid: str, credits: int) -> None:
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO message_credit_ledger (tenant_id, entry, credits, note) VALUES (%s, 'adjustment', %s, 'test')",
            (tid, credits),
        )


def _close(tid: str) -> dict:
    from services.tenant_management import usage_billing

    with patch("shared.tier_limits._overrides", return_value={}):
        return usage_billing.close_month(CLOSE_DAY, tenant_ids=[tid])


def _charges(admin, tid: str) -> list[tuple]:
    with admin.cursor() as cur:
        cur.execute(
            "SELECT month, quantity, unit_price_minor, amount_minor, subscription_invoice_id FROM usage_charge WHERE tenant_id = %s",
            (tid,),
        )
        return cur.fetchall()


def test_overage_is_drawn_from_credits_first_then_charged(admin, tenant):
    from services.tenant_management import usage_billing

    _grant(admin, tenant, 300)
    result = _close(tenant)
    assert result["overage_months_closed"] == 1
    # 2,000 sent, quota 1,500: 500 over; 300 from credits, 200 charged at ₦25.
    assert _charges(admin, tenant) == [(date(2026, 11, 1), 200, 2500, 500_000, None)]
    assert usage_billing.credit_balance(tenant) == 0


def test_a_month_closes_once_and_later_credits_are_not_drawn_against_it(admin, tenant):
    from services.tenant_management import usage_billing

    _close(tenant)
    _grant(admin, tenant, 1000)
    assert _close(tenant)["overage_months_closed"] == 0
    assert len(_charges(admin, tenant)) == 1
    assert usage_billing.credit_balance(tenant) == 1000


def test_the_charge_goes_on_the_next_period_invoice(admin, tenant):
    from services.tenant_management import invoicing

    _close(tenant)
    with patch.object(invoicing, "notify_staff"):
        assert invoicing.issue_due(date(2026, 12, 15), tenant_ids=[tenant]) == 1
    with admin.cursor() as cur:
        cur.execute(
            "SELECT id, amount_minor, line_items FROM subscription_invoice WHERE tenant_id = %s AND source = 'auto'", (tenant,)
        )
        invoice_id, amount, items = cur.fetchone()
    assert amount == 7_500_000 + 1_250_000  # the plan + 500 messages at ₦25
    assert [i["kind"] for i in items] == ["plan", "message_overage"]
    assert _charges(admin, tenant)[0][4] == invoice_id


def test_a_credit_pack_is_granted_once_when_paid(admin, tenant):
    from services.tenant_management import invoicing, usage_billing

    bought = usage_billing.buy_credit_packs(tenant, 2, tier="starter")
    assert bought["amount_minor"] == 2 * 1000 * 2500 and bought["credits"] == 2000
    assert usage_billing.credit_balance(tenant) == 0  # nothing until it is paid
    charge = {
        "status": "success",
        "currency": "NGN",
        "amount": bought["amount_minor"],
        "id": 77,
        "reference": f"SUB-{bought['invoice_id']}.0123456789",
    }
    with patch.object(invoicing, "notify_staff"):
        assert invoicing.settle_payment(charge) is not None
        assert invoicing.settle_payment(charge) is None
    assert usage_billing.grant_purchased_credits(bought["invoice_id"]) == 0  # already granted
    assert usage_billing.credit_balance(tenant) == 2000


def test_the_tenant_reads_its_own_credits(admin, tenant):
    from services.tenant_management import usage_billing

    _grant(admin, tenant, 120)
    _close(tenant)
    view = usage_billing.summary(tenant, "starter")
    assert view["balance"] == 0
    assert view["pending_overage_minor"] == 380 * 2500
    assert view["pack_price_minor"] == 1000 * 2500
