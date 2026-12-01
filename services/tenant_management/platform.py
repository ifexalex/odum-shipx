"""Platform-admin settings.

Platform settings, plans and per-tenant quota overrides, a tenant's own quota read, and the notification provider
gateways.

Split out of ``service.py`` (audit BE-13); ``service`` re-exports every public function, so callers are unchanged.
"""

import logging
from typing import TYPE_CHECKING, Any

from shared.exceptions import (
    BusinessRuleViolationError,
    ResourceNotFoundError,
)

from . import repository as repo

if TYPE_CHECKING:
    pass


logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Platform settings (platform_admin)
# ---------------------------------------------------------------------------


# Gateway settings hold third-party API secrets and are only ever read through
# GET /v1/platform/settings/gateways (which masks them). Never expose them raw
# from GET /v1/platform/settings, and never let arbitrary keys bypass validation.
_SECRET_PLATFORM_KEYS = frozenset({"sms_gateway", "whatsapp_gateway", "email_gateway"})
_ALLOWED_GENERAL_SETTINGS = frozenset(
    {
        "max_tenants",
        "maintenance_mode",
        "platform_email_from",
        "default_trial_days",
        "support_email",
        "platform_name",
        # USD per message, per channel, for the Delivery view's spend estimate (platform audit Phase 3a, C-19).
        "notification_unit_costs",
    }
)

NOTIFICATION_COST_CHANNELS = ("sms", "whatsapp", "email")


def _strip_internal_and_secret_settings(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        k: v
        for k, v in raw.items()
        if k not in _SECRET_PLATFORM_KEYS and not k.startswith("quota_override:") and k not in ("plan_limits", "plan_pricing")
    }


def get_platform_settings() -> dict[str, Any]:
    """Return general platform settings (excluding gateway secrets and internal quota tables)."""
    return _strip_internal_and_secret_settings(repo.get_platform_settings())


def update_platform_settings(
    settings: dict[str, Any],
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Validate, upsert, and audit allowlisted general platform settings."""
    from shared.auth import evict_maintenance_cache
    from shared.exceptions import ValidationError

    unknown = sorted(set(settings) - _ALLOWED_GENERAL_SETTINGS)
    if unknown:
        raise ValidationError(
            f"Unsupported or protected platform setting key(s): {', '.join(unknown)}",
            field_errors={k: "Use the dedicated settings endpoint or provide an allowed general setting key." for k in unknown},
        )

    validated: dict[str, Any] = {}
    for key, value in settings.items():
        if key == "max_tenants":
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValidationError("max_tenants must be a positive integer", field_errors={"max_tenants": "Must be >= 1"})
            current_active = repo.count_non_offboarded_tenants()
            if value < current_active:
                raise BusinessRuleViolationError(
                    f"max_tenants ({value}) cannot be lower than current active/suspended tenants ({current_active})",
                    rule_id="MAX_TENANTS_BELOW_CURRENT",
                )
            validated[key] = value
        elif key == "maintenance_mode":
            if not isinstance(value, bool):
                raise ValidationError(
                    "maintenance_mode must be a boolean", field_errors={"maintenance_mode": "Must be true or false"}
                )
            validated[key] = value
        elif key == "default_trial_days":
            if isinstance(value, bool) or not isinstance(value, int) or value < 0 or value > 365:
                raise ValidationError(
                    "default_trial_days must be an integer between 0 and 365",
                    field_errors={"default_trial_days": "Must be 0–365"},
                )
            validated[key] = value
        elif key == "notification_unit_costs":
            validated[key] = _validate_unit_costs(value)
        else:
            if not isinstance(value, str) or len(value.strip()) == 0 or len(value) > 255:
                raise ValidationError(f"{key} must be a non-empty string", field_errors={key: "Must be a non-empty string"})
            validated[key] = value.strip()

    current = repo.get_platform_settings() if validated else {}
    for key, value in validated.items():
        repo.upsert_platform_setting(key, value, actor_id)

    if "maintenance_mode" in validated:
        evict_maintenance_cache()

    if validated:
        try:
            repo.insert_platform_audit(
                action="SETTINGS_UPDATED",
                actor_id=actor_id,
                target_tenant_id=None,
                details={"updated_keys": sorted(validated.keys()), "values": validated},
                ip_address=ip_address,
                before_state={key: current.get(key) for key in validated},
                after_state=dict(validated),
            )
        except Exception as exc:
            logger.warning("Platform audit insert failed for settings update: %s", exc)

    return _strip_internal_and_secret_settings(repo.get_platform_settings())


def _validate_unit_costs(value: Any) -> dict[str, float | None]:
    """``{sms, whatsapp, email}`` → USD per message (0 to 10), or null for "no estimate"."""
    from shared.exceptions import ValidationError

    if not isinstance(value, dict) or set(value) - set(NOTIFICATION_COST_CHANNELS):
        raise ValidationError(
            "notification_unit_costs must map sms, whatsapp and email to a cost",
            field_errors={"notification_unit_costs": "Only sms, whatsapp and email"},
        )
    costs: dict[str, float | None] = {}
    for channel in NOTIFICATION_COST_CHANNELS:
        cost = value.get(channel)
        if cost is None:
            costs[channel] = None
        elif isinstance(cost, bool) or not isinstance(cost, int | float) or not 0 <= cost <= 10:
            raise ValidationError(
                f"The {channel} cost must be a number of US dollars from 0 to 10",
                field_errors={f"notification_unit_costs.{channel}": "0 to 10 USD"},
            )
        else:
            costs[channel] = float(cost)
    return costs


# ---------------------------------------------------------------------------
# Tenant quota — GET /v1/tenants/me/quota
# ---------------------------------------------------------------------------


def get_tenant_quota(tenant_id: str) -> dict[str, Any]:
    """Return real-time quota usage for the caller's own tenant.

    Response shape mirrors GET /v1/platform/tenants/{id}/usage so the same
    frontend TenantQuota type covers both.
    """
    from calendar import monthrange
    from datetime import date

    from shared.db import execute_with_tenant
    from shared.tier_limits import get_effective_limits, get_tier_features

    tier = repo.get_subscription_tier(tenant_id)
    limits = get_effective_limits(tier, tenant_id)

    users_used = repo.count_active_users(tenant_id)
    containers_used = repo.count_containers_this_month(tenant_id)
    warehouses_rows = execute_with_tenant(
        tenant_id,
        "SELECT COUNT(*) AS cnt FROM warehouse WHERE tenant_id = %s AND is_active = TRUE",
        (tenant_id,),
    )
    warehouses_used = int(warehouses_rows[0]["cnt"]) if warehouses_rows else 0

    today = date.today()
    last_day = monthrange(today.year, today.month)[1]
    period_start = date(today.year, today.month, 1)
    period_end = date(today.year, today.month, last_day)

    usage_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT metric_type, SUM(value) AS total_value
        FROM usage_record
        WHERE tenant_id   = %s
          AND period_start >= %s
          AND period_end   <= %s
        GROUP BY metric_type
        """,
        (tenant_id, period_start, period_end),
    )
    metrics: dict[str, float] = {r["metric_type"]: float(r["total_value"]) for r in usage_rows}

    storage_rows = execute_with_tenant(
        tenant_id,
        """
        SELECT value FROM usage_record
        WHERE tenant_id = %s AND metric_type = 'storage_bytes'
        ORDER BY recorded_at DESC LIMIT 1
        """,
        (tenant_id,),
    )
    storage_bytes = float(storage_rows[0]["value"]) if storage_rows else 0.0
    storage_gb = round(storage_bytes / (1024**3), 2)

    messages_used = int(metrics.get("sms_sent", 0)) + int(metrics.get("whatsapp_sent", 0))

    return {
        "tenant_id": tenant_id,
        "period": f"{today.year:04d}-{today.month:02d}",
        "subscription_tier": tier,
        "limits": {
            "users": {"used": users_used, "max": limits["users"]},
            "containers_per_month": {"used": containers_used, "max": limits["containers_per_month"]},
            "storage_gb": {"used": storage_gb, "max": limits["storage_gb"]},
            "warehouses": {"used": warehouses_used, "max": limits["warehouses"]},
            "messages_per_month": {"used": messages_used, "max": limits["messages_per_month"]},
        },
        "features": get_tier_features(tier),
        "api_calls": int(metrics.get("api_calls", 0)),
        "notifications": {
            "sms_sent": int(metrics.get("sms_sent", 0)),
            "whatsapp_sent": int(metrics.get("whatsapp_sent", 0)),
            "emails_sent": int(metrics.get("emails_sent", 0)),
        },
    }


# ---------------------------------------------------------------------------
# Platform plans + quota overrides (B-2 / B-3)
# ---------------------------------------------------------------------------


def get_plans() -> dict[str, Any]:
    """All subscription tiers with plan-level limits, pricing overrides, and feature entitlements."""
    from shared.tier_limits import get_all_plan_features, get_all_plan_limits, get_all_plan_pricing

    return {
        "plans": get_all_plan_limits(),
        "pricing": get_all_plan_pricing(),
        "features": get_all_plan_features(),
    }


def update_plan(
    tier: str, body: dict[str, Any], actor_id: str, ip_address: str | None = None, platform_user_id: str | None = None
) -> dict[str, Any]:
    """Change a tier's limits (Phase 4a plan version via ``plan_catalog.update_limits``)
    and/or platform-wide pricing copy (``platform_settings['plan_pricing']``).
    """
    from shared.exceptions import ValidationError
    from shared.tier_limits import (
        LIMIT_DIMENSIONS,
        PLAN_PRICING_SETTING_KEY,
        TIER_LIMITS,
    )

    from .plan_catalog import update_limits

    if tier not in TIER_LIMITS:
        raise ResourceNotFoundError("plan", tier)

    limit_override = {
        k: v
        for k, v in body.items()
        if k in LIMIT_DIMENSIONS and not isinstance(v, bool) and isinstance(v, int | float) and v >= 0
    }

    pricing_override: dict[str, Any] = {}
    for price_key in ("monthly_price_ngn", "monthly_price_usd"):
        if price_key in body and body[price_key] is not None:
            val = body[price_key]
            if isinstance(val, bool) or not isinstance(val, int | float) or val < 0:
                raise ValidationError(
                    f"{price_key} must be a non-negative number",
                    field_errors={price_key: "Must be >= 0"},
                )
            pricing_override[price_key] = int(round(val))

    for text_key, max_len in (("name", 80), ("description", 400)):
        if text_key in body and body[text_key] is not None:
            val = body[text_key]
            if not isinstance(val, str) or not val.strip() or len(val.strip()) > max_len:
                raise ValidationError(
                    f"{text_key} must be a non-empty string (max {max_len} chars)",
                    field_errors={text_key: f"Must be 1–{max_len} characters"},
                )
            pricing_override[text_key] = val.strip()

    if not limit_override and not pricing_override:
        raise BusinessRuleViolationError(
            f"No valid limit or pricing fields in body. Allowed limits: {', '.join(sorted(LIMIT_DIMENSIONS))}",
            rule_id="INVALID_PLAN_LIMITS",
        )

    if limit_override:
        update_limits(tier, limit_override, actor_id=actor_id, platform_user_id=platform_user_id, ip_address=ip_address)

    if pricing_override:
        settings = repo.get_platform_settings()
        plan_pricing = settings.get(PLAN_PRICING_SETTING_KEY) or {}
        if not isinstance(plan_pricing, dict):
            plan_pricing = {}
        before_pricing = dict(plan_pricing.get(tier) or {})
        plan_pricing[tier] = {**before_pricing, **pricing_override}
        repo.upsert_platform_setting(PLAN_PRICING_SETTING_KEY, plan_pricing, actor_id)
        try:
            repo.insert_platform_audit(
                action="PLAN_LIMITS_UPDATED",
                actor_id=actor_id,
                target_tenant_id=None,
                details={"tier": tier, "pricing": pricing_override},
                ip_address=ip_address,
                before_state={"tier": tier, "pricing": before_pricing},
                after_state={"tier": tier, "pricing": plan_pricing[tier]},
            )
        except Exception as exc:
            logger.warning("Platform audit insert failed: %s", exc)
    return get_plans()


def set_quota_override(
    tenant_id: str,
    body: dict[str, Any],
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Set (or clear, with an empty body) a per-tenant quota override.

    Overrides win over both the tier default and any plan-level override —
    see shared/tier_limits.get_effective_limits.
    """
    from shared.tier_limits import LIMIT_DIMENSIONS, QUOTA_OVERRIDE_KEY_PREFIX, get_effective_limits

    tenant = repo.get_tenant_by_id(tenant_id)
    if not tenant:
        raise ResourceNotFoundError("tenant", tenant_id)

    override = {k: v for k, v in body.items() if k in LIMIT_DIMENSIONS and isinstance(v, int | float) and v >= 0}
    key = f"{QUOTA_OVERRIDE_KEY_PREFIX}{tenant_id}"
    previous = repo.get_platform_settings().get(key) or {}
    repo.upsert_platform_setting(key, override, actor_id)

    try:
        repo.insert_platform_audit(
            action="QUOTA_OVERRIDE_SET" if override else "QUOTA_OVERRIDE_CLEARED",
            actor_id=actor_id,
            target_tenant_id=tenant_id,
            details={"override": override},
            ip_address=ip_address,
            before_state={"override": previous if isinstance(previous, dict) else {}},
            after_state={"override": override},
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed: %s", exc)

    tier = tenant.get("subscription_tier") or "starter"
    return {
        "tenant_id": tenant_id,
        "override": override,
        "effective_limits": get_effective_limits(tier, tenant_id),
    }


# ---------------------------------------------------------------------------
# Notification provider gateway settings (B-1)
# ---------------------------------------------------------------------------

# Per-provider config contract. Secret fields are masked on every read.
_GATEWAY_KINDS: dict[str, dict[str, Any]] = {
    "sms": {  # Termii
        "setting_key": "sms_gateway",
        "required": ("api_key", "sender_id"),
        "secret_fields": ("api_key",),
    },
    "whatsapp": {  # Meta Cloud API
        "setting_key": "whatsapp_gateway",
        "required": ("access_token", "phone_number_id"),
        "secret_fields": ("access_token",),
    },
    "email": {  # Postmark
        "setting_key": "email_gateway",
        "required": ("server_token", "from_email"),
        "secret_fields": ("server_token",),
    },
}


def _mask_gateway(cfg: dict[str, Any], secret_fields: tuple[str, ...]) -> dict[str, Any]:
    masked = dict(cfg)
    for field in secret_fields:
        if masked.get(field):
            masked[field] = "****"
    return masked


def get_gateway_settings() -> dict[str, Any]:
    """All three provider configs, secrets masked."""
    settings = repo.get_platform_settings()
    out: dict[str, Any] = {}
    for kind, spec in _GATEWAY_KINDS.items():
        cfg = settings.get(spec["setting_key"]) or {}
        out[kind] = _mask_gateway(cfg, spec["secret_fields"]) if isinstance(cfg, dict) else {}
    return out


def update_gateway_settings(
    kind: str,
    body: dict[str, Any],
    actor_id: str,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """Update one provider's gateway config.

    A masked secret value ('****') in the body means "keep the stored value" —
    so the UI can round-trip the masked GET response without wiping secrets.
    """
    spec = _GATEWAY_KINDS.get(kind)
    if not spec:
        raise ResourceNotFoundError("gateway", kind)

    settings = repo.get_platform_settings()
    existing = settings.get(spec["setting_key"]) or {}
    if not isinstance(existing, dict):
        existing = {}

    merged = {**existing}
    for k, v in body.items():
        if k in spec["secret_fields"] and v == "****":
            continue  # masked round-trip — keep stored secret
        merged[k] = v

    repo.upsert_platform_setting(spec["setting_key"], merged, actor_id)

    try:
        repo.insert_platform_audit(
            action="GATEWAY_SETTINGS_UPDATED",
            actor_id=actor_id,
            target_tenant_id=None,
            details={"gateway": kind, "fields": sorted(body.keys())},  # never log values
            ip_address=ip_address,
            # Secrets masked on both sides: the record shows a key changed, never the key.
            before_state=_mask_gateway(existing, spec["secret_fields"]),
            after_state=_mask_gateway(merged, spec["secret_fields"]),
        )
    except Exception as exc:
        logger.warning("Platform audit insert failed: %s", exc)

    return {kind: _mask_gateway(merged, spec["secret_fields"])}


def split_gateway_update(kind: str, body: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a gateway update into ``(plain_fields, changed_secrets)``.

    A secret counts as changed when the body carries a value other than the mask (``****``) that differs from the
    stored one. A change to a secret needs a second admin (decision D4); a change to plain fields alone does not.

    Raises:
        ResourceNotFoundError: Unknown gateway kind.
    """
    spec = _GATEWAY_KINDS.get(kind)
    if not spec:
        raise ResourceNotFoundError("gateway", kind)
    existing = repo.get_platform_settings().get(spec["setting_key"]) or {}
    if not isinstance(existing, dict):
        existing = {}
    plain = {k: v for k, v in body.items() if k not in spec["secret_fields"]}
    secrets = {k: v for k, v in body.items() if k in spec["secret_fields"] and v != "****" and v != existing.get(k)}
    return plain, secrets
