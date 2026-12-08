"""Impersonation audit Phase 1 (2026-12-07): what a support session may do, and who ends it.

Covers IM-04 (starting needs step-up), IM-05 (a disabled admin's sessions end and stop verifying), IM-06 (bank
details masked, exports refused), IM-08 (a session's audit rows go to the platform log), IM-09 (log lines carry the
session), IM-10 (ending a tenant's sessions audits and evicts each), IM-14 (the start's token is never stored for
replay) and IM-18 (guessing limits counted in Postgres where Redis is not deployed). Owner decisions IMD-1, IMD-2,
IMD-3 and IMD-7. The SQL itself runs against a real database in ``tests/db/test_impersonation_phase1_db.py``.
"""

import json
import logging
from unittest.mock import MagicMock, patch

import pytest

from shared import rate_limit, support_session
from shared.exceptions import BusinessRuleViolationError, RateLimitExceededError, StepUpRequiredError
from shared.logging_config import ContextFilter, bind_support_session
from shared.tenant_context import TenantContext, UserRole

TENANT_ID = "11111111-1111-1111-1111-111111111111"
SUBJECT = "00000000-0000-0000-0000-00000000000a"
PLATFORM_USER = "aaaaaaaa-0000-0000-0000-000000000001"
TARGET_ADMIN = "aaaaaaaa-0000-0000-0000-000000000002"
SESSION_ID = "66666666-6666-6666-6666-666666666666"


@pytest.fixture
def in_session():
    bind_support_session(SESSION_ID, SUBJECT)
    yield
    bind_support_session(None, None)


def _platform(role: str = "owner") -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM", user_id=SUBJECT, role=UserRole.PLATFORM_ADMIN, platform_user_id=PLATFORM_USER, platform_role=role
    )


def _event(method: str, path: str, body: dict | None = None, headers: dict | None = None) -> dict:
    return {
        "requestContext": {"requestId": "r", "http": {"method": method, "path": path}, "identity": {"sourceIp": "1.1.1.1"}},
        "headers": headers or {},
        "body": json.dumps(body) if body is not None else None,
        "queryStringParameters": {},
        "pathParameters": {},
    }


# ---------------------------------------------------------------------------
# IM-04 / IM-14: starting a session
# ---------------------------------------------------------------------------


class TestStartingASession:
    def _call(self, event: dict) -> tuple[dict, MagicMock]:
        from services.tenant_management import handler

        with (
            patch.object(handler, "get_tenant_context", return_value=_platform("support")),
            patch.object(handler.impersonation, "start_impersonation", return_value={"session_id": "s", "token": "t"}) as start,
        ):
            return handler.lambda_handler(event, None), start

    def test_without_step_up_nothing_starts(self):
        body = {"reason": "Invoice missing"}
        resp, start = self._call(_event("POST", f"/v1/platform/tenants/{TENANT_ID}/impersonate", body))
        assert resp["statusCode"] == StepUpRequiredError().status_code
        assert json.loads(resp["body"])["error_code"] == "STEP_UP_REQUIRED"
        start.assert_not_called()

    def test_the_token_is_never_kept_for_replay(self):
        from services.tenant_management import handler

        event = _event(
            "POST", f"/v1/platform/tenants/{TENANT_ID}/impersonate", {"reason": "Invoice missing"}, {"Idempotency-Key": "k-1"}
        )
        with (
            patch.object(handler.step_up, "require_step_up"),
            patch.object(handler, "check_idempotency", return_value=None),
            patch.object(handler, "store_idempotency") as store,
        ):
            resp, start = self._call(event)
        assert resp["statusCode"] == 201
        start.assert_called_once()
        store.assert_not_called()

    @pytest.mark.parametrize(
        ("path", "storable"),
        [
            (f"/v1/platform/tenants/{TENANT_ID}/impersonate", False),
            (f"/v1/platform/tenants/{TENANT_ID}/impersonate/", False),
            ("/v1/customers", True),
        ],
    )
    def test_only_credential_responses_are_unstorable(self, path, storable):
        from services.tenant_management.handler import _storable

        assert _storable(path) is storable


# ---------------------------------------------------------------------------
# IM-10 / IM-05: ending sessions in bulk
# ---------------------------------------------------------------------------


class TestEndingSessionsInBulk:
    def _rows(self) -> list[dict]:
        return [
            {"id": "s-1", "target_tenant_id": TENANT_ID, "platform_admin_id": "sub-1"},
            {"id": "s-2", "target_tenant_id": TENANT_ID, "platform_admin_id": "sub-2"},
        ]

    def test_a_suspension_audits_and_evicts_every_session_it_ends(self):
        from services.tenant_management import impersonation

        with (
            patch("shared.db.execute_write_with_tenant_many", return_value=self._rows()) as write,
            patch("services.tenant_management.repository.insert_platform_audit") as audit,
            patch.object(impersonation.impersonation_sessions, "evict") as evict,
        ):
            ended = impersonation.end_all_sessions_for_tenant(
                TENANT_ID, end_reason="tenant_suspended", actor_id=SUBJECT, ip_address="1.1.1.1"
            )
        assert ended == 2
        sql, params = write.call_args.args[1], write.call_args.args[2]
        assert "target_tenant_id = %(match)s" in sql and params["match"] == TENANT_ID
        assert [c.kwargs["details"]["session_id"] for c in audit.call_args_list] == ["s-1", "s-2"]
        assert {c.kwargs["action"] for c in audit.call_args_list} == {"IMPERSONATION_END"}
        assert audit.call_args.kwargs["actor_id"] == SUBJECT
        assert audit.call_args.kwargs["details"]["end_reason"] == "tenant_suspended"
        assert [c.args[0] for c in evict.call_args_list] == ["s-1", "s-2"]

    def test_the_end_and_its_audit_rows_share_a_transaction(self):
        from services.tenant_management import impersonation
        from shared import db

        scopes: list[object] = []
        with (
            patch(
                "shared.db.execute_write_with_tenant_many",
                side_effect=lambda *a: scopes.append(db._active_transaction.get()) or self._rows()[:1],
            ),
            patch(
                "services.tenant_management.repository.insert_platform_audit",
                side_effect=lambda **k: scopes.append(db._active_transaction.get()),
            ),
            patch.object(impersonation.impersonation_sessions, "evict") as evict,
        ):
            impersonation.end_all_sessions_for_tenant(TENANT_ID)
        assert scopes[0] is not None and scopes[0] is scopes[1]
        evict.assert_called_once_with("s-1")

    def test_a_failed_audit_write_ends_nothing_and_evicts_nothing(self):
        from services.tenant_management import impersonation

        with (
            patch("shared.db.execute_write_with_tenant_many", return_value=self._rows()),
            patch("services.tenant_management.repository.insert_platform_audit", side_effect=RuntimeError("down")),
            patch.object(impersonation.impersonation_sessions, "evict") as evict,
            pytest.raises(RuntimeError),
        ):
            impersonation.end_all_sessions_for_tenant(TENANT_ID)
        evict.assert_not_called()

    def test_an_admin_is_matched_by_directory_id_and_by_token_subject(self):
        from services.tenant_management import impersonation

        with (
            patch("shared.db.execute_write_with_tenant_many", return_value=[]) as write,
            patch("services.tenant_management.repository.insert_platform_audit"),
        ):
            impersonation.end_all_sessions_by_admin(TARGET_ADMIN, "sub-t", actor_id=SUBJECT, ended_by=PLATFORM_USER)
            with_subject = write.call_args.args
            impersonation.end_all_sessions_by_admin(TARGET_ADMIN, None)
            without_subject = write.call_args.args
        assert "platform_admin_id = %(subject)s" in with_subject[1]
        assert with_subject[2]["subject"] == "sub-t" and with_subject[2]["ended_by"] == PLATFORM_USER
        assert with_subject[2]["reason"] == "admin_disabled"
        assert "platform_admin_id = %(subject)s" not in without_subject[1]


class TestDisablingAnAdmin:
    def _target(self) -> dict:
        return {
            "id": TARGET_ADMIN,
            "role": "support",
            "status": "active",
            "email": "t@shipx.test",
            "subject": "sub-t",
            "last_seen_at": None,
        }

    def _update(self, req_kwargs: dict, end: MagicMock) -> None:
        from services.tenant_management import impersonation, platform_admins
        from services.tenant_management.models import UpdatePlatformAdminRequest

        target = self._target()
        with (
            patch.object(platform_admins.prepo, "get_platform_user", return_value=target),
            patch.object(platform_admins.prepo, "update_platform_user", return_value={**target, "status": "disabled"}),
            patch.object(platform_admins, "get_identity_provider", return_value=MagicMock()),
            patch.object(platform_admins, "get_platform_identity_provider", return_value=MagicMock()),
            patch.object(platform_admins, "evict_platform_caller"),
            patch.object(platform_admins, "insert_platform_audit"),
            patch.object(impersonation, "end_all_sessions_by_admin", end),
        ):
            platform_admins.update_admin(_platform(), TARGET_ADMIN, UpdatePlatformAdminRequest(**req_kwargs), "1.1.1.1")

    def test_disabling_ends_the_admins_support_sessions(self):
        end = MagicMock(return_value=1)
        self._update({"disabled": True}, end)
        end.assert_called_once_with(TARGET_ADMIN, "sub-t", actor_id=SUBJECT, ended_by=PLATFORM_USER, ip_address="1.1.1.1")

    def test_a_failure_to_end_them_does_not_undo_the_disable(self, caplog):
        with caplog.at_level(logging.WARNING):
            self._update({"disabled": True}, MagicMock(side_effect=RuntimeError("db")))
        assert any("support sessions failed" in r.getMessage() for r in caplog.records)

    def test_a_role_change_ends_nothing(self):
        end = MagicMock()
        self._update({"role": "finance"}, end)
        end.assert_not_called()


class TestASessionNeedsAnActiveStarter:
    def test_both_liveness_reads_require_the_starter_to_be_active(self):
        from services.tenant_management import impersonation
        from shared import impersonation_sessions

        assert "pu.status = 'active'" in impersonation_sessions.LIVE_CONDITION
        cache = MagicMock()
        cache.get.return_value = None
        with (
            patch.object(impersonation_sessions, "_cache", cache),
            patch("shared.db.execute_with_tenant", return_value=[]) as cached_read,
        ):
            assert impersonation_sessions.is_live(SESSION_ID) is False
        with patch.object(impersonation, "execute_with_tenant", return_value=[]) as verify_read:
            assert impersonation.get_active_session(SESSION_ID) is None
        for read in (cached_read, verify_read):
            assert impersonation_sessions.LIVE_CONDITION in read.call_args.args[1]


# ---------------------------------------------------------------------------
# IM-06: masking and exports
# ---------------------------------------------------------------------------


class TestMasking:
    def test_outside_a_session_values_are_unchanged(self):
        assert support_session.mask("0123456789", keep_last=4) == "0123456789"

    @pytest.mark.usefixtures("in_session")
    @pytest.mark.parametrize(
        ("value", "keep_last", "masked"),
        [
            ("0123456789", 4, "••••6789"),
            ("Ada Obi", 0, "••••"),
            ("123", 4, "••••3"),  # never more than half
            ("", 4, ""),
            (None, 4, None),
        ],
    )
    def test_in_a_session_values_are_masked(self, value, keep_last, masked):
        assert support_session.mask(value, keep_last=keep_last) == masked

    def test_refund_bank_details_are_masked_in_a_session(self, in_session):
        from services.refunds import repository

        row = {"id": "r-1", "account_number": "enc-n", "account_name": "enc-a", "bank_name": "GTBank"}
        plain = {"enc-n": "0123456789", "enc-a": "Ada Obi"}
        with patch.object(repository, "decrypt_field", side_effect=plain.get):
            out = repository._decrypt_refund_row(row)
        assert out["account_number"] == "••••6789"
        assert out["account_name"] == "••••"
        assert out["bank_name"] == "GTBank"


class TestExports:
    @pytest.mark.parametrize(
        ("path", "is_export"),
        [
            ("/v1/billing/receivables/export", True),
            ("/v1/packing-lists/abc/export", True),
            ("/v1/customers/abc/export", True),
            ("/v1/containers/abc/documents/def/download", True),
            ("/v1/containers/export/", True),
            ("/v1/tenant/export", False),  # the export's status only
            ("/v1/billing", False),
            ("/v1/exporters", False),
        ],
    )
    def test_which_paths_are_exports(self, path, is_export):
        assert support_session.is_export_path(path) is is_export

    def test_an_export_is_allowed_outside_a_session(self):
        support_session.refuse_export("/v1/billing/export")

    def test_an_export_is_refused_in_a_session(self, in_session):
        with pytest.raises(BusinessRuleViolationError) as exc_info:
            support_session.refuse_export("/v1/billing/export")
        assert exc_info.value.rule_id == "IMPERSONATION_EXPORT_BLOCKED"


_IMP_CLAIMS = {
    "sub": "tenant-user-1",
    "custom:tenant_id": TENANT_ID,
    "cognito:groups": f"{TENANT_ID}:tenant_admin",
    "impersonated_by": SUBJECT,
    "session_id": SESSION_ID,
    "read_only": "true",
}


def _claims_event(claims: dict, path: str) -> dict:
    return {"requestContext": {"authorizer": {"claims": claims}, "http": {"method": "GET", "path": path}}}


class TestTheRequestContext:
    @pytest.fixture(autouse=True)
    def _tenant_active(self, monkeypatch):
        monkeypatch.setattr("shared.auth._check_tenant_active", lambda tid: None)

    def test_a_session_request_binds_the_session(self):
        from shared.auth import get_tenant_context

        get_tenant_context(_claims_event(_IMP_CLAIMS, "/v1/customers"))
        session = support_session.current()
        assert session is not None
        assert (session.session_id, session.impersonated_by) == (SESSION_ID, SUBJECT)

    def test_a_normal_request_clears_a_session_left_by_an_earlier_one(self, in_session):
        from shared.auth import get_tenant_context

        claims = {k: v for k, v in _IMP_CLAIMS.items() if k not in ("impersonated_by", "session_id", "read_only")}
        get_tenant_context(_claims_event(claims, "/v1/customers"))
        assert support_session.current() is None

    def test_an_export_in_a_session_is_refused_before_any_handler_runs(self):
        from shared.auth import get_tenant_context

        with pytest.raises(BusinessRuleViolationError) as exc_info:
            get_tenant_context(_claims_event(_IMP_CLAIMS, "/v1/billing/receivables/export"))
        assert exc_info.value.rule_id == "IMPERSONATION_EXPORT_BLOCKED"

    def test_every_log_line_in_a_session_carries_it(self, in_session):
        record = logging.LogRecord("x", logging.INFO, __file__, 1, "m", None, None)
        ContextFilter().filter(record)
        assert record.support_session_id == SESSION_ID

    def test_a_log_line_outside_a_session_has_no_session_field(self):
        record = logging.LogRecord("x", logging.INFO, __file__, 1, "m", None, None)
        ContextFilter().filter(record)
        assert not hasattr(record, "support_session_id")

    def test_clearing_the_log_context_ends_the_binding(self, in_session):
        from shared.logging_config import clear_log_context

        clear_log_context()
        assert support_session.current() is None


# ---------------------------------------------------------------------------
# IM-08: a session's audit rows
# ---------------------------------------------------------------------------


class TestSessionAuditRouting:
    def _log(self) -> None:
        from shared.audit import log_audit

        log_audit(
            TENANT_ID,
            "refund_request",
            "r-1",
            "UPDATE",
            "tenant-user-1",
            "tenant_admin",
            before_state={"account_number": "0123456789"},
            after_state={"status": "approved"},
            ip_address="1.1.1.1",
        )

    def test_outside_a_session_the_tenant_log_gets_it(self):
        with (
            patch("shared.db.execute_write_with_tenant") as write,
            patch("shared.platform_audit.insert_platform_audit") as platform,
        ):
            self._log()
        assert "INSERT INTO audit_log" in write.call_args.args[1]
        platform.assert_not_called()

    def test_in_a_session_the_platform_log_gets_it_under_the_admin(self, in_session):
        with (
            patch("shared.db.execute_write_with_tenant") as write,
            patch("shared.platform_audit.insert_platform_audit") as platform,
        ):
            self._log()
        write.assert_not_called()
        kwargs = platform.call_args.kwargs
        assert kwargs["action"] == "SUPPORT_SESSION_ACTIVITY"
        assert kwargs["actor_id"] == SUBJECT
        assert kwargs["target_tenant_id"] == TENANT_ID
        assert kwargs["details"] == {
            "session_id": SESSION_ID,
            "entity_type": "refund_request",
            "entity_id": "r-1",
            "action": "UPDATE",
        }
        assert kwargs["before_state"] == {"account_number": "***"}

    def test_a_failed_platform_write_never_raises(self, in_session, caplog):
        with (
            patch("shared.platform_audit.insert_platform_audit", side_effect=RuntimeError("down")),
            caplog.at_level(logging.WARNING),
        ):
            self._log()
        assert any("support session audit record" in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------------------
# IM-18: the Postgres limiter
# ---------------------------------------------------------------------------


class TestPostgresLimiter:
    @pytest.fixture
    def postgres(self, monkeypatch):
        monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("RATE_LIMIT_BACKEND", "postgres")
        store = MagicMock()
        redis = MagicMock()
        with patch.object(rate_limit, "_postgres", store), patch.object(rate_limit, "_cache", redis):
            yield store, redis

    def test_a_guessing_limit_is_counted_in_postgres(self, postgres):
        store, redis = postgres
        store.incr_window.return_value = (11, 30)
        with (
            patch("shared.security_events.record"),
            pytest.raises(RateLimitExceededError),
        ):
            rate_limit.hit(rate_limit.LOGIN_IP, "1.1.1.1")
        redis.incr_window.assert_not_called()

    def test_a_flood_limit_is_off_on_postgres(self, postgres):
        store, redis = postgres
        rate_limit.hit(rate_limit.TENANT, TENANT_ID)
        rate_limit.hit(rate_limit.TRACKING_IP, "1.1.1.1")
        store.incr_window.assert_not_called()
        redis.incr_window.assert_not_called()

    def test_failures_peek_and_clear_go_to_postgres(self, postgres):
        store, _ = postgres
        store.window_state.return_value = (0, 0)
        rate_limit.peek(rate_limit.TRACKING_FAILURES, "TRK-1")
        rate_limit.record_failure(rate_limit.TRACKING_FAILURES, "TRK-1")
        rate_limit.clear(rate_limit.TRACKING_FAILURES, "TRK-1")
        assert store.window_state.call_count == store.incr_window.call_count == store.delete.call_count == 1

    def test_an_override_keeps_the_backend_flag(self, postgres, monkeypatch):
        monkeypatch.setenv("RATE_LIMIT_LOGIN_IP", "3/60")
        effective = rate_limit._effective(rate_limit.LOGIN_IP)
        assert effective is not None and effective.limit == 3 and effective.postgres is True

    def test_redis_is_the_default_backend(self, monkeypatch):
        monkeypatch.delenv("RATE_LIMIT_BACKEND", raising=False)
        assert rate_limit._store(rate_limit.TENANT) is rate_limit._cache
        assert rate_limit._store(rate_limit.LOGIN_IP) is rate_limit._cache

    def test_a_database_failure_fails_open(self, monkeypatch, caplog):
        monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
        monkeypatch.setenv("RATE_LIMIT_BACKEND", "postgres")
        monkeypatch.setattr(rate_limit, "_last_unavailable_log", 0.0)
        with (
            patch("shared.db.execute_write_with_tenant_many", side_effect=RuntimeError("db down")),
            caplog.at_level(logging.WARNING),
        ):
            rate_limit.hit(rate_limit.LOGIN_IP, "1.1.1.1")
        assert any("rate_limiter_unavailable" in r.getMessage() for r in caplog.records)

    def test_the_window_sql_resets_an_ended_window(self):
        with patch("shared.db.execute_write_with_tenant_many", return_value=[{"count": 1, "seconds_left": 60}]) as write:
            assert rate_limit._PostgresWindows().incr_window("login_ip:abc", 60) == (1, 60)
        sql, params = write.call_args.args[1], write.call_args.args[2]
        assert "ON CONFLICT (key)" in sql and "w.window_ends_at <= NOW() THEN 1" in sql
        assert params == {"key": "login_ip:abc", "window": 60}

    def test_no_live_window_reads_as_zero(self):
        with patch("shared.db.execute_with_tenant", return_value=[]):
            assert rate_limit._PostgresWindows().window_state("k") == (0, 0)
