"""109 — The customer completes their own refund (journey audit Phase 1c, owner decision JD-3).

Every refund opens on its own: an overpayment (``record_payment``), a CBM correction (``shared.billing_money``) or a
claim compensation (``services/claims``). Each opens ``pending_review`` with no way to pay it out, and staff collected
the customer's bank details by phone. Under JD-3 the customer chooses, once, between credit on the next invoice and a
transfer to a bank account they name (stored encrypted, ``shared.encryption``).

``refund_request.customer_choice_at``: when the customer made that choice. NULL means the refund still waits for them;
staff may still decide it without them. Set at creation when the customer files the refund themselves.

Revision ID: 109
Revises: 108
"""

from alembic import op

revision = "109"
down_revision = "108"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE refund_request ADD COLUMN customer_choice_at TIMESTAMPTZ;
        COMMENT ON COLUMN refund_request.customer_choice_at IS
            'When the customer chose credit or a bank refund (JD-3). NULL: the refund still waits for their choice.';
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE refund_request DROP COLUMN IF EXISTS customer_choice_at;")
