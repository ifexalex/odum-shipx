"""101 — Paid add-ons: extra containers this month, extra seats each month (cost and monetization analysis).

A tenant admin buys an add-on on the Plan page; it raises a ``purchase`` invoice and starts when that is paid
(``services/tenant_management/addons.py``). Active add-ons add to the plan limit (after any override):

* ``extra_containers``: containers this calendar month, one-off (``recurring`` false, ends at the month's end).
* ``extra_seats``: staff seats, monthly until cancelled (``recurring`` true); renewed as a line item on each later
  period invoice; cancelling ends it at the end of the current billing period.

``tenant_addon``: kind, quantity, unit price (kobo, the price at purchase), recurring, ``pending_payment`` →
``active`` → ``ended`` (or ``void`` if its invoice is voided), starts_on / ends_on, the purchase invoice. The tenant's
own (``tenant_or_platform`` RLS; the platform writes). Registered in ``shared/tenant_data.py``.

Downgrade drops the table.

Revision ID: 101
Revises: 100
"""

from alembic import op

revision = "101"
down_revision = "100"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE tenant_addon (
            id                      UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id               UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            kind                    TEXT        NOT NULL CHECK (kind IN ('extra_containers', 'extra_seats')),
            quantity                INTEGER     NOT NULL CHECK (quantity BETWEEN 1 AND 1000),
            unit_price_minor        BIGINT      NOT NULL CHECK (unit_price_minor >= 0),
            recurring               BOOLEAN     NOT NULL,
            status                  TEXT        NOT NULL DEFAULT 'pending_payment'
                                                CHECK (status IN ('pending_payment', 'active', 'ended', 'void')),
            starts_on               DATE,
            ends_on                 DATE,
            subscription_invoice_id UUID        REFERENCES subscription_invoice(id) ON DELETE SET NULL,
            created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT tenant_addon_dates CHECK (ends_on IS NULL OR starts_on IS NULL OR ends_on >= starts_on),
            CONSTRAINT tenant_addon_active_dated CHECK (status <> 'active' OR starts_on IS NOT NULL)
        );
        CREATE INDEX idx_tenant_addon_tenant ON tenant_addon (tenant_id, status);
        CREATE UNIQUE INDEX uq_tenant_addon_invoice ON tenant_addon (subscription_invoice_id)
            WHERE subscription_invoice_id IS NOT NULL;

        ALTER TABLE tenant_addon ENABLE ROW LEVEL SECURITY;
        ALTER TABLE tenant_addon FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_or_platform ON tenant_addon FOR ALL
            USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM'
                   OR tenant_id::text = current_setting('app.current_tenant_id', TRUE))
            WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM');

        DO $outer$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                GRANT SELECT, INSERT, UPDATE ON tenant_addon TO logistics_app;
                REVOKE DELETE ON tenant_addon FROM logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS tenant_addon")
