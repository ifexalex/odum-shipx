#!/usr/bin/env python3
"""List the money the journey audit's Phase 0 leaks left behind (read-only).

Finds gateway receipts that reached no invoice (dropped DVA transfers, and card or DVA payments refused because the
invoice's debt had been carried over) and storage fees charged on reissued release notes. It changes nothing: each row
is for a person to apply, reverse or refund through the app, as ``docs/runbook.md`` describes. See
``services/scheduled/money_reconciliation.py`` for what each check means.

Usage (inside the network that reaches the database, with the usual ``DATABASE_*`` settings)::

    python3 scripts/reconcile_money_phase0.py --out phase0_reconciliation.csv

The CSV holds tenant names, invoice numbers and amounts, but no customer contact details. Keep it out of the repo.
"""

import argparse
import csv
import sys
from collections import Counter

from services.scheduled import money_reconciliation

_COLUMNS = [
    "kind",
    "tenant_id",
    "tenant",
    "gateway_transaction_id",
    "channel",
    "received_at",
    "billing_id",
    "invoice_number",
    "fee_id",
    "accrual_date",
    "cartons_charged",
    "cartons_held",
    "daily_rate_ngn",
    "amount_ngn",
    "shortfall_ngn",
    "overcharge_ngn",
    "detail",
]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Phase 0 money reconciliation (read-only)")
    parser.add_argument("--out", required=True, help="CSV file to write")
    args = parser.parse_args(argv)

    rows = money_reconciliation.report()
    with open(args.out, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    counts = Counter(row["kind"] for row in rows)
    print(
        f"Wrote {len(rows)} rows to {args.out}: {counts.get('gateway_receipt', 0)} gateway receipts with no payment, "
        f"{counts.get('storage_fee', 0)} storage fee days overcharged, {counts.get('error', 0)} tenants failed."
    )
    return 1 if counts.get("error") else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
