"""Platform admin audit, Phase 5a: a searchable, exportable audit log and the security events view (C-31, C-32, PA-12).

The audit log filters by date range and actor, searches, shows before and after and exports CSV with formula cells
neutralised. Security events record the refusals and support sessions the backend sees, never blocking a request.
"""

import csv
import io
import json
import re
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import patch

import pytest
from pydantic import ValidationError as PydanticValidationError

from shared.exceptions import InsufficientPermissionsError, RateLimitExceededError
from shared.tenant_context import TenantContext, UserRole

SUBJECT = "00000000-0000-0000-0000-00000000000a"
PLATFORM_USER = "aaaaaaaa-0000-0000-0000-000000000001"
TENANT_ID = "11111111-1111-1111-1111-111111111111"
OTHER_TENANT = "22222222-2222-2222-2222-222222222222"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[2]

# The conftest stubs the impersonation check for every test; keep the real one, taken when this module is imported.
from shared.auth import _check_impersonation_session as _real_session_check  # noqa: E402


def _platform(role: str = "owner") -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM", user_id=SUBJECT, role=UserRole.PLATFORM_ADMIN, platform_user_id=PLATFORM_USER, platform_role=role
    )


@pytest.fixture
def events_on(monkeypatch):
    """Security events on, with the database write captured."""
    from shared import security_events

    monkeypatch.setenv("SECURITY_EVENTS", "on")
    security_events.reset()
    with patch("shared.db.execute_write_with_tenant", return_value={"id": "e1"}) as write:
        yield write
    security_events.reset()


# ---------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------


class TestRecording:
    def test_an_event_is_written_in_the_platform_scope_with_the_bound_context(self, events_on):
        from shared import security_events
        from shared.logging_config import bind_log_context, clear_log_context

        clear_log_context()
        bind_log_context(request_id="req-1", tenant_id=TENANT_ID, user_id=SUBJECT)
        security_events.record("cross_tenant_refused", detail={"target_tenant_id": OTHER_TENANT})
        clear_log_context()
        scope, sql, params = events_on.call_args.args
        assert scope == "PLATFORM" and "INSERT INTO security_event" in sql and "RETURNING id" in sql
        assert params["tenant_id"] == TENANT_ID and params["actor_ref"] == SUBJECT and params["request_id"] == "req-1"
        assert json.loads(params["detail"]) == {"target_tenant_id": OTHER_TENANT}

    def test_the_same_event_is_written_once_a_minute(self, events_on):
        from shared import security_events

        for _ in range(5):
            security_events.record("rate_limited", ip_address="1.2.3.4", detail={"policy": "login_ip"})
        security_events.record("rate_limited", ip_address="5.6.7.8", detail={"policy": "login_ip"})
        assert events_on.call_count == 2

    def test_off_unknown_or_failing_never_raises(self, events_on, monkeypatch):
        from shared import security_events

        security_events.record("not_a_kind")
        assert events_on.call_count == 0
        events_on.side_effect = RuntimeError("db down")
        security_events.record("step_up_failed", actor_ref=SUBJECT)  # swallowed
        monkeypatch.setenv("SECURITY_EVENTS", "off")
        security_events.reset()
        events_on.reset_mock()
        security_events.record("step_up_failed", actor_ref=SUBJECT)
        events_on.assert_not_called()

    def test_a_tenant_that_is_not_a_uuid_is_not_stored(self, events_on):
        from shared import security_events

        security_events.record("permission_refused", tenant_id="PLATFORM", actor_ref=SUBJECT)
        assert events_on.call_args.args[2]["tenant_id"] is None

    def test_fingerprints_are_short_and_stable(self):
        from shared.security_events import fingerprint

        assert fingerprint("Ada@Example.com ") == fingerprint("ada@example.com")
        assert re.fullmatch(r"[0-9a-f]{12}", fingerprint("x"))


class TestWhereEventsAreRecorded:
    def test_a_rate_limit_refusal_records_the_policy_and_a_hash_never_the_identifier(self, monkeypatch):
        from shared import rate_limit

        monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
        with (
            patch.object(rate_limit._cache, "incr_window", return_value=(11, 30)),
            patch("shared.security_events.record") as record,
            pytest.raises(RateLimitExceededError),
        ):
            rate_limit.hit_for_client(rate_limit.LOGIN_IP, {"requestContext": {"http": {"sourceIp": "9.9.9.9"}}})
        kwargs = record.call_args.kwargs
        assert record.call_args.args == ("rate_limited",)
        assert kwargs["ip_address"] == "9.9.9.9" and kwargs["detail"]["policy"] == "login_ip"
        assert "9.9.9.9" not in json.dumps(kwargs["detail"])

    def test_a_cross_tenant_request_is_recorded(self):
        ctx = TenantContext(tenant_id=TENANT_ID, user_id=SUBJECT, role=UserRole.TENANT_ADMIN)
        with patch("shared.security_events.record") as record, pytest.raises(InsufficientPermissionsError):
            ctx.assert_tenant_scope(OTHER_TENANT)
        assert record.call_args.args == ("cross_tenant_refused",)
        assert record.call_args.kwargs["detail"] == {"target_tenant_id": OTHER_TENANT}

    def test_a_platform_permission_refusal_is_recorded(self):
        with patch("shared.security_events.record") as record, pytest.raises(InsufficientPermissionsError):
            _platform("finance").assert_platform_permission("plans")
        assert record.call_args.args == ("permission_refused",)
        assert record.call_args.kwargs["detail"] == {"permission": "plans", "platform_role": "finance"}

    def test_an_ended_support_token_is_recorded(self):
        from shared.exceptions import AuthenticationRequiredError

        with (
            patch("shared.impersonation_sessions.is_live", return_value=False),
            patch("shared.security_events.record") as record,
            pytest.raises(AuthenticationRequiredError),
        ):
            _real_session_check("sess-1")
        assert record.call_args.args == ("ended_session_token",)

    def test_a_failed_step_up_is_recorded(self):
        from services.tenant_management import step_up

        with (
            patch.object(step_up, "_local_password", return_value="right"),
            patch.object(step_up.rate_limit, "peek"),
            patch.object(step_up.rate_limit, "record_failure"),
            patch.object(step_up.security_events, "record") as record,
            pytest.raises(step_up.StepUpFailedError),
        ):
            step_up.step_up(_platform(), "a@shipx.test", password="wrong", mfa_code=None, id_token=None, ip_address="1.1.1.1")
        assert record.call_args.args == ("step_up_failed",)
        assert record.call_args.kwargs == {"actor_ref": SUBJECT, "ip_address": "1.1.1.1", "detail": {"scope": "platform"}}

    def test_the_auth_lambda_outside_the_vpc_writes_none(self):
        tf = (ROOT / "infrastructure/aws/modules/lambda/main.tf").read_text()
        block = tf[tf.index('resource "aws_lambda_function" "non_vpc_api"') :]
        block = block[: block.index("depends_on")]
        assert re.search(r'SECURITY_EVENTS\s*=\s*"off"', block)


# ---------------------------------------------------------------------------
# The audit log
# ---------------------------------------------------------------------------


class TestAuditLog:
    def test_query_model(self):
        from services.tenant_management.models import PlatformAuditQuery

        query = PlatformAuditQuery(actor=PLATFORM_USER, date_from="2026-11-01", date_to="2026-11-30", q=" offboard ")
        assert query.filters() == {
            "target_tenant_id": None,
            "action": None,
            "actor_user_id": PLATFORM_USER,
            "date_from": date(2026, 11, 1),
            "date_to": date(2026, 11, 30),
            "q": "offboard",
        }
        for bad in ({"date_from": "2026-12-02", "date_to": "2026-12-01"}, {"action": "drop table"}, {"q": "x"}):
            with pytest.raises(PydanticValidationError):
                PlatformAuditQuery(**bad)

    def test_filters_are_parameters_and_the_end_date_is_inclusive(self):
        from services.tenant_management.repository import _platform_audit_filters

        conditions, params = _platform_audit_filters(
            TENANT_ID, "TENANT_SUSPENDED", PLATFORM_USER, date(2026, 11, 1), date(2026, 11, 30), "50%_off"
        )
        assert "pu.id = %(actor_user_id)s" in conditions
        assert "pal.created_at < %(date_to)s::date + 1" in conditions
        assert "pal.request_id ILIKE %(q)s" in conditions
        assert params["q"] == "%50\\%\\_off%"  # the user's own % and _ match literally
        assert "50%" not in conditions

    def test_the_export_neutralises_formulas_and_is_audited(self):
        from services.tenant_management import platform_security_views

        rows = [
            {
                "created_at": NOW,
                "action": "TENANT_UPDATED",
                "target_tenant_name": '=HYPERLINK("http://evil")',
                "target_tenant_id": TENANT_ID,
                "actor_name": "Ada",
                "actor_role": "owner",
                "actor_id": SUBJECT,
                "ip_address": "1.1.1.1",
                "request_id": "req-9",
                "details": {"field": "name"},
                "before_state": {"name": "Old"},
                "after_state": {"name": "New"},
            }
        ]
        with (
            patch.object(platform_security_views.repo, "list_platform_audit_for_export", return_value=rows) as read,
            patch.object(platform_security_views, "insert_platform_audit") as audit,
        ):
            content = platform_security_views.export_audit_csv(
                _platform(), {"target_tenant_id": None, "q": "name", "actor_user_id": None}, ip_address="1.1.1.1"
            )
        assert read.call_args.args[-1] == platform_security_views.EXPORT_CAP
        parsed = list(csv.reader(io.StringIO(content)))
        assert parsed[0][0] == "When (UTC)" and parsed[0][-2:] == ["Before", "After"]
        assert parsed[1][2].startswith("'=")  # a formula is text in a spreadsheet
        assert json.loads(parsed[1][-1]) == {"name": "New"}
        kwargs = audit.call_args.kwargs
        assert kwargs["action"] == "PLATFORM_AUDIT_EXPORTED" and kwargs["details"]["filters"] == {"q": "name"}
        assert kwargs["details"]["rows"] == 1


# ---------------------------------------------------------------------------
# Security events view
# ---------------------------------------------------------------------------


class TestSecurityView:
    def test_summary_counts_every_kind_and_the_top_addresses(self):
        from services.tenant_management import platform_security_views

        def read(scope, sql, params):
            if "GROUP BY kind" in sql:
                return [{"kind": "rate_limited", "last_24h": 4, "last_7d": 9}]
            return [{"ip_address": "9.9.9.9", "events": 4}]

        with patch.object(platform_security_views, "execute_with_tenant", side_effect=read):
            data = platform_security_views.summary(NOW)
        kinds = {k["kind"]: k for k in data["kinds"]}
        assert len(kinds) == 6 and kinds["rate_limited"] == {"kind": "rate_limited", "last_24h": 4, "last_7d": 9}
        assert kinds["step_up_failed"]["last_7d"] == 0
        assert data["top_rate_limited_addresses"] == [{"ip_address": "9.9.9.9", "events": 4}]

    def test_the_list_filters_on_the_server(self):
        from services.tenant_management import platform_security_views

        with patch.object(platform_security_views, "execute_with_tenant", return_value=[]) as read:
            platform_security_views.list_events(kind="rate_limited", ip_address="9.9.9.9", date_to=date(2026, 12, 1))
        sql, params = read.call_args.args[1:]
        assert "se.kind = %(kind)s" in sql and "se.ip_address = %(ip_address)s" in sql
        assert params["kind"] == "rate_limited" and params["ip_address"] == "9.9.9.9"

    def test_the_daily_cleanup_purges_old_events_through_the_definer_function(self):
        from services.scheduled import data_cleanup

        with patch("shared.db.execute_with_tenant", return_value=[{"removed": 12}]) as read:
            assert data_cleanup._purge_security_events() == {"security_events_purged": 12}
        assert "purge_security_events(%s)" in read.call_args.args[1]
        assert read.call_args.args[2] == (data_cleanup.SECURITY_EVENT_RETENTION_DAYS,)
        with patch("shared.db.execute_with_tenant", side_effect=RuntimeError("x")):
            assert data_cleanup._purge_security_events()["security_event_purge_failures"] == 1


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


def _event(method: str, path: str, query: dict | None = None) -> dict:
    return {
        "requestContext": {"requestId": "r", "http": {"method": method, "path": path}, "identity": {"sourceIp": "1.1.1.1"}},
        "headers": {},
        "body": None,
        "queryStringParameters": query or {},
        "pathParameters": {},
    }


def _call(event: dict, role: str = "owner") -> dict:
    from services.tenant_management import handler

    with patch("services.tenant_management.handler.get_tenant_context", return_value=_platform(role)):
        return handler.lambda_handler(event, None)


class TestRoutes:
    def test_every_platform_role_reads_the_security_area(self):
        from services.tenant_management.handler import _required_platform_permission

        for path in ("v1/platform/audit-log/export", "v1/platform/security-events", "v1/platform/security-events/summary"):
            assert _required_platform_permission("GET", path.split("/")) == "read"

    def test_the_audit_log_passes_every_filter(self):
        with patch(
            "services.tenant_management.handler.service.list_platform_audit_log", return_value=([], None, False)
        ) as listed:
            resp = _call(
                _event("GET", "/v1/platform/audit-log", {"actor": PLATFORM_USER, "date_from": "2026-11-01", "q": "suspend"})
            )
        assert resp["statusCode"] == 200
        kwargs = listed.call_args.kwargs
        assert kwargs["actor_user_id"] == PLATFORM_USER and kwargs["date_from"] == date(2026, 11, 1) and kwargs["q"] == "suspend"
        assert _call(_event("GET", "/v1/platform/audit-log", {"actor": "not-a-uuid"}))["statusCode"] == 422

    def test_the_export_is_a_csv_attachment(self):
        with patch("services.tenant_management.handler.platform_security_views.export_audit_csv", return_value="a,b\n") as export:
            resp = _call(_event("GET", "/v1/platform/audit-log/export", {"action": "TENANT_SUSPENDED"}), "finance")
        assert resp["statusCode"] == 200
        assert "text/csv" in resp["headers"]["Content-Type"]
        assert export.call_args.args[1]["action"] == "TENANT_SUSPENDED"

    def test_security_events_routes(self):
        with patch(
            "services.tenant_management.handler.platform_security_views.list_events", return_value=([], None, False)
        ) as listed:
            assert (
                _call(_event("GET", "/v1/platform/security-events", {"kind": "rate_limited", "ip": "9.9.9.9"}))["statusCode"]
                == 200
            )
            assert _call(_event("GET", "/v1/platform/security-events", {"kind": "bogus"}))["statusCode"] == 422
        assert listed.call_args.kwargs["kind"] == "rate_limited" and listed.call_args.kwargs["ip_address"] == "9.9.9.9"
        with patch("services.tenant_management.handler.platform_security_views.summary", return_value={}):
            assert _call(_event("GET", "/v1/platform/security-events/summary"))["statusCode"] == 200
