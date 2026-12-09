"""110 — The customer completes their own refund (journey audit Phase 1c, owner decision JD-3).

Every refund opens on its own: an overpayment (``record_payment``), a CBM correction (``shared.billing_money``) or a
claim compensation (``services/claims``). Each opens ``pending_review`` with no way to pay it out, and staff collected
the customer's bank details by phone. Under JD-3 the customer chooses, once, between credit on the next invoice and a
transfer to a bank account they name (stored encrypted, ``shared.encryption``).

``refund_request.customer_choice_at``: when the customer made that choice. NULL means the refund still waits for them;
staff may still decide it without them. Set at creation when the customer files the refund themselves.

``refund_request.settled_billing_ngn``: the exact amount deducted from ``billing.amount_paid_ngn`` when an overpayment
or CBM-correction refund is approved, so rejecting an ``approved`` refund before disbursement restores the invoice
atomically without stranding customer funds.

``idx_refund_request_tenant_billing``: partial index backing ``GET /v1/refunds?billing_id=...`` and overpayment cap
lookups per invoice.

Revision ID: 110
Revises: 109
"""

from alembic import op

revision = "110"
down_revision = "109"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE refund_request
            ADD COLUMN IF NOT EXISTS customer_choice_at TIMESTAMPTZ,
            ADD COLUMN IF NOT EXISTS settled_billing_ngn NUMERIC(12, 2);
        COMMENT ON COLUMN refund_request.customer_choice_at IS
            'When the customer chose credit or a bank refund (JD-3). NULL: the refund still waits for their choice.';
        COMMENT ON COLUMN refund_request.settled_billing_ngn IS
            'Exact amount deducted from billing.amount_paid_ngn on approval, reversed if rejected before payout.';
        CREATE INDEX IF NOT EXISTS idx_refund_request_tenant_billing
            ON refund_request (tenant_id, billing_id)
            WHERE billing_id IS NOT NULL;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS idx_refund_request_tenant_billing;
        ALTER TABLE refund_request
            DROP COLUMN IF EXISTS settled_billing_ngn,
            DROP COLUMN IF EXISTS customer_choice_at;
        """
    )
