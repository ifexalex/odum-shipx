"""091 — Security events (platform audit Phase 5a, C-32, PA-12).

``security_event``: one row per security-relevant refusal or session start the backend sees, for the platform
console's Security events view:

* ``rate_limited`` — a request refused by a rate limit (the policy, and a short hash of what it counted, never the raw
  identifier; the client address when the limit was per address);
* ``step_up_failed`` — a wrong password or code when re-authenticating for a dangerous action;
* ``cross_tenant_refused`` — a tenant user's request for another tenant's data;
* ``permission_refused`` — a platform admin's request their platform role does not allow;
* ``impersonation_started`` — a support session began;
* ``ended_session_token`` — a support token used after its session was ended.

Failed sign-ins are not here: sign-in happens between the browser and Cognito or Entra, and the backend never sees
a failed one (runbook, open decision).

Append-only for the app role: ``SELECT, INSERT``, with ``UPDATE``, ``DELETE`` and ``TRUNCATE`` revoked (the schema's
default privileges would otherwise grant them). ``purge_security_events(days)``, a ``SECURITY DEFINER`` function,
deletes rows older than that many days (the daily ``data_cleanup`` job keeps 180). Platform-only RLS: tenants never
read it. Counts, ids and addresses only: no names, emails or phone numbers.

Also revokes ``DELETE`` on migration 088's ``plan_version``, ``tenant_subscription`` and ``subscription_invoice``,
which the schema's default privileges had granted although nothing in the app deletes them.

Revision ID: 091
Revises: 090
"""

from alembic import op

revision = "091"
down_revision = "090"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE security_event (
            id          UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            kind        TEXT        NOT NULL CHECK (kind IN (
                            'rate_limited', 'step_up_failed', 'cross_tenant_refused', 'permission_refused',
                            'impersonation_started', 'ended_session_token')),
            tenant_id   UUID        REFERENCES tenant(id) ON DELETE SET NULL,
            actor_ref   TEXT        CHECK (actor_ref IS NULL OR char_length(actor_ref) <= 128),
            ip_address  TEXT        CHECK (ip_address IS NULL OR char_length(ip_address) <= 64),
            request_id  TEXT        CHECK (request_id IS NULL OR char_length(request_id) <= 128),
            detail      JSONB       NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(detail) = 'object')
        );
        CREATE INDEX idx_security_event_time ON security_event (occurred_at DESC);
        CREATE INDEX idx_security_event_kind ON security_event (kind, occurred_at DESC);
        CREATE INDEX idx_security_event_tenant ON security_event (tenant_id, occurred_at DESC) WHERE tenant_id IS NOT NULL;

        ALTER TABLE security_event ENABLE ROW LEVEL SECURITY;
        ALTER TABLE security_event FORCE ROW LEVEL SECURITY;
        CREATE POLICY platform_only ON security_event FOR ALL
            USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')
            WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM');

        CREATE OR REPLACE FUNCTION purge_security_events(p_days integer)
        RETURNS integer
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = public, pg_temp
        AS $fn$
        DECLARE
            removed integer;
        BEGIN
            IF p_days IS NULL OR p_days < 30 THEN
                RAISE EXCEPTION 'security events are kept at least 30 days';
            END IF;
            DELETE FROM security_event WHERE occurred_at < NOW() - make_interval(days => p_days);
            GET DIAGNOSTICS removed = ROW_COUNT;
            RETURN removed;
        END
        $fn$;
        REVOKE ALL ON FUNCTION purge_security_events(integer) FROM PUBLIC;

        DO $outer$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                GRANT SELECT, INSERT ON security_event TO logistics_app;
                -- The schema's default privileges (migration 059) give the app every privilege on a new table: take
                -- back what would let it rewrite or erase its own security log. The tenant reference is still
                -- cleared when a tenant is deleted (the foreign key's SET NULL runs as the table owner).
                REVOKE UPDATE, DELETE, TRUNCATE ON security_event FROM logistics_app;
                -- The same default privileges gave DELETE on migration 088's commercial records, which its notes said
                -- the app could not delete (versions are retired, subscriptions cancelled, invoices voided). Nothing in
                -- the app deletes them; they still go with a deleted tenant by foreign-key cascade.
                REVOKE DELETE, TRUNCATE ON plan_version, tenant_subscription, subscription_invoice FROM logistics_app;
                GRANT EXECUTE ON FUNCTION purge_security_events(integer) TO logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $outer$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                GRANT DELETE ON plan_version, tenant_subscription, subscription_invoice TO logistics_app;
            END IF;
        END $outer$;
        DROP FUNCTION IF EXISTS purge_security_events(integer);
        DROP TABLE IF EXISTS security_event;
        """
    )
