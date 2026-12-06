"""100 — Message overage and credit packs (owner's decision 2026-12-06: bill overage, never stop sending).

A tenant's WhatsApp and SMS over its monthly quota (``messages_per_month``) are no longer held back. At the close of
each calendar month they are covered from its message credits first, and the rest is charged at its tier's rate on
the next ShipX invoice (``services/tenant_management/usage_billing.py``).

1. ``message_credit_ledger``: every change to a tenant's message credits. ``purchase`` (+, a paid credit-pack
   invoice, granted once per invoice), ``usage`` (−, drawn at a month's close, once per month) and ``adjustment``
   (±, by a platform admin). The balance is the sum.
2. ``usage_charge``: a usage charge waiting for, or on, an invoice: ``message_overage`` for a month, its quantity, unit
   price and amount in kobo. One per tenant, kind and month. ``subscription_invoice_id`` is set when it is invoiced.
3. ``subscription_invoice.source`` gains ``purchase`` (a credit pack bought on the Plan page) and ``usage`` (overage
   for a subscription not billed monthly, invoiced on its own).

Both tables are the tenant's own (``tenant_or_platform`` RLS): the Plan page shows the balance and pending overage.

Downgrade drops both tables and restores the source check (purchase and usage invoices become manual).

Revision ID: 100
Revises: 099
"""

from alembic import op

revision = "100"
down_revision = "099"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE message_credit_ledger (
            id                      UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id               UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            entry                   TEXT        NOT NULL CHECK (entry IN ('purchase', 'usage', 'adjustment')),
            credits                 INTEGER     NOT NULL CHECK (credits <> 0),
            month                   DATE        CHECK (month IS NULL OR EXTRACT(DAY FROM month) = 1),
            subscription_invoice_id UUID        REFERENCES subscription_invoice(id) ON DELETE SET NULL,
            note                    TEXT        CHECK (note IS NULL OR char_length(note) <= 300),
            created_by              UUID        REFERENCES platform_user(id) ON DELETE SET NULL,
            created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT message_credit_sign CHECK (
                (entry = 'purchase' AND credits > 0 AND subscription_invoice_id IS NOT NULL)
                OR (entry = 'usage' AND credits < 0 AND month IS NOT NULL)
                OR entry = 'adjustment'
            )
        );
        CREATE UNIQUE INDEX uq_message_credit_usage_month ON message_credit_ledger (tenant_id, month) WHERE entry = 'usage';
        CREATE UNIQUE INDEX uq_message_credit_purchase
            ON message_credit_ledger (subscription_invoice_id) WHERE entry = 'purchase';
        CREATE INDEX idx_message_credit_tenant ON message_credit_ledger (tenant_id, created_at DESC);

        CREATE TABLE usage_charge (
            id                      UUID        PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id               UUID        NOT NULL REFERENCES tenant(id) ON DELETE CASCADE,
            kind                    TEXT        NOT NULL CHECK (kind IN ('message_overage')),
            month                   DATE        NOT NULL CHECK (EXTRACT(DAY FROM month) = 1),
            quantity                INTEGER     NOT NULL CHECK (quantity > 0),
            unit_price_minor        BIGINT      NOT NULL CHECK (unit_price_minor >= 0),
            amount_minor            BIGINT      NOT NULL CHECK (amount_minor >= 0),
            currency                CHAR(3)     NOT NULL DEFAULT 'NGN',
            subscription_invoice_id UUID        REFERENCES subscription_invoice(id) ON DELETE SET NULL,
            created_at              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT usage_charge_one_per_month UNIQUE (tenant_id, kind, month)
        );
        CREATE INDEX idx_usage_charge_pending ON usage_charge (tenant_id) WHERE subscription_invoice_id IS NULL;

        ALTER TABLE subscription_invoice DROP CONSTRAINT subscription_invoice_source_check;
        ALTER TABLE subscription_invoice ADD CONSTRAINT subscription_invoice_source_check
            CHECK (source IN ('manual', 'auto', 'purchase', 'usage'));

        DO $outer$
        DECLARE
            t TEXT;
        BEGIN
            FOREACH t IN ARRAY ARRAY['message_credit_ledger', 'usage_charge'] LOOP
                EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
                EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
                EXECUTE format(
                    $sql$CREATE POLICY tenant_or_platform ON %I FOR ALL
                        USING (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM'
                               OR tenant_id::text = current_setting('app.current_tenant_id', TRUE))
                        WITH CHECK (current_setting('app.current_tenant_id', TRUE) = 'PLATFORM')$sql$,
                    t);
            END LOOP;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logistics_app') THEN
                GRANT SELECT, INSERT, UPDATE ON message_credit_ledger, usage_charge TO logistics_app;
                -- History: the app never deletes these (tenant deletion still cascades as the owner).
                REVOKE DELETE ON message_credit_ledger, usage_charge FROM logistics_app;
                REVOKE UPDATE ON message_credit_ledger FROM logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DROP TABLE IF EXISTS usage_charge;
        DROP TABLE IF EXISTS message_credit_ledger;
        UPDATE subscription_invoice SET source = 'manual' WHERE source IN ('purchase', 'usage') RETURNING id;
        ALTER TABLE subscription_invoice DROP CONSTRAINT subscription_invoice_source_check;
        ALTER TABLE subscription_invoice ADD CONSTRAINT subscription_invoice_source_check
            CHECK (source IN ('manual', 'auto'));
        """
    )
