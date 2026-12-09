"""109 — Carryover billing lookup indexes (journey audit Phase 1b, CU-03 / CU-08).

Adds indexes on ``carryover_ledger(tenant_id, source_billing_id)`` and
``carryover_ledger(tenant_id, target_billing_id)`` to back the ``debt_moved_sql``
correlated EXISTS and ``_CUSTOMER_SUMMARY_SQL`` lateral join across billing stats,
customer summaries, receivables, reports, and GDPR erasure checks.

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
        CREATE INDEX IF NOT EXISTS idx_carryover_ledger_source_billing
            ON carryover_ledger (tenant_id, source_billing_id);
        CREATE INDEX IF NOT EXISTS idx_carryover_ledger_target_billing
            ON carryover_ledger (tenant_id, target_billing_id)
            WHERE target_billing_id IS NOT NULL;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS idx_carryover_ledger_target_billing;
        DROP INDEX IF EXISTS idx_carryover_ledger_source_billing;
        """
    )
