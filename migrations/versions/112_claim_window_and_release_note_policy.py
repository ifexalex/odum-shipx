"""112 — Damage claim window and release note validity become tenant policies (journey audit Phase 3a, CU-13, NS-04).

* ``damage_claim.late_reason``: why staff accepted a claim after the tenant's claim window closed (JD-5 A). A customer
  cannot file after the window; staff can, but only with a reason. ``NULL`` means the claim was on time.
* ``tenant_policy_history.policy_key`` also allows ``claims`` (``window_days``) and ``release_note``
  (``validity_days``). Defaults live in ``shared.tenant_policies.POLICY_DEFAULTS``, so no rows are written here.

Revision ID: 112
Revises: 111
"""

from alembic import op

revision = "112"
down_revision = "111"
branch_labels = None
depends_on = None

_POLICY_KEYS_BEFORE = ("storage_fee", "refund_threshold_usd", "credit_defaults", "dispute_escalation", "reminder_days")
_POLICY_KEYS_AFTER = (*_POLICY_KEYS_BEFORE, "claims", "release_note")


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
        ALTER TABLE damage_claim
            ADD COLUMN late_reason TEXT
                CHECK (late_reason IS NULL OR char_length(btrim(late_reason)) BETWEEN 1 AND 1000)
        """
    )
    op.execute(_policy_key_check(_POLICY_KEYS_AFTER))


def downgrade() -> None:
    op.execute("DELETE FROM tenant_policy_history WHERE policy_key IN ('claims', 'release_note')")
    op.execute("DELETE FROM tenant_config WHERE config_key IN ('claims', 'release_note')")
    op.execute(_policy_key_check(_POLICY_KEYS_BEFORE))
    op.execute("ALTER TABLE damage_claim DROP COLUMN IF EXISTS late_reason")
