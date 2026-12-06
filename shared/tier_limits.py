"""Subscription tier limits, plan prices, and feature entitlements — single source of truth.

Imported by services/metering and services/tenant_management so both use
identical limits, pricing, and feature gates without duplicating constants or
coupling service modules.

Resolution order for a tenant's effective limits (since platform audit Phase 4a, migration 088):
  1. The limits of the plan version the tenant is subscribed to (``tenant_subscription`` → ``plan_version``):
     a tenant keeps its version, and its limits, until it is moved.
  2. Failing that, the tier's active plan version.
  3. Failing that, the static TIER_LIMITS default for the tier (below).
  4. The tenant's active, unexpired limit overrides (``tenant_limit_override``, platform audit Phase 4c, migration 092):
     one row per dimension, each with a reason and an expiry. An expired override stops counting at once, before the
     15-minute job marks it lapsed. (Until 092 this was the platform setting 'quota_override:{tenant_id}'.)

The ``plan_limits`` platform setting (platform-wide per-plan overrides before Phase 4a) was folded into each tier's
version 1 by migration 088 and is no longer read. Prices come from the plan versions too (``get_all_plan_pricing``): the
``plan_pricing`` setting was folded into them by migration 096. ``DEFAULT_PLAN_CATALOG`` is only the fallback when the
versions cannot be read.

Overrides are partial — only the dimensions present are replaced. Then (migration 101) the tenant's running paid
add-ons add to theirs: extra seats to ``users``, extra containers to ``containers_per_month``.

Reads fail-open to the static defaults: quota enforcement is a soft
commercial limit, not a security boundary, so an infra failure must not
block tenant operations (unlike auth checks, which fail closed).
"""

import logging
from datetime import date, timedelta
from typing import Any

from shared.exceptions import FeatureNotAvailableError

logger = logging.getLogger(__name__)

TIER_LIMITS: dict[str, dict[str, Any]] = {
    "starter": {
        "users": 5,
        "containers_per_month": 5,
        "storage_gb": 5.0,
        "warehouses": 2,
        "messages_per_month": 1500,
    },
    "business": {
        "users": 20,
        "containers_per_month": 15,
        "storage_gb": 25.0,
        "warehouses": 5,
        "messages_per_month": 6000,
    },
    "enterprise": {
        "users": 100,
        "containers_per_month": 40,
        "storage_gb": 100.0,
        "warehouses": 999999,
        "messages_per_month": 18000,
    },
}

DEFAULT_TIER = "starter"

# Dimensions a plan/tenant override may set — anything else is dropped.
LIMIT_DIMENSIONS = frozenset({"users", "containers_per_month", "storage_gb", "warehouses", "messages_per_month"})

PLAN_LIMITS_SETTING_KEY = "plan_limits"  # read by nothing since Phase 4a; kept for migration history
PLAN_PRICING_SETTING_KEY = "plan_pricing"  # read by nothing since migration 096 (plan versions hold the prices)

# Overrides in force: active and not yet expired (an expired one stops counting before the job marks it lapsed).
_OVERRIDES_SQL = """
    SELECT tenant_id, dimension, value FROM tenant_limit_override
    WHERE status = 'active' AND expires_at > NOW() AND tenant_id = ANY(%s::uuid[])
"""

DEFAULT_PLAN_CATALOG: dict[str, dict[str, Any]] = {
    "starter": {
        "name": "Starter",
        "monthly_price_usd": 52,
        "monthly_price_ngn": 75000,
        "description": "Core Operations & Instant Pickup — up to 5 staff seats, 5 containers/month, and 2 warehouses.",
    },
    "business": {
        "name": "Business",
        "monthly_price_usd": 138,
        "monthly_price_ngn": 200000,
        "description": (
            "Cash-Flow Control, Governance & Brand — up to 20 seats, automated storage fees, "
            "receivables ageing, approvals inbox, and deeper reports."
        ),
    },
    "enterprise": {
        "name": "Enterprise",
        "monthly_price_usd": 345,
        "monthly_price_ngn": 500000,
        "description": (
            "White-Label, Security & ERP Scale — 100+ seats, BYO-Paystack, enforced MFA, "
            "outbound webhooks, and full tenant data export."
        ),
    },
}

# How far back a tenant can see its own activity (audit) log, by plan (owner's decision 2026-12-06: this limits what
# the tenant sees and exports; the records are kept, so ShipX can still investigate and an upgrade brings history back).
# None is unlimited.
AUDIT_LOG_VISIBLE_DAYS: dict[str, int | None] = {"starter": 30, "business": 365, "enterprise": None}


def audit_log_visible_days(tier: str) -> int | None:
    """Days of activity log the tier shows (None = all); an unknown tier gets the starter window."""
    return AUDIT_LOG_VISIBLE_DAYS.get(tier, AUDIT_LOG_VISIBLE_DAYS[DEFAULT_TIER])


def audit_log_visible_from(tier: str, today: date) -> date | None:
    """The first day of activity the tier shows, or None when it shows everything."""
    days = audit_log_visible_days(tier)
    return None if days is None else today - timedelta(days=days)


BUSINESS_FEATURES: frozenset[str] = frozenset(
    {
        "automated_storage_fees",
        "receivables_ageing",
        "approvals_inbox",
        "customer_360_merge",
        "pdf_statements",
        "deeper_reports",
        "scheduled_reports",
        "custom_branding",
        "custom_notification_templates",
        "bulk_announcements",
        "staff_session_controls",
        "unlimited_charge_types",
    }
)

ENTERPRISE_FEATURES: frozenset[str] = frozenset(
    {
        "byo_paystack",
        "enforced_mfa",
        "outbound_webhooks",
        "full_data_export",
        "white_label",
    }
)

ALL_FEATURES: frozenset[str] = BUSINESS_FEATURES | ENTERPRISE_FEATURES

TIER_ENABLED_FEATURES: dict[str, frozenset[str]] = {
    "starter": frozenset(),
    "business": BUSINESS_FEATURES,
    "enterprise": ALL_FEATURES,
}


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


_ADDON_DIMENSION = {"extra_seats": "users", "extra_containers": "containers_per_month"}


def _addons(tenant_ids: list[str]) -> dict[str, dict[str, int]]:
    """Each tenant's running paid add-ons (migration 101), as extra units per limit dimension."""
    if not tenant_ids:
        return {}
    rows = _query(
        """
        SELECT tenant_id::text AS tenant_id, kind, SUM(quantity) AS quantity FROM tenant_addon
        WHERE tenant_id = ANY(%s::uuid[]) AND status = 'active' AND starts_on <= CURRENT_DATE
          AND (ends_on IS NULL OR ends_on >= CURRENT_DATE)
        GROUP BY tenant_id, kind
        """,
        (tenant_ids,),
    )
    result: dict[str, dict[str, int]] = {}
    for row in rows or []:
        dimension = _ADDON_DIMENSION.get(str(row.get("kind")))
        if dimension and row.get("tenant_id") and isinstance(row.get("quantity"), int | float):
            result.setdefault(str(row["tenant_id"]), {})[dimension] = int(row["quantity"])
    return result


def _add_addons(limits: dict[str, Any], extra: dict[str, int] | None) -> None:
    """Paid add-ons add to the plan limit or override; an unlimited dimension stays unlimited."""
    for dimension, quantity in (extra or {}).items():
        current = limits.get(dimension)
        if isinstance(current, int | float) and current < 999999:
            limits[dimension] = current + quantity


def _sanitize(override: Any) -> dict[str, Any]:
    if not isinstance(override, dict):
        return {}
    return {k: v for k, v in override.items() if k in LIMIT_DIMENSIONS and not isinstance(v, bool) and isinstance(v, int | float)}


def _major(minor: int, cycle: str) -> int:
    """A price in minor units as a whole monthly amount (an annual price counts a twelfth)."""
    monthly = minor / 12 if cycle == "annual" else minor
    return round(monthly / 100)


def get_all_plan_pricing() -> dict[str, dict[str, Any]]:
    """Each tier's name, monthly USD and naira price and description, from its active plan version (migration 096).

    The plan versions are the one source of plan prices. ``monthly_price_ngn`` is None for a version with no naira
    price set. A tier whose version cannot be read shows the default catalogue.
    """
    result: dict[str, dict[str, Any]] = {tier: dict(base) for tier, base in DEFAULT_PLAN_CATALOG.items()}
    rows = _query(
        """
        SELECT tier, version, name, description, price_minor, price_ngn_minor, currency, billing_cycle
        FROM plan_version WHERE status = 'active'
        """,
        (),
    )
    for row in rows or []:
        tier = str(row["tier"])
        if tier not in result:
            continue
        cycle = str(row["billing_cycle"])
        usd = _major(int(row["price_minor"]), cycle) if str(row["currency"]).strip() == "USD" else None
        ngn = _major(int(row["price_ngn_minor"]), cycle) if row.get("price_ngn_minor") is not None else None
        result[tier] = {
            "name": str(row["name"]),
            "version": int(row["version"]),
            "monthly_price_usd": usd,
            "monthly_price_ngn": ngn,
            "description": str(row["description"] or result[tier]["description"]),
        }
    return result


def get_tier_features(tier: str) -> dict[str, bool]:
    """Return {feature_key: enabled} for every gated feature on the given tier."""
    enabled = TIER_ENABLED_FEATURES.get(tier, TIER_ENABLED_FEATURES[DEFAULT_TIER])
    return {feature: (feature in enabled) for feature in sorted(ALL_FEATURES)}


def get_all_plan_features() -> dict[str, dict[str, bool]]:
    """Return feature entitlement maps for all tiers."""
    return {tier: get_tier_features(tier) for tier in TIER_LIMITS}


def required_tier_for_feature(feature: str) -> str:
    """Return the minimum subscription tier that unlocks ``feature``."""
    return "enterprise" if feature in ENTERPRISE_FEATURES else "business"


def has_tier_feature(tier: str, feature: str) -> bool:
    """Return True if ``tier`` includes ``feature`` (unknown features fail open)."""
    if feature not in ALL_FEATURES:
        return True
    enabled = TIER_ENABLED_FEATURES.get(tier, TIER_ENABLED_FEATURES[DEFAULT_TIER])
    return feature in enabled


def get_tenant_tier(tenant_id: str) -> str:
    """Read a tenant's subscription_tier (PLATFORM scope), failing open to DEFAULT_TIER."""
    try:
        from shared.db import execute_with_tenant
        from shared.tenant_context import PLATFORM_TENANT_ID

        rows = execute_with_tenant(
            PLATFORM_TENANT_ID,
            "SELECT subscription_tier FROM tenant WHERE id = %s LIMIT 1",
            (tenant_id,),
        )
        if rows and rows[0].get("subscription_tier"):
            return str(rows[0]["subscription_tier"])
    except Exception as exc:
        logger.warning("tier_limits: could not read tier for tenant %s: %s", tenant_id, exc)
    return DEFAULT_TIER


def require_tier_feature(tenant_id: str, feature: str) -> None:
    """Raise FeatureNotAvailableError (403) when the tenant's tier does not unlock ``feature``."""
    tier = get_tenant_tier(tenant_id)
    if not has_tier_feature(tier, feature):
        raise FeatureNotAvailableError(feature, required_tier_for_feature(feature), current_tier=tier)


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
        _add_addons(limits, _addons([tenant_id]).get(tenant_id))
    return limits


def get_all_plan_limits() -> dict[str, dict[str, Any]]:
    """Each tier's active plan version limits (no per-tenant overrides)."""
    return _active_version_limits()


def effective_limits_for(tenants: list[tuple[str, str]]) -> dict[str, dict[str, Any]]:
    """Effective limits for many tenants at once, keyed by tenant id: four reads, not several per tenant.

    Args:
        tenants: ``(tenant_id, tier)`` pairs.
    """
    active = _active_version_limits()
    ids = [tenant_id for tenant_id, _ in tenants]
    subscribed = _subscribed_limits(ids)
    tenant_overrides = _overrides(ids)
    tenant_addons = _addons(ids)

    result: dict[str, dict[str, Any]] = {}
    for tenant_id, tier in tenants:
        limits = dict(subscribed.get(tenant_id) or active.get(tier, active[DEFAULT_TIER]))
        limits.update(_sanitize(tenant_overrides.get(tenant_id)))
        _add_addons(limits, tenant_addons.get(tenant_id))
        result[tenant_id] = limits
    return result
