"""Feature flags, as platform admins manage them (platform audit Phase 4c, C-16).

A flag is created with a key, a description and a global default, then set on or off per plan and per tenant. A
tenant's own value wins over its plan's, which wins over the default (``shared/feature_flags`` evaluates them). Every
change is audited with before and after. Deleting a flag removes its tenant values too; do it once no code reads it.

Writes need ``plans``; reads ``read``.
"""

import json
import logging
from typing import Any

import psycopg2.errors

from shared import feature_flags
from shared.db import execute_with_tenant, execute_write_with_tenant
from shared.exceptions import DuplicateResourceError, ResourceNotFoundError
from shared.platform_audit import PlatformAuditAction, insert_platform_audit
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext

logger = logging.getLogger(__name__)

_FLAGS_SQL = """
    SELECT f.key, f.description, f.default_enabled, f.plan_values, f.created_at, f.updated_at,
           creator.name AS created_by_name, updater.name AS updated_by_name,
           (SELECT COUNT(*) FILTER (WHERE ft.enabled) FROM feature_flag_tenant ft WHERE ft.flag_key = f.key) AS tenants_on,
           (SELECT COUNT(*) FILTER (WHERE NOT ft.enabled) FROM feature_flag_tenant ft WHERE ft.flag_key = f.key)
               AS tenants_off
    FROM feature_flag f
    LEFT JOIN platform_user creator ON creator.id = f.created_by
    LEFT JOIN platform_user updater ON updater.id = f.updated_by
"""


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": row["key"],
        "description": row["description"],
        "default_enabled": bool(row["default_enabled"]),
        "plan_values": dict(row["plan_values"] or {}),
        "tenants_on": int(row.get("tenants_on") or 0),
        "tenants_off": int(row.get("tenants_off") or 0),
        "created_at": row["created_at"],
        "created_by_name": row.get("created_by_name"),
        "updated_at": row["updated_at"],
        "updated_by_name": row.get("updated_by_name"),
    }


def _state(flag: dict[str, Any]) -> dict[str, Any]:
    return {"default_enabled": flag["default_enabled"], "plan_values": flag["plan_values"], "description": flag["description"]}


def list_flags() -> list[dict[str, Any]]:
    """Every flag, by key, with how many tenants have it set on or off themselves."""
    return [_public(r) for r in execute_with_tenant(PLATFORM_TENANT_ID, f"{_FLAGS_SQL} ORDER BY f.key")]


def get_flag(key: str) -> dict[str, Any]:
    """One flag.

    Raises:
        ResourceNotFoundError: No such flag.
    """
    rows = execute_with_tenant(PLATFORM_TENANT_ID, f"{_FLAGS_SQL} WHERE f.key = %(key)s", {"key": key})
    if not rows:
        raise ResourceNotFoundError("feature flag", key)
    return _public(rows[0])


def create_flag(ctx: TenantContext, body: Any, *, ip_address: str | None = None) -> dict[str, Any]:
    """Create a flag (``body`` is a ``CreateFeatureFlagRequest``).

    Raises:
        DuplicateResourceError: A flag with that key exists.
    """
    try:
        execute_write_with_tenant(
            PLATFORM_TENANT_ID,
            """
            INSERT INTO feature_flag (key, description, default_enabled, plan_values, created_by, updated_by)
            VALUES (%(key)s, %(description)s, %(default_enabled)s, %(plan_values)s::jsonb, %(by)s, %(by)s)
            RETURNING key
            """,
            {
                "key": body.key,
                "description": body.description,
                "default_enabled": body.default_enabled,
                "plan_values": json.dumps(body.plan_values),
                "by": ctx.platform_user_id,
            },
        )
    except psycopg2.errors.UniqueViolation as exc:  # ty: ignore[missing-attribute]
        raise DuplicateResourceError("feature flag", body.key) from exc
    flag = get_flag(body.key)
    _changed(PlatformAuditAction.FEATURE_FLAG_CREATED, ctx, ip_address, flag["key"], None, _state(flag))
    return flag


def update_flag(ctx: TenantContext, key: str, body: Any, *, ip_address: str | None = None) -> dict[str, Any]:
    """Change a flag's description, default or plan values (``body`` is an ``UpdateFeatureFlagRequest``; only what
    was sent changes; ``plan_values`` replaces the whole map).

    Raises:
        ResourceNotFoundError: No such flag.
    """
    before = get_flag(key)
    changes = body.model_dump(exclude_unset=True)
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        UPDATE feature_flag
        SET description = COALESCE(%(description)s, description),
            default_enabled = COALESCE(%(default_enabled)s, default_enabled),
            plan_values = COALESCE(%(plan_values)s::jsonb, plan_values),
            updated_by = %(by)s, updated_at = NOW()
        WHERE key = %(key)s
        RETURNING key
        """,
        {
            "key": key,
            "description": changes.get("description"),
            "default_enabled": changes.get("default_enabled"),
            "plan_values": json.dumps(changes["plan_values"]) if "plan_values" in changes else None,
            "by": ctx.platform_user_id,
        },
    )
    if row is None:
        raise ResourceNotFoundError("feature flag", key)
    after = get_flag(key)
    feature_flags.evict()
    _changed(PlatformAuditAction.FEATURE_FLAG_UPDATED, ctx, ip_address, key, _state(before), _state(after))
    return after


def delete_flag(ctx: TenantContext, key: str, *, ip_address: str | None = None) -> None:
    """Delete a flag and every tenant's value for it.

    Raises:
        ResourceNotFoundError: No such flag.
    """
    before = get_flag(key)
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID, "DELETE FROM feature_flag WHERE key = %(key)s RETURNING key", {"key": key}
    )
    if row is None:
        raise ResourceNotFoundError("feature flag", key)
    feature_flags.evict()
    _changed(
        PlatformAuditAction.FEATURE_FLAG_DELETED,
        ctx,
        ip_address,
        key,
        {**_state(before), "tenants_on": before["tenants_on"], "tenants_off": before["tenants_off"]},
        None,
    )


# ---------------------------------------------------------------------------
# A tenant's flags
# ---------------------------------------------------------------------------


def tenant_flags(tenant_id: str) -> list[dict[str, Any]]:
    """Every flag for one tenant: its value there and where it comes from, and the tenant's own value and reason."""
    from .tenants import get_tenant

    get_tenant(tenant_id)
    rows = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT f.key, f.description, f.default_enabled, f.plan_values -> t.subscription_tier AS plan_value,
               ft.enabled AS tenant_value, ft.reason, ft.set_at, setter.name AS set_by_name
        FROM feature_flag f
        CROSS JOIN tenant t
        LEFT JOIN feature_flag_tenant ft ON ft.flag_key = f.key AND ft.tenant_id = t.id
        LEFT JOIN platform_user setter ON setter.id = ft.set_by
        WHERE t.id = %(tenant_id)s
        ORDER BY f.key
        """,
        {"tenant_id": tenant_id},
    )
    result = []
    for row in rows:
        enabled, source = feature_flags.resolve(row["default_enabled"], row["plan_value"], row["tenant_value"])
        result.append(
            {
                "key": row["key"],
                "description": row["description"],
                "enabled": enabled,
                "source": source,
                "tenant_value": row["tenant_value"],
                "reason": row.get("reason"),
                "set_at": row.get("set_at"),
                "set_by_name": row.get("set_by_name"),
            }
        )
    return result


def set_tenant_flag(
    ctx: TenantContext, tenant_id: str, key: str, enabled: bool, reason: str, *, ip_address: str | None = None
) -> list[dict[str, Any]]:
    """Turn a flag on or off for one tenant, whatever its plan and the default say.

    Raises:
        ResourceNotFoundError: No such flag or tenant.
    """
    from .tenants import get_tenant

    get_tenant(tenant_id)
    get_flag(key)
    before = execute_with_tenant(
        PLATFORM_TENANT_ID,
        "SELECT enabled FROM feature_flag_tenant WHERE flag_key = %(key)s AND tenant_id = %(tenant_id)s",
        {"key": key, "tenant_id": tenant_id},
    )
    execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        """
        INSERT INTO feature_flag_tenant (flag_key, tenant_id, enabled, reason, set_by)
        VALUES (%(key)s, %(tenant_id)s, %(enabled)s, %(reason)s, %(by)s)
        ON CONFLICT (flag_key, tenant_id) DO UPDATE
            SET enabled = EXCLUDED.enabled, reason = EXCLUDED.reason, set_by = EXCLUDED.set_by, set_at = NOW()
        RETURNING flag_key
        """,
        {"key": key, "tenant_id": tenant_id, "enabled": enabled, "reason": reason, "by": ctx.platform_user_id},
    )
    feature_flags.evict(tenant_id)
    _audit(
        PlatformAuditAction.FEATURE_FLAG_TENANT_SET,
        ctx.user_id,
        tenant_id,
        ip_address,
        {"flag": key, "reason": reason},
        {"enabled": before[0]["enabled"]} if before else None,
        {"enabled": enabled},
    )
    return tenant_flags(tenant_id)


def clear_tenant_flag(ctx: TenantContext, tenant_id: str, key: str, *, ip_address: str | None = None) -> list[dict[str, Any]]:
    """Drop a tenant's own value for a flag: it follows its plan and the default again.

    Raises:
        ResourceNotFoundError: The tenant has no value of its own for that flag.
    """
    row = execute_write_with_tenant(
        PLATFORM_TENANT_ID,
        "DELETE FROM feature_flag_tenant WHERE flag_key = %(key)s AND tenant_id = %(tenant_id)s RETURNING enabled",
        {"key": key, "tenant_id": tenant_id},
    )
    if row is None:
        raise ResourceNotFoundError("tenant feature flag", key)
    feature_flags.evict(tenant_id)
    _audit(
        PlatformAuditAction.FEATURE_FLAG_TENANT_CLEARED,
        ctx.user_id,
        tenant_id,
        ip_address,
        {"flag": key},
        {"enabled": row["enabled"]},
        None,
    )
    return tenant_flags(tenant_id)


def _changed(
    action: PlatformAuditAction,
    ctx: TenantContext,
    ip_address: str | None,
    key: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
) -> None:
    _audit(action, ctx.user_id, None, ip_address, {"flag": key}, before, after)


def _audit(
    action: PlatformAuditAction,
    actor_id: str | None,
    tenant_id: str | None,
    ip_address: str | None,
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
            before_state=before,
            after_state=after,
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed for %s: %s", action, type(exc).__name__)
