"""115 — Two-tier Finance roles (accounting_staff, finance_manager) and refund SoD tracking.

* Widens ``tenant_user.role`` and ``tenant_user_role.role`` CHECK constraints to allow
  ``'accounting_staff'`` (Accounting Officer) and ``'finance_manager'`` (Finance Manager /
  Head of Finance), both operating strictly under ``tenant_admin``.
* Adds ``refund_request.reviewed_by`` (UUID FK → ``tenant_user(id)``) so the accounts
  debt-review actor is persisted and enforced in 4-eyes maker-checker checks (requester ≠
  reviewer ≠ approver ≠ disburser).

Revision ID: 115
Revises: 114
"""

from alembic import op

revision = "115"
down_revision = "114"
branch_labels = None
depends_on = None

_ROLES_BEFORE = (
    "tenant_admin",
    "china_office_staff",
    "nigeria_office_staff",
    "warehouse_attendant",
    "customer",
)
_ROLES_AFTER = (
    "tenant_admin",
    "china_office_staff",
    "nigeria_office_staff",
    "accounting_staff",
    "finance_manager",
    "warehouse_attendant",
    "customer",
)


def _role_checks(roles: tuple[str, ...]) -> str:
    listed = ", ".join(f"'{role}'" for role in roles)
    return f"""
        ALTER TABLE tenant_user DROP CONSTRAINT IF EXISTS tenant_user_role_check;
        ALTER TABLE tenant_user
            ADD CONSTRAINT tenant_user_role_check CHECK (role IN ({listed}));

        ALTER TABLE tenant_user_role DROP CONSTRAINT IF EXISTS tenant_user_role_role_check;
        ALTER TABLE tenant_user_role
            ADD CONSTRAINT tenant_user_role_role_check CHECK (role IN ({listed}));
    """


def upgrade() -> None:
    op.execute(_role_checks(_ROLES_AFTER))
    op.execute(
        """
        ALTER TABLE refund_request
            ADD COLUMN IF NOT EXISTS reviewed_by UUID REFERENCES tenant_user(id) ON DELETE SET NULL
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE refund_request
            DROP COLUMN IF EXISTS reviewed_by
        """
    )
    op.execute(_role_checks(_ROLES_BEFORE))
