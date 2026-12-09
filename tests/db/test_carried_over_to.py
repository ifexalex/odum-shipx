"""Every billing read names where a carried-over invoice's debt went (journey audit CU-08), as the application role.

The single read, the staff list and the customer's own list share one select, so a moved invoice reads the same in
all three; before, the customer's list never carried ``carried_over_to`` and offered payment on a debt already moved.
"""

import uuid

import pytest

from tests.db.support import _make_invoice

pytestmark = pytest.mark.db


def _carry_over(admin, world, target_billing_id: str) -> str:
    """A source invoice whose debt an applied carryover moved onto ``target_billing_id``."""
    source = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO billing (id, tenant_id, customer_id, container_id, invoice_number, cbm_rate_usd, exchange_rate_ngn, "
            "total_ngn, status) VALUES (%s, %s, %s, %s, %s, 1, 1, 5000, 'released_with_outstanding')",
            (source, world["tenant"], world["customers"][0], world["containers"][5], f"SRC-{source[:6]}"),
        )
        cur.execute(
            "INSERT INTO carryover_ledger (tenant_id, customer_id, source_billing_id, target_billing_id, carryover_amount_ngn, "
            "status, applied_at) VALUES (%s, %s, %s, %s, 5000, 'applied', now())",
            (world["tenant"], world["customers"][0], source, target_billing_id),
        )
    return source


class TestCarriedOverTo:
    def test_the_single_read_and_both_lists_agree(self, admin, world):
        from services.billing import repository as repo

        target = _make_invoice(admin, world)
        source = _carry_over(admin, world, target)

        single = repo.get_billing_by_id(world["tenant"], source)
        staff_rows, _, _ = repo.list_billing_all(world["tenant"], {"customer_id": world["customers"][0]}, limit=50)
        customer_rows = repo.list_billing_for_customer(world["tenant"], world["customers"][0])

        for row in (
            single,
            *[r for r in staff_rows if str(r["id"]) == source],
            *[r for r in customer_rows if str(r["id"]) == source],
        ):
            assert str(row["carried_over_to_billing_id"]) == target
            assert row["carried_over_to_invoice_number"]
        assert sum(str(r["id"]) == source for r in staff_rows) == 1
        assert sum(str(r["id"]) == source for r in customer_rows) == 1

    def test_an_invoice_with_nothing_carried_over_reads_null(self, admin, world):
        from services.billing import repository as repo

        billing_id = _make_invoice(admin, world)

        assert repo.get_billing_by_id(world["tenant"], billing_id)["carried_over_to_billing_id"] is None
        rows = repo.list_billing_for_customer(world["tenant"], world["customers"][0], world["containers"][0])
        assert [str(r["id"]) for r in rows] == [billing_id]
        assert rows[0]["carried_over_to_billing_id"] is None
