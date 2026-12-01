"""085 — Paystack Dedicated Virtual Accounts & Platform Fee Ledger (Track 2).

1. ``customer_virtual_account``: permanent per-customer Paystack DVA (NUBAN)
   for ODUM-Managed (Option S1) and Enterprise BYO-Paystack (Option E1), with
   active quote state for dynamic per-invoice or bundled flat splits.
2. ``platform_fee_ledger``: platform-only audit & revenue ledger recording
   ODUM verification fees collected or split-tampering incidents on Enterprise
   BYO-Paystack DVAs.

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
        CREATE TABLE customer_virtual_account (
            id                           UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id                    UUID           NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            customer_id                  UUID           NOT NULL REFERENCES customer(id) ON DELETE CASCADE,
            provider_mode                TEXT           NOT NULL CHECK (provider_mode IN ('odum_managed', 'byo_paystack')),
            paystack_customer_code       TEXT           NOT NULL,
            account_number               TEXT           NOT NULL,
            account_name                 TEXT           NOT NULL,
            bank_name                    TEXT           NOT NULL,
            bank_slug                    TEXT           NOT NULL,
            paystack_dva_id              BIGINT,
            active_split_code            TEXT,
            pending_billing_ids          JSONB          NOT NULL DEFAULT '[]'::jsonb,
            pending_invoice_subtotal_ngn NUMERIC(14,2),
            pending_verification_fee_ngn NUMERIC(14,2),
            pending_total_ngn            NUMERIC(14,2),
            pending_quoted_at            TIMESTAMPTZ,
            is_active                    BOOLEAN        NOT NULL DEFAULT TRUE,
            created_at                   TIMESTAMPTZ    NOT NULL DEFAULT NOW(),
            updated_at                   TIMESTAMPTZ    NOT NULL DEFAULT NOW()
        );
        CREATE UNIQUE INDEX uq_customer_va_active
            ON customer_virtual_account (tenant_id, customer_id, provider_mode)
            WHERE is_active = TRUE;
        CREATE UNIQUE INDEX uq_customer_va_nuban
            ON customer_virtual_account (account_number, bank_slug)
            WHERE is_active = TRUE;
        CREATE INDEX idx_customer_va_tenant
            ON customer_virtual_account (tenant_id, customer_id);

        ALTER TABLE customer_virtual_account ENABLE ROW LEVEL SECURITY;
        ALTER TABLE customer_virtual_account FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON customer_virtual_account FOR ALL
            USING (
                current_setting('app.current_tenant_id', TRUE) = 'PLATFORM'
                OR tenant_id::text = current_setting('app.current_tenant_id', TRUE)
            )
            WITH CHECK (
                current_setting('app.current_tenant_id', TRUE) = 'PLATFORM'
                OR tenant_id::text = current_setting('app.current_tenant_id', TRUE)
            );

        CREATE TABLE platform_fee_ledger (
            id                       UUID           PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id                UUID           NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            billing_id               UUID           REFERENCES billing(id) ON DELETE SET NULL,
            gateway_transaction_id   TEXT           NOT NULL,
            provider_mode            TEXT           NOT NULL CHECK (provider_mode IN ('odum_managed', 'byo_paystack')),
            invoice_amount_ngn       NUMERIC(14,2)  NOT NULL,
            expected_fee_ngn         NUMERIC(14,2)  NOT NULL,
            collected_fee_ngn        NUMERIC(14,2)  NOT NULL DEFAULT 0,
            paystack_subaccount_code TEXT,
            status                   TEXT           NOT NULL CHECK (
                status IN ('collected', 'split_tampered', 'billed_to_tenant', 'waived')
            ),
            notes                    TEXT,
            created_at               TIMESTAMPTZ    NOT NULL DEFAULT NOW()
        );
        CREATE UNIQUE INDEX uq_platform_fee_ledger_gateway_tx
            ON platform_fee_ledger (gateway_transaction_id);
        CREATE INDEX idx_platform_fee_ledger_tenant
            ON platform_fee_ledger (tenant_id, created_at DESC);
        CREATE INDEX idx_platform_fee_ledger_tampered
            ON platform_fee_ledger (status, created_at DESC)
            WHERE status = 'split_tampered';

        ALTER TABLE platform_fee_ledger ENABLE ROW LEVEL SECURITY;
        ALTER TABLE platform_fee_ledger FORCE ROW LEVEL SECURITY;
        CREATE POLICY platform_only ON platform_fee_ledger FOR ALL
            USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')
            WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM');

        DO $outer$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                GRANT SELECT, INSERT, UPDATE ON customer_virtual_account TO logistics_app;
                GRANT SELECT, INSERT, UPDATE ON platform_fee_ledger TO logistics_app;
                REVOKE DELETE ON platform_fee_ledger FROM logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS platform_fee_ledger;")
    op.execute("DROP TABLE IF EXISTS customer_virtual_account;")
