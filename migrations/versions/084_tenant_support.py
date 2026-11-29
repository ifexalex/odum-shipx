"""084 — Tenant suspensions, notes and contacts (platform audit Phase 2b, C-05, C-10).

1. ``tenant_suspension``: one row per suspension, with its reason category, the reason, when it takes effect and how it
   ended (``ended`` when lifted or overtaken by offboarding; ``cancelled`` when a scheduled one never started). A
   suspension can be scheduled for later (a grace period); the 15-minute ``platform_approvals`` job applies it
   when due. At most one open (scheduled or active) suspension per tenant. Before this, a suspension left only a
   platform audit row and the tenant's status (audit PA-18).
2. ``tenant_note``: internal notes platform staff keep about a tenant. Never shown to the tenant.
3. ``tenant_contact``: the people platform staff deal with at a tenant, each with a role; at most one is primary.

All three are platform-only (RLS ``platform_only``): the tenant reads none of them. They are the platform's records
about a tenant, not the tenant's data, so they are not in the tenant's data export; they are deleted with the tenant.

Revision ID: 084
Revises: 083
"""

from alembic import op

revision = "084"
down_revision = "083"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE tenant_suspension (
            id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id     UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            category      TEXT        NOT NULL CHECK (category IN (
                                          'non_payment', 'abuse', 'security', 'tenant_request', 'other')),
            reason        TEXT        NOT NULL CHECK (char_length(reason) BETWEEN 1 AND 2000),
            status        TEXT        NOT NULL CHECK (status IN ('scheduled', 'active', 'ended', 'cancelled')),
            effective_at  TIMESTAMPTZ NOT NULL,
            notify_tenant BOOLEAN     NOT NULL DEFAULT TRUE,
            requested_by  UUID        REFERENCES platform_user(id),
            requested_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            started_at    TIMESTAMPTZ,
            ended_at      TIMESTAMPTZ,
            ended_by      UUID        REFERENCES platform_user(id),
            end_reason    TEXT        CHECK (end_reason IN ('lifted', 'cancelled', 'offboarded', 'tenant_not_active')),
            CONSTRAINT tenant_suspension_active_started CHECK (status <> 'active' OR started_at IS NOT NULL),
            CONSTRAINT tenant_suspension_closed_ended CHECK (status NOT IN ('ended', 'cancelled') OR ended_at IS NOT NULL)
        );
        CREATE UNIQUE INDEX uq_tenant_suspension_open ON tenant_suspension (tenant_id)
            WHERE status IN ('scheduled', 'active');
        CREATE INDEX idx_tenant_suspension_due ON tenant_suspension (effective_at) WHERE status = 'scheduled';
        CREATE INDEX idx_tenant_suspension_tenant ON tenant_suspension (tenant_id, requested_at DESC);

        CREATE TABLE tenant_note (
            id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id  UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            body       TEXT        NOT NULL CHECK (char_length(body) BETWEEN 1 AND 5000),
            pinned     BOOLEAN     NOT NULL DEFAULT FALSE,
            author_id  UUID        REFERENCES platform_user(id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_tenant_note_tenant ON tenant_note (tenant_id, pinned DESC, created_at DESC);

        CREATE TABLE tenant_contact (
            id         UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id  UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            name       TEXT        NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200),
            role       TEXT        NOT NULL CHECK (role IN ('owner', 'billing', 'technical', 'operations', 'other')),
            email      TEXT        CHECK (email IS NULL OR char_length(email) <= 320),
            phone      TEXT        CHECK (phone IS NULL OR char_length(phone) <= 40),
            is_primary BOOLEAN     NOT NULL DEFAULT FALSE,
            notes      TEXT        CHECK (notes IS NULL OR char_length(notes) <= 1000),
            created_by UUID        REFERENCES platform_user(id),
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT tenant_contact_reachable CHECK (email IS NOT NULL OR phone IS NOT NULL)
        );
        CREATE UNIQUE INDEX uq_tenant_contact_primary ON tenant_contact (tenant_id) WHERE is_primary;
        CREATE INDEX idx_tenant_contact_tenant ON tenant_contact (tenant_id, is_primary DESC, name);

        DO $outer$
        DECLARE
            tbl TEXT;
        BEGIN
            FOREACH tbl IN ARRAY ARRAY['tenant_suspension', 'tenant_note', 'tenant_contact']
            LOOP
                EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tbl);
                EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tbl);
                EXECUTE format(
                    $sql$CREATE POLICY platform_only ON %I FOR ALL
                         USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')
                         WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')$sql$,
                    tbl
                );
            END LOOP;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                -- A suspension is history: closed, never deleted. Notes and contacts can be removed.
                GRANT SELECT, INSERT, UPDATE ON tenant_suspension TO logistics_app;
                REVOKE DELETE ON tenant_suspension FROM logistics_app;
                GRANT SELECT, INSERT, UPDATE, DELETE ON tenant_note, tenant_contact TO logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS tenant_contact")
    op.execute("DROP TABLE IF EXISTS tenant_note")
    op.execute("DROP TABLE IF EXISTS tenant_suspension")
