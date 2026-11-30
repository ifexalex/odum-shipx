"""087 — Accountable impersonation (platform audit Phase 3c, C-23, PA-14, decision D5).

``impersonation_session`` gains why it was opened and who closed it:

* ``reason`` (required for every new session; rows from before stay NULL) and ``ticket_ref`` (optional, a support
  ticket number), so every look inside a tenant has a stated purpose;
* ``platform_user_id``: the platform admin's directory row (``platform_admin_id`` keeps the identity subject the token
  carries);
* ``ended_by``: the platform admin who ended it, when not the one who started it or the clock.

An index on live sessions serves the console's "active sessions" list.

Revision ID: 087
Revises: 086
"""

from alembic import op

revision = "087"
down_revision = "086"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE impersonation_session
            ADD COLUMN reason           TEXT CHECK (reason IS NULL OR char_length(reason) BETWEEN 1 AND 500),
            ADD COLUMN ticket_ref       TEXT CHECK (ticket_ref IS NULL OR char_length(ticket_ref) BETWEEN 1 AND 100),
            ADD COLUMN platform_user_id UUID REFERENCES platform_user(id) ON DELETE SET NULL,
            ADD COLUMN ended_by         UUID REFERENCES platform_user(id) ON DELETE SET NULL;
        CREATE INDEX idx_impersonation_session_live ON impersonation_session (started_at DESC) WHERE ended_at IS NULL;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP INDEX IF EXISTS idx_impersonation_session_live;
        ALTER TABLE impersonation_session
            DROP COLUMN IF EXISTS ended_by,
            DROP COLUMN IF EXISTS platform_user_id,
            DROP COLUMN IF EXISTS ticket_ref,
            DROP COLUMN IF EXISTS reason;
        """
    )
