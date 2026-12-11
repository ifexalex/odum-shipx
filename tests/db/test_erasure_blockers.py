"""A customer cannot erase their own account while goods, money or claims are open (journey audit CU-15, JD-7 A).

Erasure wipes the name, phone and email, so staff would be left holding goods or money for someone they can no longer
contact or verify. Each blocker is checked against the real schema as the application role, and the message must name
what is open. Staff-initiated erasure is unchanged.
"""

import uuid

import pytest

from services.tenant_management import customers
from shared.exceptions import BusinessRuleViolationError
from tests.db.support import _make_invoice, _rows

pytestmark = pytest.mark.db


@pytest.fixture
def goods(admin, world):
    """Customer 0 has one approved packing list on container 0 (MNY0000) with one tracked carton."""
    pl, code = str(uuid.uuid4()), f"TRK-ER-{uuid.uuid4().hex[:8]}"
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO packing_list (id, tenant_id, container_id, customer_id, reference, status) "
            "VALUES (%s, %s, %s, %s, 'PL-ERASE', 'approved')",
            (pl, world["tenant"], world["containers"][0], world["customers"][0]),
        )
        cur.execute(
            "INSERT INTO packing_list_item (packing_list_id, description, carton_tag, tracking_code, cbm) "
            "VALUES (%s, 'goods', 'TAG-ER', %s, 1)",
            (pl, code),
        )
        cur.execute(
            "INSERT INTO shipment_tracking (tenant_id, tracking_code, status) VALUES (%s, %s, 'in_transit')",
            (world["tenant"], code),
        )
    yield {"pl": pl, "code": code}
    with admin.cursor() as cur:
        cur.execute("DELETE FROM shipment_tracking WHERE tenant_id = %s", (world["tenant"],))


def _container_status(admin, world, status: str) -> None:
    with admin.cursor() as cur:
        cur.execute("UPDATE container SET status = %s WHERE id = %s", (status, world["containers"][0]))


def _erase(world, *, actor_role: str = "customer") -> None:
    customers.anonymise_customer(world["tenant"], world["customers"][0], actor_id=world["user"], actor_role=actor_role)


def _refused(world) -> str:
    with pytest.raises(BusinessRuleViolationError) as exc:
        _erase(world)
    assert exc.value.rule_id == "ACCOUNT_HAS_OPEN_ITEMS"
    return exc.value.message


def _erased(admin, world) -> bool:
    return _rows(admin, "SELECT anonymised_at IS NOT NULL FROM customer WHERE id = %s", (world["customers"][0],)) == [(True,)]


def _claim(admin, world, status: str, reference: str) -> None:
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO damage_claim (tenant_id, customer_id, container_id, description, status, reference) "
            "VALUES (%s, %s, %s, 'Crushed', %s, %s)",
            (world["tenant"], world["customers"][0], world["containers"][1], status, reference),
        )


def _refund(admin, world, status: str) -> None:
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO refund_request (tenant_id, customer_id, amount_ngn, reason, status, refund_type) "
            "VALUES (%s, %s, 5000, 'Overpayment', %s, 'overpayment')",
            (world["tenant"], world["customers"][0], status),
        )


class TestGoods:
    def test_goods_on_the_way_block_erasure(self, admin, world, goods):
        _container_status(admin, world, "in_transit")

        message = _refused(world)

        assert "goods not yet collected (container MNY0000)" in message
        assert not _erased(admin, world)

    def test_goods_at_the_warehouse_block_erasure(self, admin, world, goods):
        _container_status(admin, world, "at_warehouse")

        assert "MNY0000" in _refused(world)

    def test_collected_goods_do_not_block(self, admin, world, goods):
        _container_status(admin, world, "at_warehouse")
        with admin.cursor() as cur:
            cur.execute("UPDATE shipment_tracking SET status = 'picked_up' WHERE tracking_code = %s", (goods["code"],))

        _erase(world)

        assert _erased(admin, world)

    def test_a_finished_container_does_not_block(self, admin, world, goods):
        _container_status(admin, world, "fully_released")

        _erase(world)

        assert _erased(admin, world)

    def test_a_draft_or_rejected_list_is_not_goods(self, admin, world, goods):
        _container_status(admin, world, "in_transit")
        with admin.cursor() as cur:
            cur.execute("UPDATE packing_list SET status = 'rejected' WHERE id = %s", (goods["pl"],))

        _erase(world)

        assert _erased(admin, world)


class TestClaimsAndRefunds:
    @pytest.mark.parametrize("status", ["filed", "under_inspection", "inspection_complete", "pending_resolution"])
    def test_an_open_claim_blocks_erasure(self, admin, world, status):
        _claim(admin, world, status, "DC-ER-1")

        assert "an open damage claim (DC-ER-1)" in _refused(world)

    @pytest.mark.parametrize("status", ["resolved", "closed"])
    def test_a_finished_claim_does_not_block(self, admin, world, status):
        _claim(admin, world, status, "DC-ER-2")

        _erase(world)

        assert _erased(admin, world)

    @pytest.mark.parametrize("status", ["pending_review", "accounts_reviewed", "pending_approval", "approved"])
    def test_a_refund_owed_blocks_erasure(self, admin, world, status):
        _refund(admin, world, status)

        assert "a refund still being processed" in _refused(world)

    @pytest.mark.parametrize("status", ["processed", "applied_as_credit", "rejected"])
    def test_a_finished_refund_does_not_block(self, admin, world, status):
        _refund(admin, world, status)

        _erase(world)

        assert _erased(admin, world)


class TestMessage:
    def test_every_open_item_is_named_together(self, admin, world, goods):
        _container_status(admin, world, "at_warehouse")
        _make_invoice(admin, world)
        _claim(admin, world, "filed", "DC-ER-3")
        _claim(admin, world, "filed", "DC-ER-4")
        _refund(admin, world, "approved")
        _refund(admin, world, "pending_review")

        message = _refused(world)

        assert message == (
            "Your account can't be deleted yet: you have an unpaid balance, goods not yet collected (container MNY0000), "
            "open damage claims (DC-ER-3, DC-ER-4) and 2 refunds still being processed. "
            "You can delete it once these are settled."
        )

    def test_nothing_open_erases(self, admin, world):
        _erase(world)

        assert _erased(admin, world)

    def test_staff_erasure_is_not_blocked(self, admin, world, goods):
        """JD-7 is about the customer's own request; staff erasure (a legal request handled by the tenant) is unchanged."""
        _container_status(admin, world, "in_transit")

        _erase(world, actor_role="tenant_admin")

        assert _erased(admin, world)
