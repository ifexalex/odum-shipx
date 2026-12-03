"""092 — The onboarding pipeline (platform audit Phase 5b, C-27, PA-21).

1. ``tenant_onboarding_request`` gains ``owner_id`` (the platform admin following the lead up), ``next_step`` (one line),
   ``stage_changed_at`` (when it entered its current stage) and ``provisioned_at``.
2. ``onboarding_request_stage``: one row per stage a lead has been in (``entered_at``, ``left_at``), so the console can
   show each lead's age in its stage and the median time leads spend in each, and the conversion rate. A trigger keeps
   it, ``stage_changed_at`` and ``provisioned_at`` in step whenever a lead is created or its status changes, from any
   code path (the console, or provisioning a tenant from the lead).
3. ``onboarding_request_note``: notes on a lead, newest first; append-only (an edit is a new note).

Backfill: each lead's current stage from ``reviewed_at`` (or ``created_at``, whichever is later), and its ``new`` stage
before that.

Both new tables are platform-only (no tenant column). ``logistics_app`` may insert and read notes but not change or
delete them, and may not delete stage history: the schema's default privileges (migration 059) would grant both, so
they are revoked.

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
        ALTER TABLE tenant_onboarding_request
            ADD COLUMN owner_id         UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            ADD COLUMN next_step        TEXT        CHECK (next_step IS NULL OR char_length(next_step) <= 300),
            ADD COLUMN stage_changed_at TIMESTAMPTZ,
            ADD COLUMN provisioned_at   TIMESTAMPTZ;
        UPDATE tenant_onboarding_request
        -- Never before the lead arrived (a review time earlier than creation is a clock or import artefact).
        SET stage_changed_at = GREATEST(COALESCE(reviewed_at, created_at), created_at),
            provisioned_at = CASE WHEN status = 'provisioned' THEN GREATEST(COALESCE(reviewed_at, created_at), created_at) END;
        ALTER TABLE tenant_onboarding_request
            ALTER COLUMN stage_changed_at SET DEFAULT NOW(),
            ALTER COLUMN stage_changed_at SET NOT NULL;
        CREATE INDEX idx_onboarding_request_owner ON tenant_onboarding_request (owner_id) WHERE owner_id IS NOT NULL;

        CREATE TABLE onboarding_request_stage (
            id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            request_id UUID        NOT NULL REFERENCES tenant_onboarding_request(id) ON DELETE CASCADE,
            status     TEXT        NOT NULL CHECK (status IN ('new', 'contacted', 'approved', 'rejected', 'provisioned')),
            entered_at TIMESTAMPTZ NOT NULL,
            left_at    TIMESTAMPTZ,
            CONSTRAINT onboarding_request_stage_order CHECK (left_at IS NULL OR left_at >= entered_at)
        );
        CREATE UNIQUE INDEX uq_onboarding_request_stage_open ON onboarding_request_stage (request_id) WHERE left_at IS NULL;
        CREATE INDEX idx_onboarding_request_stage_status ON onboarding_request_stage (status, entered_at);

        INSERT INTO onboarding_request_stage (request_id, status, entered_at, left_at)
        SELECT id, 'new', created_at, stage_changed_at FROM tenant_onboarding_request WHERE status <> 'new';
        INSERT INTO onboarding_request_stage (request_id, status, entered_at)
        SELECT id, status, stage_changed_at FROM tenant_onboarding_request;

        CREATE TABLE onboarding_request_note (
            id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            request_id UUID        NOT NULL REFERENCES tenant_onboarding_request(id) ON DELETE CASCADE,
            author_id  UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            body       TEXT        NOT NULL CHECK (char_length(body) BETWEEN 1 AND 2000),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_onboarding_request_note ON onboarding_request_note (request_id, created_at DESC);

        -- Keep the stage, its start and the provisioning time in step with the status, however it changes.
        CREATE OR REPLACE FUNCTION onboarding_request_stage_sync() RETURNS trigger
        LANGUAGE plpgsql AS $fn$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                INSERT INTO onboarding_request_stage (request_id, status, entered_at)
                VALUES (NEW.id, NEW.status, NEW.stage_changed_at);
                RETURN NEW;
            END IF;
            IF NEW.status IS DISTINCT FROM OLD.status THEN
                UPDATE onboarding_request_stage SET left_at = NOW() WHERE request_id = NEW.id AND left_at IS NULL;
                INSERT INTO onboarding_request_stage (request_id, status, entered_at) VALUES (NEW.id, NEW.status, NOW());
            END IF;
            RETURN NEW;
        END
        $fn$;

        CREATE OR REPLACE FUNCTION onboarding_request_stage_stamp() RETURNS trigger
        LANGUAGE plpgsql AS $fn$
        BEGIN
            IF NEW.status IS DISTINCT FROM OLD.status THEN
                NEW.stage_changed_at := NOW();
                IF NEW.status = 'provisioned' THEN
                    NEW.provisioned_at := NOW();
                END IF;
            END IF;
            RETURN NEW;
        END
        $fn$;

        CREATE TRIGGER onboarding_request_stage_stamp BEFORE UPDATE OF status ON tenant_onboarding_request
            FOR EACH ROW EXECUTE FUNCTION onboarding_request_stage_stamp();
        CREATE TRIGGER onboarding_request_stage_sync AFTER INSERT OR UPDATE OF status ON tenant_onboarding_request
            FOR EACH ROW EXECUTE FUNCTION onboarding_request_stage_sync();

        ALTER TABLE onboarding_request_stage ENABLE ROW LEVEL SECURITY;
        ALTER TABLE onboarding_request_stage FORCE ROW LEVEL SECURITY;
        CREATE POLICY platform_only ON onboarding_request_stage FOR ALL
            USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')
            WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM');
        ALTER TABLE onboarding_request_note ENABLE ROW LEVEL SECURITY;
        ALTER TABLE onboarding_request_note FORCE ROW LEVEL SECURITY;
        CREATE POLICY platform_only ON onboarding_request_note FOR ALL
            USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')
            WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM');

        DO $outer$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                GRANT SELECT, INSERT, UPDATE ON onboarding_request_stage TO logistics_app;
                GRANT SELECT, INSERT ON onboarding_request_note TO logistics_app;
                -- Default privileges (migration 059) would grant the rest; history and notes are not rewritten.
                REVOKE DELETE, TRUNCATE ON onboarding_request_stage FROM logistics_app;
                REVOKE UPDATE, DELETE, TRUNCATE ON onboarding_request_note FROM logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TRIGGER IF EXISTS onboarding_request_stage_sync ON tenant_onboarding_request;
        DROP TRIGGER IF EXISTS onboarding_request_stage_stamp ON tenant_onboarding_request;
        DROP FUNCTION IF EXISTS onboarding_request_stage_sync();
        DROP FUNCTION IF EXISTS onboarding_request_stage_stamp();
        DROP TABLE IF EXISTS onboarding_request_note;
        DROP TABLE IF EXISTS onboarding_request_stage;
        DROP INDEX IF EXISTS idx_onboarding_request_owner;
        ALTER TABLE tenant_onboarding_request
            DROP COLUMN provisioned_at, DROP COLUMN stage_changed_at, DROP COLUMN next_step, DROP COLUMN owner_id;
        """
    )
