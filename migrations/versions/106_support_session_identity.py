"""106 — A support session reads as a support identity, not a tenant's user (impersonation audit Phase 3).

Owner decisions IMD-4 (b) and IMD-5 (b), 2026-12-08. A session is now proven by the platform admin's own sign-in plus
the session id (``X-Support-Session``), and reads the tenant as a support identity with Tenant Admin read rights instead
of borrowing the tenant's oldest active Tenant Admin. So:

* ``impersonation_session.target_user_id`` becomes nullable: a new session has no target user. Rows from before keep
  theirs.
* Any session still open when this runs was started under the token model, whose tokens no longer verify. Each is
  ended with ``end_reason = 'session_model_changed'`` and its ``IMPERSONATION_END`` row in ``platform_audit_log``, so
  no session ends without a record. A session lasts at most 30 minutes, so this touches only those started just
  before the deploy.

Downgrade restores ``NOT NULL`` after giving the target-less rows an empty ``target_user_id``. The ended sessions stay
ended.

Revision ID: 106
Revises: 105
"""

from alembic import op

revision = "106"
down_revision = "105"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE impersonation_session ALTER COLUMN target_user_id DROP NOT NULL")
    op.execute(
        """
        WITH ended AS (
            UPDATE impersonation_session
            SET ended_at = NOW(), end_reason = 'session_model_changed'
            WHERE ended_at IS NULL AND expires_at > NOW()
            RETURNING id, target_tenant_id, platform_admin_id
        )
        INSERT INTO platform_audit_log (action, actor_id, target_tenant_id, details)
        SELECT 'IMPERSONATION_END', NULL, target_tenant_id,
               jsonb_build_object(
                   'session_id', id::text,
                   'end_reason', 'session_model_changed',
                   'started_by', platform_admin_id
               )
        FROM ended
        """
    )


def downgrade() -> None:
    op.execute("UPDATE impersonation_session SET target_user_id = '' WHERE target_user_id IS NULL")
    op.execute("ALTER TABLE impersonation_session ALTER COLUMN target_user_id SET NOT NULL")
