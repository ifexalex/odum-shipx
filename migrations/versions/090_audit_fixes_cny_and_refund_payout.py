"""090 — Packing list CNY declared value & refund payout reference.

1. ``packing_list_item``: add ``declared_value_cny`` and ``declared_value_currency``
   so unit prices entered in ¥ CNY are never stored verbatim in ``declared_value_usd``.
2. ``refund_request``: add ``payout_reference`` and ``payout_notes`` to separate
   refund approval (``approved``) from actual bank disbursement (``processed``).

Revision ID: 090
Revises: 089
"""

from alembic import op

revision = "090"
down_revision = "089"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE packing_list_item
            ADD COLUMN IF NOT EXISTS declared_value_cny      DECIMAL(15, 2),
            ADD COLUMN IF NOT EXISTS declared_value_currency VARCHAR(3) NOT NULL DEFAULT 'CNY';

        ALTER TABLE refund_request
            ADD COLUMN IF NOT EXISTS payout_reference VARCHAR(120),
            ADD COLUMN IF NOT EXISTS payout_notes     TEXT;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE refund_request
            DROP COLUMN IF EXISTS payout_notes,
            DROP COLUMN IF EXISTS payout_reference;

        ALTER TABLE packing_list_item
            DROP COLUMN IF EXISTS declared_value_currency,
            DROP COLUMN IF EXISTS declared_value_cny;
        """
    )
