"""Subscription tier limits — single source of truth.

Imported by services/metering and services/tenant_management so both use
identical limits without duplicating the constant or coupling service modules.

Resolution order for a tenant's effective limits (since platform audit Phase 4a, migration 088):
  1. The limits of the plan version the tenant is subscribed to (``tenant_subscription`` → ``plan_version``):
     a tenant keeps its version, and its limits, until it is moved.
  2. Failing that, the tier's active plan version.
  3. Failing that, the static TIER_LIMITS default for the tier (below).
  4. The tenant's active, unexpired limit overrides (``tenant_limit_override``, platform audit Phase 4c, migration 090):
     one row per dimension, each with a reason and an expiry. An expired override stops counting at once, before the
     15-minute job marks it lapsed. (Until 090 this was the platform setting 'quota_override:{tenant_id}'.)

The ``plan_limits`` platform setting (platform-wide per-plan overrides before Phase 4a) was folded into each tier's
version 1 by migration 088 and is no longer read.

Overrides are partial — only the dimensions present are replaced.

Reads fail-open to the static defaults: quota enforcement is a soft
commercial limit, not a security boundary, so an infra failure must not
block tenant operations (unlike auth checks, which fail closed).
"""

import logging
from typing import Any

logger = logging.getLogger(__name__)

TIER_LIMITS: dict[str, dict[str, Any]] = {
    "starter": {"users": 10, "containers_per_month": 5, "storage_gb": 5.0},
    "business": {"users": 50, "containers_per_month": 25, "storage_gb": 25.0},
    "enterprise": {"users": 999999, "containers_per_month": 999999, "storage_gb": 999999.0},
}

DEFAULT_TIER = "starter"

# Dimensions a plan/tenant override may set — anything else is dropped.
LIMIT_DIMENSIONS = frozenset({"users", "containers_per_month", "storage_gb"})

PLAN_LIMITS_SETTING_KEY = "plan_limits"  # read by nothing since Phase 4a; kept for migration history

# Overrides in force: active and not yet expired (an expired one stops counting before the job marks it lapsed).
_OVERRIDES_SQL = """
    SELECT tenant_id, dimension, value FROM tenant_limit_override
    WHERE status = 'active' AND expires_at > NOW() AND tenant_id = ANY(%s::uuid[])
"""


def _overrides(tenant_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Each tenant's overrides in force, ``{tenant_id: {dimension: value}}``; empty for a tenant with none."""
    if not tenant_ids:
        return {}
    result: dict[str, dict[str, Any]] = {}
    for row in _query(_OVERRIDES_SQL, (tenant_ids,)) or []:
        dimension = str(row["dimension"])
        # NUMERIC arrives as Decimal: seats and containers are whole numbers, storage may be fractional GB.
        number: int | float = float(row["value"]) if dimension == "storage_gb" else int(row["value"])
        result.setdefault(str(row["tenant_id"]), {})[dimension] = number
    return result


def _sanitize(override: Any) -> dict[str, Any]:
    if not isinstance(override, dict):
        return {}
    return {k: v for k, v in override.items() if k in LIMIT_DIMENSIONS and isinstance(v, int | float)}


def _query(sql: str, params: Any) -> list[dict[str, Any]] | None:
    """Run a platform-scope read; None on any failure (callers fall back to the static defaults)."""
    try:
        from shared.db import execute_with_tenant
        from shared.tenant_context import PLATFORM_TENANT_ID

        return execute_with_tenant(PLATFORM_TENANT_ID, sql, params)
    except Exception as exc:
        logger.warning("tier_limits: plan limits read failed: %s", type(exc).__name__)
        return None


def _active_version_limits() -> dict[str, dict[str, Any]]:
    """Each tier's active plan version limits (sanitised), over the static defaults; static only if the read fails."""
    result = {tier: dict(defaults) for tier, defaults in TIER_LIMITS.items()}
    rows = _query("SELECT tier, limits FROM plan_version WHERE status = 'active'", ())
    for row in rows or []:
        tier = str(row["tier"])
        if tier in result:
            result[tier].update(_sanitize(row["limits"]))
    return result


def _subscribed_limits(tenant_ids: list[str]) -> dict[str, dict[str, Any]]:
    """The limits of the plan version each tenant is subscribed to, for those that have a subscription."""
    if not tenant_ids:
        return {}
    rows = _query(
        """
        SELECT ts.tenant_id, pv.tier, pv.limits
        FROM tenant_subscription ts JOIN plan_version pv ON pv.id = ts.plan_version_id
        WHERE ts.tenant_id = ANY(%s::uuid[])
        """,
        (tenant_ids,),
    )
    result: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        limits = dict(TIER_LIMITS.get(str(row["tier"]), TIER_LIMITS[DEFAULT_TIER]))
        limits.update(_sanitize(row["limits"]))
        result[str(row["tenant_id"])] = limits
    return result


def get_effective_limits(tier: str, tenant_id: str | None = None) -> dict[str, Any]:
    """The tenant's plan version limits (or the tier's active version, or the static default) ⊕ its quota override."""
    subscribed = _subscribed_limits([tenant_id]) if tenant_id else {}
    if tenant_id and tenant_id in subscribed:
        limits = subscribed[tenant_id]
    else:
        active = _active_version_limits()
        limits = dict(active.get(tier, active[DEFAULT_TIER]))
    if tenant_id:
        limits.update(_sanitize(_overrides([tenant_id]).get(tenant_id)))
    return limits


def get_all_plan_limits() -> dict[str, dict[str, Any]]:
    """Each tier's active plan version limits (no per-tenant overrides)."""
    return _active_version_limits()


def effective_limits_for(tenants: list[tuple[str, str]]) -> dict[str, dict[str, Any]]:
    """Effective limits for many tenants at once, keyed by tenant id: three reads, not several per tenant.

    Args:
        tenants: ``(tenant_id, tier)`` pairs.
    """
    active = _active_version_limits()
    ids = [tenant_id for tenant_id, _ in tenants]
    subscribed = _subscribed_limits(ids)
    tenant_overrides = _overrides(ids)

    result: dict[str, dict[str, Any]] = {}
    for tenant_id, tier in tenants:
        limits = dict(subscribed.get(tenant_id) or active.get(tier, active[DEFAULT_TIER]))
        limits.update(_sanitize(tenant_overrides.get(tenant_id)))
        result[tenant_id] = limits
    return result
