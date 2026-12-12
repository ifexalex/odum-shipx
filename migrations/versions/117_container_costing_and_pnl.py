"""117 — Container costing (vendor AP) and Container P&L (Finance Phase 4).

Adds ``container_cost`` (tenant-scoped, RLS forced, registered in
``shared.tenant_data.TENANT_TABLES``) to track multi-currency container expenses
(USD / NGN / RMB) across ocean freight, China handling, customs duty, clearing,
port charges, haulage, and demurrage, with maker-checker approval and payment
lifecycle (``draft -> approved -> paid``, or ``cancelled``), plus
``is_pass_through_duty`` and ``wht_rate_pct`` metadata for Nigeria VAT/WHT
reporting in Phase 5.

Revision ID: 117
Revises: 116
"""

from alembic import op

revision = "117"
down_revision = "116"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE container_cost (
            id                   UUID          PRIMARY KEY DEFAULT gen_random_uuid(),
            tenant_id            UUID          NOT NULL REFERENCES tenant(id) ON DELETE RESTRICT,
            container_id         UUID          NOT NULL REFERENCES container(id) ON DELETE RESTRICT,
            category             VARCHAR(40)   NOT NULL CHECK (category IN (
                'ocean_freight',
                'china_handling',
                'customs_duty',
                'clearing_agent',
                'port_charges',
                'haulage',
                'demurrage',
                'other'
            )),
            vendor_name          VARCHAR(255)  NOT NULL CHECK (char_length(btrim(vendor_name)) BETWEEN 1 AND 255),
            description          TEXT          NOT NULL CHECK (char_length(btrim(description)) BETWEEN 1 AND 1000),
            currency             VARCHAR(3)    NOT NULL CHECK (currency IN ('USD', 'NGN', 'RMB')),
            amount_original      NUMERIC(15,2) NOT NULL CHECK (amount_original > 0),
            fx_rate_to_ngn       NUMERIC(14,4) NOT NULL CHECK (fx_rate_to_ngn > 0),
            amount_ngn           NUMERIC(15,2) NOT NULL CHECK (amount_ngn > 0),
            is_pass_through_duty BOOLEAN       NOT NULL DEFAULT FALSE,
            wht_rate_pct         NUMERIC(5,2)  NOT NULL DEFAULT 0 CHECK (wht_rate_pct >= 0 AND wht_rate_pct <= 100),
            receipt_file_key     TEXT,
            status               VARCHAR(20)   NOT NULL DEFAULT 'draft'
                                               CHECK (status IN ('draft', 'approved', 'paid', 'cancelled')),
            incurred_date        DATE          NOT NULL DEFAULT CURRENT_DATE,
            created_by           UUID          NOT NULL REFERENCES tenant_user(id),
            approved_by          UUID          REFERENCES tenant_user(id),
            approved_at          TIMESTAMPTZ,
            paid_by              UUID          REFERENCES tenant_user(id),
            paid_at              TIMESTAMPTZ,
            payment_reference    VARCHAR(120),
            created_at           TIMESTAMPTZ   NOT NULL DEFAULT NOW(),
            updated_at           TIMESTAMPTZ   NOT NULL DEFAULT NOW()
        );
        """
    )

    op.execute(
        """
        CREATE INDEX idx_container_cost_tenant_container
            ON container_cost (tenant_id, container_id, status);

        CREATE INDEX idx_container_cost_tenant_date
            ON container_cost (tenant_id, incurred_date DESC);

        ALTER TABLE container_cost ENABLE ROW LEVEL SECURITY;
        ALTER TABLE container_cost FORCE ROW LEVEL SECURITY;

        CREATE POLICY tenant_isolation ON container_cost FOR ALL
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
                GRANT SELECT, INSERT, UPDATE, DELETE ON container_cost TO logistics_app;
                REVOKE TRUNCATE ON container_cost FROM logistics_app;
            END IF;
        END $outer$;
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS container_cost;")
