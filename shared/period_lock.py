"""Accounting period lock guard (Finance Phase 5).

Financial write paths call ``assert_period_open(tenant_id, effective_date)``
before mutating ledger state. If a tenant has closed the ``(year, month)``
accounting period, writes targeting that month are rejected with HTTP 422
``ACCOUNTING_PERIOD_CLOSED`` until a Tenant Admin explicitly reopens it.
"""

from datetime import UTC, date, datetime

from shared.db import execute_with_tenant
from shared.exceptions import BusinessRuleViolationError


def _resolve_year_month(effective_date: date | datetime | None) -> tuple[int, int]:
    if effective_date is None:
        now = datetime.now(UTC)
        return now.year, now.month
    return effective_date.year, effective_date.month


def _is_period_closed(tenant_id: str, year: int, month: int) -> bool:
    rows = execute_with_tenant(
        tenant_id,
        """
        SELECT status
        FROM accounting_period
        WHERE tenant_id = %s
          AND period_year = %s
          AND period_month = %s
        """,
        (tenant_id, year, month),
    )
    return isinstance(rows, list) and bool(rows) and isinstance(rows[0], dict) and rows[0].get("status") == "closed"


def assert_period_open(tenant_id: str, effective_date: date | datetime | None = None) -> None:
    """Raise ``ACCOUNTING_PERIOD_CLOSED`` if the target accounting month is closed."""
    year, month = _resolve_year_month(effective_date)
    if _is_period_closed(tenant_id, year, month):
        raise BusinessRuleViolationError(
            f"Accounting period {year:04d}-{month:02d} is closed. Ask a Tenant Admin to reopen it before posting.",
            rule_id="ACCOUNTING_PERIOD_CLOSED",
        )
