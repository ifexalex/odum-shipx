"""Activity log window by plan against a real database (owner's decision 2026-12-06), as the application role.

A Starter tenant sees 30 days, Business a year, Enterprise everything; older records are kept, never deleted.
"""

import uuid

import pytest

pytestmark = pytest.mark.db

AGES_DAYS = (5, 45, 400)


@pytest.fixture
def tenants(admin):
    """One tenant per tier, each with activity 5, 45 and 400 days old."""
    ids = {tier: str(uuid.uuid4()) for tier in ("starter", "business", "enterprise")}
    with admin.cursor() as cur:
        for tier, tid in ids.items():
            cur.execute(
                "INSERT INTO tenant (id, company_name, primary_contact_email, subscription_tier, slug) VALUES (%s, %s, %s, %s, %s)",
                (tid, f"Log {tier}", f"log-{tier}@example.test", tier, f"log-{tid[:8]}"),
            )
            for days in AGES_DAYS:
                cur.execute(
                    "INSERT INTO audit_log (tenant_id, entity_type, entity_id, action, created_at) "
                    "VALUES (%s, 'container', %s, 'UPDATE', NOW() - make_interval(days => %s))",
                    (tid, str(uuid.uuid4()), days),
                )
    yield ids
    with admin.cursor() as cur:
        for tid in ids.values():
            cur.execute("DELETE FROM audit_log WHERE tenant_id = %s", (tid,))
            cur.execute("DELETE FROM tenant WHERE id = %s", (tid,))


def _seen(tenant_id: str) -> int:
    from services.tenant_management.tenants import list_tenant_activity

    page, _, _ = list_tenant_activity(tenant_id, limit=50)
    return len(page)


@pytest.mark.parametrize(("tier", "seen"), [("starter", 1), ("business", 2), ("enterprise", 3)])
def test_each_plan_sees_its_window(admin, tenants, tier, seen):
    assert _seen(tenants[tier]) == seen


def test_older_records_are_kept(admin, tenants):
    _seen(tenants["starter"])
    with admin.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM audit_log WHERE tenant_id = %s", (tenants["starter"],))
        assert cur.fetchone()[0] == len(AGES_DAYS)
