"""Public tracking stages and the customer's own stage (journey audit CU-07, CU-11)."""

import re
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest

from services.packing_list.service import customer_stage
from services.tracking import service as tracking_service
from services.tracking.models import PUBLIC_TRACKING_STAGES, TrackingStage

# Release notes here carry no storage terms or unpaid storage (Phase 3b's storage paths are tested on their own).
pytestmark = pytest.mark.usefixtures("no_storage_charges")

_FRONTEND_CUSTOMER_API = Path(__file__).resolve().parents[2] / "frontend/src/api/customer.ts"
_PUBLIC = [s.value for s in PUBLIC_TRACKING_STAGES]


class TestPublicStages:
    def test_the_tracking_page_steps_through_the_same_stages_as_the_api(self):
        """CU-07: the page expected packing/arrived/customs/warehouse/released while the API sent TrackingStage values,
        so from arrival to pickup the page was blank. The two lists must stay one list."""
        source = _FRONTEND_CUSTOMER_API.read_text(encoding="utf-8")
        match = re.search(r"export const PUBLIC_STAGE_ORDER = \[([^\]]*)\]", source)
        assert match, "PUBLIC_STAGE_ORDER not found in frontend/src/api/customer.ts"
        assert re.findall(r"'([a-z_]+)'", match.group(1)) == _PUBLIC

    def test_every_shipment_status_reports_a_public_stage(self):
        assert set(tracking_service._STATUS_TO_STAGE.values()) <= set(_PUBLIC)

    def test_every_container_event_records_a_public_stage(self):
        assert set(tracking_service._CONTAINER_TO_STAGE_LABEL.values()) <= set(_PUBLIC)

    def test_packed_is_never_reported(self):
        assert TrackingStage.packed not in PUBLIC_TRACKING_STAGES


class TestStageHistory:
    _CREATED = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)

    def _event(self, to_status: str, day: int) -> dict:
        return {"to_status": to_status, "created_at": datetime(2026, 11, day, tzinfo=UTC), "description": None}

    def test_received_in_china_is_dated_from_the_tracking_row(self):
        history = tracking_service._stage_history({"created_at": self._CREATED}, [self._event("in_transit", 5)])
        assert [(h["stage"], h["occurred_at"]) for h in history] == [
            ("received_china", self._CREATED),
            ("in_transit", datetime(2026, 11, 5, tzinfo=UTC)),
        ]

    def test_an_event_for_received_wins_over_the_row_date(self):
        history = tracking_service._stage_history({"created_at": self._CREATED}, [self._event("received", 2)])
        assert [h["stage"] for h in history] == ["received_china"]
        assert history[0]["occurred_at"] == datetime(2026, 11, 2, tzinfo=UTC)

    def test_older_events_holding_raw_statuses_are_translated(self):
        events = [self._event("arrived_port", 20), self._event("at_warehouse", 22), self._event("released", 30)]
        history = tracking_service._stage_history({"created_at": self._CREATED}, events)
        assert [h["stage"] for h in history] == ["received_china", "arrived_nigeria", "cleared", "picked_up"]

    def test_no_row_date_adds_nothing(self):
        assert tracking_service._stage_history({}, []) == []


class TestCustomerStage:
    @pytest.mark.parametrize(
        ("row", "expected"),
        [
            ({"container_status": "loading"}, "in_transit"),
            ({"container_status": "sealed"}, "in_transit"),
            ({"container_status": "cleared"}, "in_transit"),
            ({"container_status": "at_warehouse"}, "awaiting_payment"),
            ({"container_status": "at_warehouse", "release_note_issued": True}, "ready_for_pickup"),
            ({"container_status": "at_warehouse", "release_note_issued": True, "collected": True}, "complete"),
            ({"container_status": "fully_released"}, "complete"),
            ({"container_status": "cancelled"}, "complete"),
            ({"container_status": None}, None),
        ],
    )
    def test_stage_from_the_customers_own_records(self, row, expected):
        assert customer_stage(row) == expected


class TestRecordPickupDatesTheCollection:
    def test_the_event_is_written_before_the_status_changes(self):
        """from_status must keep the prior status, so the event comes first."""
        from services.payment_release import service

        note = {
            "id": "note-1",
            "status": "active",
            "total_cartons": 2,
            "billing_total_cartons": 2,
            "customer_id": "c-1",
            "container_id": "k-1",
            "carton_tags": [],
        }
        repo = MagicMock()
        repo.get_release_note_by_id.return_value = note
        repo.lock_release_note.return_value = note
        repo.create_pickup_record.return_value = {
            "id": "pu-1",
            "pickup_date": "2026-12-09",
            "collected_by_name": "Ngozi",
            "created_at": None,
        }
        repo.sum_cartons_picked_for_release_note.return_value = 2
        repo.sum_cartons_released_for_customer.return_value = 2
        repo.all_container_customers_fully_released.return_value = False
        repo.get_tenant_user_name.return_value = "Attendant"

        req = MagicMock(cartons_released=2, carton_tags_picked=[], is_delegate=False, notes=None, pickup_code=None)
        ctx = MagicMock()
        with (
            patch.object(service, "repo", repo),
            patch.object(service, "log_audit"),
            patch.object(service, "tenant_transaction", MagicMock()),
        ):
            service.record_pickup("t-1", "note-1", req, actor_id="u-1", ctx=ctx)

        calls = [c for c in repo.mock_calls if c[0] in ("insert_pickup_tracking_events", "update_shipment_tracking_for_customer")]
        assert calls == [
            call.insert_pickup_tracking_events("t-1", "c-1", "k-1", "u-1"),
            call.update_shipment_tracking_for_customer("t-1", "c-1", "k-1", "picked_up"),
        ]
