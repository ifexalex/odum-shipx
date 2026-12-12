"""116 — Finance reconciliation, unapplied DVA resolution links, and payment reversals.

Supports Tier 2 Finance Roles Phase 2:
  1. ``payment_reversal_request`` — maker-checker reversal workflow for recorded payments
     (accounting_staff requests; finance_manager/tenant_admin approves or rejects; non-admin
     approver cannot self-approve). Approving atomically inserts a negative reversing
     ``payment_record`` linked via ``reversal_of_payment_id`` and recalculates the invoice.
  2. ``payment_record.reversal_of_payment_id`` — nullable FK to the original ``payment_record``
     so reversing entries remain immutable double-entry ledger rows with a partial unique
     index preventing double-reversal of the same payment.
  3. ``dva_unapplied_receipt`` resolution columns — widens ``status`` to accept
     ``'allocated'``, ``'refunded'``, ``'dismissed'`` (keeping ``'open'`` and ``'resolved'``
     backward-compatible) and adds ``allocated_billing_id``, ``allocated_payment_id``, and
     ``refund_request_id`` (``ON DELETE SET NULL``).

Revision ID: 116
Revises: 115
"""

from alembic import op

revision = "116"
down_revision = "115"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Link reversing payment rows to their original payment_record
    op.execute(
        """
        ALTER TABLE payment_record
            ADD COLUMN IF NOT EXISTS reversal_of_payment_id UUID REFERENCES payment_record(id) ON DELETE SET NULL;

        CREATE UNIQUE INDEX IF NOT EXISTS idx_payment_record_reversal_of
            ON payment_record (tenant_id, reversal_of_payment_id)
            WHERE reversal_of_payment_id IS NOT NULL;
        """
    )

    # 2. Maker-checker payment reversal requests
    op.execute(
        """
        CREATE TABLE payment_reversal_request (
            id                   UUID          PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id            UUID          NOT NULL REFERENCES tenant(id) ON DELETE RESTRICT,
            payment_record_id    UUID          NOT NULL REFERENCES payment_record(id) ON DELETE RESTRICT,
            billing_id           UUID          NOT NULL REFERENCES billing(id) ON DELETE RESTRICT,
            amount_ngn           NUMERIC(15,2) NOT NULL CHECK (amount_ngn > 0),
            reason               TEXT          NOT NULL CHECK (char_length(btrim(reason)) BETWEEN 3 AND 1000),
            status               VARCHAR(30)   NOT NULL DEFAULT 'pending_approval'
                                               CHECK (status IN ('pending_approval', 'approved', 'rejected')),
            requested_by         UUID          NOT NULL REFERENCES tenant_user(id),
            approved_by          UUID          REFERENCES tenant_user(id),
            approved_at          TIMESTAMPTZ,
            rejection_reason     TEXT,
            reversing_payment_id UUID          REFERENCES payment_record(id) ON DELETE RESTRICT,
            created_at           TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
            updated_at           TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
            CHECK (status = 'pending_approval' OR approved_at IS NOT NULL)
        );
        """
    )

    op.execute(
        """
        CREATE INDEX idx_payment_reversal_tenant_status
            ON payment_reversal_request (tenant_id, status, created_at DESC);

        CREATE UNIQUE INDEX idx_payment_reversal_one_open_or_approved
            ON payment_reversal_request (tenant_id, payment_record_id)
            WHERE status IN ('pending_approval', 'approved');

        ALTER TABLE payment_reversal_request ENABLE ROW LEVEL SECURITY;
        ALTER TABLE payment_reversal_request FORCE ROW LEVEL SECURITY;

        CREATE POLICY tenant_isolation ON payment_reversal_request FOR ALL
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
                GRANT SELECT, INSERT, UPDATE, DELETE ON payment_reversal_request TO logistics_app;
                REVOKE TRUNCATE ON payment_reversal_request FROM logistics_app;
            END IF;
        END $outer$;
        """
    )

    # 3. Widen dva_unapplied_receipt for explicit allocation, refund, and dismissal tracking
    op.execute(
        """
        ALTER TABLE dva_unapplied_receipt
            DROP CONSTRAINT IF EXISTS dva_unapplied_receipt_status_check;

        ALTER TABLE dva_unapplied_receipt
            ADD CONSTRAINT dva_unapplied_receipt_status_check
            CHECK (status IN ('open', 'allocated', 'refunded', 'dismissed', 'resolved'));

        ALTER TABLE dva_unapplied_receipt
            ADD COLUMN IF NOT EXISTS allocated_billing_id UUID REFERENCES billing(id) ON DELETE SET NULL,
            ADD COLUMN IF NOT EXISTS allocated_payment_id UUID REFERENCES payment_record(id) ON DELETE SET NULL,
            ADD COLUMN IF NOT EXISTS refund_request_id    UUID REFERENCES refund_request(id) ON DELETE SET NULL;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE dva_unapplied_receipt
            DROP COLUMN IF EXISTS refund_request_id,
            DROP COLUMN IF EXISTS allocated_payment_id,
            DROP COLUMN IF EXISTS allocated_billing_id;

        ALTER TABLE dva_unapplied_receipt
            DROP CONSTRAINT IF EXISTS dva_unapplied_receipt_status_check;

        UPDATE dva_unapplied_receipt
           SET status = 'resolved'
         WHERE status IN ('allocated', 'refunded', 'dismissed');

        ALTER TABLE dva_unapplied_receipt
            ADD CONSTRAINT dva_unapplied_receipt_status_check
            CHECK (status IN ('open', 'resolved'));

        DROP TABLE IF EXISTS payment_reversal_request;

        DROP INDEX IF EXISTS idx_payment_record_reversal_of;
        ALTER TABLE payment_record DROP COLUMN IF EXISTS reversal_of_payment_id;
        """
    )
