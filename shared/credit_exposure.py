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
(``services/tenant_management``).
"""

from decimal import Decimal

from shared.db import execute_with_tenant

_EXPOSURE_SQL = """
    SELECT
        COALESCE((
            SELECT SUM(GREATEST(b.balance_ngn, 0))
            FROM billing b
            WHERE b.tenant_id = %(tenant_id)s
              AND b.customer_id = %(customer_id)s
              AND b.status NOT IN ('cancelled', 'waived', 'paid', 'overpaid')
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
