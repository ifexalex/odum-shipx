"""A tenant's active admins: the people to tell when something about their account needs them.

One query for every caller that emails a tenant's admins (webhook failure alerts, scheduled report digests, platform
suspension notices). A user is an admin when ``tenant_admin`` is their primary role or one of their extra roles
(``tenant_user_role``, migration 039). Before 2026-11-29 two copies of this query joined that table on ``user_id``, a column
that does not exist, so both failed at run time and their callers swallowed the error: no admin was emailed.
"""

from typing import Any

from shared.db import execute_with_tenant

_ACTIVE_ADMINS_SQL = """
    SELECT DISTINCT tu.id, tu.email, tu.full_name
    FROM tenant_user tu
    LEFT JOIN tenant_user_role tur ON tur.tenant_user_id = tu.id AND tur.tenant_id = tu.tenant_id
    WHERE tu.tenant_id = %s
      AND tu.status = 'active'
      AND tu.email IS NOT NULL
      AND (tu.role = 'tenant_admin' OR tur.role = 'tenant_admin')
"""


def active_tenant_admins(tenant_id: str, *, scope: str | None = None) -> list[dict[str, Any]]:
    """Every active admin of ``tenant_id`` with an email address: ``id``, ``email``, ``full_name``.

    Args:
        tenant_id: The tenant whose admins to list.
        scope: The RLS scope to read under; the tenant itself by default, ``PLATFORM`` for a platform caller.
    """
    return execute_with_tenant(scope or tenant_id, _ACTIVE_ADMINS_SQL, (tenant_id,))
