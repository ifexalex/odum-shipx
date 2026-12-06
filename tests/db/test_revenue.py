"""Plans, subscriptions, invoices and revenue against a real database (platform audit Phase 4a, migration 088).

As the application role: MRR, ARR and churn match a hand calculation; a new version carries or keeps subscribers;
a tenant's limits follow its own version; invoices are numbered, paid and listed for the tenant in its own scope.
Revenue is compared before and after the test's own tenants, so other rows in the database do not matter.
"""

import uuid
from datetime import date, timedelta
from unittest.mock import patch

import pytest

from shared.tenant_context import TenantContext, UserRole

pytestmark = pytest.mark.db


def _platform() -> TenantContext:
    return TenantContext(tenant_id="PLATFORM", user_id=str(uuid.uuid4()), role=UserRole.PLATFORM_ADMIN)


@pytest.fixture
def catalog(admin):
    """The 088 tables present; plan versions this test creates removed afterwards (version 1 of each tier kept)."""
    with admin.cursor() as cur:
        cur.execute("SELECT to_regclass('public.plan_version')")
        if cur.fetchone()[0] is None:
            pytest.skip("database is not migrated to 088 (plan_version missing)")
        cur.execute("SELECT id, tier FROM plan_version WHERE status = 'active'")
        original = {tier: str(vid) for vid, tier in cur.fetchall()}
    yield original
    with admin.cursor() as cur:
        for tier, vid in original.items():
            cur.execute(
                "UPDATE tenant_subscription SET plan_version_id = %s WHERE plan_version_id IN (SELECT id FROM plan_version WHERE tier = %s AND id <> %s)",
                (vid, tier, vid),
            )
            cur.execute("DELETE FROM plan_version WHERE tier = %s AND id <> %s", (tier, vid))
            cur.execute("UPDATE plan_version SET status = 'active', retired_at = NULL WHERE id = %s", (vid,))


@pytest.fixture
def tenants(admin, catalog):
    """Four tenants: starter ×2 (monthly), business on an annual price, and one cancelled 10 days ago."""
    ids = [str(uuid.uuid4()) for _ in range(4)]
    with admin.cursor() as cur:
        for n, (tid, tier) in enumerate(zip(ids, ("starter", "starter", "business", "starter"), strict=True)):
            cur.execute(
                "INSERT INTO tenant (id, company_name, primary_contact_email, subscription_tier, slug) VALUES (%s, %s, %s, %s, %s)",
                (tid, f"Rev {n}", f"rev{n}@example.test", tier, f"rev-{tid[:8]}"),
            )
        cur.execute(
            "INSERT INTO plan_version (tier, version, name, price_minor, billing_cycle, limits, status, retired_at) "
            "VALUES ('business', 99, 'Business annual', 299000, 'annual', '{\"users\": 70}', 'retired', NOW()) RETURNING id"
        )
        annual = str(cur.fetchone()[0])
        cur.execute(
            "INSERT INTO tenant_subscription (tenant_id, plan_version_id) VALUES (%s, %s), (%s, %s)",
            (ids[0], catalog["starter"], ids[1], catalog["starter"]),
        )
        cur.execute("INSERT INTO tenant_subscription (tenant_id, plan_version_id) VALUES (%s, %s)", (ids[2], annual))
        cur.execute(
            "INSERT INTO tenant_subscription (tenant_id, plan_version_id, status, cancelled_at, cancel_reason) "
            "VALUES (%s, %s, 'cancelled', NOW() - INTERVAL '10 days', 'offboarded')",
            (ids[3], catalog["starter"]),
        )
    yield {"ids": ids, "annual": annual}
    with admin.cursor() as cur:
        cur.execute("DELETE FROM subscription_invoice WHERE tenant_id = ANY(%s::uuid[])", (ids,))
        cur.execute("DELETE FROM tenant_subscription WHERE tenant_id = ANY(%s::uuid[])", (ids,))
        cur.execute("UPDATE platform_audit_log SET target_tenant_id = NULL WHERE target_tenant_id = ANY(%s::uuid[])", (ids,))
        cur.execute("DELETE FROM tenant WHERE id = ANY(%s::uuid[])", (ids,))
        cur.execute("DELETE FROM plan_version WHERE id = %s", (annual,))


def _usd(summary: dict, key: str) -> int:
    return int(summary[key].get("USD", 0))


def test_mrr_arr_and_churn_match_a_hand_calculation(admin, catalog):
    from services.tenant_management import subscriptions

    before = subscriptions.revenue_summary()  # read before this test's tenants exist
    ids = [str(uuid.uuid4()) for _ in range(4)]
    with admin.cursor() as cur:
        for n, (tid, tier) in enumerate(zip(ids, ("starter", "starter", "business", "starter"), strict=True)):
            cur.execute(
                "INSERT INTO tenant (id, company_name, primary_contact_email, subscription_tier, slug) VALUES (%s, %s, %s, %s, %s)",
                (tid, f"Rev {n}", f"rev{n}@example.test", tier, f"rev-{tid[:8]}"),
            )
        cur.execute(
            "INSERT INTO plan_version (tier, version, name, price_minor, billing_cycle, limits, status, retired_at) "
            "VALUES ('business', 98, 'Business annual', 299000, 'annual', '{\"users\": 70}', 'retired', NOW()) RETURNING id"
        )
        annual = str(cur.fetchone()[0])
        cur.execute(
            "INSERT INTO tenant_subscription (tenant_id, plan_version_id) VALUES (%s, %s), (%s, %s)",
            (ids[0], catalog["starter"], ids[1], catalog["starter"]),
        )
        cur.execute("INSERT INTO tenant_subscription (tenant_id, plan_version_id) VALUES (%s, %s)", (ids[2], annual))
        cur.execute(
            "INSERT INTO tenant_subscription (tenant_id, plan_version_id, status, cancelled_at, cancel_reason) "
            "VALUES (%s, %s, 'cancelled', NOW() - INTERVAL '10 days', 'offboarded')",
            (ids[3], catalog["starter"]),
        )
    try:
        after = subscriptions.revenue_summary()
    finally:
        with admin.cursor() as cur:
            cur.execute("DELETE FROM tenant_subscription WHERE tenant_id = ANY(%s::uuid[])", (ids,))
            cur.execute("DELETE FROM tenant WHERE id = ANY(%s::uuid[])", (ids,))
            cur.execute("DELETE FROM plan_version WHERE id = %s", (annual,))

    # By hand: two starters at 52.00 a month (version 1 since migration 096), one business at 2,990.00 a year (249.17 a
    # month), one cancelled starter.
    hand_mrr = 2 * 5200 + round(299000 / 12)
    assert _usd(after, "mrr_minor") - _usd(before, "mrr_minor") == hand_mrr == 35317
    assert _usd(after, "arr_minor") - _usd(before, "arr_minor") == hand_mrr * 12
    assert after["active_subscriptions"] - before["active_subscriptions"] == 3
    assert after["churn"]["cancelled"] - before["churn"]["cancelled"] == 1
    assert int(after["churn"]["mrr_minor"].get("USD", 0)) - int(before["churn"]["mrr_minor"].get("USD", 0)) == 5200


def test_versions_carry_or_keep_subscribers_and_limits_follow_the_version(admin, tenants, catalog):
    from services.tenant_management import plan_catalog
    from shared.tier_limits import get_effective_limits

    starter_a = tenants["ids"][0]
    assert get_effective_limits("starter", starter_a)["users"] == 5  # version 1, aligned by migration 097
    naira_before = plan_catalog.active_version("starter")["price_ngn_minor"]
    new = plan_catalog.update_details("starter", limits={"users": 12}, actor_id=str(uuid.uuid4()), platform_user_id=None)
    assert new["version"] == 2 and new["subscribers"] >= 2  # the limit change carried them
    assert new["price_ngn_minor"] == naira_before is not None  # the naira price carries to the new version (migration 096)
    assert get_effective_limits("starter", starter_a)["users"] == 12

    priced = plan_catalog.execute_price_change(
        {
            "tier": "starter",
            "from_version": 2,
            "fields": {**plan_catalog._fields(new, {}), "price_minor": 12900},
            "requested_by": None,
        },
        str(uuid.uuid4()),
        None,
    )
    assert priced["version"] == 3 and priced["subscribers"] == 0  # a price change keeps them where they are
    with admin.cursor() as cur:
        cur.execute(
            "SELECT pv.version FROM tenant_subscription ts JOIN plan_version pv ON pv.id = ts.plan_version_id WHERE ts.tenant_id = %s",
            (starter_a,),
        )
        assert cur.fetchone()[0] == 2
    moved = plan_catalog.move_subscribers("starter", actor_id=str(uuid.uuid4()))
    assert moved["version"] == 3 and moved["moved"] >= 2


def test_invoices_are_numbered_paid_and_shown_to_the_tenant(tenants):
    from services.tenant_management import subscriptions
    from services.tenant_management.models import MarkInvoicePaidRequest, RecordSubscriptionInvoiceRequest

    tenant = tenants["ids"][0]
    body = RecordSubscriptionInvoiceRequest(
        period_start=date(2026, 11, 1),
        period_end=date(2026, 11, 30),
        amount_minor=15000000,
        currency="NGN",
        due_at=date.today() + timedelta(days=14),
    )
    with patch("services.tenant_management.subscriptions.insert_platform_audit"):
        first = subscriptions.record_invoice(_platform(), tenant, body)
        second = subscriptions.record_invoice(_platform(), tenant, body)
        paid = subscriptions.mark_paid(_platform(), tenant, first["id"], MarkInvoicePaidRequest(payment_reference="TRF-9"))
    assert first["number"].startswith(f"SX-{date.today():%Y}-") and first["number"] != second["number"]
    assert (paid["status"], paid["payment_reference"]) == ("paid", "TRF-9")
    own = subscriptions.list_invoices(tenant, scope=tenant)  # the tenant's own RLS scope
    assert {i["number"] for i in own} == {first["number"], second["number"]}
    assert subscriptions.list_invoices(tenant, scope=tenants["ids"][1]) == []  # another tenant sees none


def test_the_lifecycle_keeps_one_subscription_per_tenant(admin, tenants):
    from services.tenant_management import subscriptions

    tenant = tenants["ids"][1]
    subscriptions.change_tier(tenant, "business")
    assert subscriptions.get_subscription(tenant)["tier"] == "business"
    subscriptions.cancel(tenant, "offboarded")
    assert subscriptions.get_subscription(tenant)["status"] == "cancelled"
    subscriptions.reactivate(tenant, "starter")
    sub = subscriptions.get_subscription(tenant)
    assert (sub["status"], sub["tier"]) == ("active", "starter")
    with admin.cursor() as cur:
        cur.execute("DELETE FROM tenant_subscription WHERE tenant_id = %s", (tenant,))
    assert subscriptions.ensure_all() >= 1
    assert subscriptions.get_subscription(tenant) is not None


def test_every_seeded_version_has_a_naira_price_and_the_catalogue_reads_it(admin, catalog):
    """Migration 096: version 1 of each tier carries the naira price; ``get_all_plan_pricing`` reads the versions."""
    from shared.tier_limits import get_all_plan_pricing

    with admin.cursor() as cur:
        cur.execute("SELECT tier, price_minor, price_ngn_minor FROM plan_version WHERE version = 1 ORDER BY tier")
        seeded = {tier: (usd, ngn) for tier, usd, ngn in cur.fetchall()}
    assert all(ngn is not None for _usd_minor, ngn in seeded.values())
    pricing = get_all_plan_pricing()
    starter_usd, starter_ngn = seeded["starter"]
    assert pricing["starter"]["monthly_price_usd"] == round(starter_usd / 100)
    assert pricing["starter"]["monthly_price_ngn"] == round(starter_ngn / 100)
