"""Accountable impersonation and the platform lookup against a real database (platform audit Phase 3c, migration 087), and the start path with nothing mocked (impersonation audit Phase 0).

As the application role: a session stores its reason and ticket, the console lists it across tenants with names, ending
it records who ended it and the auth check then refuses its token; the lookup's queries run on the real tables in the
platform scope and return only the tenant and the kind of record.
"""

import uuid
from unittest.mock import patch

import pytest

from shared.exceptions import AuthenticationRequiredError
from shared.tenant_context import TenantContext, UserRole

pytestmark = pytest.mark.db


@pytest.fixture
def tenant(admin, world):
    """``world``'s tenant with an active tenant admin and a customer with an email; sessions removed afterwards."""
    with admin.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_name = 'impersonation_session' AND column_name = 'reason'"
        )
        if cur.fetchone() is None:
            pytest.skip("database is not migrated to 087 (impersonation_session.reason missing)")
        admin_id = str(uuid.uuid4())
        cur.execute(
            "INSERT INTO tenant_user (id, tenant_id, email, full_name, role) VALUES (%s, %s, %s, 'Ada Admin', 'tenant_admin')",
            (admin_id, world["tenant"], f"admin-{world['tenant'][:8]}@example.test"),
        )
        cur.execute(
            "INSERT INTO tenant_user_role (tenant_user_id, tenant_id, role, is_primary) VALUES (%s, %s, 'tenant_admin', TRUE)",
            (admin_id, world["tenant"]),
        )
        cur.execute(
            "UPDATE customer SET email = %s WHERE id = %s", (f"buyer-{world['tenant'][:8]}@example.test", world["customers"][0])
        )
    yield {"tenant": world["tenant"], "admin": admin_id}
    with admin.cursor() as cur:
        cur.execute("DELETE FROM impersonation_session WHERE target_tenant_id = %s", (world["tenant"],))
        cur.execute("UPDATE platform_audit_log SET target_tenant_id = NULL WHERE target_tenant_id = %s", (world["tenant"],))
        cur.execute("DELETE FROM tenant_user_role WHERE tenant_id = %s", (world["tenant"],))


def _platform() -> TenantContext:
    return TenantContext(tenant_id="PLATFORM", user_id=str(uuid.uuid4()), role=UserRole.PLATFORM_ADMIN, platform_role="support")


def test_a_session_is_accountable_and_ending_it_revokes_its_token(admin, tenant):
    from services.tenant_management import impersonation
    from shared import impersonation_sessions

    with patch.object(impersonation, "_get_signing_secret", return_value="s" * 32):
        started = impersonation.start_impersonation(
            str(uuid.uuid4()), tenant["tenant"], reason="Invoice missing", ticket_ref="ZD-41"
        )
    session_id = started["session_id"]
    live = [s for s in impersonation.list_sessions(active_only=True) if s["id"] == session_id]
    assert live and live[0]["reason"] == "Invoice missing" and live[0]["ticket_ref"] == "ZD-41"
    assert live[0]["tenant_slug"].startswith("money-")
    assert impersonation_sessions.is_live(session_id) is True

    impersonation.end_impersonation(session_id, str(uuid.uuid4()))
    assert impersonation_sessions.is_live(session_id) is False
    with admin.cursor() as cur:
        cur.execute(
            "SELECT reason, ticket_ref, ended_at IS NOT NULL, end_reason FROM impersonation_session WHERE id = %s", (session_id,)
        )
        assert cur.fetchone() == ("Invoice missing", "ZD-41", True, "manual")
    assert all(s["id"] != session_id for s in impersonation.list_sessions(active_only=True))

    from tests.unit.test_platform_admin_phase3c import real_check_impersonation_session

    with pytest.raises(AuthenticationRequiredError):
        real_check_impersonation_session(session_id)


def test_the_lookup_finds_the_tenant_and_nothing_else(tenant):
    from services.tenant_management import lookup

    with patch.object(lookup.rate_limit, "hit"):
        by_user = lookup.find(_platform(), f"ADMIN-{tenant['tenant'][:8]}@example.test")
        by_customer = lookup.find(_platform(), f"buyer-{tenant['tenant'][:8]}@example.test")
        nothing = lookup.find(_platform(), "NO-SUCH-REF-123")  # runs the shipment, invoice and release-note queries
    assert [(m["tenant_id"], m["record_types"]) for m in by_user["matches"]] == [(tenant["tenant"], ["user"])]
    assert by_customer["matches"][0]["record_types"] == ["customer"]
    assert set(by_customer["matches"][0]) == {"tenant_id", "company_name", "slug", "status", "record_types"}
    assert nothing == {"query_kind": "reference", "matches": []}


# ---------------------------------------------------------------------------
# Impersonation audit Phase 0 (2026-12-07): the real path, no signing or session check mocked (IM-01, IM-02, IM-07).
# A deployed runtime (CONTAINER_APP_NAME set) with the secret from the environment, as Terraform now provisions it.
# ---------------------------------------------------------------------------


def _request(claims: dict, method: str) -> dict:
    return {"requestContext": {"authorizer": {"claims": claims}, "http": {"method": method, "path": "/v1/packing-lists"}}}


@pytest.fixture
def deployed(monkeypatch):
    monkeypatch.setenv("CONTAINER_APP_NAME", "shipx-test-api")
    monkeypatch.delenv("IMPERSONATION_SECRET_ARN", raising=False)
    monkeypatch.delenv("IMPERSONATION_SECRET", raising=False)
    return monkeypatch


def _sessions(admin, tenant_id: str) -> int:
    with admin.cursor() as cur:
        cur.execute("SELECT count(*) FROM impersonation_session WHERE target_tenant_id = %s", (tenant_id,))
        return cur.fetchone()[0]


def test_a_real_session_signs_verifies_reads_refuses_a_write_and_ends(admin, tenant, deployed):
    from services.tenant_management import impersonation
    from shared.auth import get_tenant_context
    from shared.auth_verify import build_authorizer_claims
    from shared.exceptions import BusinessRuleViolationError

    deployed.setenv("IMPERSONATION_SECRET", "i" * 64)
    started = impersonation.start_impersonation(str(uuid.uuid4()), tenant["tenant"], reason="Round trip")
    with admin.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM platform_audit_log WHERE action = 'IMPERSONATION_START' AND details ->> 'session_id' = %s",
            (started["session_id"],),
        )
        assert cur.fetchone()[0] == 1

    claims = build_authorizer_claims(started["token"])
    assert claims is not None and claims["impersonated_by"]
    ctx = get_tenant_context(_request(claims, "GET"))
    assert (ctx.tenant_id, ctx.user_id, ctx.read_only, ctx.session_id) == (
        tenant["tenant"],
        tenant["admin"],
        True,
        started["session_id"],
    )
    with pytest.raises(BusinessRuleViolationError):
        get_tenant_context(_request(claims, "POST"))

    impersonation.end_impersonation(started["session_id"], str(uuid.uuid4()))
    assert build_authorizer_claims(started["token"]) is None


def test_a_start_without_a_secret_writes_nothing(admin, tenant, deployed):
    from services.tenant_management import impersonation
    from shared.signing_secrets import SigningSecretNotConfiguredError

    with pytest.raises(SigningSecretNotConfiguredError):
        impersonation.start_impersonation(str(uuid.uuid4()), tenant["tenant"], reason="No secret")
    assert _sessions(admin, tenant["tenant"]) == 0


def test_a_failed_start_audit_rolls_the_session_back(admin, tenant, deployed):
    from services.tenant_management import impersonation

    deployed.setenv("IMPERSONATION_SECRET", "i" * 64)
    with (
        patch("services.tenant_management.repository.insert_platform_audit", side_effect=RuntimeError("audit down")),
        pytest.raises(RuntimeError),
    ):
        impersonation.start_impersonation(str(uuid.uuid4()), tenant["tenant"], reason="Audit down")
    assert _sessions(admin, tenant["tenant"]) == 0


# ---------------------------------------------------------------------------
# Impersonation audit Phase 1 (2026-12-07)
# ---------------------------------------------------------------------------


@pytest.fixture
def starter(admin):
    """An active platform admin in the directory, removed afterwards."""
    user_id, subject = str(uuid.uuid4()), str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO platform_user (id, subject, email, name, role, status) VALUES (%s, %s, %s, 'Sam Support', 'support', 'active')",
            (user_id, subject, f"sam-{user_id[:8]}@shipx.test"),
        )
    yield {"id": user_id, "subject": subject}
    with admin.cursor() as cur:
        cur.execute(
            "UPDATE impersonation_session SET platform_user_id = NULL, ended_by = NULL WHERE platform_user_id = %s OR ended_by = %s",
            (user_id, user_id),
        )
        cur.execute("DELETE FROM platform_user WHERE id = %s", (user_id,))


def _start(tenant: dict, starter: dict) -> dict:
    from services.tenant_management import impersonation

    return impersonation.start_impersonation(
        starter["subject"], tenant["tenant"], reason="Phase 1", platform_user_id=starter["id"]
    )


def _end_audits(admin, session_id: str) -> int:
    with admin.cursor() as cur:
        cur.execute(
            "SELECT count(*) FROM platform_audit_log WHERE action = 'IMPERSONATION_END' AND details ->> 'session_id' = %s",
            (session_id,),
        )
        return cur.fetchone()[0]


def test_a_disabled_starter_s_session_stops_verifying(admin, tenant, deployed, starter):
    from services.tenant_management import impersonation
    from shared import impersonation_sessions

    deployed.setenv("IMPERSONATION_SECRET", "i" * 64)
    started = _start(tenant, starter)
    assert impersonation.get_active_session(started["session_id"]) is not None
    with admin.cursor() as cur:
        cur.execute("UPDATE platform_user SET status = 'disabled' WHERE id = %s", (starter["id"],))
    impersonation_sessions.evict(started["session_id"])
    assert impersonation.get_active_session(started["session_id"]) is None
    assert impersonation_sessions.is_live(started["session_id"]) is False


def test_disabling_the_starter_ends_and_audits_their_sessions(admin, tenant, deployed, starter):
    from services.tenant_management import impersonation

    deployed.setenv("IMPERSONATION_SECRET", "i" * 64)
    started = _start(tenant, starter)
    assert impersonation.end_all_sessions_by_admin(starter["id"], starter["subject"], actor_id=str(uuid.uuid4())) == 1
    with admin.cursor() as cur:
        cur.execute("SELECT end_reason FROM impersonation_session WHERE id = %s", (started["session_id"],))
        assert cur.fetchone() == ("admin_disabled",)
    assert _end_audits(admin, started["session_id"]) == 1


def test_suspending_the_tenant_audits_every_session_it_ends(admin, tenant, deployed, starter):
    from services.tenant_management import impersonation

    deployed.setenv("IMPERSONATION_SECRET", "i" * 64)
    first, second = _start(tenant, starter), _start(tenant, starter)
    assert impersonation.end_all_sessions_for_tenant(tenant["tenant"], end_reason="tenant_suspended") == 2
    assert _end_audits(admin, first["session_id"]) == _end_audits(admin, second["session_id"]) == 1
    assert impersonation.end_all_sessions_for_tenant(tenant["tenant"]) == 0  # nothing left to end


def test_a_session_s_audit_goes_to_the_platform_log(admin, tenant, deployed, starter):
    from shared.audit import log_audit
    from shared.logging_config import bind_support_session

    entity_id = str(uuid.uuid4())
    bind_support_session("sess-db", starter["subject"])
    try:
        log_audit(tenant["tenant"], "customer", entity_id, "UPDATE", tenant["admin"], "tenant_admin")
    finally:
        bind_support_session(None, None)
    with admin.cursor() as cur:
        cur.execute("SELECT count(*) FROM audit_log WHERE entity_id = %s", (entity_id,))
        assert cur.fetchone()[0] == 0
        cur.execute(
            "SELECT actor_id, details ->> 'session_id' FROM platform_audit_log "
            "WHERE action = 'SUPPORT_SESSION_ACTIVITY' AND details ->> 'entity_id' = %s",
            (entity_id,),
        )
        assert cur.fetchone() == (starter["subject"], "sess-db")


@pytest.fixture
def windows(admin):
    """The rate_limit_window table (migration 104), with this test's keys removed afterwards."""
    with admin.cursor() as cur:
        cur.execute("SELECT to_regclass('rate_limit_window')")
        if cur.fetchone()[0] is None:
            pytest.skip("database is not migrated to 104 (rate_limit_window missing)")
    prefix = f"test-{uuid.uuid4().hex[:8]}"
    yield prefix
    with admin.cursor() as cur:
        cur.execute("DELETE FROM rate_limit_window WHERE key LIKE %s", (f"{prefix}%",))


def test_the_postgres_window_counts_reads_resets_and_forgets(admin, windows):
    from shared.rate_limit import _PostgresWindows

    store, key = _PostgresWindows(), f"{windows}:login"
    assert store.window_state(key) == (0, 0)
    assert store.incr_window(key, 60)[0] == 1
    count, seconds_left = store.incr_window(key, 60)
    assert count == 2 and 1 <= seconds_left <= 60
    assert store.window_state(key)[0] == 2

    with admin.cursor() as cur:
        cur.execute("UPDATE rate_limit_window SET window_ends_at = NOW() - interval '1 second' WHERE key = %s", (key,))
    assert store.window_state(key) == (0, 0)
    assert store.incr_window(key, 60)[0] == 1  # an ended window starts again

    store.delete(key)
    assert store.window_state(key) == (0, 0)


def test_the_postgres_limiter_refuses_past_the_limit(windows, monkeypatch):
    from shared import rate_limit
    from shared.exceptions import RateLimitExceededError

    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("RATE_LIMIT_BACKEND", "postgres")
    monkeypatch.setenv("RATE_LIMIT_LOGIN_IP", "2/60")
    address = f"{windows}-10.0.0.1"
    rate_limit.hit(rate_limit.LOGIN_IP, address)
    rate_limit.hit(rate_limit.LOGIN_IP, address)
    with patch("shared.security_events.record"), pytest.raises(RateLimitExceededError):
        rate_limit.hit(rate_limit.LOGIN_IP, address)
    rate_limit.clear(rate_limit.LOGIN_IP, address)


def test_the_cleanup_purges_ended_windows(admin, windows):
    from services.scheduled.data_cleanup import _purge_rate_limit_windows

    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO rate_limit_window (key, count, window_ends_at) VALUES (%s, 3, NOW() - interval '1 minute'), "
            "(%s, 1, NOW() + interval '1 minute')",
            (f"{windows}:old", f"{windows}:live"),
        )
    assert _purge_rate_limit_windows()["rate_limit_windows_purged"] >= 1
    with admin.cursor() as cur:
        cur.execute("SELECT key FROM rate_limit_window WHERE key LIKE %s", (f"{windows}%",))
        assert [r[0] for r in cur.fetchall()] == [f"{windows}:live"]


# ---------------------------------------------------------------------------
# Impersonation audit Phase 2 (2026-12-07)
# ---------------------------------------------------------------------------


def test_each_session_request_is_recorded_and_listed(admin, tenant, deployed, starter):
    from shared import support_session

    deployed.setenv("IMPERSONATION_SECRET", "i" * 64)
    started = _start(tenant, starter)
    for path, status in (("/v1/customers", 200), (f"/v1/customers/{uuid.uuid4()}/export?q=ada", 422)):
        event = {
            "requestContext": {
                "http": {"method": "GET", "path": path},
                "authorizer": {"claims": {"impersonated_by": starter["subject"], "session_id": started["session_id"]}},
            }
        }
        support_session.record_access(event, {"statusCode": status})
    entries = support_session.list_access(started["session_id"])
    assert [(e["method"], e["route"], e["status"]) for e in entries] == [
        ("GET", "/v1/customers", 200),
        ("GET", "/v1/customers/{id}/export", 422),
    ]


def test_the_access_record_goes_with_its_session(admin, tenant, deployed, starter):
    from shared import support_session

    deployed.setenv("IMPERSONATION_SECRET", "i" * 64)
    started = _start(tenant, starter)
    event = {
        "requestContext": {
            "http": {"method": "GET", "path": "/v1/billing"},
            "authorizer": {"claims": {"impersonated_by": starter["subject"], "session_id": started["session_id"]}},
        }
    }
    support_session.record_access(event, {"statusCode": 200})
    with admin.cursor() as cur:
        cur.execute("DELETE FROM impersonation_session WHERE id = %s", (started["session_id"],))
        cur.execute("SELECT count(*) FROM support_session_access WHERE session_id = %s", (started["session_id"],))
        assert cur.fetchone()[0] == 0


def test_the_start_returns_the_banner_names(admin, tenant, deployed, starter):
    deployed.setenv("IMPERSONATION_SECRET", "i" * 64)
    started = _start(tenant, starter)
    assert started["started_by_name"] == "Sam Support"
    assert started["target_user_name"] == "Ada Admin"
    assert started["tenant_name"]
