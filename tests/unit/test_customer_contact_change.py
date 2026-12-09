"""Customer phone / WhatsApp change confirmed by a code (journey audit CU-22): routes, the profile guard, messages.

The flow itself (codes, attempts, expiry, RLS, erasure) runs against a real database in
``tests/db/test_customer_contact_change.py``.
"""

import json
from unittest.mock import patch

import pytest

from services.notification import service as notification_service
from services.tenant_management import contact_change
from services.tenant_management import handler as tm_handler
from services.tenant_management import service as tm_service
from shared.exceptions import BusinessRuleViolationError
from shared.notification_consent import ACCOUNT_EVENTS
from shared.tenant_context import TenantContext, UserRole

TENANT = "tenant-1"
OWN = {"id": "cust-1", "user_id": "user-1", "phone": "+2348011110000", "whatsapp": None, "email": "c@example.test"}


def _ctx(role: UserRole, user_id: str = "user-1") -> TenantContext:
    return TenantContext(tenant_id=TENANT, user_id=user_id, role=role, roles=frozenset({role}))


def _call(method: str, path: str, body: dict | None, ctx: TenantContext) -> dict:
    event = {
        "requestContext": {"requestId": "req-1", "http": {"method": method, "path": path}},
        "headers": {},
        "body": json.dumps(body) if body is not None else None,
    }
    with patch.object(tm_handler, "get_tenant_context", return_value=ctx):
        return tm_handler.lambda_handler(event, None)


def _rule(resp: dict) -> str | None:
    return json.loads(resp["body"]).get("rule_id")


class TestRoutes:
    def test_the_customer_asks_for_a_code_for_a_new_number(self) -> None:
        sent = {"field": "phone", "sent_to_masked": "+23480****000", "expires_at": "2026-12-09T10:10:00Z"}
        with (
            patch.object(tm_service, "get_customer", return_value=OWN) as own,
            patch.object(tm_service, "request_contact_change", return_value=sent) as req,
        ):
            resp = _call(
                "POST", "/v1/customers/cust-1/contact-change", {"field": "phone", "value": "08022220000"}, _ctx(UserRole.CUSTOMER)
            )

        assert resp["statusCode"] == 200
        assert json.loads(resp["body"])["data"] == sent
        assert own.call_args.kwargs == {"requesting_user_id": "user-1", "is_customer_role": True}
        assert req.call_args.args == (TENANT, "cust-1", "phone", "08022220000")

    def test_the_customer_confirms_with_the_code(self) -> None:
        with (
            patch.object(tm_service, "get_customer", return_value=OWN),
            patch.object(tm_service, "confirm_contact_change", return_value={**OWN, "phone": "+2348022220000"}) as confirm,
        ):
            resp = _call("POST", "/v1/customers/cust-1/contact-change/confirm", {"code": "048213"}, _ctx(UserRole.CUSTOMER))

        assert resp["statusCode"] == 200
        assert confirm.call_args.args == (TENANT, "cust-1", "048213")

    @pytest.mark.parametrize("role", [UserRole.TENANT_ADMIN, UserRole.NIGERIA_OFFICE_STAFF])
    def test_staff_cannot_use_it(self, role: UserRole) -> None:
        with patch.object(tm_service, "request_contact_change") as req:
            resp = _call("POST", "/v1/customers/cust-1/contact-change", {"field": "phone", "value": "08022220000"}, _ctx(role))

        assert resp["statusCode"] == 403
        req.assert_not_called()

    def test_another_customers_record_is_not_found(self) -> None:
        with (
            patch.object(contact_change.repo, "get_customer_by_id", return_value={**OWN, "id": "cust-2", "user_id": "user-2"}),
            patch.object(tm_service, "request_contact_change") as req,
        ):
            resp = _call(
                "POST", "/v1/customers/cust-2/contact-change", {"field": "phone", "value": "08022220000"}, _ctx(UserRole.CUSTOMER)
            )

        assert resp["statusCode"] == 404
        req.assert_not_called()

    @pytest.mark.parametrize(
        "body", [{"field": "email", "value": "a@b.test"}, {"field": "phone"}, {"field": "phone", "value": "1", "x": 1}]
    )
    def test_a_malformed_request_is_refused(self, body: dict) -> None:
        with (
            patch.object(tm_service, "get_customer", return_value=OWN),
            patch.object(tm_service, "request_contact_change") as req,
        ):
            resp = _call("POST", "/v1/customers/cust-1/contact-change", body, _ctx(UserRole.CUSTOMER))

        assert resp["statusCode"] == 422
        req.assert_not_called()


class TestProfileUpdate:
    def test_a_customers_new_phone_in_the_profile_update_is_refused(self) -> None:
        with (
            patch.object(contact_change.repo, "get_customer_by_id", return_value=OWN),
            patch.object(contact_change.repo, "get_tenant_by_id", return_value={"destination_country": "NG"}),
            patch.object(tm_service, "get_customer", return_value=OWN),
            patch.object(tm_service, "update_customer") as update,
        ):
            resp = _call("PATCH", "/v1/customers/cust-1", {"phone": "08022220000"}, _ctx(UserRole.CUSTOMER))

        assert resp["statusCode"] == 422
        assert _rule(resp) == "CONTACT_CHANGE_NEEDS_CODE"
        update.assert_not_called()

    def test_staff_still_record_a_number_the_customer_gives_them(self) -> None:
        with (
            patch.object(tm_service, "drop_unchanged_contact_fields") as guard,
            patch.object(tm_service, "update_customer", return_value={**OWN, "phone": "+2348022220000"}) as update,
        ):
            resp = _call(
                "PATCH", "/v1/customers/cust-1", {"phone": "08022220000"}, _ctx(UserRole.NIGERIA_OFFICE_STAFF, "staff-1")
            )

        assert resp["statusCode"] == 200
        guard.assert_not_called()
        assert update.call_args.args[2] == {"phone": "08022220000"}

    def test_the_unchanged_number_the_account_page_sends_back_is_dropped(self) -> None:
        with (
            patch.object(contact_change.repo, "get_customer_by_id", return_value=OWN),
            patch.object(contact_change.repo, "get_tenant_by_id", return_value={"destination_country": "NG"}),
        ):
            kept = contact_change.drop_unchanged_contact_fields(TENANT, "cust-1", {"phone": "08011110000", "locale": "zh"})

        assert kept == {"locale": "zh"}

    def test_clearing_whatsapp_needs_no_code(self) -> None:
        with (
            patch.object(contact_change.repo, "get_customer_by_id", return_value={**OWN, "whatsapp": "+2348033330000"}),
            patch.object(contact_change.repo, "get_tenant_by_id", return_value={"destination_country": "NG"}),
        ):
            assert contact_change.drop_unchanged_contact_fields(TENANT, "cust-1", {"whatsapp": ""}) == {"whatsapp": ""}


class TestRequestGuards:
    def test_the_current_number_is_not_a_change(self) -> None:
        with (
            patch.object(contact_change.repo, "get_customer_by_id", return_value=OWN),
            patch.object(contact_change.repo, "get_tenant_by_id", return_value={"destination_country": "NG"}),
            pytest.raises(BusinessRuleViolationError) as exc,
        ):
            contact_change.request_contact_change(TENANT, "cust-1", "phone", "08011110000", actor_id="user-1")
        assert exc.value.rule_id == "CONTACT_UNCHANGED"

    def test_no_code_is_issued_without_a_pepper(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("PICKUP_CODE_PEPPER", raising=False)
        monkeypatch.setenv("ENVIRONMENT", "dev")
        with (
            patch.object(contact_change.repo, "get_customer_by_id", return_value=OWN),
            patch.object(contact_change.repo, "get_tenant_by_id", return_value={"destination_country": "NG"}),
            patch.object(contact_change.repo, "get_customer_by_phone", return_value=None),
            patch.object(contact_change.repo, "replace_pending_contact_change") as store,
            pytest.raises(BusinessRuleViolationError) as exc,
        ):
            contact_change.request_contact_change(TENANT, "cust-1", "phone", "08022220000", actor_id="user-1")
        assert exc.value.rule_id == "VERIFICATION_UNAVAILABLE"
        store.assert_not_called()


class TestMessages:
    def test_both_messages_go_whatever_the_customers_preferences(self) -> None:
        assert {"contact_change_code", "contact_changed"} <= ACCOUNT_EVENTS

    def test_the_code_never_reaches_the_notification_log_and_is_never_resent(self) -> None:
        data, body = notification_service.redact_secrets(
            {"verification_code": "048213", "minutes": 10}, "ShipX: Your code to confirm this number is 048213."
        )
        assert data["verification_code"] != "048213"
        assert "048213" not in (body or "")
        assert "contact_change_code" in notification_service._NOT_RETRYABLE_EVENTS

    @pytest.mark.parametrize("locale", ["en", "zh"])
    def test_the_texts_fill_every_placeholder(self, locale: str) -> None:
        code = notification_service.format_sms(
            "contact_change_code", {"company_name": "Acme"}, {"verification_code": "048213", "minutes": 10}, locale=locale
        )
        notice = notification_service.format_sms(
            "contact_changed",
            {"company_name": "Acme"},
            {"field_label": "phone number", "new_number_masked": "+23480****000"},
            locale=locale,
        )
        assert "048213" in code and "10" in code and "{" not in code
        assert "+23480****000" in notice and "{" not in notice
        assert notification_service.EMAIL_SUBJECTS["contact_changed"]
