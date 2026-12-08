"""105 — What each support session opened (impersonation audit IM-09, Phase 2).

``support_session_access``: one row per request made with a support (impersonation) token: the method, the route with
its ids replaced by ``{id}`` (no query string, so no search text, phone or email), the response status and the time.
Written by ``shared/support_session.record_access`` from ``shared/http_routing.invoke_handler``, the dispatch the
container app and the local server share; listed on the session in Tenant 360
(``GET /v1/platform/impersonation/{id}/access``). Before this the platform audit held only a session's start and end,
so nobody could say what support looked at.

Rows go with their session (``ON DELETE CASCADE``), and sessions go with the tenant (``data_cleanup``).
Platform-only RLS (no tenant column).

Revision ID: 105
Revises: 104
"""

from alembic import op

revision = "105"
down_revision = "104"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE support_session_access (
            id          BIGSERIAL   PRIMARY KEY,
            session_id  UUID        NOT NULL REFERENCES impersonation_session(id) ON DELETE CASCADE,
            method      TEXT        NOT NULL CHECK (method IN ('GET', 'HEAD', 'OPTIONS', 'POST', 'PUT', 'PATCH', 'DELETE')),
            route       TEXT        NOT NULL CHECK (char_length(route) BETWEEN 1 AND 300),
            status      SMALLINT    NOT NULL CHECK (status BETWEEN 100 AND 599),
            created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX idx_support_session_access_session ON support_session_access (session_id, created_at);

        ALTER TABLE support_session_access ENABLE ROW LEVEL SECURITY;
        ALTER TABLE support_session_access FORCE ROW LEVEL SECURITY;
        CREATE POLICY platform_only ON support_session_access FOR ALL
            USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')
            WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM');

        DO $outer$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                GRANT SELECT, INSERT ON support_session_access TO logistics_app;
                GRANT USAGE ON SEQUENCE support_session_access_id_seq TO logistics_app;
                REVOKE UPDATE, DELETE, TRUNCATE ON support_session_access FROM logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS support_session_access;")
