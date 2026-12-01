"""088 — Plan versions, tenant subscriptions and subscription invoices (platform audit Phase 4a, C-12, C-13; D1, D10).

1. ``plan_version``: each tier's plan as a numbered version: name, description, list price (``price_minor``, integer
   minor units) in ``currency`` (USD, decision D10), ``billing_cycle``, ``limits`` and ``features``. One ``active``
   version per tier; a new version retires the previous one. Seeded with version 1 of each tier from the prices the
   tenant plan page showed (99 / 299 / 799 USD a month) and the limits then in force (the static defaults with the
   ``plan_limits`` setting applied).
2. ``tenant_subscription``: one row per tenant: the plan version it is on (a tenant keeps its version until moved),
   ``status``, when it started and, when cancelled, when and why. Backfilled for every tenant: offboarded tenants as
   ``cancelled`` at their offboarding time, the rest ``active`` from their creation.
3. ``subscription_invoice``: the platform's invoices to tenants, raised outside ShipX and recorded here (decision D1):
   number (``SX-YYYY-NNNNN``), period, amount in the currency actually billed, ``issued``/``paid``/``void``, due and paid
   dates, payment reference. Overdue means issued and past due.

Subscriptions and invoices are the tenant's own (``tenant_or_platform``): the tenant plan page shows them. Plan
versions are platform-only; the plan page reads the catalogue in the platform scope.

``platform_settings.plan_limits`` and ``plan_pricing`` are no longer read: limits come from the plan version.

Revision ID: 088
Revises: 087
"""

from alembic import op

revision = "088"
down_revision = "087"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE plan_version (
            id             UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tier           TEXT        NOT NULL CHECK (tier IN ('starter', 'business', 'enterprise')),
            version        INTEGER     NOT NULL CHECK (version >= 1),
            name           TEXT        NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
            description    TEXT        NOT NULL DEFAULT '' CHECK (char_length(description) <= 500),
            price_minor    BIGINT      NOT NULL CHECK (price_minor >= 0),
            currency       CHAR(3)     NOT NULL DEFAULT 'USD',
            billing_cycle  TEXT        NOT NULL DEFAULT 'monthly' CHECK (billing_cycle IN ('monthly', 'annual')),
            limits         JSONB       NOT NULL,
            features       TEXT[]      NOT NULL DEFAULT '{}',
            status         TEXT        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'retired')),
            created_by     UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            retired_at     TIMESTAMPTZ,
            UNIQUE (tier, version)
        );
        CREATE UNIQUE INDEX uq_plan_version_active ON plan_version (tier) WHERE status = 'active';

        INSERT INTO plan_version (tier, version, name, description, price_minor, limits)
        SELECT v.tier, 1, v.name, v.description, v.price_minor,
               v.defaults || COALESCE(
                   (SELECT value -> v.tier FROM platform_settings
                     WHERE key = 'plan_limits' AND jsonb_typeof(value -> v.tier) = 'object'),
                   '{}'::jsonb)
        FROM (VALUES
            ('starter', 'Starter', 'For growing freight forwarders managing up to 5 containers per month.', 9900,
             '{"users": 10, "containers_per_month": 5, "storage_gb": 5.0}'::jsonb),
            ('business', 'Business',
             'For established corridors running multi-warehouse operations and high shipment volume.', 29900,
             '{"users": 50, "containers_per_month": 25, "storage_gb": 25.0}'::jsonb),
            ('enterprise', 'Enterprise', 'Unlimited seats, containers, storage, and dedicated onboarding support.', 79900,
             '{"users": 999999, "containers_per_month": 999999, "storage_gb": 999999.0}'::jsonb)
        ) AS v(tier, name, description, price_minor, defaults);

        CREATE TABLE tenant_subscription (
            tenant_id       UUID        PRIMARY KEY REFERENCES tenant(id) ON DELETE CASCADE,
            plan_version_id UUID        NOT NULL REFERENCES plan_version(id),
            status          TEXT        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled')),
            started_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            cancelled_at    TIMESTAMPTZ,
            cancel_reason   TEXT,
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT tenant_subscription_cancelled CHECK (status <> 'cancelled' OR cancelled_at IS NOT NULL)
        );
        CREATE INDEX idx_tenant_subscription_plan ON tenant_subscription (plan_version_id);

        INSERT INTO tenant_subscription (tenant_id, plan_version_id, status, started_at, cancelled_at, cancel_reason)
        SELECT t.id, pv.id,
               CASE WHEN t.status = 'offboarded' THEN 'cancelled' ELSE 'active' END,
               t.created_at,
               CASE WHEN t.status = 'offboarded' THEN COALESCE(t.offboarded_at, NOW()) END,
               CASE WHEN t.status = 'offboarded' THEN 'offboarded' END
        FROM tenant t
        JOIN plan_version pv ON pv.tier = COALESCE(t.subscription_tier, 'starter') AND pv.status = 'active';

        CREATE SEQUENCE subscription_invoice_number_seq;
        CREATE TABLE subscription_invoice (
            id                UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id         UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            number            TEXT        NOT NULL UNIQUE,
            period_start      DATE        NOT NULL,
            period_end        DATE        NOT NULL,
            amount_minor      BIGINT      NOT NULL CHECK (amount_minor >= 0),
            currency          CHAR(3)     NOT NULL,
            status            TEXT        NOT NULL DEFAULT 'issued' CHECK (status IN ('issued', 'paid', 'void')),
            issued_at         DATE        NOT NULL DEFAULT CURRENT_DATE,
            due_at            DATE        NOT NULL,
            paid_at           DATE,
            payment_reference TEXT        CHECK (payment_reference IS NULL OR char_length(payment_reference) <= 120),
            notes             TEXT        CHECK (notes IS NULL OR char_length(notes) <= 1000),
            created_by        UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT subscription_invoice_period CHECK (period_end >= period_start),
            CONSTRAINT subscription_invoice_due CHECK (due_at >= issued_at),
            CONSTRAINT subscription_invoice_paid CHECK (status <> 'paid' OR paid_at IS NOT NULL)
        );
        CREATE INDEX idx_subscription_invoice_tenant ON subscription_invoice (tenant_id, issued_at DESC);
        CREATE INDEX idx_subscription_invoice_open ON subscription_invoice (due_at) WHERE status = 'issued';

        ALTER TABLE plan_version ENABLE ROW LEVEL SECURITY;
        ALTER TABLE plan_version FORCE ROW LEVEL SECURITY;
        CREATE POLICY platform_only ON plan_version FOR ALL
            USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')
            WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM');

        DO $outer$
        DECLARE
            t TEXT;
        BEGIN
            FOREACH t IN ARRAY ARRAY['tenant_subscription', 'subscription_invoice'] LOOP
                EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
                EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
                EXECUTE format(
                    $sql$CREATE POLICY tenant_or_platform ON %I FOR ALL
                        USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM'
                               OR tenant_id::text = current_setting('app.current_tenant_id', TRUE))
                        WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM'
                                    OR tenant_id::text = current_setting('app.current_tenant_id', TRUE))$sql$,
                    t);
            END LOOP;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                GRANT SELECT, INSERT, UPDATE ON plan_version, tenant_subscription, subscription_invoice TO logistics_app;
                GRANT USAGE ON SEQUENCE subscription_invoice_number_seq TO logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS subscription_invoice;
        DROP SEQUENCE IF EXISTS subscription_invoice_number_seq;
        DROP TABLE IF EXISTS tenant_subscription;
        DROP TABLE IF EXISTS plan_version;
        """
    )
