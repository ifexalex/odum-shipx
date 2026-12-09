"""What a customer is sent about their packing lists, and which ones (journey audit CU-12, owner decision JD-6 A).

The exact field lists are pinned here: adding a field to what customers receive is a decision, so it must show up
as a change to this test.
"""

from unittest.mock import patch

import pytest

from services.excel import service as excel_service
from services.packing_list import service as pl_service
from shared.exceptions import ResourceNotFoundError
from shared.packing_list_visibility import CUSTOMER_VISIBLE_STATUSES, customer_can_see
from shared.tenant_context import TenantContext, UserRole

_CUSTOMER_FIELDS = {
    "id",
    "reference",
    "status",
    "customer_id",
    "customer_name",
    "container_id",
    "container_number",
    "container_status",
    "container_eta",
    "container_ship_date",
    "vessel_name",
    "voyage_number",
    "shipping_line",
    "origin",
    "destination",
    "arrival_warehouse_name",
    "loading_date",
    "delivery_date",
    "delivery_date_mode",
    "ship_date",
    "estimated_arrival_date",
    "loading_receipt_number",
    "loaded_at",
    "supplier_name",
    "supplier_phone",
    "remarks",
    "created_at",
    "updated_at",
    "carton_count",
    "package_count",
    "package_mix",
    "total_cbm",
    "total_weight_kg",
}
_CUSTOMER_ITEM_FIELDS = {
    "id",
    "description",
    "quantity",
    "package_unit",
    "bale_type",
    "bale_no",
    "carton_tag",
    "tracking_code",
    "cbm",
    "length_cm",
    "width_cm",
    "height_cm",
    "weight_dispatch_kg",
    "weight_actual_kg",
    "received_date",
    "loading_date",
    "declared_value_usd",
    "declared_value_cny",
    "declared_value_currency",
    "delivery_note_number",
    "original_receipt_number",
    "created_at",
}
_INTERNAL_FIELDS = {
    "tenant_id",
    "release_note_issued",
    "collected",
    "manifest_id",
    "approval_comments",
    "approved_by",
    "approved_at",
    "rejected_by",
    "rejected_at",
    "created_by",
    "approved_by_name",
    "rejected_by_name",
    "created_by_name",
    "customer_phone",
    "customer_whatsapp",
    "container_parcel_number",
}
_INTERNAL_ITEM_FIELDS = {"packing_list_id", "on_hold", "hold_reason", "batch_ref", "delivery_zone", "quantity_raw"}


def _row() -> dict:
    """A packing list row as the detail query returns it: every customer field and every internal one."""
    item = {k: f"item-{k}" for k in _CUSTOMER_ITEM_FIELDS | _INTERNAL_ITEM_FIELDS}
    return {**{k: f"pl-{k}" for k in _CUSTOMER_FIELDS | _INTERNAL_FIELDS}, "items": [item]}


def _customer_ctx() -> TenantContext:
    return TenantContext(tenant_id="t-1", user_id="u-cust", role=UserRole.CUSTOMER)


class TestVisibilityRule:
    def test_customers_see_approved_and_pending_only(self):
        assert CUSTOMER_VISIBLE_STATUSES == ("pending_approval", "approved")
        assert [s for s in ("draft", "pending_approval", "approved", "rejected", None) if customer_can_see(s)] == [
            "pending_approval",
            "approved",
        ]


class TestCustomerView:
    def test_the_exact_fields_a_customer_receives(self):
        view = pl_service.customer_packing_list(_row())
        assert set(view) == _CUSTOMER_FIELDS | {"items", "customer_stage"}
        assert set(view["items"][0]) == _CUSTOMER_ITEM_FIELDS

    def test_a_list_row_without_items_stays_without_items(self):
        row = _row()
        del row["items"]
        assert "items" not in pl_service.customer_packing_list(row)

    def test_the_allowlists_match_this_test(self):
        """A field added to the service's allowlist without updating this test fails here."""
        assert pl_service._CUSTOMER_PACKING_LIST_FIELDS == _CUSTOMER_FIELDS
        assert pl_service._CUSTOMER_PACKING_LIST_ITEM_FIELDS == _CUSTOMER_ITEM_FIELDS


class TestServiceAppliesTheRule:
    def test_a_customers_list_is_filtered_and_projected(self):
        with (
            patch.object(pl_service.repo, "get_customer_by_user_id", return_value={"id": "c-1"}),
            patch.object(pl_service.repo, "list_packing_lists", return_value=([_row()], None, False)) as listed,
        ):
            rows, _, _, total = pl_service.list_packing_lists("t-1", {"status": "draft"}, 50, None, _customer_ctx())
        filters = listed.call_args[0][1]
        assert filters["customer_id"] == "c-1"
        assert filters["statuses"] == CUSTOMER_VISIBLE_STATUSES
        assert filters["status"] == "draft"  # ANDed with the allowed set, so it matches nothing
        assert total == 1 and not _INTERNAL_FIELDS & rows[0].keys()

    def test_staff_lists_are_not_filtered_or_projected(self):
        ctx = TenantContext(tenant_id="t-1", user_id="u-staff", role=UserRole.NIGERIA_OFFICE_STAFF)
        with patch.object(pl_service.repo, "list_packing_lists", return_value=([_row()], None, False)) as listed:
            rows, _, _, _ = pl_service.list_packing_lists("t-1", {}, 50, None, ctx)
        assert "statuses" not in listed.call_args[0][1]
        assert "approval_comments" in rows[0]

    @pytest.mark.parametrize("status", ["draft", "rejected"])
    def test_a_customers_hidden_list_is_not_found(self, status):
        pl = {**_row(), "status": status, "customer_id": "c-1"}
        with (
            patch.object(pl_service.repo, "get_packing_list_by_id", return_value=pl),
            patch.object(pl_service.repo, "get_customer_by_user_id", return_value={"id": "c-1"}),
            patch.object(pl_service.repo, "get_items_by_packing_list") as items,
            pytest.raises(ResourceNotFoundError),
        ):
            pl_service.get_packing_list("t-1", "pl-1", _customer_ctx())
        items.assert_not_called()


class TestDocumentsApplyTheRule:
    @pytest.mark.parametrize("status", ["draft", "rejected"])
    def test_a_customer_gets_no_documents_for_a_hidden_list(self, status):
        with (
            patch.object(excel_service.repo, "get_customer_id_for_user", return_value="c-1"),
            pytest.raises(ResourceNotFoundError),
        ):
            excel_service._assert_customer_sees_packing_list("t-1", "u-cust", {"customer_id": "c-1", "status": status}, "pl-1")

    def test_a_customer_gets_documents_for_a_pending_list(self):
        with patch.object(excel_service.repo, "get_customer_id_for_user", return_value="c-1"):
            excel_service._assert_customer_sees_packing_list(
                "t-1", "u-cust", {"customer_id": "c-1", "status": "pending_approval"}, "pl-1"
            )

    def test_staff_get_documents_for_any_status(self):
        excel_service._assert_customer_sees_packing_list("t-1", None, {"customer_id": "c-1", "status": "draft"}, "pl-1")
