"""Missing and seized items reach the customer (journey audit Phase 3e, CU-17)."""

from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from services.claims import service
from shared.exceptions import InsufficientPermissionsError
from shared.tenant_context import UserRole

TENANT = "11111111-1111-1111-1111-111111111111"
CUSTOMER = "33333333-3333-3333-3333-333333333333"
CONTAINER = "44444444-4444-4444-4444-444444444444"
ITEM = "55555555-5555-5555-5555-555555555555"
MANIFEST = "66666666-6666-6666-6666-666666666666"


def _staff() -> MagicMock:
    ctx = MagicMock()
    ctx.user_id = "staff-1"
    ctx.role = UserRole.NIGERIA_OFFICE_STAFF
    ctx.has_role.side_effect = lambda *roles: UserRole.NIGERIA_OFFICE_STAFF in roles
    return ctx


def _missing(status: str = "reported", **over) -> dict:
    return {
        "id": ITEM,
        "manifest_id": MANIFEST,
        "customer_id": CUSTOMER,
        "container_id": CONTAINER,
        "container_number": "MSCU1234567",
        "carton_tags": ["A12", "A13"],
        "description": "2 cartons not offloaded",
        "status": status,
        "notes": "internal: driver says the seal was cut",
        "refund_request_id": None,
        "created_at": "2026-12-11T09:00:00Z",
        **over,
    }


def _seized(status: str = "seized", **over) -> dict:
    return {
        "id": ITEM,
        "container_id": CONTAINER,
        "container_number": "MSCU1234567",
        "customer_id": CUSTOMER,
        "carton_tags": ["B1"],
        "description": "Customs: undeclared batteries",
        "recovery_status": status,
        "refund_request_id": None,
        "created_at": "2026-12-11T09:00:00Z",
        **over,
    }


class TestCartonPhrase:
    def test_one(self):
        assert service._carton_phrase(["A1"]) == "1 carton (A1)"

    def test_several(self):
        assert service._carton_phrase(["A1", "A2"]) == "2 cartons (A1, A2)"

    def test_more_than_five_are_counted(self):
        assert service._carton_phrase([f"T{i}" for i in range(8)]) == "8 cartons (T0, T1, T2, T3, T4 and 3 more)"

    def test_no_tags(self):
        assert service._carton_phrase([]) == "0 cartons"


class TestTheNotice:
    def test_it_names_the_cartons_and_container_and_opens_the_shipment(self):
        with patch.object(service, "notify_customer") as told:
            service._notify_item_customer(TENANT, _missing(), "missing_item_reported", request_id="r1")
        args, kwargs = told.call_args
        assert args[:4] == (TENANT, CUSTOMER, "missing_item_reported", "r1")
        assert args[4] == {"carton_tags": "2 cartons (A12, A13)", "container_number": "MSCU1234567"}
        assert (kwargs["entity_type"], kwargs["entity_id"]) == ("container", CONTAINER)
        assert "MSCU1234567" in kwargs["bell_body"] and "MSCU1234567" in kwargs["bell_body_zh"]

    def test_staff_notes_never_reach_the_customer(self):
        with patch.object(service, "notify_customer") as told:
            service._notify_item_customer(TENANT, _missing(), "missing_item_reported")
        assert "internal" not in str(told.call_args)

    def test_a_seizure_says_why(self):
        with patch.object(service, "notify_customer") as told:
            service._notify_item_customer(TENANT, _seized(), "seized_item_reported")
        assert told.call_args.args[4]["reason"] == "Customs: undeclared batteries"

    def test_no_event_or_no_customer_sends_nothing(self):
        with patch.object(service, "notify_customer") as told:
            service._notify_item_customer(TENANT, _missing(), None)
            service._notify_item_customer(TENANT, _seized(customer_id=None), "seized_item_reported")
        told.assert_not_called()


class TestWhenItSends:
    def test_logging_a_missing_item_tells_the_customer(self):
        req = SimpleNamespace(manifest_id=MANIFEST, customer_id=CUSTOMER, carton_tags=["A12", "A13"], description="gone")
        with (
            patch.object(service.repo, "create_missing_item", return_value=_missing()),
            patch.object(service.repo, "get_missing_item_by_id", return_value=_missing()),
            patch.object(service, "log_audit"),
            patch.object(service, "notify_staff"),
            patch.object(service, "_notify_item_customer") as notify,
        ):
            service.log_missing_item(TENANT, req, "staff-1", _staff())
        assert notify.call_args.args[2] == "missing_item_reported"

    def test_logging_a_seized_item_tells_the_customer(self):
        req = SimpleNamespace(container_id=CONTAINER, customer_id=CUSTOMER, carton_tags=["B1"], reason="customs")
        with (
            patch.object(service.repo, "create_seized_item", return_value=_seized()),
            patch.object(service.repo, "get_seized_item_by_id", return_value=_seized()),
            patch.object(service, "log_audit"),
            patch.object(service, "_notify_item_customer") as notify,
        ):
            service.log_seized_item(TENANT, req, "staff-1", _staff())
        assert notify.call_args.args[2] == "seized_item_reported"

    def _update_missing(self, current: str, target: str, amount: Decimal | None = None):
        with (
            patch.object(service.repo, "get_missing_item_by_id", return_value=_missing(current)),
            patch.object(service.repo, "update_missing_item_status", return_value={**_missing(target), "container_number": None}),
            patch.object(service, "tenant_transaction", MagicMock()),
            patch.object(service, "log_audit"),
            patch.object(service, "_check_staff_threshold"),
            patch.object(service, "_notify_item_customer") as notify,
        ):
            service.update_missing_item(TENANT, ITEM, target, None, "staff-1", _staff(), refund_amount_ngn=amount)
        return notify

    @pytest.mark.parametrize(
        ("current", "target", "event"),
        [
            ("reported", "found_and_shipping", "missing_item_found"),
            ("investigating", "confirmed_lost", "missing_item_lost"),
            ("confirmed_lost", "resolved", "missing_item_closed"),
        ],
    )
    def test_each_outcome_of_a_missing_item_is_sent(self, current, target, event):
        notify = self._update_missing(current, target)
        assert notify.call_args.args[2] == event
        assert notify.call_args.args[1]["container_number"] == "MSCU1234567", "the joined container survives the update"

    def test_investigating_sends_nothing(self):
        notify = self._update_missing("reported", "investigating")
        assert notify.call_args.args[2] is None

    def test_an_update_that_keeps_the_status_sends_nothing(self):
        notify = self._update_missing("confirmed_lost", "confirmed_lost")
        notify.assert_not_called()

    def _update_seized(self, current: str, target: str):
        with (
            patch.object(service.repo, "get_seized_item_by_id", return_value=_seized(current)),
            patch.object(service.repo, "update_seized_item_status", return_value={**_seized(target), "container_number": None}),
            patch.object(service, "tenant_transaction", MagicMock()),
            patch.object(service, "log_audit"),
            patch.object(service, "_notify_item_customer") as notify,
        ):
            service.update_seized_item(TENANT, ITEM, target, None, "staff-1", _staff())
        return notify

    @pytest.mark.parametrize(
        ("target", "event"),
        [("recovered", "seized_item_recovered"), ("permanently_lost", "seized_item_lost"), ("recovery_in_progress", None)],
    )
    def test_each_outcome_of_a_seized_item(self, target, event):
        notify = self._update_seized("seized", target)
        assert notify.call_args.args[2] == event
        assert notify.call_args.args[1]["container_number"] == "MSCU1234567"


class TestTheCustomerList:
    def test_only_a_customer_record_can_list(self):
        ctx = SimpleNamespace(user_id="u1")
        with patch.object(service.repo, "get_customer_by_user_id", return_value=None):
            with pytest.raises(InsufficientPermissionsError):
                service.list_my_items(TENANT, ctx)

    def test_it_is_scoped_to_the_callers_customer_and_hides_staff_fields(self):
        row = {
            "kind": "missing",
            "id": ITEM,
            "container_id": CONTAINER,
            "container_number": "MSCU1234567",
            "carton_tags": ["A12"],
            "description": "not offloaded",
            "status": "confirmed_lost",
            "created_at": "2026-12-11",
            "updated_at": "2026-12-12",
            "refund_request_id": "77777777-7777-7777-7777-777777777777",
            "refund_amount_ngn": Decimal("15000.00"),
            "refund_status": "pending_review",
        }
        with (
            patch.object(service.repo, "get_customer_by_user_id", return_value={"id": CUSTOMER}),
            patch.object(service.repo, "list_customer_items", return_value=[row]) as listed,
        ):
            items = service.list_my_items(TENANT, SimpleNamespace(user_id="u1"), CONTAINER)
        assert listed.call_args.args == (TENANT, CUSTOMER, CONTAINER)
        assert items == [
            {
                "id": ITEM,
                "kind": "missing",
                "container_id": CONTAINER,
                "container_number": "MSCU1234567",
                "carton_tags": ["A12"],
                "description": "not offloaded",
                "status": "confirmed_lost",
                "reported_at": "2026-12-11",
                "updated_at": "2026-12-12",
                "refund": {
                    "id": "77777777-7777-7777-7777-777777777777",
                    "amount_ngn": Decimal("15000.00"),
                    "status": "pending_review",
                },
            }
        ]


class TestTheRoute:
    def _call(self, role: UserRole, query: dict | None = None):
        from services.claims import handler

        def assert_role(*roles):
            if role not in roles:
                raise InsufficientPermissionsError("no")

        ctx = SimpleNamespace(tenant_id=TENANT, user_id="u1", assert_role=assert_role)
        event = {"queryStringParameters": query or {}}
        with patch.object(handler.service, "list_my_items", return_value=[]) as listed:
            response = handler._dispatch(event, "GET", "/v1/claims/my-items", ctx, "r1", None)
        return response, listed

    def test_a_customer_lists_their_items(self):
        response, listed = self._call(UserRole.CUSTOMER, {"container_id": CONTAINER})
        assert response["statusCode"] == 200
        assert listed.call_args.args[2] == CONTAINER

    def test_staff_are_refused(self):
        with pytest.raises(InsufficientPermissionsError):
            self._call(UserRole.NIGERIA_OFFICE_STAFF)

    def test_a_bad_container_id_is_a_validation_error(self):
        from shared.exceptions import ValidationError

        with pytest.raises(ValidationError):
            self._call(UserRole.CUSTOMER, {"container_id": "not-a-uuid"})

    def test_the_gateway_routes_it(self):
        from pathlib import Path

        source = (Path(__file__).resolve().parents[2] / "infrastructure/aws/modules/api-gateway/main.tf").read_text()
        assert '"GET /v1/claims/my-items"' in source


EVENTS = {
    "missing_item_reported": {"carton_tags": "2 cartons (A12, A13)", "container_number": "MSCU1234567"},
    "missing_item_found": {"carton_tags": "2 cartons (A12, A13)", "container_number": "MSCU1234567"},
    "missing_item_lost": {"carton_tags": "2 cartons (A12, A13)", "container_number": "MSCU1234567"},
    "missing_item_closed": {"carton_tags": "2 cartons (A12, A13)", "container_number": "MSCU1234567"},
    "seized_item_reported": {"carton_tags": "1 carton (B1)", "container_number": "MSCU1234567", "reason": "customs"},
    "seized_item_recovered": {"carton_tags": "1 carton (B1)", "container_number": "MSCU1234567"},
    "seized_item_lost": {"carton_tags": "1 carton (B1)", "container_number": "MSCU1234567"},
}


class TestMessageTexts:
    BRANDING = {"company_name": "Acme Shipping"}

    @pytest.mark.parametrize("event", sorted(EVENTS))
    @pytest.mark.parametrize("locale", ["en", "zh"])
    def test_every_sms_fills_every_value(self, event, locale):
        from services.notification.service import format_sms

        text = format_sms(event, self.BRANDING, EVENTS[event], locale=locale)
        assert "{" not in text
        assert "MSCU1234567" in text

    @pytest.mark.parametrize("event", sorted(EVENTS))
    def test_whatsapp_sends_the_company_then_the_declared_values(self, event):
        from services.notification.service import WA_TEMPLATE_MAP, WA_TEMPLATE_MAP_ZH, WA_TEMPLATE_PARAMS, build_wa_components

        assert (WA_TEMPLATE_MAP[event], WA_TEMPLATE_MAP_ZH[event]) == (event, f"{event}_zh")
        body = build_wa_components(self.BRANDING, EVENTS[event], event)[-1]
        assert [p["text"] for p in body["parameters"]] == [
            "Acme Shipping",
            *(EVENTS[event][k] for k in WA_TEMPLATE_PARAMS[event]),
        ]

    @pytest.mark.parametrize("event", sorted(EVENTS))
    def test_they_are_operational(self, event):
        from shared.notification_consent import OPERATIONAL_EVENTS

        assert event in OPERATIONAL_EVENTS

    def test_service_events_all_have_texts(self):
        assert set(service._MISSING_ITEM_EVENTS.values()) | set(service._SEIZED_ITEM_EVENTS.values()) == set(EVENTS)
        assert set(service._BELL_TEXT) == set(EVENTS)


def test_no_whatsapp_body_starts_or_ends_with_a_variable():
    """Meta rejects a body with a leading or trailing variable (whatsapp_templates.md, rule 1)."""
    from scripts.create_wa_templates import validate

    placement = [p for p in validate() if "starts with a variable" in p or "ends with a variable" in p]
    assert placement == []
