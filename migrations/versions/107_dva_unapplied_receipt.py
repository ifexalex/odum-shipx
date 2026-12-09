"""107 — DVA transfers that could not be applied to an invoice (journey audit CU-01, Phase 0).

``dva_unapplied_receipt``: one row per inbound transfer to a customer's permanent DVA that the webhook could not put
on an invoice, or the part of one it could not. Before this, a transfer with no pending quote (a customer reusing the
saved account number, or the second half of a split payment) wrote only a platform-fee ledger row and returned: no
payment, no alert, and the invoice still showed as owed. Now every transfer ends as a payment, or as a row here plus a
staff alert.

``reason``:
  * ``no_quote``: the account had no pending quote when the money arrived.
  * ``invoices_settled``: the quoted invoices had nothing left to pay (settled some other way meanwhile).
  * ``invoice_not_payable``: a quoted invoice refused the payment (cancelled, waived, or its debt carried over).

Staff resolve a row once they have applied or returned the money (``status`` → ``resolved``, with who, when and a
note). Automatic allocation of these receipts waits on owner decision JD-1.

``UNIQUE (tenant_id, gateway_transaction_id)`` makes a redelivered webhook a no-op. Tenant RLS, same as
``customer_virtual_account``.

Revision ID: 107
Revises: 106
"""

from alembic import op

revision = "107"
down_revision = "106"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE dva_unapplied_receipt (
            id                     UUID          PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id              UUID          NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            customer_id            UUID          NOT NULL REFERENCES customer(id) ON DELETE CASCADE,
            virtual_account_id     UUID          REFERENCES customer_virtual_account(id) ON DELETE SET NULL,
            gateway_transaction_id TEXT          NOT NULL CHECK (char_length(gateway_transaction_id) BETWEEN 1 AND 200),
            payment_reference      TEXT,
            amount_ngn             NUMERIC(14,2) NOT NULL CHECK (amount_ngn > 0),
            reason                 TEXT          NOT NULL
                                   CHECK (reason IN ('no_quote', 'invoices_settled', 'invoice_not_payable')),
            detail                 TEXT,
            status                 TEXT          NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
            resolved_at            TIMESTAMPTZ,
            resolved_by            UUID,
            resolution_note        TEXT,
            created_at             TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
            updated_at             TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
            UNIQUE (tenant_id, gateway_transaction_id),
            CHECK (status = 'open' OR resolved_at IS NOT NULL)
        );
        CREATE INDEX idx_dva_unapplied_receipt_open ON dva_unapplied_receipt (tenant_id, status, created_at);

        ALTER TABLE dva_unapplied_receipt ENABLE ROW LEVEL SECURITY;
        ALTER TABLE dva_unapplied_receipt FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON dva_unapplied_receipt FOR ALL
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
                GRANT SELECT, INSERT, UPDATE, DELETE ON dva_unapplied_receipt TO logistics_app;
                REVOKE TRUNCATE ON dva_unapplied_receipt FROM logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS dva_unapplied_receipt;")
