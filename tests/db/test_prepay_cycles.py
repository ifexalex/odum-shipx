"""Paying ahead against a real database (migration 102), as the application role.

A switch to annual waits for the next period, then that period is a year at 10 × the monthly price; quarterly is
3 × monthly less 10%; switching back to the current cycle cancels a pending switch; the options show the savings.
"""

import uuid
from datetime import date
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.db


@pytest.fixture
def tenant(admin):
    """A starter tenant paying monthly since 15 Oct, already invoiced for 15 Nov to 14 Dec."""
    with admin.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'tenant_subscription' AND column_name = 'cycle_anchor'"
        )
        if cur.fetchone() is None:
            pytest.skip("database is not migrated to 102")
        cur.execute("SELECT id FROM plan_version WHERE tier = 'starter' AND status = 'active'")
        starter = str(cur.fetchone()[0])
        tid = str(uuid.uuid4())
        cur.execute(
            "INSERT INTO tenant (id, company_name, primary_contact_email, subscription_tier, slug) "
            "VALUES (%s, 'Ahead Ltd', 'ahead@example.test', 'starter', %s)",
            (tid, f"ahead-{tid[:8]}"),
        )
        cur.execute(
            "INSERT INTO tenant_subscription (tenant_id, plan_version_id, status, started_at) VALUES (%s, %s, 'active', '2026-10-15')",
            (tid, starter),
        )
    from services.tenant_management import invoicing

    with patch.object(invoicing, "notify_staff"):
        invoicing.issue_due(date(2026, 12, 6), tenant_ids=[tid])
    yield tid
    with admin.cursor() as cur:
        cur.execute("DELETE FROM subscription_invoice WHERE tenant_id = %s", (tid,))
        cur.execute("DELETE FROM tenant_subscription WHERE tenant_id = %s", (tid,))
        cur.execute("UPDATE platform_audit_log SET target_tenant_id = NULL WHERE target_tenant_id = %s", (tid,))
        cur.execute("DELETE FROM tenant WHERE id = %s", (tid,))


def _auto(admin, tid: str) -> list[tuple]:
    with admin.cursor() as cur:
        cur.execute(
            "SELECT period_start, period_end, amount_minor FROM subscription_invoice WHERE tenant_id = %s AND source = 'auto' ORDER BY period_start",
            (tid,),
        )
        return cur.fetchall()


def _issue(tid: str, day: date) -> int:
    from services.tenant_management import invoicing

    with patch.object(invoicing, "notify_staff"):
        return invoicing.issue_due(day, tenant_ids=[tid])


def test_a_switch_to_annual_starts_at_the_next_period(admin, tenant):
    from services.tenant_management import invoicing

    assert invoicing.request_cycle_change(tenant, "annual") == {"billing_cycle": "monthly", "pending_billing_cycle": "annual"}
    assert _issue(tenant, date(2026, 12, 10)) == 0  # the paid month runs on
    assert _issue(tenant, date(2026, 12, 15)) == 1
    assert _auto(admin, tenant)[-1] == (date(2026, 12, 15), date(2027, 12, 14), 75_000_000)  # 10 × ₦75,000
    assert _issue(tenant, date(2027, 3, 1)) == 0  # inside the paid year
    summary = invoicing.billing_summary(tenant)
    assert summary["billing_cycle"] == "annual" and summary["pending_billing_cycle"] is None


def test_quarterly_is_ten_percent_off(admin, tenant):
    from services.tenant_management import invoicing

    invoicing.request_cycle_change(tenant, "quarterly")
    _issue(tenant, date(2026, 12, 15))
    assert _auto(admin, tenant)[-1] == (date(2026, 12, 15), date(2027, 3, 14), 20_250_000)  # 3 × ₦75,000 × 0.9


def test_asking_for_the_current_cycle_cancels_a_pending_switch(admin, tenant):
    from services.tenant_management import invoicing

    invoicing.request_cycle_change(tenant, "annual")
    assert invoicing.request_cycle_change(tenant, "monthly")["pending_billing_cycle"] is None
    _issue(tenant, date(2026, 12, 15))
    assert _auto(admin, tenant)[-1][2] == 7_500_000


def test_the_options_show_the_savings(admin, tenant):
    from services.tenant_management import invoicing

    options = {o["cycle"]: (o["price_minor"], o["saving_minor"]) for o in invoicing.billing_summary(tenant)["options"]}
    assert options == {
        "monthly": (7_500_000, 0),
        "quarterly": (20_250_000, 2_250_000),
        "annual": (75_000_000, 15_000_000),
    }
