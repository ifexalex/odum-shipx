"""Subscription tier limits, default pricing, and feature entitlements — single source of truth.

Imported by services/metering and services/tenant_management so both use
identical limits, pricing, and feature gates without duplicating constants or
coupling service modules.

Resolution order for a tenant's effective limits:
  1. Static TIER_LIMITS default for the tenant's tier (below)
  2. Platform-wide per-plan overrides   — platform_settings key 'plan_limits'
     (shape: {"starter": {"users": 8, ...}, "business": {...}, ...})
  3. Per-tenant quota override          — platform_settings key
     'quota_override:{tenant_id}' (shape: {"users": 20, ...})

Overrides are partial — only the dimensions present are replaced.
Reads fail-open to the static defaults: quota enforcement is a soft
commercial limit, not a security boundary, so an infra failure must not
block tenant operations (unlike auth checks, which fail closed).
"""

import logging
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

PLAN_LIMITS_SETTING_KEY = "plan_limits"
PLAN_PRICING_SETTING_KEY = "plan_pricing"
QUOTA_OVERRIDE_KEY_PREFIX = "quota_override:"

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


def _read_setting(key: str) -> Any | None:
    """Read a single platform_settings value (PLATFORM scope); None on any failure."""
    try:
        from shared.db import execute_with_tenant
        from shared.tenant_context import PLATFORM_TENANT_ID

        rows = execute_with_tenant(
            PLATFORM_TENANT_ID,
            "SELECT value FROM platform_settings WHERE key = %s LIMIT 1",
            (key,),
        )
        return rows[0]["value"] if rows else None
    except Exception as exc:
        logger.warning("tier_limits: could not read platform setting %s: %s", key, exc)
        return None


def _sanitize(override: Any) -> dict[str, Any]:
    if not isinstance(override, dict):
        return {}
    return {k: v for k, v in override.items() if k in LIMIT_DIMENSIONS and not isinstance(v, bool) and isinstance(v, int | float)}


def get_effective_limits(tier: str, tenant_id: str | None = None) -> dict[str, Any]:
    """Merge static tier defaults ⊕ plan overrides ⊕ per-tenant override."""
    limits = dict(TIER_LIMITS.get(tier, TIER_LIMITS[DEFAULT_TIER]))

    plan_overrides = _read_setting(PLAN_LIMITS_SETTING_KEY)
    if isinstance(plan_overrides, dict):
        limits.update(_sanitize(plan_overrides.get(tier)))

    if tenant_id:
        tenant_override = _read_setting(f"{QUOTA_OVERRIDE_KEY_PREFIX}{tenant_id}")
        limits.update(_sanitize(tenant_override))

    return limits


def get_all_plan_limits() -> dict[str, dict[str, Any]]:
    """All tiers with plan-level overrides applied (no per-tenant overrides)."""
    plan_overrides = _read_setting(PLAN_LIMITS_SETTING_KEY)
    result: dict[str, dict[str, Any]] = {}
    for tier, defaults in TIER_LIMITS.items():
        merged = dict(defaults)
        if isinstance(plan_overrides, dict):
            merged.update(_sanitize(plan_overrides.get(tier)))
        result[tier] = merged
    return result


def get_all_plan_pricing() -> dict[str, dict[str, Any]]:
    """All tiers' pricing & copy, merged with platform_settings['plan_pricing'] overrides."""
    pricing_overrides = _read_setting(PLAN_PRICING_SETTING_KEY)
    if not isinstance(pricing_overrides, dict):
        pricing_overrides = {}

    result: dict[str, dict[str, Any]] = {}
    for tier, base in DEFAULT_PLAN_CATALOG.items():
        raw_ov = pricing_overrides.get(tier)
        ov: dict[str, Any] = raw_ov if isinstance(raw_ov, dict) else {}
        result[tier] = {
            "name": str(ov.get("name") or base["name"]),
            "monthly_price_usd": int(ov.get("monthly_price_usd", base["monthly_price_usd"])),
            "monthly_price_ngn": int(ov.get("monthly_price_ngn", base["monthly_price_ngn"])),
            "description": str(ov.get("description") or base["description"]),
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


def effective_limits_for(tenants: list[tuple[str, str]]) -> dict[str, dict[str, Any]]:
    """Effective limits for many tenants at once, keyed by tenant id: two settings reads, not two per tenant.

    Args:
        tenants: ``(tenant_id, tier)`` pairs.
    """
    plan_overrides = _read_setting(PLAN_LIMITS_SETTING_KEY)
    tenant_overrides: dict[str, Any] = {}
    try:
        from shared.db import execute_with_tenant
        from shared.tenant_context import PLATFORM_TENANT_ID

        rows = execute_with_tenant(
            PLATFORM_TENANT_ID,
            "SELECT key, value FROM platform_settings WHERE key LIKE %s",
            (f"{QUOTA_OVERRIDE_KEY_PREFIX}%",),
        )
        tenant_overrides = {str(r["key"])[len(QUOTA_OVERRIDE_KEY_PREFIX) :]: r["value"] for r in rows}
    except Exception as exc:
        logger.warning("tier_limits: could not read quota overrides: %s", exc)

    result: dict[str, dict[str, Any]] = {}
    for tenant_id, tier in tenants:
        limits = dict(TIER_LIMITS.get(tier, TIER_LIMITS[DEFAULT_TIER]))
        if isinstance(plan_overrides, dict):
            limits.update(_sanitize(plan_overrides.get(tier)))
        limits.update(_sanitize(tenant_overrides.get(tenant_id)))
        result[tenant_id] = limits
    return result
