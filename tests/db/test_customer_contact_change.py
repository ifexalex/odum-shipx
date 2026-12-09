"""A customer's new phone or WhatsApp number waits for a code sent to it (journey audit CU-22, migration 111).

Runs the real service and repository SQL as the application role, so row-level security applies. Only the
notification queue and the audit writer are stubbed; the queue stub is where the test reads the code the customer
would have received.
"""

import uuid
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest

from shared.exceptions import BusinessRuleViolationError, DuplicateResourceError, ValidationError

pytestmark = pytest.mark.db

OLD_PHONE = "+2348011110000"
NEW_PHONE = "+2348022220000"


@pytest.fixture(autouse=True)
def _pepper(monkeypatch):
    monkeypatch.setenv("PICKUP_CODE_PEPPER", "db-test-pepper-0123456789abcdef")


@pytest.fixture
def customer(world, admin) -> str:
    customer_id = world["customers"][0]
    with admin.cursor() as cur:
        cur.execute(
            "UPDATE customer SET phone = %s, email = %s, whatsapp = NULL WHERE id = %s",
            (OLD_PHONE, f"c-{uuid.uuid4().hex[:8]}@example.test", customer_id),
        )
    return customer_id


def _phone_of(admin, customer_id: str) -> tuple[str | None, str | None]:
    with admin.cursor() as cur:
        cur.execute("SELECT phone, whatsapp FROM customer WHERE id = %s", (customer_id,))
        return cur.fetchone()


def _rows(admin, customer_id: str) -> list[tuple]:
    with admin.cursor() as cur:
        cur.execute(
            "SELECT field, new_value, code_hash, failed_attempts, consumed_at FROM customer_contact_change "
            "WHERE customer_id = %s ORDER BY created_at",
            (customer_id,),
        )
        return cur.fetchall()


def _request(world, customer_id: str, field: str, value: str, enqueue: MagicMock) -> dict:
    from services.tenant_management import contact_change

    with (
        patch("shared.notifications.enqueue_notification", enqueue),
        patch.object(contact_change, "log_audit"),
    ):
        return contact_change.request_contact_change(world["tenant"], customer_id, field, value, actor_id=world["user"])


def _confirm(world, customer_id: str, code: str, enqueue: MagicMock) -> dict:
    from services.tenant_management import contact_change

    with (
        patch("shared.notifications.enqueue_notification", enqueue),
        patch.object(contact_change, "log_audit"),
    ):
        return contact_change.confirm_contact_change(world["tenant"], customer_id, code, actor_id=world["user"])


def _sent_code(enqueue: MagicMock) -> str:
    call = next(c for c in reversed(enqueue.call_args_list) if c.kwargs["template_id"] == "contact_change_code")
    return call.kwargs["template_vars"]["verification_code"]


def _backdate(admin, customer_id: str, *, created: timedelta = timedelta(0), expires: timedelta | None = None) -> None:
    with admin.cursor() as cur:
        cur.execute(
            "UPDATE customer_contact_change SET created_at = created_at - %s WHERE customer_id = %s AND consumed_at IS NULL",
            (created, customer_id),
        )
        if expires is not None:
            cur.execute(
                "UPDATE customer_contact_change SET expires_at = NOW() - %s WHERE customer_id = %s AND consumed_at IS NULL",
                (expires, customer_id),
            )


class TestConfirmedChange:
    def test_the_right_code_changes_the_phone_and_tells_the_old_number_and_the_email(self, world, admin, customer):
        old_phone, _ = _phone_of(admin, customer)
        enqueue = MagicMock(return_value=True)

        result = _request(world, customer, "phone", "08022220000", enqueue)

        assert result["field"] == "phone"
        assert result["sent_to_masked"] == "+23480****000"
        code_call = enqueue.call_args_list[0].kwargs
        assert (code_call["channel"], code_call["recipient"]) == ("sms", NEW_PHONE)
        assert _phone_of(admin, customer)[0] == old_phone, "nothing changes before the code is confirmed"
        (row,) = _rows(admin, customer)
        assert row[1] == NEW_PHONE
        assert _sent_code(enqueue) not in row[2], "only the code's keyed hash is stored"

        updated = _confirm(world, customer, _sent_code(enqueue), enqueue)

        assert updated["phone"] == NEW_PHONE
        assert _phone_of(admin, customer)[0] == NEW_PHONE
        assert _rows(admin, customer)[0][4] is not None, "the change is used up"
        notices = [c.kwargs for c in enqueue.call_args_list if c.kwargs["template_id"] == "contact_changed"]
        assert {(n["channel"], n["recipient"]) for n in notices} == {("sms", old_phone), ("email", notices[-1]["recipient"])}
        assert all(n["template_vars"]["new_number_masked"] == "+23480****000" for n in notices)

    def test_a_used_code_does_not_work_twice(self, world, admin, customer):
        enqueue = MagicMock(return_value=True)
        _request(world, customer, "phone", NEW_PHONE, enqueue)
        code = _sent_code(enqueue)
        _confirm(world, customer, code, enqueue)

        with pytest.raises(BusinessRuleViolationError) as exc:
            _confirm(world, customer, code, enqueue)
        assert exc.value.rule_id == "NO_PENDING_CHANGE"

    def test_a_whatsapp_change_leaves_the_phone_alone(self, world, admin, customer):
        old_phone, _ = _phone_of(admin, customer)
        enqueue = MagicMock(return_value=True)
        _request(world, customer, "whatsapp", "+2348033330000", enqueue)

        _confirm(world, customer, _sent_code(enqueue), enqueue)

        assert _phone_of(admin, customer) == (old_phone, "+2348033330000")


class TestRefusedChange:
    def test_wrong_codes_count_and_the_fifth_ends_the_change(self, world, admin, customer):
        old_phone, _ = _phone_of(admin, customer)
        enqueue = MagicMock(return_value=True)
        _request(world, customer, "phone", NEW_PHONE, enqueue)
        right = _sent_code(enqueue)
        wrong = "000000" if right != "000000" else "111111"

        messages = []
        for _ in range(5):
            with pytest.raises(ValidationError) as exc:
                _confirm(world, customer, wrong, enqueue)
            messages.append(exc.value.message)

        assert messages[0] == "That code is not right. 4 tries left."
        assert messages[-1] == "That code is not right. Ask for a new one."
        with pytest.raises(BusinessRuleViolationError) as exc:
            _confirm(world, customer, right, enqueue)
        assert exc.value.rule_id == "TOO_MANY_ATTEMPTS"
        assert _phone_of(admin, customer)[0] == old_phone

    def test_an_expired_code_is_refused(self, world, admin, customer):
        enqueue = MagicMock(return_value=True)
        _request(world, customer, "phone", NEW_PHONE, enqueue)
        _backdate(admin, customer, expires=timedelta(seconds=1))

        with pytest.raises(BusinessRuleViolationError) as exc:
            _confirm(world, customer, _sent_code(enqueue), enqueue)
        assert exc.value.rule_id == "CODE_EXPIRED"

    def test_a_new_request_replaces_the_last_so_its_code_stops_working(self, world, admin, customer):
        enqueue = MagicMock(return_value=True)
        _request(world, customer, "phone", NEW_PHONE, enqueue)
        first = _sent_code(enqueue)
        _backdate(admin, customer, created=timedelta(minutes=2))
        _request(world, customer, "phone", "+2348044440000", enqueue)
        second = _sent_code(enqueue)

        assert [r[1] for r in _rows(admin, customer)] == ["+2348044440000"], "one pending change per customer"
        if first != second:
            with pytest.raises(ValidationError):
                _confirm(world, customer, first, enqueue)
        assert _confirm(world, customer, second, enqueue)["phone"] == "+2348044440000"

    def test_a_second_code_within_a_minute_is_refused(self, world, admin, customer):
        enqueue = MagicMock(return_value=True)
        _request(world, customer, "phone", NEW_PHONE, enqueue)

        with pytest.raises(BusinessRuleViolationError) as exc:
            _request(world, customer, "phone", NEW_PHONE, enqueue)
        assert exc.value.rule_id == "CODE_RECENTLY_SENT"
        assert enqueue.call_count == 1

    def test_another_customers_phone_is_refused(self, world, admin, customer):
        other = world["customers"][1]
        with admin.cursor() as cur:
            cur.execute("UPDATE customer SET phone = %s WHERE id = %s", ("+2348055550000", other))

        with pytest.raises(DuplicateResourceError):
            _request(world, customer, "phone", "+2348055550000", MagicMock(return_value=True))
        assert _rows(admin, customer) == []

    def test_a_number_taken_after_the_code_went_out_is_refused_at_confirm(self, world, admin, customer):
        enqueue = MagicMock(return_value=True)
        _request(world, customer, "phone", NEW_PHONE, enqueue)
        with admin.cursor() as cur:
            cur.execute("UPDATE customer SET phone = %s WHERE id = %s", (NEW_PHONE, world["customers"][1]))

        with pytest.raises(DuplicateResourceError):
            _confirm(world, customer, _sent_code(enqueue), enqueue)

    def test_a_code_that_could_not_be_sent_leaves_nothing_pending(self, world, admin, customer):
        enqueue = MagicMock(return_value=False)  # e.g. the tenant turned SMS off

        with pytest.raises(BusinessRuleViolationError) as exc:
            _request(world, customer, "phone", NEW_PHONE, enqueue)
        assert exc.value.rule_id == "CODE_NOT_SENT"
        assert all(r[4] is not None for r in _rows(admin, customer))
        # ...so the customer may ask again straight away.
        _request(world, customer, "phone", NEW_PHONE, MagicMock(return_value=True))


class TestProfileUpdateGuard:
    def test_an_unchanged_number_passes_through_the_profile_update_and_a_new_one_is_refused(self, world, admin, customer):
        from services.tenant_management.contact_change import drop_unchanged_contact_fields

        phone, _ = _phone_of(admin, customer)
        assert drop_unchanged_contact_fields(world["tenant"], customer, {"phone": phone, "locale": "zh"}) == {"locale": "zh"}
        assert drop_unchanged_contact_fields(world["tenant"], customer, {"whatsapp": ""}) == {"whatsapp": ""}
        with pytest.raises(BusinessRuleViolationError) as exc:
            drop_unchanged_contact_fields(world["tenant"], customer, {"phone": NEW_PHONE})
        assert exc.value.rule_id == "CONTACT_CHANGE_NEEDS_CODE"


class TestIsolationAndErasure:
    def test_another_tenant_cannot_see_the_change(self, world, admin, customer):
        from shared.db import execute_with_tenant

        _request(world, customer, "phone", NEW_PHONE, MagicMock(return_value=True))

        rows = execute_with_tenant(
            str(uuid.uuid4()), "SELECT id FROM customer_contact_change WHERE customer_id = %s", (customer,)
        )
        assert rows == []

    def test_erasing_the_customer_removes_their_number_changes(self, world, admin, customer):
        from services.tenant_management import customers

        enqueue = MagicMock(return_value=True)
        _request(world, customer, "phone", NEW_PHONE, enqueue)
        _confirm(world, customer, _sent_code(enqueue), enqueue)
        _backdate(admin, customer, created=timedelta(minutes=2))
        _request(world, customer, "whatsapp", "+2348066660000", enqueue)
        assert len(_rows(admin, customer)) == 2

        with patch.object(customers, "log_audit"):
            customers.anonymise_customer(world["tenant"], customer, actor_id=world["user"], actor_role="tenant_admin")

        assert _rows(admin, customer) == []
