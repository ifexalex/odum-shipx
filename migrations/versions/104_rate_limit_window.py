"""104 — Rate-limit counters in Postgres where Redis is not deployed (impersonation audit IM-18, decision IMD-7).

``rate_limit_window``: one fixed-window counter per policy and hashed identifier, for ``shared/rate_limit.py`` when
``RATE_LIMIT_BACKEND=postgres``. Azure runs without Redis (``enable_redis = false`` in every environment), and until
this table the limiter failed open there on every request, so sign-in, tracking-phone and lookup guessing had no
limit. Only the guessing policies are counted here; the high-volume flood limits stay with Redis.

``key`` is ``{policy}:{sha256 prefix}``: no email, tracking code or address is stored. A row whose window has ended
is reused by the next event (the upsert resets it) and deleted by the daily ``data_cleanup`` job.

Platform-only RLS (no tenant column).

Revision ID: 104
Revises: 103
"""

from alembic import op

revision = "104"
down_revision = "103"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE rate_limit_window (
            key            TEXT        PRIMARY KEY CHECK (char_length(key) BETWEEN 1 AND 200),
            count          INTEGER     NOT NULL CHECK (count >= 0),
            window_ends_at TIMESTAMPTZ NOT NULL
        );
        CREATE INDEX idx_rate_limit_window_ends ON rate_limit_window (window_ends_at);

        ALTER TABLE rate_limit_window ENABLE ROW LEVEL SECURITY;
        ALTER TABLE rate_limit_window FORCE ROW LEVEL SECURITY;
        CREATE POLICY platform_only ON rate_limit_window FOR ALL
            USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')
            WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM');

        DO $outer$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON rate_limit_window TO logistics_app;
                REVOKE TRUNCATE ON rate_limit_window FROM logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS rate_limit_window;")
