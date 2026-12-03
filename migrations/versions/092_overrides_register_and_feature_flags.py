"""092 — Overrides register and feature flags (platform audit Phase 4c, C-15, C-16, PA-19).

1. ``tenant_limit_override``: one row per override of one plan limit (seats, containers a month, storage, warehouses or
   messages a month) for one tenant, with the value, a reason, an
   expiry (required) and who set it. ``active`` until it expires (``lapsed``, set by the 15-minute
   ``platform_approvals`` job and audited), is removed (``removed``) or is replaced by a newer one for the same
   dimension (``replaced``). At most one active row per tenant and dimension. An expired row stops counting at once:
   ``shared/tier_limits`` reads only active rows whose ``expires_at`` is in the future.

   The ``quota_override:{tenant_id}`` platform settings it replaces are moved in, one row per dimension, with the reason
   "Set before overrides needed a reason" and an expiry 90 days from the migration, then deleted. Review them: each one
   lapses on that date unless renewed.
2. ``feature_flag``: a flag's key, description, global default and per-plan values (``plan_values``, tier → on/off).
   ``feature_flag_tenant``: a tenant's own value for a flag, with a reason. A tenant's value wins over its plan's,
   which wins over the default (``shared/feature_flags``).

Overrides and tenant flag values are the tenant's own (``tenant_or_platform``); the flag catalogue is platform-only.

Revision ID: 092
Revises: 091
"""

from alembic import op

revision = "092"
down_revision = "091"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE tenant_limit_override (
            id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id   UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            dimension   TEXT        NOT NULL CHECK (dimension IN (
                            'users', 'containers_per_month', 'storage_gb', 'warehouses', 'messages_per_month')),
            value       NUMERIC     NOT NULL CHECK (value >= 0),
            reason      TEXT        NOT NULL CHECK (char_length(reason) BETWEEN 1 AND 500),
            expires_at  TIMESTAMPTZ NOT NULL,
            status      TEXT        NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'lapsed', 'removed', 'replaced')),
            created_by  UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            ended_at    TIMESTAMPTZ,
            ended_by    UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            end_reason  TEXT        CHECK (end_reason IS NULL OR char_length(end_reason) <= 500),
            CONSTRAINT tenant_limit_override_ended CHECK (status = 'active' OR ended_at IS NOT NULL)
        );
        CREATE UNIQUE INDEX uq_tenant_limit_override_active ON tenant_limit_override (tenant_id, dimension)
            WHERE status = 'active';
        CREATE INDEX idx_tenant_limit_override_expiry ON tenant_limit_override (expires_at) WHERE status = 'active';
        CREATE INDEX idx_tenant_limit_override_tenant ON tenant_limit_override (tenant_id, created_at DESC);

        INSERT INTO tenant_limit_override (tenant_id, dimension, value, reason, expires_at)
        SELECT t.id, d.key, (d.value #>> '{}')::numeric,
               'Set before overrides needed a reason (moved from the settings by migration 092)',
               NOW() + INTERVAL '90 days'
        FROM platform_settings s
        JOIN tenant t ON t.id::text = substring(s.key FROM length('quota_override:') + 1)
        CROSS JOIN LATERAL jsonb_each(CASE WHEN jsonb_typeof(s.value) = 'object' THEN s.value ELSE '{}'::jsonb END) AS d
        WHERE s.key LIKE 'quota_override:%'
          AND d.key IN ('users', 'containers_per_month', 'storage_gb', 'warehouses', 'messages_per_month')
          AND jsonb_typeof(d.value) = 'number'
          AND (d.value #>> '{}')::numeric >= 0;
        DELETE FROM platform_settings WHERE key LIKE 'quota_override:%';

        CREATE TABLE feature_flag (
            key             TEXT        PRIMARY KEY CHECK (key ~ '^[a-z][a-z0-9_]{2,59}$'),
            description     TEXT        NOT NULL CHECK (char_length(description) BETWEEN 1 AND 300),
            default_enabled BOOLEAN     NOT NULL DEFAULT FALSE,
            plan_values     JSONB       NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(plan_values) = 'object'),
            created_by      UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_by      UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        CREATE TABLE feature_flag_tenant (
            flag_key   TEXT        NOT NULL REFERENCES feature_flag(key) ON DELETE CASCADE,
            tenant_id  UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            enabled    BOOLEAN     NOT NULL,
            reason     TEXT        NOT NULL CHECK (char_length(reason) BETWEEN 1 AND 500),
            set_by     UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            set_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (flag_key, tenant_id)
        );
        CREATE INDEX idx_feature_flag_tenant_tenant ON feature_flag_tenant (tenant_id);

        ALTER TABLE feature_flag ENABLE ROW LEVEL SECURITY;
        ALTER TABLE feature_flag FORCE ROW LEVEL SECURITY;
        CREATE POLICY platform_only ON feature_flag FOR ALL
            USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')
            WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM');

        DO $outer$
        DECLARE
            t TEXT;
        BEGIN
            FOREACH t IN ARRAY ARRAY['tenant_limit_override', 'feature_flag_tenant'] LOOP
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
                GRANT SELECT, INSERT, UPDATE ON tenant_limit_override TO logistics_app;
                -- The schema's default privileges (migration 059) give the app every privilege on a new table; an
                -- override is history, so take DELETE back. Tenant deletion still removes the rows: a foreign-key
                -- cascade runs as the table owner.
                REVOKE DELETE, TRUNCATE ON tenant_limit_override FROM logistics_app;
                GRANT SELECT, INSERT, UPDATE, DELETE ON feature_flag, feature_flag_tenant TO logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS feature_flag_tenant;
        DROP TABLE IF EXISTS feature_flag;

        INSERT INTO platform_settings (key, value)
        SELECT 'quota_override:' || tenant_id::text, jsonb_object_agg(dimension, value)
        FROM tenant_limit_override
        WHERE status = 'active' AND expires_at > NOW()
        GROUP BY tenant_id
        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW();
        DROP TABLE IF EXISTS tenant_limit_override;
        """
    )
