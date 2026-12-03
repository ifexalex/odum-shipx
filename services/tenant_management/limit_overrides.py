"""The overrides register: per-tenant plan limit overrides with a reason and an expiry (platform audit Phase 4c, C-15).

An override raises (or lowers) one of a tenant's plan limits (``users``, ``containers_per_month``, ``storage_gb``,
``warehouses``, ``messages_per_month``) above
what its plan version gives, for a stated reason, until a stated date. Each one is a row of ``tenant_limit_override``:

    active ──expires──► lapsed       (the 15-minute platform_approvals job; audited QUOTA_OVERRIDE_LAPSED)
       │──removed by an admin──► removed     (QUOTA_OVERRIDE_CLEARED)
       └──a new one for the same limit──► replaced   (the new one is QUOTA_OVERRIDE_SET)

An override stops counting the moment it expires (``shared/tier_limits`` reads only unexpired rows); the job only
records that it lapsed. Before migration 092 overrides were a platform setting per tenant with no reason or expiry,
and they lasted for ever.

Writes need ``plans``; reads ``read``.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from shared.db import execute_with_tenant, execute_write_with_tenant, execute_write_with_tenant_many, tenant_transaction
from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError, ValidationError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext

logger = logging.getLogger(__name__)

#: An override must end between an hour and a year from when it is set.
MIN_DURATION = timedelta(hours=1)
MAX_DAYS = 365
#: The register's "expiring soon" window.
EXPIRING_DAYS = 14
_LIMIT = 500

DIMENSION_LABELS: dict[str, str] = {
    "users": "Staff seats",
    "containers_per_month": "Containers a month",
    "storage_gb": "Storage (GB)",
    "warehouses": "Warehouses",
    "messages_per_month": "Messages a month",
}

_SELECT_SQL = """
    SELECT o.id, o.tenant_id, o.dimension, o.value, o.reason, o.expires_at, o.status, o.created_at, o.ended_at,
           o.end_reason, creator.name AS created_by_name, ender.name AS ended_by_name, t.company_name, t.slug
    FROM tenant_limit_override o
    JOIN tenant t ON t.id = o.tenant_id
    LEFT JOIN platform_user creator ON creator.id = o.created_by
    LEFT JOIN platform_user ender ON ender.id = o.ended_by
"""


def _number(dimension: str, value: Any) -> int | float:
    return float(value) if dimension == "storage_gb" else int(value)


def _public(row: dict[str, Any], now: datetime) -> dict[str, Any]:
    in_force = row["status"] == "active" and row["expires_at"] > now
    return {
        "id": str(row["id"]),
        "tenant_id": str(row["tenant_id"]),
        "company_name": row["company_name"],
        "slug": row["slug"],
        "dimension": row["dimension"],
        "dimension_label": DIMENSION_LABELS.get(row["dimension"], row["dimension"]),
        "value": _number(row["dimension"], row["value"]),
        "reason": row["reason"],
        "expires_at": row["expires_at"],
        # An active row whose time has passed is not counted; the job will mark it lapsed.
        "status": row["status"] if row["status"] != "active" or in_force else "lapsed",
        "created_at": row["created_at"],
        "created_by_name": row.get("created_by_name"),
        "ended_at": row.get("ended_at"),
        "ended_by_name": row.get("ended_by_name"),
        "end_reason": row.get("end_reason"),
    }


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def list_for_tenant(tenant_id: str) -> dict[str, Any]:
    """The tenant's overrides, in force first then the newest history, with its effective limits."""
    from shared.tier_limits import get_effective_limits

    from .tenants import get_tenant

    tenant = get_tenant(tenant_id)
    now = datetime.now(UTC)
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        f"{_SELECT_SQL} WHERE o.tenant_id = %(tenant_id)s ORDER BY (o.status = 'active') DESC, o.created_at DESC LIMIT 50",
        {"tenant_id": tenant_id},
    )
    overrides = [_public(r, now) for r in rows]
    return {
        "tenant_id": tenant_id,
        "overrides": overrides,
        "effective_limits": get_effective_limits(str(tenant.get("subscription_tier") or "starter"), tenant_id),
    }


def register(*, expiring_days: int | None = None) -> dict[str, Any]:
    """Every override in force across tenants, soonest to expire first (``expiring_days`` narrows to those ending
    within that many days), and how many expire within ``EXPIRING_DAYS``."""
    now = datetime.now(UTC)
    where = "o.status = 'active' AND o.expires_at > %(now)s"
    params: dict[str, Any] = {"now": now, "limit": _LIMIT}
    if expiring_days is not None:
        where += " AND o.expires_at <= %(until)s"
        params["until"] = now + timedelta(days=expiring_days)
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID, f"{_SELECT_SQL} WHERE {where} ORDER BY o.expires_at, t.company_name LIMIT %(limit)s", params
    )
    overrides = [_public(r, now) for r in rows]
    soon = now + timedelta(days=EXPIRING_DAYS)
    return {
        "overrides": overrides,
        "expiring_soon": sum(1 for o in overrides if o["expires_at"] <= soon),
        "expiring_days": EXPIRING_DAYS,
    }


# ---------------------------------------------------------------------------
# Add and remove
# ---------------------------------------------------------------------------


def add(
    ctx: TenantContext, tenant_id: str, body: Any, *, ip_address: str | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """Set an override of one limit (``body`` is an ``AddLimitOverrideRequest``); one already in force for that limit
    is replaced.

    Raises:
        ValidationError: The expiry is less than an hour or more than a year away.
        BusinessRuleViolationError: The tenant is offboarded.
    """
    from .tenants import get_tenant

    moment = now or datetime.now(UTC)
    tenant = get_tenant(tenant_id)
    if tenant["status"] == "offboarded":
        raise BusinessRuleViolationError("The tenant is offboarded", rule_id="TENANT_OFFBOARDED")
    if body.expires_at < moment + MIN_DURATION or body.expires_at > moment + timedelta(days=MAX_DAYS):
        raise ValidationError(
            f"An override must end between an hour and {MAX_DAYS} days from now",
            field_errors={"expires_at": f"Within {MAX_DAYS} days"},
        )
    with tenant_transaction(PLATFORM_TENANT_ID):
        replaced = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            """
            UPDATE tenant_limit_override
            SET status = 'replaced', ended_at = %(now)s, ended_by = %(by)s, end_reason = 'Replaced by a new override'
            WHERE tenant_id = %(tenant_id)s AND dimension = %(dimension)s AND status = 'active'
            RETURNING value, expires_at, reason
            """,
            {"tenant_id": tenant_id, "dimension": body.dimension, "now": moment, "by": ctx.platform_user_id},
        )
        row = execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            """
            INSERT INTO tenant_limit_override (tenant_id, dimension, value, reason, expires_at, created_by)
            VALUES (%(tenant_id)s, %(dimension)s, %(value)s, %(reason)s, %(expires_at)s, %(by)s)
            RETURNING id
            """,
            {
                "tenant_id": tenant_id,
                "dimension": body.dimension,
                "value": body.value,
                "reason": body.reason,
                "expires_at": body.expires_at,
                "by": ctx.platform_user_id,
            },
        )
    if row is None:
        raise RuntimeError("tenant_limit_override insert returned no row")
    before = (
        {"dimension": body.dimension, "value": _number(body.dimension, replaced["value"]), "expires_at": replaced["expires_at"]}
        if replaced
        else None
    )
    _audit(
        PlatformAuditAction.QUOTA_OVERRIDE_SET,
        ctx.user_id,
        tenant_id,
        ip_address,
        details={"override_id": str(row["id"]), "dimension": body.dimension, "reason": body.reason},
        before=before,
        after={"dimension": body.dimension, "value": body.value, "expires_at": body.expires_at},
    )
    return list_for_tenant(tenant_id)


def remove(ctx: TenantContext, tenant_id: str, override_id: str, reason: str, *, ip_address: str | None = None) -> dict[str, Any]:
    """End an override in force now; the tenant is back on its plan's limit for that dimension.

    Raises:
        ResourceNotFoundError: No such override in force for this tenant.
    """
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_limit_override
        SET status = 'removed', ended_at = NOW(), ended_by = %(by)s, end_reason = %(reason)s
        WHERE id = %(id)s AND tenant_id = %(tenant_id)s AND status = 'active'
        RETURNING dimension, value, expires_at
        """,
        {"id": override_id, "tenant_id": tenant_id, "by": ctx.platform_user_id, "reason": reason},
    )
    if row is None:
        raise ResourceNotFoundError("override", override_id)
    _audit(
        PlatformAuditAction.QUOTA_OVERRIDE_CLEARED,
        ctx.user_id,
        tenant_id,
        ip_address,
        details={"override_id": override_id, "dimension": row["dimension"], "reason": reason},
        before={"dimension": row["dimension"], "value": _number(row["dimension"], row["value"]), "expires_at": row["expires_at"]},
        after=None,
    )
    return list_for_tenant(tenant_id)


# ---------------------------------------------------------------------------
# The timer: record lapses
# ---------------------------------------------------------------------------


def lapse_due(now: datetime | None = None) -> dict[str, int]:
    """Mark every override past its expiry as lapsed and audit each one (every 15 minutes, ``platform_approvals``).

    Returns:
        ``{"overrides_lapsed"}``.
    """
    moment = now or datetime.now(UTC)
    rows = execute_write_with_tenant_many(
        PLATFORM_TENANT_ID,
        """
        UPDATE tenant_limit_override
        SET status = 'lapsed', ended_at = %(now)s, end_reason = 'Expired'
        WHERE status = 'active' AND expires_at <= %(now)s
        RETURNING id, tenant_id, dimension, value, expires_at, reason
        """,
        {"now": moment},
    )
    for row in rows:
        _audit(
            PlatformAuditAction.QUOTA_OVERRIDE_LAPSED,
            None,
            str(row["tenant_id"]),
            None,
            details={"override_id": str(row["id"]), "dimension": row["dimension"], "reason": row["reason"]},
            before={
                "dimension": row["dimension"],
                "value": _number(row["dimension"], row["value"]),
                "expires_at": row["expires_at"],
            },
            after=None,
        )
    return {"overrides_lapsed": len(rows)}


def _audit(
    action: PlatformAuditAction,
    actor_id: str | None,
    tenant_id: str,
    ip_address: str | None,
    *,
    details: dict[str, Any],
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> None:
    try:
        insert_platform_audit(
            action=action,
            actor_id=actor_id,
            target_tenant_id=tenant_id,
            details=details,
            ip_address=ip_address,
            before_state={"override": before} if before else None,
            after_state={"override": after} if after else None,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for %s: %s", action, type(exc).__name__)
