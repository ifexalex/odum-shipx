"""091 — Trials and dunning (platform audit Phase 4b, C-04, C-14; decision D8).

1. ``tenant_subscription`` gains the trial: status ``trialing`` (until ``trial_ends_at``) and ``expired`` (a trial that
   ended without converting, or was cancelled while a trial). ``trial_reminders_sent`` counts the reminders sent (7 days
   and 1 day before the end), so each goes once; ``converted_at`` records when a trial became a paid subscription.
   The trial lives on the subscription, not on ``tenant.status``: a tenant on trial is an active tenant, and every
   ``tenant.status = 'active'`` check across the app stays right.
2. ``subscription_invoice`` gains its dunning stage: 0 none, 1–3 the reminders sent at 1, 7 and 14 days overdue, 4 a
   suspension proposed (``dunning_approval_id``) at 21 days. ``dunning_last_at`` is when the last stage was reached.
3. ``tenant_suspension.category`` gains ``trial_ended``: the suspension a trial's expiry applies.
4. ``platform_approval.action`` gains ``non_payment_suspension``, and ``requested_by`` may be NULL: a request ShipX
   itself proposes (an invoice 21 days overdue). A person still approves it; nothing suspends a tenant for non-payment
   without one.

Revision ID: 091
Revises: 090
"""

from alembic import op

revision = "091"
down_revision = "090"
branch_labels = None
depends_on = None

_ACTIONS_BEFORE = (
    "'offboard_tenant', 'gateway_secret_change', 'maintenance_on', 'plan_price_change', 'data_cleanup_rerun', "
    "'admin_transfer', 'maintenance_window'"
)
_ACTIONS_AFTER = _ACTIONS_BEFORE + ", 'non_payment_suspension'"

_CATEGORIES_BEFORE = "'non_payment', 'abuse', 'security', 'tenant_request', 'other'"
_CATEGORIES_AFTER = _CATEGORIES_BEFORE + ", 'trial_ended'"


def upgrade() -> None:
    op.execute(
        f"""
        ALTER TABLE tenant_subscription DROP CONSTRAINT tenant_subscription_status_check;
        ALTER TABLE tenant_subscription ADD CONSTRAINT tenant_subscription_status_check
            CHECK (status IN ('trialing', 'active', 'expired', 'cancelled'));
        ALTER TABLE tenant_subscription
            ADD COLUMN trial_ends_at        TIMESTAMPTZ,
            ADD COLUMN trial_reminders_sent SMALLINT NOT NULL DEFAULT 0 CHECK (trial_reminders_sent BETWEEN 0 AND 2),
            ADD COLUMN converted_at         TIMESTAMPTZ,
            ADD CONSTRAINT tenant_subscription_trial CHECK (status <> 'trialing' OR trial_ends_at IS NOT NULL);
        CREATE INDEX idx_tenant_subscription_trial ON tenant_subscription (trial_ends_at) WHERE status = 'trialing';

        ALTER TABLE subscription_invoice
            ADD COLUMN dunning_stage       SMALLINT    NOT NULL DEFAULT 0 CHECK (dunning_stage BETWEEN 0 AND 4),
            ADD COLUMN dunning_last_at     TIMESTAMPTZ,
            ADD COLUMN dunning_approval_id UUID        REFERENCES platform_approval(id) ON DELETE SET NULL;

        ALTER TABLE tenant_suspension DROP CONSTRAINT tenant_suspension_category_check;
        ALTER TABLE tenant_suspension ADD CONSTRAINT tenant_suspension_category_check
            CHECK (category IN ({_CATEGORIES_AFTER}));

        ALTER TABLE platform_approval DROP CONSTRAINT platform_approval_action_check;
        ALTER TABLE platform_approval ADD CONSTRAINT platform_approval_action_check CHECK (action IN ({_ACTIONS_AFTER}));
        ALTER TABLE platform_approval ALTER COLUMN requested_by DROP NOT NULL;
        """
    )


def downgrade() -> None:
    op.execute(
        f"""
        DELETE FROM platform_approval WHERE action = 'non_payment_suspension' OR requested_by IS NULL;
        ALTER TABLE platform_approval ALTER COLUMN requested_by SET NOT NULL;
        ALTER TABLE platform_approval DROP CONSTRAINT platform_approval_action_check;
        ALTER TABLE platform_approval ADD CONSTRAINT platform_approval_action_check CHECK (action IN ({_ACTIONS_BEFORE}));

        UPDATE tenant_suspension SET category = 'other' WHERE category = 'trial_ended';
        ALTER TABLE tenant_suspension DROP CONSTRAINT tenant_suspension_category_check;
        ALTER TABLE tenant_suspension ADD CONSTRAINT tenant_suspension_category_check
            CHECK (category IN ({_CATEGORIES_BEFORE}));

        ALTER TABLE subscription_invoice
            DROP COLUMN dunning_approval_id, DROP COLUMN dunning_last_at, DROP COLUMN dunning_stage;

        UPDATE tenant_subscription SET status = 'active' WHERE status = 'trialing';
        UPDATE tenant_subscription SET status = 'cancelled', cancelled_at = COALESCE(cancelled_at, NOW())
            WHERE status = 'expired';
        DROP INDEX IF EXISTS idx_tenant_subscription_trial;
        ALTER TABLE tenant_subscription DROP CONSTRAINT tenant_subscription_trial;
        ALTER TABLE tenant_subscription
            DROP COLUMN converted_at, DROP COLUMN trial_reminders_sent, DROP COLUMN trial_ends_at;
        ALTER TABLE tenant_subscription DROP CONSTRAINT tenant_subscription_status_check;
        ALTER TABLE tenant_subscription ADD CONSTRAINT tenant_subscription_status_check
            CHECK (status IN ('active', 'cancelled'));
        """
    )
