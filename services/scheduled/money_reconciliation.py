"""Read-only money reconciliation for the journey audit's Phase 0 repair (CU-01, CU-02, CU-08).

Phase 0 stops three leaks going forward; this finds what they left behind, so each record can be applied, reversed or
refunded by a person with an audit trail. It changes nothing.

* **Gateway receipts with no payment**: a Paystack transfer or card charge the platform-fee ledger saw but no invoice
  took and no held receipt covers. Before Phase 0 a DVA transfer with no pending quote ended here (CU-01), and so did a
  card or DVA payment refused because the invoice's debt had been carried over (``carryover_already_applied``, CU-08).
* **Storage fees charged on a reissued note**: a day's fee on an invoice that was billing an expired note after it had
  been reissued, so the reissued cartons were charged twice, or charged after they were collected (CU-02). Each row
  shows what was charged and what the cartons held that day come to, using pickups recorded before that day.

Run from ``scripts/reconcile_money_phase0.py``. The ledger is platform-only, so it is read in PLATFORM scope; every other
table has strict per-tenant row-level security, so those reads run tenant by tenant.
"""

import logging
from decimal import Decimal
from typing import Any

from shared.db import execute_with_tenant
from shared.tenant_context import PLATFORM_TENANT_ID

logger = logging.getLogger(__name__)


def tenants() -> list[dict[str, Any]]:
    """Every tenant, whatever its status: a suspended or offboarding tenant can still owe or be owed money."""
    return execute_with_tenant(PLATFORM_TENANT_ID, "SELECT id, company_name FROM tenant ORDER BY created_at")


def gateway_receipts_without_payment(tenant_id: str) -> list[dict[str, Any]]:
    """Ledger rows for this tenant whose transfer or charge was not fully applied or held.

    Catches both completely unapplied receipts and multi-invoice bundles where one invoice failed and left a shortfall
    of more than NGN 1.00 relative to ``invoice_amount_ngn - collected_fee_ngn``.

    Returns:
        One dict per receipt: ``gateway_transaction_id``, ``channel``, ``amount_ngn``, ``billing_id``, ``received_at``,
        ``shortfall_ngn``.
    """
    ledger = execute_with_tenant(
        PLATFORM_TENANT_ID,
        """
        SELECT gateway_transaction_id, channel, invoice_amount_ngn AS amount_ngn,
               COALESCE(collected_fee_ngn, 0) AS collected_fee_ngn,
               billing_id, created_at AS received_at
        FROM platform_fee_ledger
        WHERE tenant_id = %s
        ORDER BY created_at
        """,
        (tenant_id,),
    )
    if not ledger:
        return []
    tx_ids = [str(row["gateway_transaction_id"]) for row in ledger]
    handled = execute_with_tenant(
        tenant_id,
        """
        SELECT tx, SUM(amount_ngn) AS recorded_ngn
        FROM (
            SELECT split_part(gateway_transaction_id, ':', 1) AS tx, amount_ngn
            FROM payment_record
            WHERE tenant_id = %(tenant_id)s AND split_part(gateway_transaction_id, ':', 1) = ANY(%(tx)s)
            UNION ALL
            SELECT gateway_transaction_id AS tx, amount_ngn
            FROM dva_unapplied_receipt
            WHERE tenant_id = %(tenant_id)s AND gateway_transaction_id = ANY(%(tx)s)
        ) combined
        GROUP BY tx
        """,
        {"tenant_id": tenant_id, "tx": tx_ids},
    )
    recorded_by_tx = {str(row["tx"]): Decimal(str(row["recorded_ngn"] or 0)) for row in handled}
    out: list[dict[str, Any]] = []
    for row in ledger:
        tx = str(row["gateway_transaction_id"])
        expected_credit = max(
            Decimal("0.00"),
            Decimal(str(row["amount_ngn"] or 0)) - Decimal(str(row["collected_fee_ngn"] or 0)),
        )
        recorded = recorded_by_tx.get(tx, Decimal("0.00"))
        shortfall = expected_credit - recorded
        if tx not in recorded_by_tx or shortfall > Decimal("1.00"):
            out.append(
                {
                    "gateway_transaction_id": tx,
                    "channel": row["channel"],
                    "amount_ngn": row["amount_ngn"],
                    "billing_id": row["billing_id"],
                    "received_at": row["received_at"],
                    "shortfall_ngn": max(shortfall, Decimal("0.00")),
                }
            )
    return out


def storage_fees_on_reissued_notes(tenant_id: str) -> list[dict[str, Any]]:
    """Storage fee days charged while the invoice had an expired note that had already been reissued.

    ``cartons_held`` counts, on the fee's day, the invoice's notes that existed by then, less pickups recorded before
    that day, leaving out any expired note already reissued (its cartons are on the reissue). A reissue is a child
    created after its parent's ``valid_until``, the same test the storage job now uses. Notes still inside their grace
    period are counted as held too, so the overcharge errs low, never high.

    Returns:
        One dict per fee day with ``overcharge_ngn`` > 0: ``fee_id``, ``billing_id``, ``invoice_number``,
        ``accrual_date``, ``cartons_charged``, ``cartons_held``, ``daily_rate_ngn``, ``amount_ngn``, ``overcharge_ngn``.
    """
    rows = execute_with_tenant(
        tenant_id,
        """
        WITH reissued AS (
            SELECT parent.id AS parent_id, parent.billing_id,
                   MIN((child.created_at AT TIME ZONE 'UTC')::date) AS reissued_on
            FROM release_note parent
            JOIN release_note child
              ON child.parent_release_note_id = parent.id AND child.tenant_id = parent.tenant_id
            WHERE parent.tenant_id = %(tenant_id)s
              AND parent.status = 'expired'
              AND child.status <> 'cancelled'
              AND (
                  parent.valid_until IS NULL
                  OR (child.created_at AT TIME ZONE 'UTC')::date > parent.valid_until
              )
            GROUP BY parent.id, parent.billing_id
        )
        SELECT f.id AS fee_id, f.billing_id, b.invoice_number, f.accrual_date,
               f.cartons_in_storage AS cartons_charged, f.daily_rate_ngn, f.amount_ngn,
               (
                   SELECT COALESCE(SUM(GREATEST(
                       n.total_cartons - COALESCE((
                           SELECT SUM(pr.cartons_count) FROM pickup_record pr
                           WHERE pr.tenant_id = n.tenant_id AND pr.release_note_id = n.id
                             AND (pr.created_at AT TIME ZONE 'UTC')::date < f.accrual_date
                       ), 0),
                       0)), 0)
                   FROM release_note n
                   WHERE n.tenant_id = f.tenant_id AND n.billing_id = f.billing_id
                     AND n.status <> 'cancelled'
                     AND (n.created_at AT TIME ZONE 'UTC')::date <= f.accrual_date
                     AND NOT EXISTS (
                         SELECT 1 FROM reissued r WHERE r.parent_id = n.id AND r.reissued_on <= f.accrual_date
                     )
               ) AS cartons_held
        FROM storage_fee_log f
        JOIN billing b ON b.id = f.billing_id AND b.tenant_id = f.tenant_id
        WHERE f.tenant_id = %(tenant_id)s
          AND f.waived_at IS NULL
          AND b.status NOT IN ('cancelled', 'waived')
          AND EXISTS (
              SELECT 1 FROM reissued r WHERE r.billing_id = f.billing_id AND r.reissued_on <= f.accrual_date
          )
        ORDER BY f.billing_id, f.accrual_date
        """,
        {"tenant_id": tenant_id},
    )
    out = []
    for row in rows:
        should_be = Decimal(int(row["cartons_held"])) * Decimal(str(row["daily_rate_ngn"]))
        overcharge = Decimal(str(row["amount_ngn"])) - should_be
        if overcharge > 0:
            out.append({**row, "cartons_held": int(row["cartons_held"]), "overcharge_ngn": overcharge})
    return out


def report() -> list[dict[str, Any]]:
    """Both checks for every tenant, as flat rows for a CSV: ``kind`` is ``gateway_receipt`` or ``storage_fee``.

    A tenant whose check fails is reported as a ``kind = "error"`` row and the run carries on.
    """
    rows: list[dict[str, Any]] = []
    for tenant in tenants():
        tenant_id = str(tenant["id"])
        base = {"tenant_id": tenant_id, "tenant": tenant.get("company_name")}
        try:
            for receipt in gateway_receipts_without_payment(tenant_id):
                rows.append({**base, "kind": "gateway_receipt", **receipt})
            for fee in storage_fees_on_reissued_notes(tenant_id):
                rows.append({**base, "kind": "storage_fee", **fee})
        except Exception as exc:
            logger.exception("Reconciliation failed for tenant %s", tenant_id)
            rows.append({**base, "kind": "error", "detail": type(exc).__name__})
    return rows
