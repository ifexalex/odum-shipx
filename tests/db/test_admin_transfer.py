"""Tenant admin transfer against a real database (platform audit Phase 2c, C-24).

A platform admin has no ``tenant_user`` row, so the tenant-side writes must carry no actor id: ``audit_log.actor_id``
and ``tenant_user_role.assigned_by`` both reference ``tenant_user``. These check that the transfer's role change,
deactivation and both audit trails are accepted by the real schema, as the application role.
"""

import uuid
from unittest.mock import MagicMock, patch

import pytest

pytestmark = pytest.mark.db


@pytest.fixture
def people(admin, world):
    """``world``'s staff member, plus a sole tenant admin; their role rows and platform rows removed afterwards."""
    tenant = world["tenant"]
    admin_id = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant_user (id, tenant_id, email, full_name, role) VALUES (%s, %s, %s, 'Ada Admin', 'tenant_admin')",
            (admin_id, tenant, f"admin-{tenant[:8]}@example.test"),
        )
        cur.execute(
            "INSERT INTO tenant_user_role (tenant_user_id, tenant_id, role, is_primary) VALUES (%s, %s, 'tenant_admin', TRUE), "
            "(%s, %s, 'nigeria_office_staff', TRUE)",
            (admin_id, tenant, world["user"], tenant),
        )
    yield {"tenant": tenant, "admin": admin_id, "staff": world["user"]}
    with admin.cursor() as cur:
        cur.execute("UPDATE platform_audit_log SET target_tenant_id = NULL WHERE target_tenant_id = %s", (tenant,))
        cur.execute("DELETE FROM tenant_user_role WHERE tenant_id = %s", (tenant,))


def test_a_transfer_grants_then_deactivates_and_records_both_sides(admin, people):
    from services.tenant_management import admin_recovery

    with (
        patch("services.tenant_management.users.get_identity_provider", return_value=MagicMock()),
        patch("services.tenant_management.users.evict_identity_cache"),
    ):
        result = admin_recovery.execute_admin_transfer(
            {
                "tenant_id": people["tenant"],
                "to_user_id": people["staff"],
                "from_user_id": people["admin"],
                "deactivate_previous": True,
                "reason": "Ada left",
            },
            str(uuid.uuid4()),
            "1.1.1.1",
        )

    assert result["new_admin"]["roles"][0] == "tenant_admin"
    assert result["previous_admin"]["status"] == "deactivated"
    with admin.cursor() as cur:
        cur.execute(
            "SELECT role, (SELECT array_agg(role ORDER BY is_primary DESC, role) FROM tenant_user_role r "
            "WHERE r.tenant_user_id = tu.id) FROM tenant_user tu WHERE id = %s",
            (people["staff"],),
        )
        assert cur.fetchone() == ("tenant_admin", ["tenant_admin", "nigeria_office_staff"])
        cur.execute("SELECT status FROM tenant_user WHERE id = %s", (people["admin"],))
        assert cur.fetchone()[0] == "deactivated"
        # The tenant sees what support did: no actor id, the role says who.
        cur.execute(
            "SELECT action, actor_id FROM audit_log WHERE tenant_id = %s AND actor_role = 'platform_admin' ORDER BY action",
            (people["tenant"],),
        )
        assert cur.fetchall() == [("STATUS_CHANGE", None), ("UPDATE", None)]
        cur.execute(
            "SELECT details->>'previous_admin' FROM platform_audit_log WHERE target_tenant_id = %s "
            "AND action = 'TENANT_ADMIN_TRANSFERRED'",
            (people["tenant"],),
        )
        assert cur.fetchone()[0] == "deactivated"


def test_the_sole_admin_cannot_lose_the_role_without_a_replacement(people):
    """The tenant-side guard still holds under a platform actor: removing the last admin is refused."""
    from services.tenant_management import users
    from shared.exceptions import BusinessRuleViolationError

    with (
        patch("services.tenant_management.users.get_identity_provider", return_value=MagicMock()),
        pytest.raises(BusinessRuleViolationError),
    ):
        users.deactivate_user(people["tenant"], people["admin"], actor_id=None, actor_role="platform_admin")
