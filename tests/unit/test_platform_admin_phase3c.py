"""Platform admin audit, Phase 3c: accountable impersonation and the platform lookup (C-23, C-25, PA-14, PA-22, D5).

Every support session states a reason; every platform admin sees the live ones and may end any; an ended session
stops working on its next request. The lookup says which tenant holds an email, tracking code, invoice or release note, and nothing
about the record itself.
"""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError as PydanticValidationError

from shared.auth import _live_support_session
from shared.exceptions import ServiceUnavailableError, SupportSessionEndedError, ValidationError
from shared.tenant_context import TenantContext, UserRole

SUBJECT = "00000000-0000-0000-0000-00000000000a"
PLATFORM_USER = "aaaaaaaa-0000-0000-0000-000000000001"
TENANT_ID = "11111111-1111-1111-1111-111111111111"
OTHER_TENANT = "55555555-5555-5555-5555-555555555555"
SESSION_ID = "66666666-6666-6666-6666-666666666666"
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def _platform(role: str = "owner") -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM", user_id=SUBJECT, role=UserRole.PLATFORM_ADMIN, platform_user_id=PLATFORM_USER, platform_role=role
    )


# ---------------------------------------------------------------------------
# An ended session stops working
# ---------------------------------------------------------------------------


class TestLiveSession:
    @pytest.fixture
    def cache(self):
        cache = MagicMock()
        cache.get.return_value = None
        with patch("shared.impersonation_sessions._cache", cache):
            yield cache

    def test_a_live_session_passes_and_is_cached(self, cache):
        from shared import impersonation_sessions

        row = {"target_tenant_id": TENANT_ID, "platform_user_id": PLATFORM_USER}
        with patch("shared.db.execute_with_tenant", return_value=[row]) as read:
            assert _live_support_session(SESSION_ID, PLATFORM_USER) == TENANT_ID
        assert impersonation_sessions.LIVE_CONDITION in read.call_args.args[1]
        cache.set.assert_called_once_with(SESSION_ID, f"{TENANT_ID}|{PLATFORM_USER}")

    def test_an_ended_session_is_refused(self, cache):
        with patch("shared.db.execute_with_tenant", return_value=[]), pytest.raises(SupportSessionEndedError):
            _live_support_session(SESSION_ID, PLATFORM_USER)
        cache.set.assert_called_once_with(SESSION_ID, "0")

    def test_a_cached_answer_is_used(self, cache):
        cache.get.return_value = "0"
        with patch("shared.db.execute_with_tenant") as read, pytest.raises(SupportSessionEndedError):
            _live_support_session(SESSION_ID, PLATFORM_USER)
        read.assert_not_called()

    def test_a_session_id_that_is_not_a_uuid_is_refused_unread(self, cache):
        with patch("shared.db.execute_with_tenant") as read, pytest.raises(SupportSessionEndedError):
            _live_support_session("not-a-session", PLATFORM_USER)
        read.assert_not_called()

    def test_another_admins_session_is_refused(self, cache):
        cache.get.return_value = f"{TENANT_ID}|someone-else"
        with patch("shared.security_events.record") as record, pytest.raises(SupportSessionEndedError):
            _live_support_session(SESSION_ID, PLATFORM_USER)
        assert record.call_args.args == ("permission_refused",)

    def test_a_failed_lookup_fails_closed(self, cache):
        with patch("shared.db.execute_with_tenant", side_effect=RuntimeError("db down")), pytest.raises(ServiceUnavailableError):
            _live_support_session(SESSION_ID, PLATFORM_USER)

    def test_ending_evicts_the_cached_answer(self):
        from services.tenant_management import impersonation

        active = {"id": SESSION_ID, "target_tenant_id": TENANT_ID, "platform_admin_id": "someone-else"}
        with (
            patch.object(impersonation, "get_active_session", return_value=active),
            patch.object(impersonation, "execute_write_with_tenant", return_value={"id": SESSION_ID, "ended_at": NOW}) as write,
            patch.object(impersonation.impersonation_sessions, "evict") as evict,
            patch("services.tenant_management.repository.insert_platform_audit") as audit,
        ):
            impersonation.end_impersonation(SESSION_ID, SUBJECT, ended_by=PLATFORM_USER)
        assert write.call_args.args[2]["ended_by"] == PLATFORM_USER
        evict.assert_called_once_with(SESSION_ID)
        assert audit.call_args.kwargs["details"]["started_by"] == "someone-else"


# ---------------------------------------------------------------------------
# Starting needs a reason
# ---------------------------------------------------------------------------


class TestStart:
    def test_the_body_needs_a_reason(self):
        from services.tenant_management.models import StartImpersonationRequest

        body = StartImpersonationRequest(reason="  Customer cannot see invoice  ", ticket_ref="  ")
        assert (body.reason, body.ticket_ref) == ("Customer cannot see invoice", None)
        for bad in ({}, {"reason": "   "}, {"reason": "x", "ticket_ref": "t" * 101}, {"reason": "x", "extra": 1}):
            with pytest.raises(PydanticValidationError):
                StartImpersonationRequest(**bad)

    def test_the_reason_and_ticket_are_stored_and_audited(self):
        from services.tenant_management import impersonation

        with (
            patch.object(impersonation, "_get_tenant_status", return_value="active"),
            patch.object(impersonation, "_create_session", return_value={"id": "s"}) as create,
            patch("services.tenant_management.repository.insert_platform_audit") as audit,
        ):
            impersonation.start_impersonation(
                SUBJECT, TENANT_ID, reason="Invoice missing", ticket_ref="ZD-41", platform_user_id=PLATFORM_USER
            )
        row = create.call_args.args[0]
        assert (row["reason"], row["ticket_ref"], row["platform_user_id"]) == ("Invoice missing", "ZD-41", PLATFORM_USER)
        details = audit.call_args.kwargs["details"]
        assert details["reason"] == "Invoice missing" and details["ticket_ref"] == "ZD-41"


class TestList:
    def test_active_sessions_across_tenants(self):
        from services.tenant_management import impersonation

        row = {
            "id": SESSION_ID,
            "target_tenant_id": TENANT_ID,
            "tenant_name": "Acme",
            "tenant_slug": "acme",
            "started_at": NOW,
            "expires_at": datetime.now(UTC) + timedelta(minutes=10),
            "ended_at": None,
            "end_reason": None,
            "reason": "Invoice missing",
            "ticket_ref": None,
            "read_only": True,
            "admin_name": "Ada",
            "ended_by_name": None,
        }
        with patch.object(impersonation, "execute_with_tenant", return_value=[row]) as read:
            sessions = impersonation.list_sessions(active_only=True, limit=50)
        assert "ended_at IS NULL AND s.expires_at > NOW()" in read.call_args.args[1]
        assert read.call_args.args[2] == {"limit": 50}
        assert sessions[0]["active"] is True and sessions[0]["reason"] == "Invoice missing"
        with patch.object(impersonation, "execute_with_tenant", return_value=[]) as read:
            impersonation.list_sessions(active_only=False)
        assert "WHERE" not in read.call_args.args[1].split("LEFT JOIN platform_user ender")[1]


# ---------------------------------------------------------------------------
# Lookup
# ---------------------------------------------------------------------------


class TestLookup:
    @pytest.fixture
    def env(self):
        from services.tenant_management import lookup

        with (
            patch.object(lookup.rate_limit, "hit") as hit,
            patch.object(lookup, "insert_platform_audit") as audit,
        ):
            yield lookup, hit, audit

    def _reads(self, matches: dict[str, list[str]], tenants: list[dict]):
        def read(_scope, sql, params):
            assert _scope == "PLATFORM"
            if "FROM tenant WHERE id = ANY" in sql:
                return tenants
            for source, ids in matches.items():
                if source in sql:
                    return [{"tenant_id": t} for t in ids]
            return []

        return read

    def test_an_email_searches_users_and_customers_and_returns_only_tenants(self, env):
        lookup, hit, audit = env
        tenants = [{"id": TENANT_ID, "company_name": "Acme", "slug": "acme", "status": "active"}]
        with patch.object(
            lookup, "execute_with_tenant", side_effect=self._reads({"tenant_user": [TENANT_ID], "customer": [TENANT_ID]}, tenants)
        ) as read:
            result = lookup.find(_platform(), "  Ada@Example.test ")
        assert result == {
            "query_kind": "email",
            "matches": [
                {
                    "tenant_id": TENANT_ID,
                    "company_name": "Acme",
                    "slug": "acme",
                    "status": "active",
                    "record_types": ["customer", "user"],
                }
            ],
        }
        sqls = " ".join(c.args[1] for c in read.call_args_list)
        assert "lower(email) = lower(%(q)s)" in sqls and "billing" not in sqls
        assert read.call_args_list[0].args[2] == {"q": "Ada@Example.test"}
        details = audit.call_args.kwargs["details"]
        assert details["query"] == "Ad***@Example.test" and details["matches"] == 1
        assert audit.call_args.kwargs["target_tenant_id"] == TENANT_ID
        hit.assert_called_once()

    def test_a_reference_searches_shipments_invoices_and_release_notes(self, env):
        lookup, _, audit = env
        tenants = [
            {"id": TENANT_ID, "company_name": "Acme", "slug": "acme", "status": "active"},
            {"id": OTHER_TENANT, "company_name": "Bolt", "slug": "bolt", "status": "suspended"},
        ]
        with patch.object(
            lookup,
            "execute_with_tenant",
            side_effect=self._reads({"billing": [TENANT_ID], "release_note": [OTHER_TENANT]}, tenants),
        ) as read:
            result = lookup.find(_platform(), "INV-0042")
        sqls = " ".join(c.args[1] for c in read.call_args_list)
        assert "shipment_tracking" in sqls and "tenant_user" not in sqls
        assert [m["record_types"] for m in result["matches"]] == [["invoice"], ["release_note"]]
        assert audit.call_args.kwargs["target_tenant_id"] is None  # two tenants: no single target

    def test_no_match(self, env):
        lookup, _, _ = env
        with patch.object(lookup, "execute_with_tenant", return_value=[]) as read:
            assert lookup.find(_platform(), "TRK-NOPE") == {"query_kind": "reference", "matches": []}
        assert all("FROM tenant WHERE" not in c.args[1] for c in read.call_args_list)

    def test_too_short_is_refused_before_counting(self, env):
        lookup, hit, _ = env
        with pytest.raises(ValidationError):
            lookup.find(_platform(), " ab ")
        hit.assert_not_called()


# ---------------------------------------------------------------------------
# Routes and permissions
# ---------------------------------------------------------------------------


def _event(method: str, path: str, body: dict | None = None, query: dict | None = None) -> dict:
    return {
        "requestContext": {"requestId": "r", "http": {"method": method, "path": path}, "identity": {"sourceIp": "1.1.1.1"}},
        "headers": {},
        "body": json.dumps(body) if body is not None else None,
        "queryStringParameters": query or {},
        "pathParameters": {},
    }


def _call(event: dict, role: str = "owner") -> dict:
    from services.tenant_management import handler

    with patch("services.tenant_management.handler.get_tenant_context", return_value=_platform(role)):
        return handler.lambda_handler(event, None)


class TestRoutes:
    @pytest.mark.parametrize(
        ("method", "path", "permission"),
        [
            ("GET", "/v1/platform/impersonation", "read"),
            ("DELETE", f"/v1/platform/impersonation/{SESSION_ID}", "read"),
            ("POST", f"/v1/platform/tenants/{TENANT_ID}/impersonate", "support"),
            ("GET", "/v1/platform/lookup", "support"),
        ],
    )
    def test_each_route_names_its_permission(self, method, path, permission):
        from services.tenant_management.handler import _required_platform_permission

        assert _required_platform_permission(method, path.strip("/").split("/")) == permission

    def test_starting_needs_a_reason(self):
        with (
            patch(
                "services.tenant_management.handler.impersonation.start_impersonation", return_value={"session_id": "s"}
            ) as start,
            patch("services.tenant_management.handler.step_up.require_step_up"),
        ):
            assert _call(_event("POST", f"/v1/platform/tenants/{TENANT_ID}/impersonate", {}), "support")["statusCode"] == 422
            start.assert_not_called()
            resp = _call(
                _event(
                    "POST", f"/v1/platform/tenants/{TENANT_ID}/impersonate", {"reason": "Invoice missing", "ticket_ref": "ZD-41"}
                ),
                "support",
            )
        assert resp["statusCode"] == 201
        assert start.call_args.kwargs == {
            "platform_admin_id": SUBJECT,
            "target_tenant_id": TENANT_ID,
            "ip_address": "1.1.1.1",
            "reason": "Invoice missing",
            "ticket_ref": "ZD-41",
            "platform_user_id": PLATFORM_USER,
        }

    def test_finance_can_see_and_end_any_session(self):
        with patch("services.tenant_management.handler.impersonation.list_sessions", return_value=[]) as listing:
            assert _call(_event("GET", "/v1/platform/impersonation", query={"active": "false"}), "finance")["statusCode"] == 200
        assert listing.call_args.kwargs == {"active_only": False, "limit": 100}
        with patch("services.tenant_management.handler.impersonation.end_impersonation", return_value={}) as end:
            assert _call(_event("DELETE", f"/v1/platform/impersonation/{SESSION_ID}"), "finance")["statusCode"] == 200
        assert end.call_args.kwargs["ended_by"] == PLATFORM_USER

    def test_lookup_is_for_support(self):
        with patch("services.tenant_management.handler.lookup.find", return_value={"matches": []}) as find:
            assert _call(_event("GET", "/v1/platform/lookup", query={"q": "INV-1"}), "finance")["statusCode"] == 403
            assert _call(_event("GET", "/v1/platform/lookup", query={"q": "x"}), "support")["statusCode"] == 422
            assert _call(_event("GET", "/v1/platform/lookup", query={"q": "INV-1"}), "support")["statusCode"] == 200
        assert find.call_args.args[1] == "INV-1"
