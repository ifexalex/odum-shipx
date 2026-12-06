"""Automatic subscription invoices in naira against a real database (migration 099).

As the application role: the current period's invoice is issued once, in naira, from the version's naira price, with
the plan as its line item; a period covered by a manual invoice, a trial, and a version with no naira price are not
invoiced; a voided automatic invoice is not issued again; a verified Paystack charge marks the invoice paid once, and a
short one leaves it open.
"""

import uuid
from datetime import date
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.db

TODAY = date(2026, 12, 6)


@pytest.fixture
def world(admin):
    """Four starter tenants: paying since 15 Oct, one with a manual invoice for the period, one on trial, one on a
    version with no naira price."""
    with admin.cursor() as cur:
        cur.execute("SELECT to_regclass('public.subscription_invoice'), to_regclass('public.plan_version')")
        if None in cur.fetchone():
            pytest.skip("database is not migrated to 088")
        cur.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'subscription_invoice' AND column_name = 'source'"
        )
        if cur.fetchone() is None:
            pytest.skip("database is not migrated to 099")
        cur.execute("SELECT id FROM plan_version WHERE tier = 'starter' AND status = 'active'")
        starter = str(cur.fetchone()[0])
        cur.execute(
            "INSERT INTO plan_version (tier, version, name, price_minor, billing_cycle, limits, status, retired_at) "
            "VALUES ('starter', 98, 'Starter no naira', 5200, 'monthly', '{}', 'retired', NOW()) RETURNING id"
        )
        no_naira = str(cur.fetchone()[0])
        ids = [str(uuid.uuid4()) for _ in range(4)]
        for n, tid in enumerate(ids):
            cur.execute(
                "INSERT INTO tenant (id, company_name, primary_contact_email, subscription_tier, slug) "
                "VALUES (%s, %s, %s, 'starter', %s)",
                (tid, f"Inv {n}", f"inv{n}@example.test", f"inv-{tid[:8]}"),
            )
        paying, manual, trial, unpriced = ids
        cur.execute(
            "INSERT INTO tenant_subscription (tenant_id, plan_version_id, status, started_at, trial_ends_at) VALUES "
            "(%s, %s, 'active', '2026-10-15', NULL), (%s, %s, 'active', '2026-10-15', NULL), "
            "(%s, %s, 'trialing', '2026-12-01', '2026-12-15'), (%s, %s, 'active', '2026-10-15', NULL)",
            (paying, starter, manual, starter, trial, starter, unpriced, no_naira),
        )
        cur.execute(
            "INSERT INTO subscription_invoice (tenant_id, number, period_start, period_end, amount_minor, currency, issued_at, due_at) "
            "VALUES (%s, %s, '2026-11-15', '2026-12-14', 5200, 'USD', '2026-11-15', '2026-11-22')",
            (manual, f"SX-TEST-{manual[:8]}"),
        )
    yield {"paying": paying, "manual": manual, "trial": trial, "unpriced": unpriced, "ids": ids}
    with admin.cursor() as cur:
        cur.execute("DELETE FROM subscription_invoice WHERE tenant_id = ANY(%s::uuid[])", (ids,))
        cur.execute("DELETE FROM tenant_subscription WHERE tenant_id = ANY(%s::uuid[])", (ids,))
        cur.execute("UPDATE platform_audit_log SET target_tenant_id = NULL WHERE target_tenant_id = ANY(%s::uuid[])", (ids,))
        cur.execute("DELETE FROM tenant WHERE id = ANY(%s::uuid[])", (ids,))
        cur.execute("DELETE FROM plan_version WHERE id = %s", (no_naira,))


def _invoices(admin, tenant_id: str) -> list[tuple]:
    with admin.cursor() as cur:
        cur.execute(
            "SELECT period_start, period_end, amount_minor, currency, source, status, due_at, line_items "
            "FROM subscription_invoice WHERE tenant_id = %s AND source = 'auto'",
            (tenant_id,),
        )
        return cur.fetchall()


def _issue(world) -> int:
    from services.tenant_management import invoicing

    with patch.object(invoicing, "notify_staff"):
        return invoicing.issue_due(TODAY, tenant_ids=world["ids"])


def test_the_current_period_is_invoiced_once_in_naira(admin, world):
    assert _issue(world) == 1
    rows = _invoices(admin, world["paying"])
    assert len(rows) == 1
    period_start, period_end, amount, currency, source, status, due_at, items = rows[0]
    assert (period_start, period_end) == (date(2026, 11, 15), date(2026, 12, 14))
    assert (amount, currency.strip(), source, status) == (7_500_000, "NGN", "auto", "issued")  # ₦75,000 (096)
    assert due_at == date(2026, 12, 13)
    assert items[0]["kind"] == "plan" and items[0]["amount_minor"] == 7_500_000
    assert _issue(world) == 0  # idempotent


def test_manual_trial_and_unpriced_are_not_invoiced(admin, world):
    _issue(world)
    for key in ("manual", "trial", "unpriced"):
        assert _invoices(admin, world[key]) == []


def test_a_voided_automatic_invoice_is_not_issued_again(admin, world):
    _issue(world)
    with admin.cursor() as cur:
        cur.execute(
            "UPDATE subscription_invoice SET status = 'void' WHERE tenant_id = %s AND source = 'auto'", (world["paying"],)
        )
    assert _issue(world) == 0


def _invoice_id(admin, tenant_id: str) -> str:
    with admin.cursor() as cur:
        cur.execute("SELECT id FROM subscription_invoice WHERE tenant_id = %s AND source = 'auto'", (tenant_id,))
        return str(cur.fetchone()[0])


def _charge(invoice_id: str, amount_kobo: int) -> dict:
    return {
        "status": "success",
        "currency": "NGN",
        "amount": amount_kobo,
        "id": 4242,
        "reference": f"SUB-{invoice_id}.0123456789",
    }


def test_a_verified_charge_pays_it_once_and_a_short_one_does_not(admin, world):
    from services.tenant_management import invoicing

    _issue(world)
    invoice_id = _invoice_id(admin, world["paying"])
    with patch.object(invoicing, "notify_staff"):
        assert invoicing.settle_payment(_charge(invoice_id, 7_000_000)) is None  # short
        assert _invoices(admin, world["paying"])[0][5] == "issued"
        paid = invoicing.settle_payment(_charge(invoice_id, 7_500_000))
        assert paid is not None and paid["status"] == "paid"
        assert invoicing.settle_payment(_charge(invoice_id, 7_500_000)) is None  # webhook and return both arrive
    with admin.cursor() as cur:
        cur.execute("SELECT status, payment_reference, paid_at FROM subscription_invoice WHERE id = %s", (invoice_id,))
        status, reference, paid_at = cur.fetchone()
    assert status == "paid" and reference == f"SUB-{invoice_id}.0123456789" and paid_at is not None


def test_the_tenant_sees_it_as_payable_in_its_own_scope(admin, world):
    from services.tenant_management import subscriptions

    _issue(world)
    own = subscriptions.list_invoices(world["paying"], scope=world["paying"])
    auto = [i for i in own if i["source"] == "auto"]
    assert len(auto) == 1 and auto[0]["payable_online"] is True and auto[0]["line_items"][0]["kind"] == "plan"
