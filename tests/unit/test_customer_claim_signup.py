"""The public sign-up answers the same in every case (journey audit CU-10).

A phone already on file returned 409 from this public endpoint, which both blocked the sign-up and confirmed the
number belongs to a customer, while the email path had been built to reveal nothing. Every case now gets the same
status and body: a new customer, an existing login, and a staff-created record matched by email or by phone.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

from services.tenant_management import customers
from tests.patching import patch_tenant_management

_TENANT = {"id": "00000000-0000-0000-0000-0000000000aa", "status": "active", "destination_country": "Nigeria"}
_RECORD = {"id": "c-staff", "name": "Ngozi", "email": "ngozi@example.com", "phone": "+2348012345678"}


def _post(by_email: dict | None, by_phone: dict | None) -> tuple[dict, MagicMock, MagicMock]:
    from services.tenant_management import handler, service

    idp = MagicMock()
    idp.create_user.return_value = "cog-sub-001"
    claim = MagicMock()
    event = {
        "requestContext": {"requestId": "r1", "http": {"method": "POST", "path": "/v1/register/acme"}},
        "headers": {"host": "api.shipx.test"},
        "body": json.dumps({"name": "Typed", "email": "ngozi@example.com", "phone": "08012345678"}),
        "cookies": [],
    }
    with (
        patch.object(service.repo, "get_tenant_by_slug", return_value=_TENANT),
        patch.object(service.repo, "get_all_configs", return_value=[]),
        patch.object(service.repo, "get_customer_by_email", return_value=by_email),
        patch.object(service.repo, "get_customer_by_phone", return_value=by_phone),
        patch.object(service.repo, "find_user_across_tenants", return_value=None),
        patch.object(service.repo, "create_tenant_user", return_value={"id": "tu-001"}),
        patch.object(service.repo, "create_customer", return_value={"id": "c-new", "name": "Typed"}),
        patch_tenant_management("get_identity_provider", return_value=idp),
        patch_tenant_management("log_audit"),
        patch.object(customers, "_invite_to_claim_record", claim),
        patch.object(customers, "login_url", return_value="https://app.shipx.test/login"),
        patch("shared.notifications.enqueue_notifications"),
    ):
        response = handler.lambda_handler(event, None)
    return response, idp, claim


_CASES = {
    "new": (None, None),
    "email has a login": ({**_RECORD, "user_id": "u-1"}, None),
    "email on a staff-created record": ({**_RECORD, "user_id": None}, None),
    "phone on a staff-created record": (None, {**_RECORD, "user_id": None}),
    "phone of a customer with a login": (None, {**_RECORD, "user_id": "u-1"}),
}


def test_every_case_gets_the_same_status_and_body():
    answers = {name: _post(*args)[0] for name, args in _CASES.items()}
    assert {a["statusCode"] for a in answers.values()} == {202}
    assert len({a["body"] for a in answers.values()}) == 1


@pytest.mark.parametrize("case", ["email on a staff-created record", "phone on a staff-created record"])
def test_a_staff_created_record_gets_the_claim_link_and_no_new_account(case):
    _, idp, claim = _post(*_CASES[case])
    claim.assert_called_once()
    assert claim.call_args.args[1] == "c-staff"
    idp.create_user.assert_not_called()


@pytest.mark.parametrize("case", ["new", "email has a login", "phone of a customer with a login"])
def test_no_claim_link_without_a_staff_created_record(case):
    _, _, claim = _post(*_CASES[case])
    claim.assert_not_called()


class TestClaimLinkIsThrottled:
    def test_a_recent_live_invite_means_nothing_is_sent(self):
        with (
            patch("shared.invites.has_recent_invite", return_value=True),
            patch.object(customers, "issue_customer_invite") as issue,
        ):
            customers._invite_to_claim_record("t-1", "c-1", "r-1")
        issue.assert_not_called()

    def test_otherwise_the_record_gets_an_invite_from_the_system(self):
        with (
            patch("shared.invites.has_recent_invite", return_value=False),
            patch.object(customers, "issue_customer_invite") as issue,
        ):
            customers._invite_to_claim_record("t-1", "c-1", "r-1")
        issue.assert_called_once_with("t-1", "c-1", actor_id=None, request_id="r-1")

    def test_a_failure_never_reaches_the_sign_up(self):
        with (
            patch("shared.invites.has_recent_invite", side_effect=RuntimeError("db down")),
            patch.object(customers, "issue_customer_invite") as issue,
        ):
            customers._invite_to_claim_record("t-1", "c-1", "r-1")
        issue.assert_not_called()
