"""Feature flags: is a feature on for a tenant? (platform audit Phase 4c, C-16, migration 092).

A flag (``feature_flag``) has a global default and optional per-plan values (``plan_values``: tier → on/off); a tenant
may have its own value (``feature_flag_tenant``). The most specific wins: the tenant's value, else its plan's, else the
default. Platform admins set all three on the Plans → Feature flags page and a tenant's Tenant 360.

Evaluation reads every flag for one tenant in a single query and keeps the answer for ``CACHE_SECONDS`` per process,
so a change reaches every request within that time. A failed read **fails closed**: every flag is off. A flag gates a
feature that is being released, so "off" is the safe answer, the same as a tenant without the feature.

**Not tier entitlements.** What a plan includes (``byo_paystack`` on Enterprise, ``receivables_ageing`` on Business, …)
is fixed packaging in ``shared/tier_limits`` (``require_tier_feature``, ``<FeatureGate>``), changed by a release. A flag
is a switch for a feature being rolled out, set without a release. Gate a feature by entitlement when it is part of
what a plan sells; by flag while it is being released; by both when a sold feature is released gradually.

Usage::

    from shared.feature_flags import is_enabled

    if is_enabled("bulk_release_notes", ctx.tenant_id):
        ...
"""

import logging
import re
import time
from typing import Any

logger = logging.getLogger(__name__)

FLAG_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]{2,59}$")
CACHE_SECONDS = 30

_EVALUATE_SQL = """
    SELECT f.key, f.default_enabled, f.plan_values -> t.subscription_tier AS plan_value, ft.enabled AS tenant_value
    FROM feature_flag f
    CROSS JOIN tenant t
    LEFT JOIN feature_flag_tenant ft ON ft.flag_key = f.key AND ft.tenant_id = t.id
    WHERE t.id = %s
"""

_cache: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}


def resolve(default_enabled: bool, plan_value: Any, tenant_value: bool | None) -> tuple[bool, str]:
    """A flag's value for one tenant and where it came from: ``tenant``, ``plan`` or ``default``."""
    if tenant_value is not None:
        return bool(tenant_value), "tenant"
    if isinstance(plan_value, bool):
        return plan_value, "plan"
    return bool(default_enabled), "default"


def evaluate(tenant_id: str, *, use_cache: bool = True) -> dict[str, dict[str, Any]]:
    """Every flag for ``tenant_id``: ``{key: {"enabled": bool, "source": "tenant" | "plan" | "default"}}``.

    Empty (every flag off) when the read fails or the tenant does not exist.
    """
    now = time.monotonic()
    cached = _cache.get(tenant_id) if use_cache else None
    if cached and cached[0] > now:
        return cached[1]
    try:
        from shared.db import execute_with_tenant
        from shared.tenant_context import PLATFORM_TENANT_ID

        rows = execute_with_tenant(PLATFORM_TENANT_ID, _EVALUATE_SQL, (tenant_id,))
    except Exception as exc:
        logger.warning("feature_flags: read failed for tenant %s, every flag off: %s", tenant_id, type(exc).__name__)
        return {}
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        enabled, source = resolve(row["default_enabled"], row["plan_value"], row["tenant_value"])
        result[str(row["key"])] = {"enabled": enabled, "source": source}
    _cache[tenant_id] = (now + CACHE_SECONDS, result)
    return result


def is_enabled(key: str, tenant_id: str) -> bool:
    """Whether flag ``key`` is on for ``tenant_id``; False for an unknown flag or when flags cannot be read."""
    return bool(evaluate(tenant_id).get(key, {}).get("enabled", False))


def enabled_keys(tenant_id: str) -> list[str]:
    """The keys of every flag that is on for ``tenant_id``, sorted (what the tenant app is sent)."""
    return sorted(key for key, value in evaluate(tenant_id).items() if value["enabled"])


def evict(tenant_id: str | None = None) -> None:
    """Forget cached answers (one tenant's, or all) after a change, in this process."""
    if tenant_id is None:
        _cache.clear()
    else:
        _cache.pop(tenant_id, None)
