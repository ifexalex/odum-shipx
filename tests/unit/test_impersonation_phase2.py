"""Impersonation audit Phase 2 (2026-12-07): record what support did, and local dev runs the real verification.

Covers IM-09 (one access record per session request, listed per session; the starter on every log line), the backend
half of IM-13 (names for the banner, ``reason=abandoned`` for a session a reload left open), IM-15 (local dev runs the
cloud's session check) and IM-19 (session requests are not the tenant's usage or traffic). Updated for Phase 3
(2026-12-08, IMD-4 (b)): a session is the admin's sign-in plus ``X-Support-Session``, with no token to verify. The SQL runs against a
real database in ``tests/db/test_support.py``; the browser half is in the frontend suites and
``frontend/e2e/flows/impersonation.spec.ts``.
"""

import importlib.util
import json
import logging
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from shared import support_session
from shared.logging_config import ContextFilter, bind_support_session
from shared.tenant_context import TenantContext, UserRole
from tests.support_sessions import live_session, support_event

TENANT_ID = "11111111-1111-1111-1111-111111111111"
SUBJECT = "00000000-0000-0000-0000-00000000000a"
PLATFORM_USER = "aaaaaaaa-0000-0000-0000-000000000001"
SESSION_ID = "66666666-6666-6666-6666-666666666666"


def _support_event(path: str = "/v1/customers", method: str = "GET") -> dict:
    return {"requestContext": {"http": {"method": method, "path": path}, "authorizer": {"claims": {"sub": "admin-1"}}}}


@pytest.fixture
def verified():
    """The request was verified as part of the session (what ``get_tenant_context`` notes for the dispatcher)."""
    support_session.mark_verified(support_session.SupportSession(session_id=SESSION_ID, impersonated_by=SUBJECT))
    yield
    support_session.begin_request()


# ---------------------------------------------------------------------------
# IM-09: what a session opened
# ---------------------------------------------------------------------------


class TestRouteTemplate:
    @pytest.mark.parametrize(
        ("path", "route"),
        [
            ("/v1/customers/3f0c1e2a-0000-4000-8000-000000000001/export?x=1", "/v1/customers/{id}/export"),
            ("/v1/shipments/TRK-12345?phone=08000000000", "/v1/shipments/{id}"),
            ("/v1/billing/INV-0042", "/v1/billing/{id}"),
            ("/v1/customers?q=ada@example.test", "/v1/customers"),
            ("/v1/packing-lists", "/v1/packing-lists"),
            ("/", "/"),
        ],
    )
    def test_ids_codes_and_queries_never_reach_the_record(self, path, route):
        assert support_session.route_template(path) == route


class TestRecordingAccess:
    def test_a_session_request_is_recorded(self, verified):
        with patch("shared.db.execute_write_with_tenant") as write:
            support_session.record_access(_support_event("/v1/billing/INV-1"), {"statusCode": 200})
        params = write.call_args.args[2]
        assert write.call_args.args[0] == "PLATFORM"
        assert "INSERT INTO support_session_access" in write.call_args.args[1]
        assert params == {"session_id": SESSION_ID, "method": "GET", "route": "/v1/billing/{id}", "status": 200}

    def test_a_normal_request_is_not(self):
        support_session.begin_request()
        with patch("shared.db.execute_write_with_tenant") as write:
            support_session.record_access(_support_event(), {"statusCode": 200})
            support_session.record_access({}, {"statusCode": 200})
        write.assert_not_called()

    def test_a_request_only_naming_a_session_is_not(self):
        """Recording follows verification, never the header: a refused request is not on the session."""
        support_session.begin_request()
        event = support_event("GET", "/v1/customers")
        with patch("shared.db.execute_write_with_tenant") as write:
            support_session.record_access(event, {"statusCode": 401})
        write.assert_not_called()

    def test_a_verified_session_request_is_recorded_through_the_real_dispatch(self):
        from shared import http_routing
        from shared.auth import get_tenant_context

        def handler(event, _context):
            get_tenant_context(event)
            return {"statusCode": 200}

        module = MagicMock(lambda_handler=handler)
        with (
            live_session(),
            patch.object(http_routing, "_get_handler_module", return_value=module),
            patch("shared.db.execute_write_with_tenant") as write,
        ):
            http_routing.invoke_handler("billing", support_event("GET", "/v1/billing/INV-9"))
        assert write.call_args.args[2] == {"session_id": SESSION_ID, "method": "GET", "route": "/v1/billing/{id}", "status": 200}

    def test_the_dispatch_forgets_the_previous_requests_session(self, verified):
        from shared import http_routing

        module = MagicMock(lambda_handler=MagicMock(return_value={"statusCode": 200}))
        with (
            patch.object(http_routing, "_get_handler_module", return_value=module),
            patch("shared.db.execute_write_with_tenant") as write,
        ):
            http_routing.invoke_handler("billing", _support_event("/v1/billing/x"))
        write.assert_not_called()

    def test_a_failed_write_never_fails_the_response(self, verified, caplog):
        with (
            patch("shared.db.execute_write_with_tenant", side_effect=RuntimeError("db down")),
            caplog.at_level(logging.WARNING),
        ):
            support_session.record_access(_support_event(), {"statusCode": 200})
        assert any("access record failed" in r.getMessage() for r in caplog.records)

    def test_every_dispatch_records_after_the_handler(self):
        from shared import http_routing

        handler = MagicMock(lambda_handler=MagicMock(return_value={"statusCode": 404}))
        with (
            patch.object(http_routing, "_get_handler_module", return_value=handler),
            patch.object(support_session, "record_access") as record,
        ):
            result = http_routing.invoke_handler("billing", _support_event("/v1/billing/x"))
        assert result == {"statusCode": 404}
        record.assert_called_once()
        assert record.call_args.args[1] == {"statusCode": 404}

    def test_the_list_reads_one_session_oldest_first(self):
        from datetime import UTC, datetime

        row = {"method": "GET", "route": "/v1/billing", "status": 200, "created_at": datetime(2026, 12, 7, tzinfo=UTC)}
        with patch("shared.db.execute_with_tenant", return_value=[row]) as read:
            assert support_session.list_access(SESSION_ID) == [{**row, "created_at": "2026-12-07T00:00:00+00:00"}]
        assert "ORDER BY created_at, id" in read.call_args.args[1]
        assert read.call_args.args[2] == {"session_id": SESSION_ID, "limit": 500}


def _platform() -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM",
        user_id=SUBJECT,
        role=UserRole.PLATFORM_ADMIN,
        platform_user_id=PLATFORM_USER,
        platform_role="finance",
    )


def _call(method: str, path: str, query: dict | None = None) -> dict:
    from services.tenant_management import handler

    event = {
        "requestContext": {"requestId": "r", "http": {"method": method, "path": path}, "identity": {"sourceIp": "1.1.1.1"}},
        "headers": {},
        "body": None,
        "queryStringParameters": query or {},
        "pathParameters": {},
    }
    with patch.object(handler, "get_tenant_context", return_value=_platform()):
        return handler.lambda_handler(event, None)


class TestSessionRoutes:
    def test_any_platform_admin_can_read_what_a_session_opened(self):
        entries = [{"method": "GET", "route": "/v1/billing", "status": 200, "created_at": "2026-12-07T00:00:00+00:00"}]
        with patch.object(support_session, "list_access", return_value=entries) as listing:
            resp = _call("GET", f"/v1/platform/impersonation/{SESSION_ID}/access")
        assert resp["statusCode"] == 200
        assert json.loads(resp["body"])["data"] == entries
        listing.assert_called_once_with(SESSION_ID)

    def test_a_session_id_that_is_not_a_uuid_is_404(self):
        with patch.object(support_session, "list_access") as listing:
            assert _call("GET", "/v1/platform/impersonation/not-a-uuid/access")["statusCode"] == 404
        listing.assert_not_called()

    @pytest.mark.parametrize(("query", "reason"), [({}, "manual"), ({"reason": "abandoned"}, "abandoned")])
    def test_ending_records_why(self, query, reason):
        from services.tenant_management import handler

        with patch.object(handler.impersonation, "end_impersonation", return_value={}) as end:
            assert _call("DELETE", f"/v1/platform/impersonation/{SESSION_ID}", query)["statusCode"] == 200
        assert end.call_args.kwargs["end_reason"] == reason

    def test_any_other_reason_is_refused(self):
        from services.tenant_management import handler

        with patch.object(handler.impersonation, "end_impersonation") as end:
            assert (
                _call("DELETE", f"/v1/platform/impersonation/{SESSION_ID}", {"reason": "tenant_suspended"})["statusCode"] == 422
            )
        end.assert_not_called()


class TestLogLines:
    def test_a_session_log_line_carries_the_session_and_its_starter(self):
        bind_support_session(SESSION_ID, SUBJECT)
        record = logging.LogRecord("x", logging.INFO, __file__, 1, "m", None, None)
        ContextFilter().filter(record)
        assert (record.support_session_id, record.impersonated_by) == (SESSION_ID, SUBJECT)


# ---------------------------------------------------------------------------
# IM-13 (backend): names for the banner
# ---------------------------------------------------------------------------


class TestStartReturnsNames:
    def test_the_banner_gets_the_tenant_the_admin_and_the_starter(self, monkeypatch):
        from services.tenant_management import impersonation

        monkeypatch.delenv("CONTAINER_APP_NAME", raising=False)
        names = {"tenant_name": "Acme Cargo", "started_by_name": "Ada Nwachukwu"}
        with (
            patch.object(impersonation, "_get_tenant_status", return_value="active"),
            patch.object(impersonation, "execute_with_tenant", return_value=[names]) as read,
            patch.object(impersonation, "_create_session", return_value={"id": "s"}),
            patch("services.tenant_management.repository.insert_platform_audit"),
        ):
            result = impersonation.start_impersonation(SUBJECT, TENANT_ID, reason="x", platform_user_id=PLATFORM_USER)
        assert (result["tenant_name"], result["started_by_name"]) == ("Acme Cargo", "Ada Nwachukwu")
        assert "target_user_name" not in result  # no tenant user is borrowed (IMD-5 (b))
        assert read.call_args.args[2] == {"tenant_id": TENANT_ID, "platform_user_id": PLATFORM_USER}


# ---------------------------------------------------------------------------
# IM-19: support traffic is not the tenant's
# ---------------------------------------------------------------------------


class TestNotTheTenantsUsage:
    def test_a_session_request_records_no_usage(self):
        from shared import metering

        bind_support_session(SESSION_ID, SUBJECT)
        with patch("shared.db.execute_write_with_tenant") as write, patch.object(metering, "publish_event", create=True):
            metering.record_usage(TENANT_ID, "api_calls", request_id="r")
        write.assert_not_called()

    def test_a_session_request_skips_the_tenant_traffic_limit(self):
        from shared.auth import get_tenant_context

        with live_session(), patch("shared.rate_limit.hit") as hit:
            get_tenant_context(support_event("GET", "/v1/x"))
        assert all(c.args[0].name != "tenant" for c in hit.call_args_list)

    def test_a_normal_request_still_counts(self, monkeypatch):
        from shared.auth import get_tenant_context

        monkeypatch.setattr("shared.auth._check_tenant_active", lambda tid: None)
        claims = {"sub": "tenant-user-1", "custom:tenant_id": TENANT_ID, "cognito:groups": f"{TENANT_ID}:tenant_admin"}
        with patch("shared.rate_limit.hit") as hit:
            get_tenant_context({"requestContext": {"authorizer": {"claims": claims}, "http": {"method": "GET", "path": "/v1/x"}}})
        assert any(c.args[0].name == "tenant" for c in hit.call_args_list)


# ---------------------------------------------------------------------------
# IM-15: local dev runs the cloud's session check
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def local_server():
    path = Path(__file__).resolve().parents[2] / "scripts" / "local_server.py"
    spec = importlib.util.spec_from_file_location("local_server_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["local_server_under_test"] = module
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop("local_server_under_test", None)


class TestLocalServer:
    def test_the_session_header_reaches_the_shared_check(self, local_server):
        """The local server builds the admin's identity and passes X-Support-Session on; get_tenant_context decides."""
        client = local_server.app.test_client()
        with patch.object(local_server, "invoke_handler", return_value={"statusCode": 200, "body": "{}"}) as invoke:
            resp = client.get(
                "/v1/customers",
                headers={"X-Tenant-ID": "PLATFORM", "X-Role": "platform_admin", "X-Support-Session": SESSION_ID},
            )
        assert resp.status_code == 200
        event = invoke.call_args.args[1]
        assert support_session.requested_session_id(event) == SESSION_ID

    def test_a_browser_may_send_the_session_header(self, local_server):
        client = local_server.app.test_client()
        resp = client.options(
            "/v1/customers",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "X-Support-Session",
            },
        )
        assert "x-support-session" in resp.headers.get("Access-Control-Allow-Headers", "").lower()
