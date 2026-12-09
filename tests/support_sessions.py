"""Test helpers for support-session requests (impersonation audit Phase 3, IMD-4 (b)).

A support session is a platform admin's own sign-in plus the ``X-Support-Session`` header naming a live session they
started. These build such a request and stub the session lookup, so a suite can exercise ``get_tenant_context`` and
the handlers behind it without a database. ``PLATFORM_USER`` matches the directory id ``tests/conftest.py`` gives
every platform caller.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

from shared.impersonation_sessions import LiveSession

SESSION_ID = "66666666-6666-6666-6666-666666666666"
TENANT_ID = "11111111-1111-1111-1111-111111111111"
ADMIN_SUBJECT = "00000000-0000-0000-0000-00000000000a"
PLATFORM_USER = "pu-test-owner"

ADMIN_CLAIMS: dict[str, Any] = {
    "sub": ADMIN_SUBJECT,
    "custom:tenant_id": "PLATFORM",
    "cognito:groups": "platform_admin",
}


def support_event(
    method: str = "GET",
    path: str = "/v1/customers",
    *,
    session_id: str | None = SESSION_ID,
    claims: dict[str, Any] | None = None,
    body: str | None = None,
) -> dict[str, Any]:
    """A request from the platform admin naming ``session_id`` in ``X-Support-Session`` (no header when None)."""
    headers = {"x-support-session": session_id} if session_id else {}
    return {
        "httpMethod": method,
        "path": path,
        "rawPath": path,
        "headers": headers,
        "body": body,
        "queryStringParameters": None,
        "pathParameters": None,
        "requestContext": {
            "http": {"method": method, "path": path},
            "authorizer": {"claims": dict(claims if claims is not None else ADMIN_CLAIMS)},
        },
    }


@contextmanager
def live_session(tenant_id: str = TENANT_ID, platform_user_id: str = PLATFORM_USER) -> Iterator[None]:
    """Make every session lookup answer "live, on ``tenant_id``, started by ``platform_user_id``"; tenant active."""
    with (
        patch("shared.impersonation_sessions.get_live", return_value=LiveSession(tenant_id, platform_user_id)),
        patch("shared.auth._check_tenant_active", return_value=None),
    ):
        yield
