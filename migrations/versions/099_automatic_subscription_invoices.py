"""099 — Automatic subscription invoices in naira, paid through ODUM's Paystack (supersedes decision D1).

Until now subscription invoices were raised outside ShipX and recorded by a platform admin (platform audit decision D1).
The owner decided on 2026-12-06 (cost and monetization analysis) that ShipX issues them itself, in naira, and the tenant
pays on its Plan page; recording an invoice by hand stays for anything paid outside Paystack.

``subscription_invoice`` gains:

1. ``source``: ``manual`` (recorded by an admin, every existing row) or ``auto`` (issued by the hourly billing job).
2. ``plan_version_id``: the version an automatic invoice charged for (NULL for manual ones).
3. ``line_items``: what the invoice is made of, ``[{"kind", "description", "amount_minor"}]``; the plan line now,
   message overage and add-ons in later phases. Manual invoices keep ``[]``.
4. A unique index on ``(tenant_id, period_start)`` for automatic invoices, void ones included: the job is idempotent,
   and an automatic invoice an admin voided is not issued again.

Downgrade drops the index and the columns; automatic invoices stay, indistinguishable from manual ones.

Revision ID: 099
Revises: 098
"""

from alembic import op

revision = "099"
down_revision = "098"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE subscription_invoice
            ADD COLUMN source          TEXT  NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'auto')),
            ADD COLUMN plan_version_id UUID  REFERENCES plan_version(id) ON DELETE SET NULL,
            ADD COLUMN line_items      JSONB NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(line_items) = 'array');
        CREATE UNIQUE INDEX uq_subscription_invoice_auto_period
            ON subscription_invoice (tenant_id, period_start) WHERE source = 'auto';
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS uq_subscription_invoice_auto_period;
        ALTER TABLE subscription_invoice
            DROP COLUMN IF EXISTS line_items,
            DROP COLUMN IF EXISTS plan_version_id,
            DROP COLUMN IF EXISTS source;
        """
    )
