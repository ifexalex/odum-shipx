"""Maintenance windows and announcements against a real database (platform audit Phase 3b, migration 086).

As the application role: the state query the auth check runs, the no-overlap constraint, the advance notice sweep,
announcement targeting by plan and tenant, read receipts written in the tenant's own scope, the counts the platform
sees, and the email sweep sending once.
"""

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import psycopg2
import pytest

from shared.exceptions import ResourceNotFoundError

pytestmark = pytest.mark.db


@pytest.fixture
def clean(admin):
    with admin.cursor() as cur:
        cur.execute("SELECT to_regclass('public.maintenance_window')")
        if cur.fetchone()[0] is None:
            pytest.skip("database is not migrated to 086 (maintenance_window missing)")
        cur.execute("DELETE FROM platform_announcement")
        cur.execute("DELETE FROM maintenance_window")
    yield
    with admin.cursor() as cur:
        cur.execute("DELETE FROM platform_announcement")
        cur.execute("DELETE FROM maintenance_window")


@pytest.fixture
def tenant_admin(admin, world, clean):
    """``world``'s tenant (starter plan) with an active tenant admin."""
    admin_id = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant_user (id, tenant_id, email, full_name, role) VALUES (%s, %s, %s, 'Ada Admin', 'tenant_admin')",
            (admin_id, world["tenant"], f"admin-{world['tenant'][:8]}@example.test"),
        )
        cur.execute(
            "INSERT INTO tenant_user_role (tenant_user_id, tenant_id, role, is_primary) VALUES (%s, %s, 'tenant_admin', TRUE)",
            (admin_id, world["tenant"]),
        )
    yield {"tenant": world["tenant"], "admin": admin_id}
    with admin.cursor() as cur:
        cur.execute("DELETE FROM platform_announcement_read WHERE tenant_id = %s", (world["tenant"],))
        cur.execute("DELETE FROM tenant_user_role WHERE tenant_id = %s", (world["tenant"],))
        cur.execute("UPDATE platform_audit_log SET target_tenant_id = NULL WHERE target_tenant_id = %s", (world["tenant"],))


def _window(admin, starts: datetime, ends: datetime, mode: str = "read_only", **extra) -> str:
    columns = {"starts_at": starts, "ends_at": ends, "mode": mode, "message": "Database upgrade", **extra}
    with admin.cursor() as cur:
        cur.execute(
            f"INSERT INTO maintenance_window ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))}) RETURNING id",
            tuple(columns.values()),
        )
        return str(cur.fetchone()[0])


def test_the_state_query_finds_the_window_in_force_and_the_next(admin, clean):
    from shared import maintenance

    now = datetime.now(UTC)
    _window(admin, now - timedelta(minutes=5), now + timedelta(minutes=30))
    _window(admin, now + timedelta(days=2), now + timedelta(days=2, hours=1), mode="full")
    _window(admin, now - timedelta(minutes=10), now + timedelta(hours=1), status="cancelled", cancelled_at=now)
    state = maintenance._read_state()
    assert state["current"]["mode"] == "read_only" and state["current"]["source"] == "window"
    assert state["upcoming"]["mode"] == "full"


def test_two_live_windows_cannot_overlap(admin, clean):
    now = datetime.now(UTC)
    _window(admin, now + timedelta(hours=1), now + timedelta(hours=3))
    with pytest.raises(psycopg2.errors.ExclusionViolation):
        _window(admin, now + timedelta(hours=2), now + timedelta(hours=4))
    _window(admin, now + timedelta(hours=2), now + timedelta(hours=4), status="cancelled")  # a cancelled one may


def test_the_notice_sweep_posts_one_announcement(admin, clean):
    from services.tenant_management import maintenance_windows

    now = datetime.now(UTC)
    window_id = _window(admin, now + timedelta(hours=2), now + timedelta(hours=3), mode="full")
    assert maintenance_windows.send_due_notices() == {"notices_sent": 1, "notices_failed": 0}
    assert maintenance_windows.send_due_notices() == {"notices_sent": 0, "notices_failed": 0}
    with admin.cursor() as cur:
        cur.execute(
            "SELECT severity, audience, send_email FROM platform_announcement WHERE maintenance_window_id = %s", (window_id,)
        )
        assert cur.fetchall() == [("critical", "all", True)]


def test_cancelling_withdraws_the_notice(admin, clean):
    from services.tenant_management import maintenance_windows
    from shared.tenant_context import TenantContext, UserRole

    now = datetime.now(UTC)
    window_id = _window(admin, now + timedelta(hours=2), now + timedelta(hours=3))
    maintenance_windows.send_due_notices()
    ctx = TenantContext(tenant_id="PLATFORM", user_id=str(uuid.uuid4()), role=UserRole.PLATFORM_ADMIN)
    with patch("services.tenant_management.maintenance_windows.insert_platform_audit"):
        assert maintenance_windows.cancel_window(ctx, window_id)["state"] == "cancelled"
    with admin.cursor() as cur:
        cur.execute("SELECT status FROM platform_announcement WHERE maintenance_window_id = %s", (window_id,))
        assert cur.fetchone()[0] == "withdrawn"


def _announce(admin, **columns) -> str:
    values = {"title": "Hello", "body": "News", **columns}
    with admin.cursor() as cur:
        cur.execute(
            f"INSERT INTO platform_announcement ({', '.join(values)}) "
            f"VALUES ({', '.join('%s::uuid[]' if k == 'tenant_ids' else '%s' for k in values)}) RETURNING id",
            tuple(values.values()),
        )
        return str(cur.fetchone()[0])


def test_targeting_reads_and_counts(admin, tenant_admin):
    from services.tenant_management import announcements
    from shared.tenant_context import TenantContext, UserRole

    to_all = _announce(admin)
    to_starter = _announce(admin, audience="plans", plans=["starter"])
    to_business = _announce(admin, audience="plans", plans=["business"])
    to_tenant = _announce(admin, audience="tenants", tenant_ids=[tenant_admin["tenant"]])
    _announce(admin, status="withdrawn")
    _announce(admin, starts_at=datetime.now(UTC) + timedelta(days=1))

    ctx = TenantContext(tenant_id=tenant_admin["tenant"], user_id=tenant_admin["admin"], role=UserRole.TENANT_ADMIN)
    seen = {n["id"] for n in announcements.notices_for_tenant(ctx)}
    assert seen == {to_all, to_starter, to_tenant}
    assert to_business not in seen

    announcements.mark_read(ctx, to_all)
    announcements.mark_read(ctx, to_all)  # idempotent
    with pytest.raises(ResourceNotFoundError):
        announcements.mark_read(ctx, to_business)
    assert {n["id"]: n["read"] for n in announcements.notices_for_tenant(ctx)}[to_all] is True

    listed = {a["id"]: a for a in announcements.list_announcements()}
    assert listed[to_all]["reads"] == 1 and listed[to_all]["tenants_read"] == 1
    assert listed[to_tenant]["tenants_targeted"] == 1 and listed[to_tenant]["admins_targeted"] == 1


def test_a_tenant_cannot_write_a_read_for_another_tenant(admin, tenant_admin):
    from shared.db import execute_write_with_tenant

    announcement = _announce(admin)
    with pytest.raises(psycopg2.Error):
        execute_write_with_tenant(
            str(uuid.uuid4()),
            "INSERT INTO platform_announcement_read (announcement_id, tenant_id, user_id) VALUES (%s, %s, %s) RETURNING user_id",
            (announcement, tenant_admin["tenant"], tenant_admin["admin"]),
        )


def test_the_email_sweep_sends_once(admin, tenant_admin):
    from services.tenant_management import announcements

    announcement = _announce(admin, audience="tenants", tenant_ids=[tenant_admin["tenant"]], send_email=True)
    with patch("services.tenant_management.announcements.send_platform_email", return_value=True) as send:
        first = announcements.send_due_emails()
        second = announcements.send_due_emails()
    assert first["announcement_emails"] == 1 and second["announcements_emailed"] == 0
    assert send.call_count == 1
    with admin.cursor() as cur:
        cur.execute("SELECT emailed_at IS NOT NULL, emailed_count FROM platform_announcement WHERE id = %s", (announcement,))
        assert cur.fetchone() == (True, 1)
