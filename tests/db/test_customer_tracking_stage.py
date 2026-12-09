"""A customer's own stage and their public tracking history, against a real database (journey audit CU-07, CU-11).

CU-11: once the container reached the warehouse, the portal told every customer "ready for pickup", paid or not, and
kept telling a customer who had collected. The customer's own release note and tracking rows decide now.

CU-07: public tracking never dated "received in China" or a customer's own pickup. Only a database shows that the
stage columns are valid SQL against the real schema and that the pickup event lands on the right rows.
"""

import uuid

import pytest

from services.packing_list import service as pl_service
from services.payment_release import repository as release_repo
from services.tracking import service as tracking_service
from services.tracking.models import PUBLIC_TRACKING_STAGES
from shared.tenant_context import TenantContext, UserRole
from tests.db.support import _make_invoice

pytestmark = pytest.mark.db

_PHONE = "+2348011112222"


@pytest.fixture
def shipment(world, admin):
    """Customer 0 (with a login and phone) has an approved list of two cartons on container 0, now at the warehouse."""
    login, pl, code = str(uuid.uuid4()), str(uuid.uuid4()), f"TRK-STAGE-{uuid.uuid4().hex[:6]}"
    customer, container = world["customers"][0], world["containers"][0]
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant_user (id, tenant_id, email, full_name, role) VALUES (%s, %s, %s, 'Ngozi', 'customer')",
            (login, world["tenant"], f"ngozi-{login[:6]}@example.test"),
        )
        cur.execute("UPDATE customer SET user_id = %s, phone = %s WHERE id = %s", (login, _PHONE, customer))
        cur.execute("UPDATE container SET status = 'at_warehouse' WHERE id = %s", (container,))
        cur.execute(
            "INSERT INTO packing_list (id, tenant_id, container_id, customer_id, reference, status) "
            "VALUES (%s, %s, %s, %s, 'PL-STAGE', 'approved')",
            (pl, world["tenant"], container, customer),
        )
        for tag in ("A", "B"):
            cur.execute(
                "INSERT INTO packing_list_item (packing_list_id, description, carton_tag, tracking_code, cbm) "
                "VALUES (%s, 'goods', %s, %s, 1)",
                (pl, f"TAG-STAGE-{tag}", code),
            )
        cur.execute(
            "INSERT INTO shipment_tracking (tenant_id, tracking_code, status, created_at) "
            "VALUES (%s, %s, 'ready_for_pickup', NOW() - INTERVAL '20 days') RETURNING id, created_at",
            (world["tenant"], code),
        )
        tracking_id, created_at = cur.fetchone()
    yield {"login": login, "pl": pl, "code": code, "tracking_id": str(tracking_id), "created_at": created_at}
    with admin.cursor() as cur:
        cur.execute("DELETE FROM tracking_event WHERE shipment_tracking_id = %s", (tracking_id,))
        cur.execute("DELETE FROM shipment_tracking WHERE tenant_id = %s", (world["tenant"],))


def _stage(world, shipment) -> str | None:
    ctx = TenantContext(tenant_id=world["tenant"], user_id=shipment["login"], role=UserRole.CUSTOMER)
    rows, _, _, _ = pl_service.list_packing_lists(world["tenant"], {}, 50, None, ctx)
    detail = pl_service.get_packing_list(world["tenant"], shipment["pl"], ctx)
    assert [r["customer_stage"] for r in rows] == [detail["customer_stage"]]
    return detail["customer_stage"]


def _issue_release_note(admin, world, status: str = "active") -> None:
    billing = _make_invoice(admin, world)
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO release_note (tenant_id, billing_id, customer_id, container_id, reference_number, status, "
            "carton_tags, total_cartons) VALUES (%s, %s, %s, %s, %s, %s, ARRAY['TAG-STAGE-A', 'TAG-STAGE-B'], 2)",
            (world["tenant"], billing, world["customers"][0], world["containers"][0], f"RN-{uuid.uuid4().hex[:6]}", status),
        )


class TestCustomerStage:
    def test_at_the_warehouse_without_a_release_note_is_awaiting_payment(self, world, shipment):
        assert _stage(world, shipment) == "awaiting_payment"

    def test_a_release_note_makes_it_ready_for_pickup(self, world, admin, shipment):
        _issue_release_note(admin, world)
        assert _stage(world, shipment) == "ready_for_pickup"

    def test_a_cancelled_release_note_does_not(self, world, admin, shipment):
        _issue_release_note(admin, world, status="cancelled")
        assert _stage(world, shipment) == "awaiting_payment"

    def test_a_customer_who_collected_is_complete_while_the_container_waits_for_others(self, world, admin, shipment):
        _issue_release_note(admin, world, status="picked_up")
        with admin.cursor() as cur:
            cur.execute("UPDATE shipment_tracking SET status = 'picked_up' WHERE id = %s", (shipment["tracking_id"],))
        assert _stage(world, shipment) == "complete"

    def test_still_at_sea_is_in_transit(self, world, admin, shipment):
        with admin.cursor() as cur:
            cur.execute("UPDATE container SET status = 'in_transit' WHERE id = %s", (world["containers"][0],))
        assert _stage(world, shipment) == "in_transit"


class TestPickupEvent:
    def test_collection_writes_one_dated_picked_up_event(self, world, admin, shipment):
        release_repo.insert_pickup_tracking_events(world["tenant"], world["customers"][0], world["containers"][0], world["user"])
        release_repo.update_shipment_tracking_for_customer(
            world["tenant"], world["customers"][0], world["containers"][0], "picked_up"
        )
        # A repeat (another pickup after everything is collected) adds nothing.
        release_repo.insert_pickup_tracking_events(world["tenant"], world["customers"][0], world["containers"][0], world["user"])
        with admin.cursor() as cur:
            cur.execute(
                "SELECT from_status, to_status FROM tracking_event WHERE shipment_tracking_id = %s", (shipment["tracking_id"],)
            )
            assert cur.fetchall() == [("ready_for_pickup", "picked_up")]

    def test_another_customers_pickup_leaves_this_shipment_alone(self, world, admin, shipment):
        release_repo.insert_pickup_tracking_events(world["tenant"], world["customers"][1], world["containers"][0], world["user"])
        with admin.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM tracking_event WHERE shipment_tracking_id = %s", (shipment["tracking_id"],))
            assert cur.fetchone()[0] == 0


class TestPublicTracking:
    def test_every_stage_is_a_public_stage_and_each_is_dated(self, world, shipment):
        release_repo.insert_pickup_tracking_events(world["tenant"], world["customers"][0], world["containers"][0], world["user"])
        release_repo.update_shipment_tracking_for_customer(
            world["tenant"], world["customers"][0], world["containers"][0], "picked_up"
        )

        result = tracking_service.get_shipment_by_code_and_phone(shipment["code"], "08011112222")

        public = {s.value for s in PUBLIC_TRACKING_STAGES}
        assert result["current_stage"] == "picked_up"
        assert [h["stage"] for h in result["stage_history"]] == ["received_china", "picked_up"]
        assert {h["stage"] for h in result["stage_history"]} <= public
        assert result["stage_history"][0]["occurred_at"] == shipment["created_at"]
        assert all(h["occurred_at"] for h in result["stage_history"])
