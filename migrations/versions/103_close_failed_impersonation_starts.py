"""103 — Close the support sessions that failed to start (impersonation audit IM-02).

Until 2026-12-07 ``start_impersonation`` inserted the session row before it signed the token, and no cloud environment
had the signing secret, so every attempt left an open session with no ``IMPERSONATION_START`` audit row behind its 500.
The code now signs first and writes the session and its audit row in one transaction; this closes the rows already left.

A row is a failed start when it has a reason (so it was written by the Phase 3c code of migration 087, which always
audits a start that succeeds), is still open, and has no ``IMPERSONATION_START`` row naming it. Older rows without a
reason are left alone: before migration 045 the start audit failed silently even for sessions that worked. Each is
closed at its own start time with end reason ``start_failed``, so it lasted no time and never shows as active.

Downgrade reopens nothing: the rows were never usable sessions.

Revision ID: 103
Revises: 102
"""

from alembic import op
from sqlalchemy import text

revision = "103"
down_revision = "102"
branch_labels = None
depends_on = None

_TENANT_SETTING = "app.current_tenant_id"


def upgrade() -> None:
    bind = op.get_bind()
    previous = bind.execute(text("SELECT current_setting(:name, TRUE)"), {"name": _TENANT_SETTING}).scalar()
    bind.execute(text("SELECT set_config(:name, 'PLATFORM', TRUE)"), {"name": _TENANT_SETTING})
    op.execute(
        """
        UPDATE impersonation_session s
        SET ended_at = s.started_at, end_reason = 'start_failed'
        WHERE s.ended_at IS NULL
          AND s.reason IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM platform_audit_log a
              WHERE a.action = 'IMPERSONATION_START' AND a.details ->> 'session_id' = s.id::text
          )
        """
    )
    bind.execute(text("SELECT set_config(:name, :value, TRUE)"), {"name": _TENANT_SETTING, "value": previous or ""})


def downgrade() -> None:
    """Nothing to undo: a closed failed start was never a usable session."""
