"""Which packing lists a customer sees, and what they are sent about them, against a real database (CU-12, JD-6 A).

A customer sees their approved packing lists and the ones waiting for approval; drafts and rejected lists stay
hidden from the list, the detail route and search. What they are sent is an allowlist: no staff names, approval
comments or item hold reasons. Only a database shows that the status predicate is valid SQL and that the counts
agree with the rows.
"""

import uuid

import pytest

from services.packing_list import service as pl_service
from services.search import service as search_service
from shared.exceptions import ResourceNotFoundError
from shared.tenant_context import TenantContext, UserRole

pytestmark = pytest.mark.db

_STATUSES = ("draft", "pending_approval", "approved", "rejected")


@pytest.fixture
def lists(world, admin):
    """Customer 0 has a portal login and one packing list in every status, each with one held carton."""
    login = str(uuid.uuid4())
    ids: dict = {"login": login}
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant_user (id, tenant_id, email, full_name, role) VALUES (%s, %s, %s, 'Ngozi', 'customer')",
            (login, world["tenant"], f"ngozi-{login[:6]}@example.test"),
        )
        cur.execute("UPDATE customer SET user_id = %s WHERE id = %s", (login, world["customers"][0]))
        for status in _STATUSES:
            pl = str(uuid.uuid4())
            cur.execute(
                "INSERT INTO packing_list (id, tenant_id, container_id, customer_id, reference, status, created_by, "
                'approval_comments) VALUES (%s, %s, %s, %s, %s, %s, %s, \'[{"comment": "internal note"}]\'::jsonb)',
                (pl, world["tenant"], world["containers"][0], world["customers"][0], f"PL-VIS-{status}", status, world["user"]),
            )
            cur.execute(
                "INSERT INTO packing_list_item (packing_list_id, description, carton_tag, tracking_code, cbm, on_hold, "
                "hold_reason) VALUES (%s, 'goods', %s, %s, 1, TRUE, 'customs query')",
                (pl, f"TAG-VIS-{status}", f"TRK-VIS-{status}"),
            )
            ids[status] = pl
    return ids


def _customer(world, lists) -> TenantContext:
    return TenantContext(tenant_id=world["tenant"], user_id=lists["login"], role=UserRole.CUSTOMER)


def _staff(world) -> TenantContext:
    return TenantContext(tenant_id=world["tenant"], user_id=world["user"], role=UserRole.NIGERIA_OFFICE_STAFF)


class TestCustomerList:
    def test_a_customer_sees_only_approved_and_pending_lists(self, world, lists):
        rows, _, _, total = pl_service.list_packing_lists(world["tenant"], {}, 50, None, _customer(world, lists))
        assert {r["id"] for r in rows} == {lists["approved"], lists["pending_approval"]}
        assert total == 2

    def test_the_count_agrees_with_the_rows_across_pages(self, world, lists):
        rows, _, has_more, total = pl_service.list_packing_lists(world["tenant"], {}, 1, None, _customer(world, lists))
        assert has_more and total == 2 and len(rows) == 1

    def test_asking_for_a_hidden_status_finds_nothing(self, world, lists):
        for status in ("draft", "rejected"):
            rows, _, _, total = pl_service.list_packing_lists(
                world["tenant"], {"status": status}, 50, None, _customer(world, lists)
            )
            assert rows == [] and total == 0, status

    def test_list_rows_carry_no_internal_fields(self, world, lists):
        rows, _, _, _ = pl_service.list_packing_lists(world["tenant"], {}, 50, None, _customer(world, lists))
        for row in rows:
            assert not {"approval_comments", "created_by", "approved_by", "rejected_by", "tenant_id"} & row.keys()

    def test_staff_still_see_every_status_with_their_fields(self, world, lists):
        rows, _, _, _ = pl_service.list_packing_lists(world["tenant"], {}, 50, None, _staff(world))
        assert {lists[s] for s in _STATUSES} <= {r["id"] for r in rows}
        assert all("approval_comments" in r for r in rows)


class TestCustomerDetail:
    @pytest.mark.parametrize("status", ["draft", "rejected"])
    def test_a_hidden_list_is_not_found(self, world, lists, status):
        with pytest.raises(ResourceNotFoundError):
            pl_service.get_packing_list(world["tenant"], lists[status], _customer(world, lists))

    def test_the_detail_has_no_staff_names_comments_or_hold_reasons(self, world, lists):
        pl = pl_service.get_packing_list(world["tenant"], lists["pending_approval"], _customer(world, lists))
        assert pl["status"] == "pending_approval"
        assert not {"approval_comments", "created_by_name", "approved_by_name", "rejected_by_name", "customer_phone"} & pl.keys()
        assert pl["items"] and not {"hold_reason", "on_hold", "batch_ref"} & pl["items"][0].keys()
        assert pl["items"][0]["tracking_code"] == "TRK-VIS-pending_approval"

    def test_staff_see_the_internal_fields(self, world, lists):
        pl = pl_service.get_packing_list(world["tenant"], lists["approved"], _staff(world))
        assert pl["approval_comments"] == [{"comment": "internal note"}]
        assert pl["items"][0]["hold_reason"] == "customs query"


class TestCustomerSearch:
    def test_search_finds_only_the_visible_lists(self, world, lists):
        result = search_service.search(world["tenant"], "PL-VIS", _customer(world, lists))
        found = {r["id"] for r in result["results"] if r["kind"] == "shipment"}
        assert found == {lists["approved"], lists["pending_approval"]}

    def test_a_hidden_lists_tracking_code_finds_nothing(self, world, lists):
        for status in ("draft", "rejected"):
            assert search_service.search(world["tenant"], f"TRK-VIS-{status}", _customer(world, lists))["results"] == []

    def test_staff_search_still_finds_every_status(self, world, lists):
        ctx = TenantContext(tenant_id=world["tenant"], user_id=world["user"], role=UserRole.TENANT_ADMIN)
        found = {r["id"] for r in search_service.search(world["tenant"], "PL-VIS", ctx)["results"] if r["kind"] == "shipment"}
        assert {lists[s] for s in _STATUSES} <= found
