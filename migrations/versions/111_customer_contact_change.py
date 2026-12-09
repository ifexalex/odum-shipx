"""111 — A customer's phone or WhatsApp change waits for a code sent to the new number (journey audit CU-22, Phase 2d).

A customer could change their phone or WhatsApp number on the Account page with no confirmation, and nobody was told.
The phone matters: public tracking checks it to prove ownership, and pickup codes are sent to it.

``customer_contact_change``: one pending change per customer. The customer asks for a change; a six digit code goes to
the new number; the change applies only when they enter it, and then the old number and the email are told.

* ``code_hash`` is an HMAC under ``PICKUP_CODE_PEPPER`` bound to the row id (``shared.pickup_code``), never the code.
* ``expires_at`` is ten minutes after the request; ``failed_attempts`` stops guessing after five wrong codes.
* ``consumed_at`` is set when the change is applied. A new request deletes the customer's earlier pending ones, so the
  partial unique index holds at most one live row per customer.

Tenant RLS, same as ``dva_unapplied_receipt``.

Revision ID: 111
Revises: 110
"""

from alembic import op

revision = "111"
down_revision = "110"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE customer_contact_change (
            id              UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            customer_id     UUID        NOT NULL REFERENCES customer(id) ON DELETE CASCADE,
            field           TEXT        NOT NULL CHECK (field IN ('phone', 'whatsapp')),
            new_value       TEXT        NOT NULL CHECK (char_length(new_value) BETWEEN 4 AND 32),
            code_hash       TEXT        NOT NULL CHECK (char_length(code_hash) = 64),
            expires_at      TIMESTAMPTZ NOT NULL,
            failed_attempts INTEGER     NOT NULL DEFAULT 0 CHECK (failed_attempts >= 0),
            consumed_at     TIMESTAMPTZ,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        CREATE UNIQUE INDEX uq_customer_contact_change_pending
            ON customer_contact_change (tenant_id, customer_id) WHERE consumed_at IS NULL;

        ALTER TABLE customer_contact_change ENABLE ROW LEVEL SECURITY;
        ALTER TABLE customer_contact_change FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON customer_contact_change FOR ALL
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
                -- Registered in shared.tenant_data.TENANT_TABLES, so 90-day offboarding cleanup
                -- (data_cleanup._delete_tenant) runs DELETE as logistics_app.
                GRANT SELECT, INSERT, UPDATE, DELETE ON customer_contact_change TO logistics_app;
                REVOKE TRUNCATE ON customer_contact_change FROM logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS customer_contact_change;")
