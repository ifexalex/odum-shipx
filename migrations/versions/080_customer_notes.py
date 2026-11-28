"""080 — Internal customer notes (Tenant Admin Phase 2, TC-10).

Adds ``customer_note`` so staff and admins can record internal context on a
customer profile (Customer 360). Tenant-scoped with canonical RLS and
``logistics_app`` grants.

Revision ID: 080
Revises: 079
"""

from alembic import op

revision = "080"
down_revision = "079"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE customer_note (
            id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id   UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            customer_id UUID        NOT NULL REFERENCES customer(id) ON DELETE CASCADE,
            author_id   UUID        REFERENCES tenant_user(id) ON DELETE SET NULL,
            body        TEXT        NOT NULL,
            created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_customer_note_tenant_customer
            ON customer_note (tenant_id, customer_id, created_at DESC);

        ALTER TABLE customer_note ENABLE ROW LEVEL SECURITY;
        ALTER TABLE customer_note FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON customer_note FOR ALL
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
                GRANT SELECT, INSERT, UPDATE, DELETE ON customer_note TO logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS customer_note;")
