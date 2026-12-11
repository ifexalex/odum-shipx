"""A customer's missing and seized items, against a real database (journey audit Phase 3e, CU-17).

Staff log and update items through the real service; the customer's list joins the manifest's container, the seized
item's own container, and any compensation refund, and shows only that customer's items.
"""

import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from shared.tenant_context import UserRole

pytestmark = pytest.mark.db


def _staff(world) -> MagicMock:
    ctx = MagicMock()
    ctx.user_id = world["user"]
    ctx.role = UserRole.NIGERIA_OFFICE_STAFF
    ctx.has_role.side_effect = lambda *roles: UserRole.NIGERIA_OFFICE_STAFF in roles
    return ctx


def _as_customer(admin, world, index: int = 0) -> SimpleNamespace:
    """Give customer ``index`` a portal account and return a context for it."""
    user_id = str(uuid.uuid4())
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO tenant_user (id, tenant_id, email, full_name, role) VALUES (%s, %s, %s, 'Cust', 'customer')",
            (user_id, world["tenant"], f"cust-{user_id[:8]}@example.test"),
        )
        cur.execute("UPDATE customer SET user_id = %s WHERE id = %s", (user_id, world["customers"][index]))
    return SimpleNamespace(user_id=user_id)


def _manifest(admin, world, index: int = 0) -> str:
    """The container's manifest (one per container), created on first use."""
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO manifest (id, tenant_id, container_id) VALUES (%s, %s, %s) "
            "ON CONFLICT (tenant_id, container_id) DO UPDATE SET container_id = EXCLUDED.container_id RETURNING id",
            (str(uuid.uuid4()), world["tenant"], world["containers"][index]),
        )
        return str(cur.fetchone()[0])


def _log_missing(admin, world, customer: int = 0, container: int = 0) -> tuple[dict, MagicMock]:
    from services.claims import service

    req = SimpleNamespace(
        manifest_id=_manifest(admin, world, container),
        customer_id=world["customers"][customer],
        carton_tags=["A12", "A13"],
        description="2 cartons not offloaded",
    )
    with patch.object(service, "notify_customer") as told, patch.object(service, "notify_staff"):
        item = service.log_missing_item(world["tenant"], req, actor_id=world["user"], ctx=_staff(world))
    return item, told


def _log_seized(world, customer: int = 0) -> tuple[dict, MagicMock]:
    from services.claims import service

    req = SimpleNamespace(
        container_id=world["containers"][0], customer_id=world["customers"][customer], carton_tags=["B1"], reason="Customs hold"
    )
    with patch.object(service, "notify_customer") as told:
        item = service.log_seized_item(world["tenant"], req, actor_id=world["user"], ctx=_staff(world))
    return item, told


class TestNotices:
    def test_logging_a_missing_item_tells_the_customer_with_the_container(self, admin, world):
        _item, told = _log_missing(admin, world)

        args, kwargs = told.call_args
        assert args[2] == "missing_item_reported"
        assert args[4] == {"carton_tags": "2 cartons (A12, A13)", "container_number": "MNY0000"}
        assert (kwargs["entity_type"], kwargs["entity_id"]) == ("container", world["containers"][0])

    def test_confirming_it_lost_tells_the_customer_and_opens_compensation(self, admin, world):
        from services.claims import service

        item, _ = _log_missing(admin, world)
        with (
            patch.object(service, "notify_customer") as told,
            patch.object(service, "notify_customer_refund_awaiting_choice") as refund_notice,
        ):
            service.update_missing_item(
                world["tenant"],
                item["id"],
                "confirmed_lost",
                "checked both ends",
                world["user"],
                _staff(world),
                refund_amount_ngn=Decimal("15000"),
            )

        assert told.call_args.args[2] == "missing_item_lost"
        assert told.call_args.args[4]["container_number"] == "MNY0000"
        refund_notice.assert_called_once()

    def test_a_seizure_tells_the_customer_why(self, admin, world):
        _item, told = _log_seized(world)

        assert told.call_args.args[2] == "seized_item_reported"
        assert told.call_args.args[4]["reason"] == "Customs hold"


class TestTheCustomerList:
    def test_it_shows_both_kinds_with_the_compensation_refund(self, admin, world):
        from services.claims import service

        missing, _ = _log_missing(admin, world)
        _log_seized(world)
        with patch.object(service, "notify_customer"), patch.object(service, "notify_customer_refund_awaiting_choice"):
            service.update_missing_item(
                world["tenant"],
                missing["id"],
                "confirmed_lost",
                "internal note",
                world["user"],
                _staff(world),
                refund_amount_ngn=Decimal("15000"),
            )

        items = service.list_my_items(world["tenant"], _as_customer(admin, world))

        assert sorted(i["kind"] for i in items) == ["missing", "seized"]
        lost = next(i for i in items if i["kind"] == "missing")
        assert lost["status"] == "confirmed_lost"
        assert lost["container_number"] == "MNY0000"
        assert lost["refund"]["amount_ngn"] == Decimal("15000.00")
        assert lost["refund"]["status"] == "pending_review"
        assert "internal note" not in str(items)

    def test_only_the_callers_items_and_only_the_asked_container(self, admin, world):
        from services.claims import service

        _log_missing(admin, world, customer=0, container=0)
        _log_missing(admin, world, customer=0, container=1)
        _log_missing(admin, world, customer=1, container=0)

        ctx = _as_customer(admin, world, 0)
        everything = service.list_my_items(world["tenant"], ctx)
        one_container = service.list_my_items(world["tenant"], ctx, world["containers"][1])

        assert len(everything) == 2, "another customer's item is not listed"
        assert [i["container_number"] for i in one_container] == ["MNY0001"]

    def test_another_tenant_has_no_such_customer(self, admin, world):
        from services.claims import service
        from shared.exceptions import InsufficientPermissionsError

        _log_missing(admin, world)
        ctx = _as_customer(admin, world)
        with pytest.raises(InsufficientPermissionsError):
            service.list_my_items(str(uuid.uuid4()), ctx)
