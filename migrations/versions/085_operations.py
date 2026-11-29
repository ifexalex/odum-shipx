"""085 — Operations: queued manual job runs and daily delivery counts (platform audit Phase 3a, C-17, C-19).

1. ``job_run`` can be ``queued``: a manual re-run asked for from the console (``data_cleanup``, approved by a second
   admin) is recorded first, then started through the cloud's job trigger, and the run claims its queued row when it
   starts. ``requested_by`` is the platform admin who asked (the approval and the platform audit log record who
   agreed). A run that never starts is closed as ``failed`` by the request, with the reason.
2. ``notification_delivery_daily``: notifications per tenant, UTC day, channel, provider, status and failure reason,
   counts only. The hourly usage job fills it from ``notification_log`` in each tenant's own RLS scope (the platform
   cannot read ``notification_log``, whose rows hold message bodies and recipient names). Failure reasons are stored
   with anything shaped like a phone number or an email address removed. Platform-only: tenants have their own
   delivery log.

Revision ID: 085
Revises: 084
"""

from alembic import op

revision = "085"
down_revision = "084"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE job_run DROP CONSTRAINT job_run_status_check;
        ALTER TABLE job_run ADD CONSTRAINT job_run_status_check
            CHECK (status IN ('queued', 'running', 'succeeded', 'failed'));
        ALTER TABLE job_run ADD COLUMN requested_by UUID REFERENCES platform_user(id) ON DELETE SET NULL;
        -- A queued run has not started: its started_at is when it was asked for, until the run claims it.
        CREATE INDEX idx_job_run_open ON job_run (job) WHERE status IN ('queued', 'running');

        CREATE TABLE notification_delivery_daily (
            tenant_id   UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            metric_date DATE        NOT NULL,
            channel     TEXT        NOT NULL CHECK (channel IN ('sms', 'email', 'whatsapp')),
            provider    TEXT        NOT NULL DEFAULT '',
            status      TEXT        NOT NULL,
            reason      TEXT        NOT NULL DEFAULT '',
            count       INTEGER     NOT NULL CHECK (count >= 0),
            computed_at TIMESTAMPTZ NOT NULL,
            PRIMARY KEY (tenant_id, metric_date, channel, provider, status, reason)
        );
        CREATE INDEX idx_notification_delivery_daily_date ON notification_delivery_daily (metric_date);

        ALTER TABLE notification_delivery_daily ENABLE ROW LEVEL SECURITY;
        ALTER TABLE notification_delivery_daily FORCE ROW LEVEL SECURITY;
        CREATE POLICY platform_only ON notification_delivery_daily FOR ALL
            USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')
            WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM');

        DO $outer$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON notification_delivery_daily TO logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS notification_delivery_daily;

        DROP INDEX IF EXISTS idx_job_run_open;
        ALTER TABLE job_run DROP COLUMN IF EXISTS requested_by;
        DELETE FROM job_run WHERE status = 'queued';
        ALTER TABLE job_run DROP CONSTRAINT job_run_status_check;
        ALTER TABLE job_run ADD CONSTRAINT job_run_status_check CHECK (status IN ('running', 'succeeded', 'failed'));
        """
    )
