"""A staff-created customer claims their record, against a real database (journey audit CU-06, CU-10).

CU-06: accepting an invite with the customer's own email failed (409), because the duplicate check found the invited
record itself. The unit test mocked that lookup to return nothing, which is why it never caught it.

CU-10: self-registration dead-ended for a customer staff had created: the same email got "you already have an
account, sign in" (they had no login), and the same phone got a 409 from a public endpoint, which also confirmed the
number was on file. Both now send the record's own contacts the claim link, and answer like any other sign-up.

The identity provider and the message queue are mocked; every customer, invite and lookup is real.
"""

import secrets
from unittest.mock import MagicMock, patch

import pytest

from services.tenant_management import customers
from services.tenant_management.models import AcceptCustomerInviteRequest, CustomerRegistrationRequest
from shared.exceptions import DuplicateResourceError
from shared.invites import create_invite, hash_token

pytestmark = pytest.mark.db

_EMAIL = "ngozi.claim@example.test"
_PHONE = "+2348033334444"


@pytest.fixture
def record(world, admin):
    """Customer 0 as staff created it: a name, email and phone, and no login."""
    with admin.cursor() as cur:
        cur.execute("UPDATE customer SET email = %s, phone = %s WHERE id = %s", (_EMAIL, _PHONE, world["customers"][0]))
        cur.execute("SELECT slug FROM tenant WHERE id = %s", (world["tenant"],))
        slug = cur.fetchone()[0]
    yield {"id": world["customers"][0], "slug": slug}
    with admin.cursor() as cur:
        cur.execute("DELETE FROM customer_invite WHERE tenant_id = %s", (world["tenant"],))
        cur.execute("UPDATE customer SET user_id = NULL WHERE tenant_id = %s", (world["tenant"],))
        cur.execute("DELETE FROM tenant_user_role WHERE tenant_id = %s", (world["tenant"],))
        cur.execute("DELETE FROM tenant_user WHERE tenant_id = %s AND role = 'customer'", (world["tenant"],))


def _invites(admin, customer_id: str) -> list[tuple]:
    with admin.cursor() as cur:
        cur.execute("SELECT id, consumed_at FROM customer_invite WHERE customer_id = %s ORDER BY created_at", (customer_id,))
        return cur.fetchall()


class TestAcceptWithOwnEmail:
    def _accept(self, world, record, email: str):
        create_invite(world["tenant"], record["id"], hash_token("raw-claim-token"), None, None, None)
        idp = MagicMock()
        idp.create_user_with_password.return_value = "11111111-2222-3333-4444-555555555555"
        with patch.object(customers, "get_identity_provider", return_value=idp), patch.object(customers, "log_audit"):
            return customers.accept_customer_invite(
                "raw-claim-token", AcceptCustomerInviteRequest(email=email, password=secrets.token_urlsafe(16))
            )

    def test_the_invited_customer_accepts_with_the_email_on_their_record(self, world, admin, record):
        result = self._accept(world, record, _EMAIL.upper())
        assert str(result["id"]) == record["id"] and result["user_id"]
        assert _invites(admin, record["id"])[0][1] is not None

    def test_another_customers_email_is_still_taken(self, world, admin, record):
        with admin.cursor() as cur:
            cur.execute("UPDATE customer SET email = 'chidi@example.test' WHERE id = %s", (world["customers"][1],))
        with pytest.raises(DuplicateResourceError):
            self._accept(world, record, "chidi@example.test")


class TestSelfRegisterClaimsTheRecord:
    def _register(self, record, *, email: str, phone: str):
        idp = MagicMock()
        enqueue = MagicMock()
        with (
            patch.object(customers, "get_identity_provider", return_value=idp),
            patch.object(customers, "invite_url", return_value="https://app.shipx.test/invite/x"),
            patch.object(customers, "login_url", return_value="https://app.shipx.test/login"),
            patch("shared.notifications.enqueue_notifications", enqueue),
            patch.object(customers, "log_audit"),
        ):
            answer = customers.self_register_customer(
                CustomerRegistrationRequest(name="Typed Name", email=email, phone=phone), slug=record["slug"]
            )
        return answer, idp, enqueue

    def test_the_same_email_sends_the_claim_link_and_creates_nothing(self, world, admin, record):
        answer, idp, enqueue = self._register(record, email=_EMAIL, phone="08099990000")
        assert answer is None
        idp.create_user.assert_not_called()
        assert len(_invites(admin, record["id"])) == 1
        assert [c.kwargs["event_type"] for c in enqueue.call_args_list] == ["customer_invite"]

    def test_the_same_phone_sends_the_claim_link_instead_of_a_409(self, world, admin, record):
        answer, idp, _ = self._register(record, email="someone.new@example.test", phone="08033334444")
        assert answer is None
        idp.create_user.assert_not_called()
        assert len(_invites(admin, record["id"])) == 1

    def test_a_second_sign_up_soon_after_does_not_resend_or_break_the_link(self, world, admin, record):
        self._register(record, email=_EMAIL, phone="08099990000")
        first = _invites(admin, record["id"])
        _, _, enqueue = self._register(record, email=_EMAIL, phone="08099990000")
        assert _invites(admin, record["id"]) == first
        enqueue.assert_not_called()

    def test_a_phone_belonging_to_a_customer_with_a_login_tells_their_email_and_sends_no_invite(self, world, admin, record):
        with admin.cursor() as cur:
            cur.execute(
                "INSERT INTO tenant_user (id, tenant_id, email, full_name, role) "
                "VALUES ('22222222-3333-4444-5555-666666666666', %s, %s, 'Ngozi', 'customer')",
                (world["tenant"], _EMAIL),
            )
            cur.execute("UPDATE customer SET user_id = '22222222-3333-4444-5555-666666666666' WHERE id = %s", (record["id"],))
        _, idp, enqueue = self._register(record, email="someone.new@example.test", phone="08033334444")
        idp.create_user.assert_not_called()
        assert _invites(admin, record["id"]) == []
        assert [(c.kwargs["event_type"], c.kwargs["recipient"]["email"]) for c in enqueue.call_args_list] == [
            ("registration_existing_account", _EMAIL)
        ]
