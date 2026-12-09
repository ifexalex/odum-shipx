"""108 — A DVA transfer with no quote pays the oldest invoices; its fee is billed to the tenant (journey audit Phase 1a).

Owner decision JD-1 (2026-12-08): a transfer to a customer's permanent DVA that matches no quote pays the customer's
oldest unpaid invoices, and anything left over becomes credit. ODUM's verification fee is still due on it: an
ODUM-managed account with no quote settles the whole transfer to the tenant's subaccount, so the fee cannot come out
through Paystack, and it is billed to the tenant on its next ShipX invoice instead.

1. ``platform_fee_ledger.customer_credit_ngn``: what the transfer was worth to the customer's invoices (the transfer
   less the fee it carried). Written once, at the first delivery, so a redelivered webhook resumes from the same figure
   whatever has changed on the invoices since. NULL on rows written before this migration.
2. ``usage_charge.kind`` gains ``dva_fee``: one charge per tenant and month for the fees of that month's
   ``billed_to_tenant`` ledger rows (``usage_billing.close_dva_fees``).
3. ``dva_unapplied_receipt.reason`` gains ``no_open_invoice`` (nothing payable to put it on) and ``below_fee`` (an
   unquoted transfer no larger than the fee). The Phase 0 reasons stay valid for the rows that carry them.

Revision ID: 108
Revises: 107
"""

from alembic import op

revision = "108"
down_revision = "107"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE platform_fee_ledger
            ADD COLUMN customer_credit_ngn NUMERIC(14,2) CHECK (customer_credit_ngn IS NULL OR customer_credit_ngn >= 0);

        ALTER TABLE usage_charge DROP CONSTRAINT usage_charge_kind_check;
        ALTER TABLE usage_charge ADD CONSTRAINT usage_charge_kind_check CHECK (kind IN ('message_overage', 'dva_fee'));

        ALTER TABLE dva_unapplied_receipt DROP CONSTRAINT dva_unapplied_receipt_reason_check;
        ALTER TABLE dva_unapplied_receipt ADD CONSTRAINT dva_unapplied_receipt_reason_check CHECK (
            reason IN ('no_quote', 'invoices_settled', 'invoice_not_payable', 'no_open_invoice', 'below_fee')
        );
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DELETE FROM usage_charge WHERE kind = 'dva_fee';  -- invoices keep their line items (a copy)
        ALTER TABLE usage_charge DROP CONSTRAINT usage_charge_kind_check;
        ALTER TABLE usage_charge ADD CONSTRAINT usage_charge_kind_check CHECK (kind IN ('message_overage'));

        UPDATE dva_unapplied_receipt SET reason = 'no_quote' WHERE reason IN ('no_open_invoice', 'below_fee');
        ALTER TABLE dva_unapplied_receipt DROP CONSTRAINT dva_unapplied_receipt_reason_check;
        ALTER TABLE dva_unapplied_receipt ADD CONSTRAINT dva_unapplied_receipt_reason_check CHECK (
            reason IN ('no_quote', 'invoices_settled', 'invoice_not_payable')
        );

        ALTER TABLE platform_fee_ledger DROP COLUMN customer_credit_ngn;
        """
    )
