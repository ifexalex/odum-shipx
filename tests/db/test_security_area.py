"""The audit log filters and security events against a real database (platform audit Phase 5a, migration 091).

As the application role: a security event is written in the platform scope and read back with its tenant's name; the
summary counts it; the purge function keeps recent events, deletes old ones and refuses a retention under 30 days;
the app role cannot delete events itself. The audit log's actor, date and search filters run on the real query.
"""

import uuid
from datetime import UTC, date, datetime, timedelta

import psycopg2
import pytest

pytestmark = pytest.mark.db


@pytest.fixture
def tenant(admin):
    with admin.cursor() as cur:
        cur.execute("SELECT to_regclass('public.security_event')")
        if cur.fetchone()[0] is None:
            pytest.skip("database is not migrated to 091")
    tid = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant (id, company_name, primary_contact_email, subscription_tier, slug) VALUES (%s, %s, %s, %s, %s)",
            (tid, "Secure Co", "secure@example.test", "starter", f"secure-{tid[:8]}"),
        )
    yield tid
    with admin.cursor() as cur:
        cur.execute("DELETE FROM security_event WHERE tenant_id = %s OR ip_address = '203.0.113.77'", (tid,))
        cur.execute("UPDATE platform_audit_log SET target_tenant_id = NULL WHERE target_tenant_id = %s", (tid,))
        cur.execute("DELETE FROM tenant WHERE id = %s", (tid,))


def test_an_event_is_recorded_listed_and_counted(admin, tenant, monkeypatch):
    from services.tenant_management import platform_security_views
    from shared import security_events

    monkeypatch.setenv("SECURITY_EVENTS", "on")
    security_events.reset()
    security_events.record(
        "rate_limited", tenant_id=tenant, ip_address="203.0.113.77", detail={"policy": "tenant", "key": "abc123"}
    )
    page, _, _ = platform_security_views.list_events(tenant_id=tenant)
    assert len(page) == 1
    assert page[0]["kind"] == "rate_limited" and page[0]["tenant_name"] == "Secure Co"
    assert page[0]["detail"] == {"policy": "tenant", "key": "abc123"}
    by_ip, _, _ = platform_security_views.list_events(ip_address="203.0.113.77", kind="rate_limited")
    assert [e["id"] for e in by_ip] == [page[0]["id"]]
    summary = platform_security_views.summary()
    assert next(k for k in summary["kinds"] if k["kind"] == "rate_limited")["last_24h"] >= 1
    assert any(a["ip_address"] == "203.0.113.77" for a in summary["top_rate_limited_addresses"])


def test_old_events_are_purged_and_the_app_cannot_delete_them(admin, tenant):
    from shared.db import execute_with_tenant

    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO security_event (kind, tenant_id, occurred_at) VALUES "
            "('step_up_failed', %s, NOW() - INTERVAL '200 days'), ('step_up_failed', %s, NOW() - INTERVAL '2 days')",
            (tenant, tenant),
        )
    removed = execute_with_tenant("PLATFORM", "SELECT purge_security_events(%s) AS removed", (180,))
    assert removed[0]["removed"] >= 1
    with admin.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM security_event WHERE tenant_id = %s", (tenant,))
        assert cur.fetchone()[0] == 1  # the recent one stays
    with pytest.raises(psycopg2.Error):
        execute_with_tenant("PLATFORM", "SELECT purge_security_events(%s) AS removed", (7,))
    with admin.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app'")
        if cur.fetchone():
            cur.execute(
                "SELECT has_table_privilege('logistics_app', 'security_event', 'DELETE'), "
                "has_table_privilege('logistics_app', 'security_event', 'INSERT')"
            )
            assert cur.fetchone() == (False, True)  # append-only for the app; only the purge function deletes


def test_the_audit_log_filters_by_date_and_search(admin, tenant):
    from services.tenant_management import repository

    marker = f"needle-{uuid.uuid4().hex[:8]}"
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO platform_audit_log (action, actor_id, target_tenant_id, details, request_id, created_at) VALUES "
            "('TENANT_UPDATED', NULL, %s, %s::jsonb, 'req-a', NOW() - INTERVAL '10 days'), "
            "('TENANT_UPDATED', NULL, %s, '{}'::jsonb, %s, NOW())",
            (tenant, f'{{"note": "{marker}"}}', tenant, marker),
        )
    rows, _, _ = repository.list_platform_audit_log(target_tenant_id=tenant, q=marker)
    assert len(rows) == 2  # one by details, one by request id
    recent, _, _ = repository.list_platform_audit_log(
        target_tenant_id=tenant, date_from=datetime.now(UTC).date() - timedelta(days=1)
    )
    assert len(recent) == 1 and recent[0]["request_id"] == marker
    old, _, _ = repository.list_platform_audit_log(target_tenant_id=tenant, date_to=datetime.now(UTC).date() - timedelta(days=5))
    assert [r["request_id"] for r in old] == ["req-a"]
    exported = repository.list_platform_audit_for_export(tenant, None, None, None, date.today(), None, 10)
    assert len(exported) == 2 and exported[0]["target_tenant_name"] == "Secure Co"
