"""Unit tests for services.manifest.service — verification workflow."""

from unittest.mock import MagicMock, patch

import pytest

from shared.exceptions import BusinessRuleViolationError, ResourceNotFoundError
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


def _ctx(role: UserRole = UserRole.NIGERIA_OFFICE_STAFF) -> TenantContext:
    return TenantContext(tenant_id=TENANT_ID, user_id="user-1", role=role)


def _download_storage() -> MagicMock:
    """Fake StorageProvider returning a fixed presigned GET URL."""
    storage = MagicMock()
    storage.presigned_get_url.return_value = "https://s3/download"
    return storage


def _manifest(**kw) -> dict:
    base = {
        "id": "manifest-001",
        "tenant_id": TENANT_ID,
        "container_id": "container-001",
        "manifest_number": "ACME-MN-001",
        "verification_status": "pending",
        "created_by": "user-china",
    }
    base.update(kw)
    return base


# ---------------------------------------------------------------------------
# get_manifest
# ---------------------------------------------------------------------------


class TestGetManifest:
    def test_returns_manifest_with_customers(self):
        from services.manifest import service

        manifest = _manifest()
        customers = [{"customer_id": "cust-001", "total_cbm": 5.0}]

        with (
            patch.object(service.repo, "get_manifest_by_id", return_value=manifest),
            patch.object(service.repo, "get_customer_summaries", return_value=customers),
            patch.object(service.repo, "get_items_with_weights_for_manifest", return_value=[]),
            patch.object(service.repo, "get_missing_items_for_manifest", return_value=[]),
            patch.object(service.repo, "list_manifest_evidence", return_value=[]),
        ):
            result = service.get_manifest(TENANT_ID, "manifest-001")

        assert result["id"] == "manifest-001"
        assert result["customers"] == customers
        assert result["evidence"] == []

    def test_not_found_raises(self):
        from services.manifest import service

        with patch.object(service.repo, "get_manifest_by_id", return_value=None):
            with pytest.raises(ResourceNotFoundError):
                service.get_manifest(TENANT_ID, "nonexistent")


# ---------------------------------------------------------------------------
# verify_manifest — transition guards
# ---------------------------------------------------------------------------


class TestVerifyManifest:
    def _req(self, status: str, discrepancies=None) -> MagicMock:
        req = MagicMock()
        from services.manifest.models import VerificationStatus

        req.verification_status = VerificationStatus.verified if status == "verified" else VerificationStatus.discrepancies_found
        req.discrepancies = discrepancies or []
        return req

    def test_already_verified_raises(self):
        from services.manifest import service

        manifest = _manifest(verification_status="verified")

        with patch.object(service.repo, "get_manifest_by_id", return_value=manifest):
            with pytest.raises(BusinessRuleViolationError):
                service.verify_manifest(TENANT_ID, "manifest-001", self._req("verified"), actor_id="u", ctx=_ctx())

    def test_already_discrepancies_raises(self):
        from services.manifest import service

        manifest = _manifest(verification_status="discrepancies_found")

        with patch.object(service.repo, "get_manifest_by_id", return_value=manifest):
            with pytest.raises(BusinessRuleViolationError):
                service.verify_manifest(TENANT_ID, "manifest-001", self._req("discrepancies_found"), actor_id="u", ctx=_ctx())

    def test_not_found_raises(self):
        from services.manifest import service

        with patch.object(service.repo, "get_manifest_by_id", return_value=None):
            with pytest.raises(ResourceNotFoundError):
                service.verify_manifest(TENANT_ID, "nonexistent", self._req("verified"), actor_id="u", ctx=_ctx())

    def test_verified_transition_calls_set_verified(self):
        from services.manifest import service

        manifest = _manifest()
        updated = {**manifest, "verification_status": "verified"}
        customers = []

        with (
            patch.object(service.repo, "get_manifest_by_id", return_value=manifest),
            patch.object(service.repo, "set_manifest_verified", return_value=updated) as mock_verify,
            patch.object(service.repo, "get_customer_summaries", return_value=customers),
            patch.object(service.repo, "get_items_with_weights_for_manifest", return_value=[]),
            patch("services.manifest.service.log_audit"),
        ):
            result = service.verify_manifest(TENANT_ID, "manifest-001", self._req("verified"), actor_id="u", ctx=_ctx())

        mock_verify.assert_called_once_with(TENANT_ID, "manifest-001", "u", notes=None)
        assert result["verification_status"] == "verified"

    def test_discrepancies_transition_creates_missing_items(self):
        from services.manifest import service

        manifest = _manifest()
        updated = {**manifest, "verification_status": "discrepancies_found"}
        customers = []

        disc = MagicMock()
        disc.type = "missing"
        disc.carton_tags = ["TAG-001", "TAG-002"]
        disc.customer_id = "cust-001"
        disc.notes = "Missing at arrival"

        req = self._req("discrepancies_found", discrepancies=[disc])

        item = {"packing_list_id": "pl-001", "tracking_code": "TK-001"}

        with (
            patch.object(service.repo, "get_manifest_by_id", return_value=manifest),
            patch.object(service.repo, "set_manifest_discrepancies_found", return_value=updated),
            patch.object(service.repo, "get_item_by_carton_tag", return_value=item),
            patch.object(service.repo, "create_missing_item") as mock_create,
            patch.object(service.repo, "get_customer_summaries", return_value=customers),
            patch.object(service.repo, "get_items_with_weights_for_manifest", return_value=[]),
            patch("services.manifest.service.log_audit"),
        ):
            service.verify_manifest(TENANT_ID, "manifest-001", req, actor_id="u", ctx=_ctx())

        # One call per carton_tag
        assert mock_create.call_count == 2
        call_args = mock_create.call_args_list
        tags_used = [c[0][1]["carton_tag"] for c in call_args]
        assert "TAG-001" in tags_used
        assert "TAG-002" in tags_used

    def test_damaged_discrepancy_does_not_create_missing_item(self):
        """Damaged items are noted but no missing_item row is created."""
        from services.manifest import service

        manifest = _manifest()
        updated = {**manifest, "verification_status": "discrepancies_found"}

        disc = MagicMock()
        disc.type = "damaged"
        disc.carton_tags = ["TAG-999"]
        disc.customer_id = "cust-001"
        disc.notes = "Visibly damaged"

        req = self._req("discrepancies_found", discrepancies=[disc])

        with (
            patch.object(service.repo, "get_manifest_by_id", return_value=manifest),
            patch.object(service.repo, "set_manifest_discrepancies_found", return_value=updated),
            patch.object(service.repo, "create_missing_item") as mock_create,
            patch.object(service.repo, "get_customer_summaries", return_value=[]),
            patch.object(service.repo, "get_items_with_weights_for_manifest", return_value=[]),
            patch("services.manifest.service.log_audit"),
        ):
            service.verify_manifest(TENANT_ID, "manifest-001", req, actor_id="u", ctx=_ctx())

        mock_create.assert_not_called()

    def test_missing_item_with_no_packing_list_item_still_created(self):
        """carton_tag with no matching item → packing_list_id and tracking_code are None."""
        from services.manifest import service

        manifest = _manifest()
        updated = {**manifest, "verification_status": "discrepancies_found"}

        disc = MagicMock()
        disc.type = "missing"
        disc.carton_tags = ["UNKNOWN-TAG"]
        disc.customer_id = "cust-001"
        disc.notes = ""

        req = self._req("discrepancies_found", discrepancies=[disc])

        with (
            patch.object(service.repo, "get_manifest_by_id", return_value=manifest),
            patch.object(service.repo, "set_manifest_discrepancies_found", return_value=updated),
            patch.object(service.repo, "get_item_by_carton_tag", return_value=None),
            patch.object(service.repo, "create_missing_item") as mock_create,
            patch.object(service.repo, "get_customer_summaries", return_value=[]),
            patch.object(service.repo, "get_items_with_weights_for_manifest", return_value=[]),
            patch("services.manifest.service.log_audit"),
        ):
            service.verify_manifest(TENANT_ID, "manifest-001", req, actor_id="u", ctx=_ctx())

        mock_create.assert_called_once()
        created_data = mock_create.call_args[0][1]
        assert created_data["packing_list_id"] is None
        assert created_data["tracking_code"] is None

    def test_verify_logs_audit(self):
        from services.manifest import service

        manifest = _manifest()
        updated = {**manifest, "verification_status": "verified"}

        with (
            patch.object(service.repo, "get_manifest_by_id", return_value=manifest),
            patch.object(service.repo, "set_manifest_verified", return_value=updated),
            patch.object(service.repo, "get_customer_summaries", return_value=[]),
            patch.object(service.repo, "get_items_with_weights_for_manifest", return_value=[]),
            patch("services.manifest.service.log_audit") as mock_audit,
        ):
            service.verify_manifest(TENANT_ID, "manifest-001", self._req("verified"), actor_id="auditor", ctx=_ctx())

        mock_audit.assert_called_once()
        audit_kwargs = mock_audit.call_args[1]
        assert audit_kwargs["action"] == "STATUS_CHANGE"
        assert audit_kwargs["entity_type"] == "manifest"
        assert audit_kwargs["before_state"]["verification_status"] == "pending"


# ---------------------------------------------------------------------------
# list_manifests
# ---------------------------------------------------------------------------


class TestListManifests:
    def test_delegates_to_repo(self):
        from services.manifest import service

        rows = [_manifest()]
        with (
            patch.object(service.repo, "list_manifests", return_value=(rows, None, False)) as mock_list,
            patch.object(service.repo, "count_manifests", return_value=68) as mock_count,
        ):
            result, _cursor, has_more, total = service.list_manifests(TENANT_ID, {"verification_status": "pending"}, 20, None)

        mock_list.assert_called_once_with(TENANT_ID, {"verification_status": "pending"}, 20, None)
        # The total is counted with the same filters as the page (the list shows "1 of 68").
        mock_count.assert_called_once_with(TENANT_ID, {"verification_status": "pending"})
        assert len(result) == 1 and total == 68
        assert not has_more


# ---------------------------------------------------------------------------
# Verification evidence upload (F-D3, §6.3)
# ---------------------------------------------------------------------------


class TestEvidenceUpload:
    def test_generates_presigned_upload_and_records_row(self):
        from services.manifest import service
        from shared.providers.base import UploadTicket

        storage = MagicMock()
        storage.presigned_upload.return_value = UploadTicket(
            url="https://s3.example/bucket", method="PUT", headers={"Content-Type": "image/jpeg"}
        )
        with (
            patch.object(service.repo, "get_manifest_by_id", return_value=_manifest()),
            patch("shared.uploads.get_storage_provider", return_value=storage),
            patch.object(service.repo, "create_manifest_evidence", return_value={"id": "ev-1"}) as mock_create,
        ):
            result = service.generate_evidence_upload(
                TENANT_ID,
                "manifest-001",
                filename="damage.jpg",
                content_type="image/jpeg",
                actor_id="user-1",
                size_bytes=1024,
                label="Carton ABC-123",
            )

        # Tenant-isolated S3 key prefix.
        key = storage.presigned_upload.call_args.args[0]
        assert key.startswith(f"{TENANT_ID}/manifests/manifest-001/") and key.endswith("-damage.jpg")
        # Evidence row captured the label + key.
        stored = mock_create.call_args[0][1]
        assert stored["file_key"] == key
        assert stored["file_name"] == "damage.jpg"
        assert stored["label"] == "Carton ABC-123"
        assert result["evidence_id"] == "ev-1"
        assert result["upload_url"] == "https://s3.example/bucket"
        assert result["upload_method"] == "PUT"

    def test_rejects_disallowed_content_type(self):
        from services.manifest import service

        with pytest.raises(BusinessRuleViolationError):
            service.generate_evidence_upload(
                TENANT_ID,
                "manifest-001",
                filename="malware.exe",
                content_type="application/x-msdownload",
                actor_id="user-1",
                size_bytes=1024,
            )

    def test_missing_manifest_raises_not_found(self):
        from services.manifest import service

        with (
            patch.object(service.repo, "get_manifest_by_id", return_value=None),
            pytest.raises(ResourceNotFoundError),
        ):
            service.generate_evidence_upload(
                TENANT_ID,
                "nope",
                filename="x.png",
                content_type="image/png",
                actor_id="user-1",
                size_bytes=1024,
            )

    def test_get_manifest_serializes_evidence_with_download_url(self):
        from services.manifest import service

        evidence_row = {
            "id": "ev-1",
            "file_key": f"{TENANT_ID}/manifests/m/x.jpg",
            "file_name": "x.jpg",
            "file_type": "image/jpeg",
            "label": "note",
            "created_at": "2026-07-13T00:00:00Z",
        }
        with (
            patch.object(service.repo, "get_manifest_by_id", return_value=_manifest()),
            patch.object(service.repo, "get_customer_summaries", return_value=[]),
            patch.object(service.repo, "get_items_with_weights_for_manifest", return_value=[]),
            patch.object(service.repo, "get_missing_items_for_manifest", return_value=[]),
            patch.object(service.repo, "list_manifest_evidence", return_value=[evidence_row]),
            patch.object(service, "get_storage_provider", return_value=_download_storage()),
        ):
            result = service.get_manifest(TENANT_ID, "manifest-001")

        assert len(result["evidence"]) == 1
        ev = result["evidence"][0]
        assert ev["download_url"] == "https://s3/download"
        assert ev["file_name"] == "x.jpg"
        assert "file_key" not in ev  # internal key not leaked to the wire


class TestManifestPackageMixQuery:
    """The manifest list + detail queries carry a live package-mix breakdown
    (carton/bale/bag/sack/pallet counts) aggregated from approved packing-list
    items. Guards the SQL against accidental removal (mocked DB, so we inspect
    the query string rather than run it)."""

    def test_list_query_includes_package_mix_aggregation(self):
        from services.manifest import repository as repo

        with patch.object(repo, "execute_with_tenant", return_value=[]) as mock_exec:
            repo.list_manifests(TENANT_ID, {}, limit=10, cursor=None)

        sql = mock_exec.call_args.args[1]
        assert "package_mix" in sql
        assert "jsonb_object_agg" in sql
        assert "pli.package_unit" in sql
        assert "pl.status      = 'approved'" in sql

    def test_detail_query_includes_package_mix_aggregation(self):
        from services.manifest import repository as repo

        with patch.object(repo, "execute_with_tenant", return_value=[]) as mock_exec:
            repo.get_manifest_by_id(TENANT_ID, "mf-1")

        sql = mock_exec.call_args.args[1]
        assert "package_mix" in sql
        assert "jsonb_object_agg" in sql


class TestManifestCustomerDetail:
    """Combined per-customer manifest detail across all approved packing lists in a container."""

    MANIFEST_UUID = "11111111-1111-1111-1111-111111111111"
    CUSTOMER_UUID = "22222222-2222-2222-2222-222222222222"

    def test_combines_items_from_multiple_packing_lists(self):
        from services.manifest import service

        packing_lists = [
            {
                "id": "pl-1",
                "reference": "PL-001",
                "supplier_name": "Shenzhen Co",
                "status": "approved",
                "created_at": "2026-07-01T10:00:00Z",
                "customer_name": "Christopher Okonkwo",
                "customer_phone": "+2348033259345",
                "carton_count": 2,
                "total_cbm": "0.800",
                "total_weight_kg": "40.0",
            },
            {
                "id": "pl-2",
                "reference": "PL-002",
                "supplier_name": "Guangzhou Ltd",
                "status": "approved",
                "created_at": "2026-07-02T10:00:00Z",
                "customer_name": "Christopher Okonkwo",
                "customer_phone": "+2348033259345",
                "carton_count": 3,
                "total_cbm": "1.200",
                "total_weight_kg": "60.5",
            },
        ]
        items = [
            {
                "id": "i-1",
                "packing_list_id": "pl-1",
                "packing_list_reference": "PL-001",
                "carton_tag": "SHX-001",
                "description": "LED Bulbs",
                "package_unit": "carton",
                "quantity": 2,
                "cbm": "0.800",
                "weight_actual_kg": "40.0",
            },
            {
                "id": "i-2",
                "packing_list_id": "pl-2",
                "packing_list_reference": "PL-002",
                "carton_tag": "SHX-002",
                "description": "Solar Panels",
                "package_unit": "bale",
                "quantity": 3,
                "cbm": "1.200",
                "weight_actual_kg": "60.5",
            },
        ]
        with (
            patch.object(service.repo, "get_manifest_by_id", return_value=_manifest(id=self.MANIFEST_UUID)),
            patch.object(service.repo, "get_customer_packing_lists_for_manifest", return_value=packing_lists),
            patch.object(service.repo, "get_customer_items_for_manifest", return_value=items),
            patch.object(service.repo, "get_missing_items_for_manifest", return_value=[]),
        ):
            result = service.get_manifest_customer(TENANT_ID, self.MANIFEST_UUID, self.CUSTOMER_UUID)

        assert result["customer_name"] == "Christopher Okonkwo"
        assert result["customer_phone"] == "+2348033259345"
        assert result["packing_list_count"] == 2
        assert len(result["packing_lists"]) == 2
        assert len(result["items"]) == 2
        assert result["carton_count"] == 5
        assert result["total_cbm"] == "2.000"
        assert result["total_weight_kg"] == "100.5"
        assert result["package_mix"] == {"carton": 2, "bale": 3}

    def test_raises_not_found_when_customer_not_in_manifest(self):
        from services.manifest import service

        with (
            patch.object(service.repo, "get_manifest_by_id", return_value=_manifest(id=self.MANIFEST_UUID)),
            patch.object(service.repo, "get_customer_packing_lists_for_manifest", return_value=[]),
            pytest.raises(ResourceNotFoundError),
        ):
            service.get_manifest_customer(TENANT_ID, self.MANIFEST_UUID, self.CUSTOMER_UUID)

    def test_raises_not_found_on_invalid_customer_uuid(self):
        from services.manifest import service

        with pytest.raises(ResourceNotFoundError):
            service.get_manifest_customer(TENANT_ID, self.MANIFEST_UUID, "not-a-uuid")

    def test_handler_enforces_staff_roles_for_customer_detail(self):
        import json

        from services.manifest import handler, service
        from shared.tenant_context import TenantContext, UserRole

        event = {
            "requestContext": {
                "requestId": "req-1",
                "http": {"method": "GET", "path": f"/v1/manifests/{self.MANIFEST_UUID}/customers/{self.CUSTOMER_UUID}"},
            },
            "headers": {},
        }
        with (
            patch.object(
                handler,
                "get_tenant_context",
                return_value=TenantContext(tenant_id=TENANT_ID, user_id="u-cust", role=UserRole.CUSTOMER),
            ),
            patch.object(handler, "record_usage"),
            patch.object(service, "get_manifest_customer") as mock_get,
        ):
            resp = handler.lambda_handler(event, None)

        assert resp["statusCode"] == 403
        assert not mock_get.called

        with (
            patch.object(
                handler,
                "get_tenant_context",
                return_value=TenantContext(tenant_id=TENANT_ID, user_id="u-ng", role=UserRole.NIGERIA_OFFICE_STAFF),
            ),
            patch.object(handler, "record_usage"),
            patch.object(
                service, "get_manifest_customer", return_value={"customer_id": self.CUSTOMER_UUID, "items": []}
            ) as mock_get,
        ):
            ok_resp = handler.lambda_handler(event, None)

        assert ok_resp["statusCode"] == 200
        assert json.loads(ok_resp["body"])["data"]["customer_id"] == self.CUSTOMER_UUID

    def test_customer_summaries_sql_counts_packing_lists_and_orders_alphabetically(self):
        from services.manifest import repository as repo

        with patch.object(repo, "execute_with_tenant", return_value=[]) as mock_exec:
            repo.get_customer_summaries(TENANT_ID, self.MANIFEST_UUID)

        sql = mock_exec.call_args.args[1]
        assert "COUNT(DISTINCT pl.id)::int" in sql
        assert "packing_list_count" in sql
        assert "LOWER(COALESCE(c.name, '')) ASC" in sql
