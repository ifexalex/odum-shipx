"""095 — Default notification templates at platform level (platform audit Phase 5c, C-35, PA-19, FR-TN-016).

``platform_notification_template``: ShipX's own wording for a notification event on one channel, which every tenant
uses until it writes its own (``notification_template``). One row per event and channel: the SMS text, the email body
and subject, or for WhatsApp the name of a Meta-approved template. No row means the built-in text in
``services/notification/service.py``. Resolution, at send time: the tenant's template, else the platform default, else
the built-in (``shared/notifications``).

Platform-only RLS (no tenant column). ``logistics_app`` may delete a row: that is how a default is reset to the
built-in text.

Revision ID: 095
Revises: 094
"""

from alembic import op

revision = "095"
down_revision = "094"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE platform_notification_template (
            id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            event_type    TEXT        NOT NULL CHECK (event_type ~ '^[a-z][a-z0-9_]{1,99}$'),
            channel       TEXT        NOT NULL CHECK (channel IN ('sms', 'email', 'whatsapp')),
            template_body TEXT        NOT NULL CHECK (char_length(template_body) BETWEEN 1 AND 20000),
            subject       TEXT        CHECK (subject IS NULL OR char_length(subject) <= 500),
            updated_by    UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            UNIQUE (event_type, channel)
        );

        ALTER TABLE platform_notification_template ENABLE ROW LEVEL SECURITY;
        ALTER TABLE platform_notification_template FORCE ROW LEVEL SECURITY;
        CREATE POLICY platform_only ON platform_notification_template FOR ALL
            USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')
            WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM');

        DO $outer$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON platform_notification_template TO logistics_app;
                REVOKE TRUNCATE ON platform_notification_template FROM logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS platform_notification_template;")
