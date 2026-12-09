"""The Phase 0 reconciliation report: flat rows per tenant, and one tenant's failure doesn't stop the rest."""

from decimal import Decimal
from unittest.mock import patch

from services.scheduled import money_reconciliation as rec


def test_rows_are_tagged_by_kind_and_a_failing_tenant_is_reported_not_raised() -> None:
    def receipts(tenant_id: str) -> list[dict]:
        if tenant_id == "t2":
            raise RuntimeError("db down")
        return [{"gateway_transaction_id": "tx-1", "amount_ngn": Decimal("100")}]

    with (
        patch.object(rec, "tenants", return_value=[{"id": "t1", "company_name": "A"}, {"id": "t2", "company_name": "B"}]),
        patch.object(rec, "gateway_receipts_without_payment", side_effect=receipts),
        patch.object(rec, "storage_fees_on_reissued_notes", return_value=[{"fee_id": "f1"}]),
    ):
        rows = rec.report()

    assert [(r["tenant_id"], r["kind"]) for r in rows] == [
        ("t1", "gateway_receipt"),
        ("t1", "storage_fee"),
        ("t2", "error"),
    ]
    assert rows[-1]["detail"] == "RuntimeError", "the error row names the failure type only"


def test_only_overcharged_days_are_returned() -> None:
    fee_rows = [
        {"fee_id": "over", "cartons_held": 6, "daily_rate_ngn": Decimal("500"), "amount_ngn": Decimal("8000")},
        {"fee_id": "fair", "cartons_held": 6, "daily_rate_ngn": Decimal("500"), "amount_ngn": Decimal("3000")},
    ]
    with patch.object(rec, "execute_with_tenant", return_value=fee_rows):
        found = rec.storage_fees_on_reissued_notes("t1")
    assert [(r["fee_id"], r["overcharge_ngn"]) for r in found] == [("over", Decimal("5000"))]
