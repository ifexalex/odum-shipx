"""114 — CBM disputes after payment, and an outcome the customer can see (journey audit Phase 3d, CU-16, JD-8).

* ``tenant_policy_history.policy_key`` also allows ``cbm_dispute`` (``paid_window_days``, default 14 in
  ``shared.tenant_policies.POLICY_DEFAULTS``): a paid invoice can be disputed this many days after it was issued.
* ``cbm_dispute.total_before_ngn`` / ``total_after_ngn``: the invoice total before and after a ``resolved_adjusted``
  decision, so the invoice can show what the correction changed. ``NULL`` for disputes resolved before this migration.
* ``cbm_dispute.refund_request_id``: the ``cbm_correction`` refund the correction opened when it left the invoice
  overpaid, ``NULL`` when it opened none.

Revision ID: 114
Revises: 113
"""

from alembic import op

revision = "114"
down_revision = "113"
branch_labels = None
depends_on = None

_POLICY_KEYS_BEFORE = (
    "storage_fee",
    "refund_threshold_usd",
    "credit_defaults",
    "dispute_escalation",
    "reminder_days",
    "claims",
    "release_note",
)
_POLICY_KEYS_AFTER = (*_POLICY_KEYS_BEFORE, "cbm_dispute")


def _policy_key_check(keys: tuple[str, ...]) -> str:
    listed = ", ".join(f"'{key}'" for key in keys)
    return f"""
        ALTER TABLE tenant_policy_history DROP CONSTRAINT IF EXISTS tenant_policy_history_policy_key_check;
        ALTER TABLE tenant_policy_history
            ADD CONSTRAINT tenant_policy_history_policy_key_check CHECK (policy_key IN ({listed}));
    """


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE cbm_dispute
            ADD COLUMN total_before_ngn NUMERIC(14, 2),
            ADD COLUMN total_after_ngn NUMERIC(14, 2),
            ADD COLUMN refund_request_id UUID REFERENCES refund_request(id) ON DELETE SET NULL,
            ADD CONSTRAINT cbm_dispute_totals_together
                CHECK ((total_before_ngn IS NULL) = (total_after_ngn IS NULL))
        """
    )
    op.execute(_policy_key_check(_POLICY_KEYS_AFTER))


def downgrade() -> None:
    op.execute("DELETE FROM tenant_policy_history WHERE policy_key = 'cbm_dispute'")
    op.execute("DELETE FROM tenant_config WHERE config_key = 'cbm_dispute'")
    op.execute(_policy_key_check(_POLICY_KEYS_BEFORE))
    op.execute(
        """
        ALTER TABLE cbm_dispute
            DROP CONSTRAINT IF EXISTS cbm_dispute_totals_together,
            DROP COLUMN IF EXISTS refund_request_id,
            DROP COLUMN IF EXISTS total_after_ngn,
            DROP COLUMN IF EXISTS total_before_ngn
        """
    )
