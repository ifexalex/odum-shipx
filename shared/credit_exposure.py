"""A customer's credit exposure: what they owe the tenant now, each debt counted once (journey audit NS-03).

A debt can sit in three places, and used to be counted in two of them at once:

* an open invoice's balance;
* a ``released_with_outstanding`` invoice's balance, which is the same debt as its ``outstanding`` carryover;
* an applied carryover's amount, which was added to the target invoice's total.

So the open-invoice sum leaves out any invoice whose debt a carryover carries (``outstanding``: counted as the
carryover; ``applied``: counted on the target invoice), and the carryover sum takes only ``outstanding`` rows. Before,
a released-on-credit invoice counted twice, and an Approvals request could be flagged "exceeds credit limit" while
within it.

Used by the credit-release request (``services/payment_release``) and the customer's credit summary
(``services/tenant_management``). The SQL fragments below are shared by every query that sums what is owed (billing
stats, receivables, the customer billing summary, DVA allocation), so they all agree on which invoice owes what.
"""

from decimal import Decimal
from typing import Final

from shared.db import execute_with_tenant

OWED_STATUSES_SQL: Final = "('unpaid', 'partially_paid', 'released_with_outstanding')"
"""Invoice statuses that can still be owed: every status except cancelled, waived, paid and overpaid."""


def debt_moved_sql(alias: str = "b") -> str:
    """SQL condition: an applied carryover moved this invoice's debt onto another invoice, whose total now carries it.

    That invoice keeps its balance (a generated column) but owes nothing and takes no payment (CU-08). A fixed
    fragment, no input.

    Args:
        alias: The billing table's alias in the caller's query, or empty for an unaliased ``billing``.
    """
    table = alias or "billing"
    return (
        "EXISTS (SELECT 1 FROM carryover_ledger moved_co"
        f" WHERE moved_co.tenant_id = {table}.tenant_id AND moved_co.source_billing_id = {table}.id"
        " AND moved_co.status = 'applied')"
    )


OWED_INVOICE_SQL: Final = f"(b.status IN {OWED_STATUSES_SQL} AND b.balance_ngn > 0 AND NOT {debt_moved_sql('b')})"
"""True when invoice ``b`` is owed in its own right: its balance is what the customer still has to pay on it."""

_EXPOSURE_SQL = f"""
    SELECT
        COALESCE((
            SELECT SUM(GREATEST(b.balance_ngn, 0))
            FROM billing b
            WHERE b.tenant_id = %(tenant_id)s
              AND b.customer_id = %(customer_id)s
              AND b.status IN {OWED_STATUSES_SQL}
              AND NOT EXISTS (
                  SELECT 1 FROM carryover_ledger co
                  WHERE co.tenant_id = b.tenant_id AND co.source_billing_id = b.id
                    AND co.status IN ('outstanding', 'applied')
              )
        ), 0) AS unpaid_billing_ngn,
        COALESCE((
            SELECT SUM(co.carryover_amount_ngn)
            FROM carryover_ledger co
            WHERE co.tenant_id = %(tenant_id)s AND co.customer_id = %(customer_id)s AND co.status = 'outstanding'
        ), 0) AS active_carryover_ngn
"""


def customer_credit_exposure(tenant_id: str, customer_id: str) -> dict[str, Decimal]:
    """What the customer owes, split into open invoices and carried-over debt that no invoice has taken yet.

    Returns:
        ``{"unpaid_billing_ngn", "active_carryover_ngn"}``; their sum is the exposure.
    """
    rows = execute_with_tenant(tenant_id, _EXPOSURE_SQL, {"tenant_id": tenant_id, "customer_id": customer_id})
    row = rows[0] if rows else {}
    return {
        "unpaid_billing_ngn": Decimal(str(row.get("unpaid_billing_ngn") or 0)),
        "active_carryover_ngn": Decimal(str(row.get("active_carryover_ngn") or 0)),
    }
