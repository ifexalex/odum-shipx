"""083 — Tenant health (platform audit Phase 2a, C-08).

One row per tenant: a 0–100 score, its band (healthy, watch, at_risk) and the factors that lowered it, as a JSON list
the console shows beside the score. Recomputed hourly from ``tenant_metrics_daily`` and the tenant's limits by the usage
job (``services/scheduled/tenant_metrics.refresh_health``); the platform tenant list filters and sorts on it.
Counts and labels only. Deleted with the tenant.

Revision ID: 083
Revises: 082
"""

from alembic import op

revision = "083"
down_revision = "082"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE tenant_health (
            tenant_id   UUID        PRIMARY KEY REFERENCES tenant(id) ON DELETE CASCADE,
            score       INTEGER     NOT NULL CHECK (score BETWEEN 0 AND 100),
            band        TEXT        NOT NULL CHECK (band IN ('healthy', 'watch', 'at_risk')),
            factors     JSONB       NOT NULL DEFAULT '[]'::jsonb,
            computed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_tenant_health_band ON tenant_health (band, score);

        ALTER TABLE tenant_health ENABLE ROW LEVEL SECURITY;
        ALTER TABLE tenant_health FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_or_platform ON tenant_health FOR ALL
            USING (
                current_setting('app.current_tenant_id', TRUE) = 'PLATFORM'
                OR tenant_id::text = current_setting('app.current_tenant_id', TRUE)
            )
            WITH CHECK (
                current_setting('app.current_tenant_id', TRUE) = 'PLATFORM'
                OR tenant_id::text = current_setting('app.current_tenant_id', TRUE)
            );

        DO $outer$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON tenant_health TO logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS tenant_health")
