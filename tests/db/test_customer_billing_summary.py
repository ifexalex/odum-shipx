"""What a customer owes, counted once, against real Postgres as the application role (journey audit CU-03).

One customer holds every case at once: an open invoice that took a carried-over debt, a part-paid invoice, a
cancelled one, a waived one with a payment on it, and the released-on-credit invoice whose debt was carried over.
The customer summary, each invoice's ``amount_due_ngn``, the staff billing stats and receivables must all agree on
21,000 owed. Before, the customer pages summed raw balances (cancelled 7,000 and the moved 5,000 counted as owed),
and staff stats and receivables counted the moved 5,000 twice.
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest

from shared.tenant_context import TenantContext, UserRole

pytestmark = pytest.mark.db

D = Decimal


def _invoice(admin, world, container: int, *, total: str, paid: str = "0", status: str) -> str:
    billing_id = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO billing (id, tenant_id, customer_id, container_id, invoice_number, cbm_rate_usd, exchange_rate_ngn, "
            "total_ngn, amount_paid_ngn, status, billed_at) VALUES (%s, %s, %s, %s, %s, 1, 1, %s, %s, %s, now())",
            (
                billing_id,
                world["tenant"],
                world["customers"][0],
                world["containers"][container],
                f"SUM-{billing_id[:6]}",
                total,
                paid,
                status,
            ),
        )
    return billing_id


@pytest.fixture
def books(admin, world) -> dict[str, str]:
    """The five invoices; ``moved`` carried its 5,000 onto ``target`` (whose total of 15,000 includes it)."""
    ids = {
        "target": _invoice(admin, world, 0, total="15000", status="unpaid"),
        "part_paid": _invoice(admin, world, 1, total="10000", paid="4000", status="partially_paid"),
        "cancelled": _invoice(admin, world, 2, total="7000", status="cancelled"),
        "waived": _invoice(admin, world, 3, total="3000", paid="1000", status="waived"),
        "moved": _invoice(admin, world, 4, total="5000", status="released_with_outstanding"),
    }
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO carryover_ledger (tenant_id, customer_id, source_billing_id, target_billing_id, carryover_amount_ngn, "
            "status, applied_at) VALUES (%s, %s, %s, %s, 5000, 'applied', now())",
            (world["tenant"], world["customers"][0], ids["moved"], ids["target"]),
        )
    return ids


class TestCustomerBillingSummary:
    def test_totals_count_each_naira_once(self, world, books) -> None:
        from services.billing import repository as repo

        row = repo.get_customer_billing_summary(world["tenant"], world["customers"][0])

        assert row["invoice_count"] == 4  # the cancelled invoice is not one
        assert row["open_invoice_count"] == 2
        assert row["settled_invoice_count"] == 1  # waived only; moved unpaid debt is not settled
        assert D(row["total_billed_ngn"]) == D("25000")  # 15,000 − 5,000 moved in + 10,000 + 5,000
        assert D(row["total_paid_ngn"]) == D("5000")  # 4,000 + 1,000 on the waived invoice
        assert D(row["amount_due_ngn"]) == D("21000")  # 15,000 + 6,000

    def test_open_only_and_settled_only_filters_match_summary_and_exclude_moved_debt(self, world, books) -> None:
        from services.billing import repository as repo

        open_rows, _, _ = repo.list_billing_all(world["tenant"], {"customer_id": world["customers"][0], "open_only": True}, 50)
        settled_rows, _, _ = repo.list_billing_all(
            world["tenant"], {"customer_id": world["customers"][0], "settled_only": True}, 50
        )

        assert {str(r["id"]) for r in open_rows} == {books["target"], books["part_paid"]}
        assert {str(r["id"]) for r in settled_rows} == {books["waived"]}

    def test_customer_has_unpaid_balance_ignores_carried_over_source_once_target_is_paid(self, admin, world, books) -> None:
        from services.tenant_management import repository as tm_repo

        assert tm_repo.customer_has_unpaid_balance(world["tenant"], world["customers"][0]) is True
        with admin.cursor() as cur:
            cur.execute(
                "UPDATE billing SET amount_paid_ngn = total_ngn, status = 'paid' WHERE id IN (%s, %s)",
                (books["target"], books["part_paid"]),
            )
        # Source invoice ``moved`` still has status='released_with_outstanding' and balance_ngn=5000,
        # but its carryover is 'applied' so GDPR self-erasure must no longer see unpaid debt.
        assert tm_repo.customer_has_unpaid_balance(world["tenant"], world["customers"][0]) is False

    def test_each_invoice_says_what_is_due_on_it(self, world, books) -> None:
        from services.billing import service

        staff = TenantContext(tenant_id=world["tenant"], user_id=world["user"], role=UserRole.TENANT_ADMIN)
        invoices = {inv["id"]: inv for inv in service.get_billing_for_customer(world["tenant"], world["customers"][0], staff)}

        due = {name: invoices[billing_id]["amount_due_ngn"] for name, billing_id in books.items()}
        assert due == {"target": D("15000"), "part_paid": D("6000"), "cancelled": 0, "waived": 0, "moved": 0}
        assert invoices[books["cancelled"]]["outstanding_ngn"] == D("7000")  # the raw balance is unchanged
        assert sum(due.values()) == D(
            service.get_customer_billing_summary(world["tenant"], staff, world["customers"][0])["amount_due_ngn"]
        )

    def test_a_customer_with_no_invoices_reads_zero(self, world) -> None:
        from services.billing import repository as repo

        row = repo.get_customer_billing_summary(world["tenant"], world["customers"][1])
        assert row["invoice_count"] == 0 and D(row["amount_due_ngn"]) == 0


class TestStaffTotalsAgree:
    def test_billing_stats_leave_out_the_moved_debt(self, world, books) -> None:
        from services.billing import repository as repo

        assert D(repo.get_billing_stats(world["tenant"])["outstanding_ngn"]) == D("21000")

    def test_the_overdue_filter_leaves_out_the_moved_debt(self, admin, world, books) -> None:
        from services.billing import repository as repo

        with admin.cursor() as cur:
            cur.execute("UPDATE billing SET billed_at = now() - interval '45 days' WHERE tenant_id = %s", (world["tenant"],))
        rows, _, _ = repo.list_billing_all(world["tenant"], {"overdue": True}, limit=50)

        assert {str(r["id"]) for r in rows} == {books["target"], books["part_paid"]}
        assert repo.get_billing_stats(world["tenant"])["overdue"] == 2

    def test_receivables_age_the_debt_once(self, world, books) -> None:
        from services.billing import receivables

        with patch("services.billing.receivables.resolve_policy_for_date", return_value={}):
            result = receivables.get_receivables(world["tenant"], as_of_date=datetime.now(UTC).date())

        assert sum(D(b["amount_ngn"]) for b in result["buckets"]) == D("21000")
        (debtor,) = result["debtors"]
        assert D(debtor["total_owed_ngn"]) == D("21000") and debtor["invoice_count"] == 2

    def test_the_dashboard_leaves_out_the_moved_debt(self, admin, world, books) -> None:
        from services.tenant_management import dashboard

        with admin.cursor() as cur:
            cur.execute("UPDATE billing SET created_at = now() - interval '45 days' WHERE tenant_id = %s", (world["tenant"],))
        with patch("services.tenant_management.dashboard.get_effective_dollar_rate", return_value=None):
            kpis = dashboard.get_admin_dashboard(world["tenant"], actor_id=world["user"])["kpis"]

        assert D(kpis["outstanding_ngn"]) == D("21000")
        assert D(kpis["overdue_30d_ngn"]) == D("21000") and kpis["overdue_30d_count"] == 2

    def test_the_receivables_report_leaves_out_the_moved_debt(self, world, books) -> None:
        from services.tenant_management import reports

        now = datetime.now(UTC)
        metrics, top_open = reports._receivables_report(
            world["tenant"], now - timedelta(days=1), now + timedelta(days=1), now - timedelta(days=3), now - timedelta(days=2)
        )

        open_balance = next(m for m in metrics if m["key"] == "open_balance_ngn")
        assert D(str(open_balance["current"])) == D("21000")
        (row,) = top_open
        assert D(row["open_ngn"]) == D("21000") and row["invoice_count"] == 2

    def test_container_billing_report_leaves_out_the_moved_debt(self, world, books) -> None:
        from services.billing import repository as repo

        rows = repo.get_container_billing(world["tenant"], None, None, limit=50)
        assert sum(D(str(r["outstanding"])) for r in rows) == D("21000")
