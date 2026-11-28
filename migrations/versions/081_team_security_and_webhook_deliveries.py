"""081 — Team security metadata and webhook delivery log (Tenant Admin Phase 3, TC-12, TC-13, TC-16).

Changes:
  - ``tenant_user``: adds ``last_sign_in_at`` and ``mfa_enrolled`` columns so
    admins can audit sign-in recency and MFA coverage (TC-12, TC-13, D6).
  - ``webhook_delivery``: stores every outbound webhook attempt with status,
    HTTP code, latency, error message, retry schedule, and PII-free payload
    for retries and auto-pause streak tracking (TC-16).

Revision ID: 081
Revises: 080
"""

from alembic import op

revision = "081"
down_revision = "080"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE tenant_user
            ADD COLUMN IF NOT EXISTS last_sign_in_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS mfa_enrolled    BOOLEAN NOT NULL DEFAULT FALSE;

        CREATE TABLE webhook_delivery (
            id              UUID         PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID         NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            event_type      VARCHAR(64)  NOT NULL,
            endpoint_host   VARCHAR(255) NOT NULL,
            endpoint_url    TEXT         NOT NULL,
            payload         JSONB        NOT NULL DEFAULT '{}'::jsonb,
            attempt_number  INTEGER      NOT NULL DEFAULT 1,
            status_code     INTEGER,
            latency_ms      INTEGER,
            error_message   TEXT,
            status          VARCHAR(20)  NOT NULL CHECK (status IN ('delivered', 'retrying', 'failed', 'exhausted')),
            next_retry_at   TIMESTAMPTZ,
            delivered_at    TIMESTAMPTZ,
            created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_webhook_delivery_tenant_created
            ON webhook_delivery (tenant_id, created_at DESC);
        CREATE INDEX idx_webhook_delivery_due_retries
            ON webhook_delivery (next_retry_at)
            WHERE status = 'retrying' AND next_retry_at IS NOT NULL;

        ALTER TABLE webhook_delivery ENABLE ROW LEVEL SECURITY;
        ALTER TABLE webhook_delivery FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON webhook_delivery FOR ALL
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
                GRANT SELECT, INSERT, UPDATE, DELETE ON webhook_delivery TO logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS webhook_delivery;
        ALTER TABLE tenant_user
            DROP COLUMN IF EXISTS mfa_enrolled,
            DROP COLUMN IF EXISTS last_sign_in_at;
        """
    )
