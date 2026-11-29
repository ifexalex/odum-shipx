"""086 — Maintenance windows and platform announcements (platform audit Phase 3b, C-21, C-22; decision D9).

1. ``maintenance_window``: a scheduled pause of ShipX, ``full`` (every tenant request refused) or ``read_only`` (reads
   still served, writes refused), with a message for users. Whether a window is in force is decided from its times on
   every request (``shared/maintenance.py``), so it starts and ends on time with no job involved. Ending one early sets
   ``ends_at`` to now; ``cancelled`` is a window that was called off. Two live windows may not overlap (an exclusion
   constraint on the time range). Scheduling one needs a second admin (decision D4): the approval's executor inserts
   the row. ``notice_hours`` before the start, the 15-minute sweep posts an announcement to every tenant admin and
   records ``notice_sent_at``.
2. ``platform_announcement``: a notice from the platform to tenant admins, to every tenant, the tenants on some plans,
   or named tenants; shown in the tenant admin app from ``starts_at`` until ``expires_at`` or withdrawal, and emailed
   once by the sweep when ``send_email`` (``emailed_at``). Platform-only: tenants read their notices through a route
   that filters by their own tenant and plan.
3. ``platform_announcement_read``: which tenant admin has read which announcement, written by the code in the tenant's
   own scope; the canonical ``tenant_or_platform`` policy (migration 059's predicate), so the platform can count reads.
4. ``platform_approval.action`` gains ``maintenance_window``.

Revision ID: 086
Revises: 085
"""

from alembic import op

revision = "086"
down_revision = "085"
branch_labels = None
depends_on = None

_ACTIONS_BEFORE = (
    "'offboard_tenant', 'gateway_secret_change', 'maintenance_on', 'plan_price_change', 'data_cleanup_rerun', 'admin_transfer'"
)
_ACTIONS_AFTER = _ACTIONS_BEFORE + ", 'maintenance_window'"


def upgrade() -> None:
    op.execute(
        f"""
        ALTER TABLE platform_approval DROP CONSTRAINT platform_approval_action_check;
        ALTER TABLE platform_approval ADD CONSTRAINT platform_approval_action_check CHECK (action IN ({_ACTIONS_AFTER}));

        CREATE TABLE maintenance_window (
            id             UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            starts_at      TIMESTAMPTZ NOT NULL,
            ends_at        TIMESTAMPTZ NOT NULL,
            mode           TEXT        NOT NULL DEFAULT 'read_only' CHECK (mode IN ('full', 'read_only')),
            message        TEXT        NOT NULL CHECK (char_length(message) BETWEEN 1 AND 500),
            status         TEXT        NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled', 'cancelled')),
            notice_hours   INTEGER     NOT NULL DEFAULT 24 CHECK (notice_hours BETWEEN 0 AND 168),
            notice_sent_at TIMESTAMPTZ,
            created_by     UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            ended_early_at TIMESTAMPTZ,
            ended_by       UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            cancelled_at   TIMESTAMPTZ,
            CONSTRAINT maintenance_window_order CHECK (ends_at > starts_at),
            CONSTRAINT maintenance_window_no_overlap EXCLUDE USING gist (tstzrange(starts_at, ends_at) WITH &&)
                WHERE (status = 'scheduled')
        );
        CREATE INDEX idx_maintenance_window_ends ON maintenance_window (ends_at) WHERE status = 'scheduled';

        CREATE TABLE platform_announcement (
            id            UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            title         TEXT        NOT NULL CHECK (char_length(title) BETWEEN 1 AND 120),
            body          TEXT        NOT NULL CHECK (char_length(body) BETWEEN 1 AND 2000),
            severity      TEXT        NOT NULL DEFAULT 'info' CHECK (severity IN ('info', 'warning', 'critical')),
            audience      TEXT        NOT NULL DEFAULT 'all' CHECK (audience IN ('all', 'plans', 'tenants')),
            plans         TEXT[]      NOT NULL DEFAULT '{{}}',
            tenant_ids    UUID[]      NOT NULL DEFAULT '{{}}',
            send_email    BOOLEAN     NOT NULL DEFAULT FALSE,
            starts_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            expires_at    TIMESTAMPTZ,
            status        TEXT        NOT NULL DEFAULT 'published' CHECK (status IN ('published', 'withdrawn')),
            maintenance_window_id UUID REFERENCES maintenance_window(id) ON DELETE SET NULL,
            emailed_at    TIMESTAMPTZ,
            emailed_count INTEGER,
            created_by    UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            withdrawn_at  TIMESTAMPTZ,
            CONSTRAINT platform_announcement_audience CHECK (
                (audience = 'all') OR (audience = 'plans' AND cardinality(plans) > 0)
                OR (audience = 'tenants' AND cardinality(tenant_ids) > 0)
            ),
            CONSTRAINT platform_announcement_expiry CHECK (expires_at IS NULL OR expires_at > starts_at)
        );
        CREATE INDEX idx_platform_announcement_live ON platform_announcement (starts_at DESC) WHERE status = 'published';

        CREATE TABLE platform_announcement_read (
            announcement_id UUID        NOT NULL REFERENCES platform_announcement(id) ON DELETE CASCADE,
            tenant_id       UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            user_id         UUID        NOT NULL REFERENCES tenant_user(id) ON DELETE CASCADE,
            read_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            PRIMARY KEY (announcement_id, user_id)
        );
        CREATE INDEX idx_platform_announcement_read_tenant ON platform_announcement_read (tenant_id);

        ALTER TABLE maintenance_window ENABLE ROW LEVEL SECURITY;
        ALTER TABLE maintenance_window FORCE ROW LEVEL SECURITY;
        CREATE POLICY platform_only ON maintenance_window FOR ALL
            USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')
            WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM');

        ALTER TABLE platform_announcement ENABLE ROW LEVEL SECURITY;
        ALTER TABLE platform_announcement FORCE ROW LEVEL SECURITY;
        CREATE POLICY platform_only ON platform_announcement FOR ALL
            USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')
            WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM');

        ALTER TABLE platform_announcement_read ENABLE ROW LEVEL SECURITY;
        ALTER TABLE platform_announcement_read FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_or_platform ON platform_announcement_read FOR ALL
            USING (
                current_setting('app.current_tenant_id', TRUE) = 'PLATFORM'
                OR tenant_id::text = current_setting('app.current_tenant_id', TRUE)
            )
            WITH CHECK (
                current_setting('app.current_tenant_id', TRUE) = 'PLATFORM'
                OR tenant_id::text = current_setting('app.current_tenant_id', TRUE)
            );

        DO $outer$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                GRANT SELECT, INSERT, UPDATE ON maintenance_window, platform_announcement TO logistics_app;
                GRANT SELECT, INSERT ON platform_announcement_read TO logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute(
        f"""
        DROP TABLE IF EXISTS platform_announcement_read;
        DROP TABLE IF EXISTS platform_announcement;
        DROP TABLE IF EXISTS maintenance_window;
        DELETE FROM platform_approval WHERE action = 'maintenance_window';
        ALTER TABLE platform_approval DROP CONSTRAINT platform_approval_action_check;
        ALTER TABLE platform_approval ADD CONSTRAINT platform_approval_action_check CHECK (action IN ({_ACTIONS_BEFORE}));
        """
    )
