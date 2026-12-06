"""098 — Card checkout in the platform fee ledger: the channel and Paystack's card fee passed on to the payer.

Card checkout now runs under the same fee rules as a DVA transfer (cost and monetization analysis gap 9,
``services/payment_release/card_checkout.py``): ODUM's verification fee and Paystack's card fee are charged on top, and
each card charge is recorded in ``platform_fee_ledger`` beside the DVA transfers.

1. ``platform_fee_ledger.channel``: ``dva`` (bank transfer to a customer's virtual account) or ``card`` (checkout).
   Existing rows are DVA transfers.
2. ``platform_fee_ledger.card_fee_ngn``: the card fee the payer was charged on top (0 for a DVA transfer). On an
   ODUM-managed charge it pays Paystack's fee out of ODUM's share.

Downgrade drops both columns (the card rows stay, indistinguishable from DVA rows).

Revision ID: 098
Revises: 097
"""

from alembic import op

revision = "098"
down_revision = "097"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE platform_fee_ledger
            ADD COLUMN channel TEXT NOT NULL DEFAULT 'dva' CHECK (channel IN ('dva', 'card')),
            ADD COLUMN card_fee_ngn NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (card_fee_ngn >= 0);
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE platform_fee_ledger
            DROP COLUMN IF EXISTS card_fee_ngn,
            DROP COLUMN IF EXISTS channel;
        """
    )
