"""113 — Nigeria staff can let goods go with storage fees unpaid, on the record (journey audit Phase 3b, JD-4).

Recording a pickup is refused while the invoice has unpaid storage fees (``STORAGE_FEES_OUTSTANDING``), unless Nigeria
office staff or a tenant admin allowed it with a reason. The allowance is stored on the release note:

* ``storage_override_amount_ngn``: the unpaid storage when it was given. It covers that amount only: a fee that
  accrues afterwards blocks the pickup again until it is paid or allowed anew.
* ``storage_override_by`` / ``storage_override_by_name``: who allowed it (the name is kept as it was then, like
  ``credit_granted_by_name``).
* ``storage_override_reason``: why, 1 to 1000 characters.
* ``storage_override_at``: when.

All four are set together or not at all. A new allowance replaces the previous one; every allowance is in the audit log.

Revision ID: 113
Revises: 112
"""

from alembic import op

revision = "113"
down_revision = "112"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE release_note
            ADD COLUMN storage_override_amount_ngn NUMERIC(14, 2)
                CHECK (storage_override_amount_ngn IS NULL OR storage_override_amount_ngn > 0),
            ADD COLUMN storage_override_by UUID REFERENCES tenant_user(id),
            ADD COLUMN storage_override_by_name TEXT,
            ADD COLUMN storage_override_reason TEXT
                CHECK (storage_override_reason IS NULL OR char_length(btrim(storage_override_reason)) BETWEEN 1 AND 1000),
            ADD COLUMN storage_override_at TIMESTAMPTZ,
            ADD CONSTRAINT release_note_storage_override_complete CHECK (
                (storage_override_amount_ngn IS NULL) = (storage_override_reason IS NULL)
                AND (storage_override_amount_ngn IS NULL) = (storage_override_at IS NULL)
            )
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE release_note
            DROP CONSTRAINT IF EXISTS release_note_storage_override_complete,
            DROP COLUMN IF EXISTS storage_override_at,
            DROP COLUMN IF EXISTS storage_override_reason,
            DROP COLUMN IF EXISTS storage_override_by_name,
            DROP COLUMN IF EXISTS storage_override_by,
            DROP COLUMN IF EXISTS storage_override_amount_ngn
        """
    )
