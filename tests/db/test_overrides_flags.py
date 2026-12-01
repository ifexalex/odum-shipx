"""The overrides register and feature flags against a real database (platform audit Phase 4c, migration 090).

As the application role: an override raises a tenant's limit until it expires and stops counting after; adding a second
one for the same limit replaces the first; the sweep marks expired ones lapsed and audits them. Flags resolve tenant
value, then plan value, then default, in one query. The sweep and flags touch only this test's own rows in assertions.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from shared.tenant_context import TenantContext, UserRole

pytestmark = pytest.mark.db


def _platform() -> TenantContext:
    return TenantContext(tenant_id="PLATFORM", user_id=str(uuid.uuid4()), role=UserRole.PLATFORM_ADMIN)


@pytest.fixture
def tenant(admin):
    """One active business tenant with its rows, and this test's flags, removed afterwards."""
    with admin.cursor() as cur:
        cur.execute("SELECT to_regclass('public.tenant_limit_override'), to_regclass('public.feature_flag')")
        if None in cur.fetchone():
            pytest.skip("database is not migrated to 090")
    tid = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, company_name, primary_contact_email, subscription_tier, slug) VALUES (%s, %s, %s, %s, %s)",
            (tid, "Flags Co", "flags@example.test", "business", f"flags-{tid[:8]}"),
        )
    yield tid
    with admin.cursor() as cur:
        cur.execute("DELETE FROM feature_flag WHERE key LIKE 'dbtest_%%'")
        cur.execute("DELETE FROM tenant_limit_override WHERE tenant_id = %s", (tid,))
        cur.execute("UPDATE platform_audit_log SET target_tenant_id = NULL WHERE target_tenant_id = %s", (tid,))
        cur.execute("DELETE FROM tenant WHERE id = %s", (tid,))


def _body(**values):
    from services.tenant_management.models import AddLimitOverrideRequest

    base = {"dimension": "users", "value": 70, "reason": "Peak season", "expires_at": datetime.now(UTC) + timedelta(days=30)}
    return AddLimitOverrideRequest(**{**base, **values})


def test_an_override_raises_the_limit_until_it_expires_and_then_lapses(admin, tenant):
    from services.tenant_management import limit_overrides
    from shared.tier_limits import get_effective_limits

    base = get_effective_limits("business", tenant)["users"]
    result = limit_overrides.add(_platform(), tenant, _body())
    assert result["effective_limits"]["users"] == 70 != base

    # A second override of the same limit replaces the first.
    limit_overrides.add(_platform(), tenant, _body(value=80))
    with admin.cursor() as cur:
        cur.execute("SELECT status, value FROM tenant_limit_override WHERE tenant_id = %s ORDER BY created_at", (tenant,))
        assert [(s, int(v)) for s, v in cur.fetchall()] == [("replaced", 70), ("active", 80)]
    assert get_effective_limits("business", tenant)["users"] == 80

    # Expired: no longer counted, even before the sweep.
    with admin.cursor() as cur:
        cur.execute(
            "UPDATE tenant_limit_override SET expires_at = NOW() - INTERVAL '1 minute' WHERE tenant_id = %s AND status = 'active'",
            (tenant,),
        )
    assert get_effective_limits("business", tenant)["users"] == base
    assert all(o["tenant_id"] != tenant for o in limit_overrides.register()["overrides"])  # not in force

    limit_overrides.lapse_due()
    with admin.cursor() as cur:
        cur.execute("SELECT status FROM tenant_limit_override WHERE tenant_id = %s ORDER BY created_at", (tenant,))
        assert [r[0] for r in cur.fetchall()] == ["replaced", "lapsed"]
        cur.execute(
            "SELECT COUNT(*) FROM platform_audit_log WHERE target_tenant_id = %s AND action = 'QUOTA_OVERRIDE_LAPSED'", (tenant,)
        )
        assert cur.fetchone()[0] == 1


def test_removing_puts_the_plan_limit_back(admin, tenant):
    from services.tenant_management import limit_overrides

    added = limit_overrides.add(_platform(), tenant, _body(dimension="storage_gb", value=7.5))
    override = next(o for o in added["overrides"] if o["status"] == "active")
    assert override["value"] == 7.5
    result = limit_overrides.remove(_platform(), tenant, override["id"], "Season over")
    assert result["effective_limits"]["storage_gb"] == 25.0
    assert [o["status"] for o in result["overrides"]] == ["removed"]


def test_flags_resolve_tenant_then_plan_then_default(admin, tenant):
    from services.tenant_management import flags
    from services.tenant_management.models import CreateFeatureFlagRequest, UpdateFeatureFlagRequest
    from shared import feature_flags

    ctx = _platform()
    flags.create_flag(ctx, CreateFeatureFlagRequest(key="dbtest_default_on", description="d", default_enabled=True))
    flags.create_flag(ctx, CreateFeatureFlagRequest(key="dbtest_plan_on", description="d", plan_values={"business": True}))
    flags.create_flag(ctx, CreateFeatureFlagRequest(key="dbtest_tenant_off", description="d", default_enabled=True))
    flags.set_tenant_flag(ctx, tenant, "dbtest_tenant_off", False, "Pilot")

    values = {k: v for k, v in feature_flags.evaluate(tenant, use_cache=False).items() if k.startswith("dbtest_")}
    assert values == {
        "dbtest_default_on": {"enabled": True, "source": "default"},
        "dbtest_plan_on": {"enabled": True, "source": "plan"},
        "dbtest_tenant_off": {"enabled": False, "source": "tenant"},
    }
    flags.update_flag(ctx, "dbtest_plan_on", UpdateFeatureFlagRequest(plan_values={"business": False}))
    flags.clear_tenant_flag(ctx, tenant, "dbtest_tenant_off")
    after = feature_flags.evaluate(tenant, use_cache=False)
    assert after["dbtest_plan_on"] == {"enabled": False, "source": "plan"}
    assert after["dbtest_tenant_off"] == {"enabled": True, "source": "default"}
    listed = {f["key"]: f for f in flags.list_flags()}
    assert listed["dbtest_tenant_off"]["tenants_on"] == 0 and listed["dbtest_default_on"]["default_enabled"] is True

    flags.delete_flag(ctx, "dbtest_default_on")
    assert "dbtest_default_on" not in feature_flags.evaluate(tenant, use_cache=False)
