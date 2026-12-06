"""102 — Paying ahead: quarterly and annual naira prices per plan version, and the cycle each tenant chose.

Owner's decision 2026-12-06 (cost and monetization analysis): annual is two months free (10 × the monthly price) and
quarterly is 10% off (3 × monthly × 0.9). A tier has one active plan version, so the discounts live on the version as
prices, not as separate versions: changing them is a price change and needs a second admin, like any other.

1. ``plan_version.price_ngn_quarterly_minor`` / ``price_ngn_annual_minor`` (kobo, nullable = not offered). Every monthly
   version with a naira price is backfilled with the discounted figures.
2. ``tenant_subscription.billing_cycle``: the cycle the tenant pays on (``monthly``, ``quarterly``, ``annual``),
   backfilled from its version's cycle; ``pending_billing_cycle``: a switch the tenant asked for, applied when its
   current period ends; ``cycle_anchor``: the day the current cycle started (NULL = the subscription's own start), so a
   switch starts a fresh period without re-billing the one already paid.

Runs in the PLATFORM RLS scope (``plan_version`` and ``tenant_subscription`` force RLS). Downgrade drops the columns.

Revision ID: 102
Revises: 101
"""

from alembic import op
from sqlalchemy import text

revision = "102"
down_revision = "101"
branch_labels = None
depends_on = None

_TENANT_SETTING = "app.current_tenant_id"


def upgrade() -> None:
    bind = op.get_bind()
    previous = bind.execute(text("SELECT current_setting(:name, TRUE)"), {"name": _TENANT_SETTING}).scalar()
    bind.execute(text("SELECT set_config(:name, 'PLATFORM', TRUE)"), {"name": _TENANT_SETTING})
    op.execute(
        """
        ALTER TABLE plan_version
            ADD COLUMN price_ngn_quarterly_minor BIGINT
                CHECK (price_ngn_quarterly_minor IS NULL OR price_ngn_quarterly_minor >= 0),
            ADD COLUMN price_ngn_annual_minor BIGINT
                CHECK (price_ngn_annual_minor IS NULL OR price_ngn_annual_minor >= 0);
        UPDATE plan_version
        SET price_ngn_quarterly_minor = ROUND(price_ngn_minor * 3 * 0.9),
            price_ngn_annual_minor = price_ngn_minor * 10
        WHERE billing_cycle = 'monthly' AND price_ngn_minor IS NOT NULL
        RETURNING id;

        ALTER TABLE tenant_subscription
            ADD COLUMN billing_cycle TEXT NOT NULL DEFAULT 'monthly'
                CHECK (billing_cycle IN ('monthly', 'quarterly', 'annual')),
            ADD COLUMN pending_billing_cycle TEXT
                CHECK (pending_billing_cycle IS NULL OR pending_billing_cycle IN ('monthly', 'quarterly', 'annual')),
            ADD COLUMN cycle_anchor DATE;
        UPDATE tenant_subscription ts SET billing_cycle = 'annual'
        FROM plan_version pv
        WHERE pv.id = ts.plan_version_id AND pv.billing_cycle = 'annual'
        RETURNING ts.tenant_id;
        """
    )
    bind.execute(text("SELECT set_config(:name, :value, TRUE)"), {"name": _TENANT_SETTING, "value": previous or ""})


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE tenant_subscription
            DROP COLUMN IF EXISTS cycle_anchor,
            DROP COLUMN IF EXISTS pending_billing_cycle,
            DROP COLUMN IF EXISTS billing_cycle;
        ALTER TABLE plan_version
            DROP COLUMN IF EXISTS price_ngn_annual_minor,
            DROP COLUMN IF EXISTS price_ngn_quarterly_minor;
        """
    )
