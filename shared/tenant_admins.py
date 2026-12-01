"""A tenant's active admins: the people to tell when something about their account needs them.

One query for every caller that emails a tenant's admins (webhook failure alerts, scheduled report digests, platform
suspension notices). A user is an admin when ``tenant_admin`` is their primary role or one of their extra roles
(``tenant_user_role``, migration 039). Before 2026-11-29 two copies of this query joined that table on ``user_id``, a column
that does not exist, so both failed at run time and their callers swallowed the error: no admin was emailed.
"""

import logging
from typing import Any

from shared.db import execute_with_tenant
from shared.platform_mail import send_platform_email

logger = logging.getLogger(__name__)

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


def email_tenant_admins(
    tenant: dict[str, Any], subject: str, body: str, *, scope: str, include_primary_contact: bool = False
) -> int:
    """Email a platform notice to every active admin of ``tenant``; never raises. Returns how many were sent.

    Args:
        tenant: The tenant row (``id``, ``primary_contact_email``).
        subject: The subject line.
        body: The message; each admin's copy opens with their name and closes with "ShipX".
        scope: The RLS scope to read the admins under (``PLATFORM`` for a platform caller).
        include_primary_contact: Also email the tenant's primary contact when no admin has that address. Off when the
            primary contact gets its own notice (the suspension template).
    """
    try:
        admins = active_tenant_admins(str(tenant["id"]), scope=scope)
    except Exception as exc:
        logger.warning("Could not list admins of tenant %s: %s", tenant.get("id"), type(exc).__name__)
        return 0
    recipients: dict[str, str] = {}
    for admin in admins:
        email = (admin.get("email") or "").strip()
        if email:
            recipients.setdefault(email.lower(), admin.get("full_name") or "there")
    primary = (tenant.get("primary_contact_email") or "").strip().lower()
    if primary:
        if include_primary_contact:
            recipients.setdefault(primary, "there")
        else:
            recipients.pop(primary, None)
    sent = 0
    for email, name in recipients.items():
        if send_platform_email(email, subject, f"Hello {name},\n\n{body}\n\nShipX"):
            sent += 1
    return sent
