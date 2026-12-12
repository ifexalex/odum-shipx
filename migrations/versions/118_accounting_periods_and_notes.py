"""118 — Accounting Periods and Credit/Debit Notes (Finance Phase 5).

Creates:
- ``accounting_period``: monthly close/reopen ledger per tenant with RLS.
  Finance Managers and Tenant Admins may close a period; only Tenant Admins
  may reopen a closed period (with mandatory audit reason).
- ``credit_debit_note``: sequential Credit Notes and Debit Notes linked to
  billing invoices and customers, with RLS.

Revision ID: 118
Revises: 117
Create Date: 2026-12-12
"""

from collections.abc import Sequence

from alembic import op

revision: str = "118"
down_revision: str | None = "117"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create accounting_period and credit_debit_note with RLS."""
    op.execute(
        """
        CREATE TABLE accounting_period (
            id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id       UUID NOT NULL REFERENCES tenant(id),
            period_year     INTEGER NOT NULL CHECK (period_year BETWEEN 2020 AND 2100),
            period_month    INTEGER NOT NULL CHECK (period_month BETWEEN 1 AND 12),
            status          VARCHAR(20) NOT NULL DEFAULT 'open'
                            CHECK (status IN ('open', 'closed')),
            closed_by       UUID REFERENCES tenant_user(id) ON DELETE SET NULL,
            closed_at       TIMESTAMPTZ,
            close_notes     TEXT,
            reopened_by     UUID REFERENCES tenant_user(id) ON DELETE SET NULL,
            reopened_at     TIMESTAMPTZ,
            reopen_reason   TEXT,
            created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_accounting_period_tenant_ym UNIQUE (tenant_id, period_year, period_month)
        )
        """
    )

    op.execute(
        """
        CREATE INDEX idx_accounting_period_tenant_ym
            ON accounting_period (tenant_id, period_year DESC, period_month DESC);
        ALTER TABLE accounting_period ENABLE ROW LEVEL SECURITY;
        ALTER TABLE accounting_period FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON accounting_period FOR ALL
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
                GRANT SELECT, INSERT, UPDATE, DELETE ON accounting_period TO logistics_app;
                REVOKE TRUNCATE ON accounting_period FROM logistics_app;
            END IF;
        END $outer$;
        """
    )

    op.execute(
        """
        CREATE TABLE credit_debit_note (
            id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id           UUID NOT NULL REFERENCES tenant(id),
            note_number         VARCHAR(64) NOT NULL,
            note_type           VARCHAR(20) NOT NULL
                                CHECK (note_type IN ('credit_note', 'debit_note')),
            billing_id          UUID NOT NULL REFERENCES billing(id) ON DELETE RESTRICT,
            customer_id         UUID NOT NULL REFERENCES customer(id) ON DELETE RESTRICT,
            amount_ngn          NUMERIC(14, 2) NOT NULL CHECK (amount_ngn > 0),
            reason              TEXT NOT NULL CHECK (char_length(btrim(reason)) BETWEEN 3 AND 1000),
            source_entity_type  VARCHAR(40),
            source_entity_id    UUID,
            issued_by           UUID NOT NULL REFERENCES tenant_user(id) ON DELETE RESTRICT,
            issued_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            CONSTRAINT uq_credit_debit_note_number UNIQUE (tenant_id, note_number)
        )
        """
    )

    op.execute(
        """
        CREATE INDEX idx_credit_debit_note_tenant_issued
            ON credit_debit_note (tenant_id, issued_at DESC, id DESC);
        CREATE INDEX idx_credit_debit_note_billing
            ON credit_debit_note (tenant_id, billing_id);
        ALTER TABLE credit_debit_note ENABLE ROW LEVEL SECURITY;
        ALTER TABLE credit_debit_note FORCE ROW LEVEL SECURITY;
        CREATE POLICY tenant_isolation ON credit_debit_note FOR ALL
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
                GRANT SELECT, INSERT, UPDATE, DELETE ON credit_debit_note TO logistics_app;
                REVOKE TRUNCATE ON credit_debit_note FROM logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    """Drop credit_debit_note and accounting_period."""
    op.execute("DROP TABLE IF EXISTS credit_debit_note;")
    op.execute("DROP TABLE IF EXISTS accounting_period;")
