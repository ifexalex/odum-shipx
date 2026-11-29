"""Tenant suspensions, notes and contacts against a real database (platform audit Phase 2b, migration 084).

The code runs as the application role, so these check what mocks cannot: the platform-only RLS policies, the revoked
DELETE on suspension history, the one-open-suspension index, the schedule → apply → lift path, and the tenant-admin
lookup's join on ``tenant_user_role`` (two copies of it joined on a column that does not exist until 2026-11-29).
"""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest

pytestmark = pytest.mark.db


@pytest.fixture
def tenant(admin, world):
    """``world``'s tenant, with the 084 tables present and its platform rows removed afterwards."""
    with admin.cursor() as cur:
        cur.execute("SELECT to_regclass('public.tenant_suspension')")
        if cur.fetchone()[0] is None:
            pytest.skip("database is not migrated to 084 (tenant_suspension missing)")
    yield world["tenant"]
    with admin.cursor() as cur:
        # platform_audit_log keeps its rows when a tenant goes (it is anonymised); detach them so world can delete it.
        cur.execute("UPDATE platform_audit_log SET target_tenant_id = NULL WHERE target_tenant_id = %s", (world["tenant"],))
        cur.execute("DELETE FROM tenant_user_role WHERE tenant_id = %s", (world["tenant"],))


@pytest.fixture
def quiet():
    """No events, emails or notification queue writes leave the test."""
    with (
        patch("services.tenant_management.suspensions.publish_event"),
        patch("services.tenant_management.suspensions.send_platform_email", return_value=True),
        patch("shared.notifications.enqueue_notifications"),
        patch("services.tenant_management.impersonation.end_all_sessions_for_tenant"),
    ):
        yield


def _scalar(tenant_scope: str, query: str, params: tuple = ()) -> int:
    from shared.db import execute_with_tenant

    return int(execute_with_tenant(tenant_scope, query, params)[0]["n"])


def test_the_tenant_cannot_see_its_platform_records(admin, tenant):
    with admin.cursor() as cur:
        cur.execute("INSERT INTO tenant_note (tenant_id, body) VALUES (%s, 'Prefers WhatsApp')", (tenant,))
        cur.execute(
            "INSERT INTO tenant_contact (tenant_id, name, role, email) VALUES (%s, 'Ada', 'owner', 'ada@example.test')",
            (tenant,),
        )
        cur.execute(
            "INSERT INTO tenant_suspension (tenant_id, category, reason, status, effective_at) "
            "VALUES (%s, 'other', 'test', 'scheduled', NOW() + INTERVAL '1 day')",
            (tenant,),
        )
    for table in ("tenant_note", "tenant_contact", "tenant_suspension"):
        assert _scalar(tenant, f"SELECT COUNT(*) AS n FROM {table}") == 0, table  # noqa: S608 - fixed names
        assert _scalar("PLATFORM", f"SELECT COUNT(*) AS n FROM {table} WHERE tenant_id = %s", (tenant,)) == 1, table  # noqa: S608


def test_suspension_history_cannot_be_deleted(tenant):
    import psycopg2.errors

    from shared.db import execute_write_with_tenant

    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        execute_write_with_tenant("PLATFORM", "DELETE FROM tenant_suspension WHERE tenant_id = %s RETURNING id", (tenant,))


def test_schedule_apply_and_lift(tenant, quiet):
    from services.tenant_management import suspensions
    from shared.exceptions import BusinessRuleViolationError

    now = datetime.now(UTC)
    actor = str(uuid.uuid4())
    scheduled = suspensions.suspend_tenant(
        tenant, "Invoice unpaid", actor, category="non_payment", effective_at=now + timedelta(hours=1), now=now
    )
    assert (scheduled["tenant"]["status"], scheduled["suspension"]["status"]) == ("active", "scheduled")
    with pytest.raises(BusinessRuleViolationError):  # one open suspension per tenant
        suspensions.suspend_tenant(tenant, "Again", actor, effective_at=now + timedelta(hours=2), now=now)

    assert suspensions.apply_due(now)["applied"] == 0  # not due yet
    assert suspensions.apply_due(now + timedelta(hours=2))["applied"] >= 1
    assert _scalar("PLATFORM", "SELECT COUNT(*) AS n FROM tenant WHERE id = %s AND status = 'suspended'", (tenant,)) == 1

    lifted = suspensions.activate_tenant(tenant, actor, now=now + timedelta(hours=3))
    assert lifted["status"] == "active"
    history = suspensions.list_suspensions(tenant)
    assert [(h["status"], h["end_reason"]) for h in history] == [("ended", "lifted")]
    assert suspensions.get_open_suspension(tenant) is None


def test_a_cancelled_schedule_never_applies(tenant, quiet):
    from services.tenant_management import suspensions

    now = datetime.now(UTC)
    suspensions.suspend_tenant(tenant, "Grace", str(uuid.uuid4()), effective_at=now + timedelta(days=3), now=now)
    cancelled = suspensions.cancel_scheduled_suspension(tenant, str(uuid.uuid4()), now=now)
    assert cancelled["status"] == "cancelled"
    suspensions.apply_due(now + timedelta(days=4))
    assert _scalar("PLATFORM", "SELECT COUNT(*) AS n FROM tenant WHERE id = %s AND status = 'active'", (tenant,)) == 1


def test_only_one_primary_contact(tenant):
    from services.tenant_management import tenant_support
    from services.tenant_management.models import CreateTenantContactRequest, UpdateTenantContactRequest
    from shared.exceptions import ValidationError
    from shared.tenant_context import TenantContext, UserRole

    ctx = TenantContext(tenant_id="PLATFORM", user_id=str(uuid.uuid4()), role=UserRole.PLATFORM_ADMIN, platform_role="support")
    first = tenant_support.add_contact(
        tenant, CreateTenantContactRequest(name="Ada", role="owner", email="ada@example.test", is_primary=True), ctx
    )
    tenant_support.add_contact(
        tenant, CreateTenantContactRequest(name="Bo", role="billing", phone="+234 800 000 0000", is_primary=True), ctx
    )
    assert [(c["name"], c["is_primary"]) for c in tenant_support.list_contacts(tenant)] == [("Bo", True), ("Ada", False)]
    with pytest.raises(ValidationError):  # Ada has only an email: clearing it would leave no way to reach her
        tenant_support.update_contact(tenant, first["id"], UpdateTenantContactRequest(email=""), ctx)


def test_the_admin_lookup_finds_an_admin_by_extra_role(admin, world, tenant):
    from shared.tenant_admins import active_tenant_admins

    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant_user_role (tenant_user_id, tenant_id, role, is_primary) VALUES (%s, %s, 'tenant_admin', FALSE)",
            (world["user"], tenant),
        )
    found = {str(a["id"]) for a in active_tenant_admins(tenant)}
    assert world["user"] in found
    assert world["user"] in {str(a["id"]) for a in active_tenant_admins(tenant, scope="PLATFORM")}
