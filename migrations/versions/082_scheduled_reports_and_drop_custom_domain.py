"""082 — Scheduled reports and drop unused tenant.custom_domain (Tenant Admin Phase 4, TC-19, D8).

Changes:
  - Creates ``scheduled_report`` table for automated weekly/monthly report email
    digests to tenant admins, with canonical RLS and ``logistics_app`` grants.
  - Drops unused ``tenant.custom_domain`` column per owner decision D8.

Revision ID: 082
Revises: 081
"""

from alembic import op

revision = "082"
down_revision = "081"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE scheduled_report (
            id                  UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id           UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            report_kind         VARCHAR(40) NOT NULL CHECK (
                report_kind IN ('summary', 'receivables', 'sla', 'team', 'claims_refunds', 'storage_fees')
            ),
            frequency           VARCHAR(20) NOT NULL DEFAULT 'weekly' CHECK (frequency IN ('weekly', 'monthly')),
            recipient_user_ids  UUID[]      NOT NULL DEFAULT '{}',
            enabled             BOOLEAN     NOT NULL DEFAULT TRUE,
            last_sent_at        TIMESTAMPTZ,
            created_by          UUID        REFERENCES tenant_user(id) ON DELETE SET NULL,
            created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_scheduled_report_tenant_enabled
            ON scheduled_report (tenant_id, enabled);

        ALTER TABLE scheduled_report ENABLE ROW LEVEL SECURITY;
        ALTER TABLE scheduled_report FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON scheduled_report FOR ALL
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
                GRANT SELECT, INSERT, UPDATE, DELETE ON scheduled_report TO logistics_app;
            END IF;
        END $outer$;

        ALTER TABLE tenant DROP COLUMN IF EXISTS custom_domain;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE tenant ADD COLUMN IF NOT EXISTS custom_domain VARCHAR(255);
        DROP TABLE IF EXISTS scheduled_report;
        """
    )
