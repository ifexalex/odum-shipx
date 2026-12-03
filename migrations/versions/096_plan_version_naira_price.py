"""096 — Plan versions carry the naira price: one source for plan prices.

Until now a plan's price lived in two places. The plan version (migration 088, platform audit Phase 4a) held the USD list
price that subscriptions, invoices and revenue use; the ``plan_pricing`` platform setting (#221) held the naira and
dollar prices tenants were shown and Settings → Plans edited, outside the second-admin rule for price changes (D4).

1. ``plan_version.price_ngn_minor``: the naira list price, in kobo, for the same billing cycle as ``price_minor``. NULL
   means no naira price is set (only the USD price is shown). Every version is backfilled with its tier's naira price:
   the ``plan_pricing`` setting where an admin set one, else the default catalogue (₦75,000 / ₦200,000 / ₦500,000 a
   month), times 12 for an annual version.
2. Version 1 of each tier still holding 088's placeholder seed is aligned to the catalogue tenants were shown: the USD
   price (9900 / 29900 / 79900 → the ``plan_pricing`` USD figure, default 52 / 138 / 345 USD) and the description. A
   version anyone has changed since (a new version, or a different value) is left alone.

``plan_pricing`` is no longer read after this migration; the row stays for history, like ``plan_limits``. The plan
limits in version 1 are not touched: they differ from ``TIER_LIMITS`` too, but a lower limit could block a live tenant,
so that alignment is a decision for the Plans tab, not a migration.

Downgrade drops the column; the aligned prices and descriptions stay.

Revision ID: 096
Revises: 095
"""

from typing import Any

from alembic import op
from sqlalchemy import text

revision = "096"
down_revision = "095"
branch_labels = None
depends_on = None

# The 088 seed and #221's catalogue defaults, per tier: (seed USD minor, seed description, USD, NGN, description).
_TIERS = {
    "starter": (
        9900,
        "For growing freight forwarders managing up to 5 containers per month.",
        52,
        75000,
        "Core Operations & Instant Pickup — up to 5 staff seats, 5 containers/month, and 2 warehouses.",
    ),
    "business": (
        29900,
        "For established corridors running multi-warehouse operations and high shipment volume.",
        138,
        200000,
        "Cash-Flow Control, Governance & Brand — up to 20 seats, automated storage fees, receivables ageing, approvals "
        "inbox, and deeper reports.",
    ),
    "enterprise": (
        79900,
        "Unlimited seats, containers, storage, and dedicated onboarding support.",
        345,
        500000,
        "White-Label, Security & ERP Scale — 100+ seats, BYO-Paystack, enforced MFA, outbound webhooks, and full tenant "
        "data export.",
    ),
}


_TENANT_SETTING = "app.current_tenant_id"


def _number(pricing: dict[str, Any], key: str, default: int) -> float:
    """The setting's figure where it is a non-negative number (not a bool), else the default."""
    value = pricing.get(key)
    if isinstance(value, int | float) and not isinstance(value, bool) and value >= 0:
        return float(value)
    return float(default)


def upgrade() -> None:
    bind = op.get_bind()
    # plan_version and platform_settings force RLS; a non-superuser migrator (Aurora) sees rows only in the PLATFORM scope.
    previous = bind.execute(text("SELECT current_setting(:name, TRUE)"), {"name": _TENANT_SETTING}).scalar()
    bind.execute(text("SELECT set_config(:name, 'PLATFORM', TRUE)"), {"name": _TENANT_SETTING})

    op.execute(
        "ALTER TABLE plan_version ADD COLUMN price_ngn_minor BIGINT CHECK (price_ngn_minor IS NULL OR price_ngn_minor >= 0)"
    )
    setting = bind.execute(text("SELECT value FROM platform_settings WHERE key = 'plan_pricing'")).scalar()
    overrides: dict[str, Any] = setting if isinstance(setting, dict) else {}
    for tier, (seed_usd_minor, seed_description, usd, ngn, description) in _TIERS.items():
        raw = overrides.get(tier)
        pricing: dict[str, Any] = raw if isinstance(raw, dict) else {}
        custom_description = pricing.get("description")
        params = {
            "tier": tier,
            "ngn_minor": round(_number(pricing, "monthly_price_ngn", ngn) * 100),
            "usd_minor": round(_number(pricing, "monthly_price_usd", usd) * 100),
            "seed_usd": seed_usd_minor,
            "seed_desc": seed_description,
            "desc": (
                custom_description.strip() if isinstance(custom_description, str) and custom_description.strip() else description
            )[:500],
        }
        bind.execute(
            text(
                """
                UPDATE plan_version
                SET price_ngn_minor = :ngn_minor * CASE billing_cycle WHEN 'annual' THEN 12 ELSE 1 END
                WHERE tier = :tier
                """
            ),
            params,
        )
        bind.execute(
            text(
                """
                UPDATE plan_version
                SET price_minor = CASE WHEN price_minor = :seed_usd AND currency = 'USD' AND billing_cycle = 'monthly'
                                       THEN :usd_minor ELSE price_minor END,
                    description = CASE WHEN description = :seed_desc THEN :desc ELSE description END
                WHERE tier = :tier AND version = 1
                """
            ),
            params,
        )

    bind.execute(text("SELECT set_config(:name, :value, TRUE)"), {"name": _TENANT_SETTING, "value": previous or ""})


def downgrade() -> None:
    op.execute("ALTER TABLE plan_version DROP COLUMN IF EXISTS price_ngn_minor")
