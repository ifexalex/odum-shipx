"""Accountable impersonation and the platform lookup against a real database (platform audit Phase 3c, migration 087).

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
