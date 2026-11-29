"""Platform admin audit, Phase 3b: maintenance windows, read-only mode and announcements (C-21, C-22, PA-01, PA-16).

Decisions D4 (scheduling a window needs a second admin) and D9 (the emergency switch plus scheduled windows that are
read-only by default).
"""

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError as PydanticValidationError

from shared.auth import _check_maintenance_mode as real_check_maintenance_mode  # before conftest stubs it
from shared.exceptions import (
    BusinessRuleViolationError,
    MaintenanceModeError,
    MaintenanceReadOnlyError,
    ResourceNotFoundError,
    ValidationError,
)
from shared.tenant_context import TenantContext, UserRole

SUBJECT = "00000000-0000-0000-0000-00000000000a"
PLATFORM_USER = "aaaaaaaa-0000-0000-0000-000000000001"
TENANT_ID = "11111111-1111-1111-1111-111111111111"
ADMIN_ID = "22222222-2222-2222-2222-222222222222"
WINDOW_ID = "33333333-3333-3333-3333-333333333333"
ANN_ID = "44444444-4444-4444-4444-444444444444"
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def _platform(role: str = "owner") -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM", user_id=SUBJECT, role=UserRole.PLATFORM_ADMIN, platform_user_id=PLATFORM_USER, platform_role=role
    )


def _tenant_admin() -> TenantContext:
    return TenantContext(tenant_id=TENANT_ID, user_id=ADMIN_ID, role=UserRole.TENANT_ADMIN)


# ---------------------------------------------------------------------------
# shared/maintenance.py — what a request may do now
# ---------------------------------------------------------------------------


def _window(mode="read_only", message="Database upgrade", ends="2026-11-29T14:00:00+00:00"):
    return {"id": WINDOW_ID, "mode": mode, "message": message, "starts_at": "2026-11-29T11:00:00+00:00", "ends_at": ends}


class TestMaintenanceState:
    @pytest.fixture
    def cache(self):
        cache = MagicMock()
        cache.get.return_value = None
        with patch("shared.maintenance._cache", cache):
            yield cache

    def _read(self, **row):
        base = {"switch": False, "current": None, "upcoming": None, "now": NOW}
        return patch("shared.db.execute_with_tenant", return_value=[{**base, **row}])

    def test_nothing_in_force_lets_everything_through(self, cache):
        from shared import maintenance

        with self._read():
            maintenance.check_request("POST")

    def test_a_read_only_window_serves_reads_and_refuses_writes(self, cache):
        from shared import maintenance

        with self._read(current=_window()):
            for method in ("GET", "HEAD", "OPTIONS", "get"):
                maintenance.check_request(method)
            with pytest.raises(MaintenanceReadOnlyError) as err:
                maintenance.check_request("PATCH")
        assert err.value.error_code == "MAINTENANCE_READ_ONLY" and err.value.status_code == 503
        assert err.value.message == "Database upgrade"
        assert err.value.maintenance == {
            "mode": "read_only",
            "message": "Database upgrade",
            "ends_at": "2026-11-29T14:00:00+00:00",
        }

    def test_a_full_window_refuses_reads_too(self, cache):
        from shared import maintenance

        with self._read(current=_window(mode="full")), pytest.raises(MaintenanceModeError) as err:
            maintenance.check_request("GET")
        assert err.value.maintenance["ends_at"] == "2026-11-29T14:00:00+00:00"

    def test_the_switch_is_a_full_stop_with_no_end(self, cache):
        from shared import maintenance

        with self._read(switch="true", current=_window()), pytest.raises(MaintenanceModeError) as err:
            maintenance.check_request("GET")
        assert err.value.maintenance == {"mode": "full", "message": None, "ends_at": None}

    def test_a_failed_lookup_lets_the_request_through(self, cache):
        from shared import maintenance

        with patch("shared.db.execute_with_tenant", side_effect=RuntimeError("db down")):
            maintenance.check_request("POST")
        cache.set.assert_not_called()

    def test_the_cache_never_outlives_the_next_boundary(self, cache):
        from shared import maintenance

        soon = (NOW + timedelta(seconds=2)).isoformat()
        with self._read(upcoming={**_window(), "starts_at": soon}):
            maintenance.current_state()
        assert cache.set.call_args.kwargs["ttl"] == 2
        with self._read():
            maintenance.current_state()
        assert cache.set.call_args.kwargs["ttl"] == maintenance.CACHE_SECONDS

    def test_a_cached_state_is_used(self, cache):
        from shared import maintenance

        cache.get.return_value = json.dumps({"current": _window(mode="full"), "upcoming": None})
        with patch("shared.db.execute_with_tenant") as read, pytest.raises(MaintenanceModeError):
            maintenance.check_request("GET")
        read.assert_not_called()

    def test_the_public_status_has_no_ids(self, cache):
        from shared import maintenance

        with self._read(current=_window(), upcoming=_window(mode="full")):
            status = maintenance.public_status()
        assert status["current"] == {k: _window()[k] for k in ("mode", "message", "starts_at", "ends_at")}
        assert "id" not in status["upcoming"]

    def test_auth_delegates_with_the_method(self):
        with patch("shared.maintenance.check_request") as check:
            real_check_maintenance_mode("DELETE")
        check.assert_called_once_with("DELETE")

    def test_the_error_envelope_carries_the_window(self):
        from shared.responses import error_response

        body = json.loads(error_response(MaintenanceReadOnlyError("Upgrade", "2026-11-29T14:00:00+00:00"))["body"])
        assert body["error_code"] == "MAINTENANCE_READ_ONLY"
        assert body["maintenance"] == {"mode": "read_only", "message": "Upgrade", "ends_at": "2026-11-29T14:00:00+00:00"}
        assert json.loads(error_response(MaintenanceModeError())["body"])["detail"].startswith("ShipX is undergoing")


# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------


class TestModels:
    def test_a_window_is_read_only_by_default_and_needs_a_timezone(self):
        from services.tenant_management.models import ScheduleMaintenanceWindowRequest

        body = ScheduleMaintenanceWindowRequest(
            starts_at="2026-12-01T01:00:00Z", ends_at="2026-12-01T03:00:00Z", message=" Upgrade "
        )
        assert (body.mode, body.notice_hours, body.message) == ("read_only", 24, "Upgrade")
        for bad in (
            {"starts_at": "2026-12-01T01:00:00", "ends_at": "2026-12-01T03:00:00Z", "message": "x"},
            {"starts_at": "2026-12-01T01:00:00Z", "ends_at": "2026-12-01T03:00:00Z", "message": "  "},
            {"starts_at": "2026-12-01T01:00:00Z", "ends_at": "2026-12-01T03:00:00Z", "message": "x", "mode": "partial"},
            {"starts_at": "2026-12-01T01:00:00Z", "ends_at": "2026-12-01T03:00:00Z", "message": "x", "notice_hours": 200},
        ):
            with pytest.raises(PydanticValidationError):
                ScheduleMaintenanceWindowRequest(**bad)

    def test_an_announcement_names_its_audience(self):
        from services.tenant_management.models import CreatePlatformAnnouncementRequest

        assert CreatePlatformAnnouncementRequest(title="Hi", body="Hello").audience == "all"
        assert CreatePlatformAnnouncementRequest(title="Hi", body="x", audience="plans", plans=["business"]).plans == ["business"]
        for bad in (
            {"title": "Hi", "body": "x", "audience": "plans"},
            {"title": "Hi", "body": "x", "audience": "tenants"},
            {"title": "Hi", "body": "x", "audience": "plans", "plans": ["gold"]},
            {"title": "", "body": "x"},
            {"title": "Hi", "body": "x", "extra": 1},
        ):
            with pytest.raises(PydanticValidationError):
                CreatePlatformAnnouncementRequest(**bad)


# ---------------------------------------------------------------------------
# Maintenance windows
# ---------------------------------------------------------------------------


def _row(**overrides):
    return {
        "id": WINDOW_ID,
        "starts_at": NOW + timedelta(hours=2),
        "ends_at": NOW + timedelta(hours=4),
        "mode": "read_only",
        "message": "Database upgrade",
        "status": "scheduled",
        "notice_hours": 24,
        "notice_sent_at": None,
        "created_at": NOW,
        "ended_early_at": None,
        "cancelled_at": None,
        "created_by_name": "Ada",
        "ended_by_name": None,
        **overrides,
    }


class TestWindows:
    def test_times_are_checked(self):
        from services.tenant_management.maintenance_windows import _check_times

        _check_times(NOW - timedelta(minutes=4), NOW + timedelta(hours=1), NOW)  # "now" allows a few minutes' slack
        for starts, ends in (
            (NOW - timedelta(hours=1), NOW + timedelta(hours=1)),
            (NOW + timedelta(hours=2), NOW + timedelta(hours=1)),
            (NOW, NOW + timedelta(hours=73)),
        ):
            with pytest.raises(ValidationError):
                _check_times(starts, ends, NOW)

    def test_scheduling_goes_to_two_person_approval(self):
        from services.tenant_management import approvals, maintenance_windows

        starts, ends = datetime.now(UTC) + timedelta(days=1), datetime.now(UTC) + timedelta(days=1, hours=2)
        with (
            patch.object(maintenance_windows, "execute_with_tenant", return_value=[]),
            patch.object(
                maintenance_windows.approvals, "request_protected_action", return_value={"outcome": "pending_approval"}
            ) as req,
        ):
            maintenance_windows.request_window(
                _platform(), starts_at=starts, ends_at=ends, mode="full", message="Upgrade", notice_hours=12, confirm=None
            )
        protected = req.call_args.args[1]
        assert protected.action == approvals.ApprovalAction.MAINTENANCE_WINDOW
        assert protected.confirm_text == "maintenance"
        assert protected.payload["mode"] == "full" and protected.payload["requested_by"] == PLATFORM_USER
        assert protected.summary.startswith("Full maintenance")
        assert approvals.ApprovalAction.MAINTENANCE_WINDOW in approvals._EXECUTORS

    def test_an_overlap_is_refused_before_asking(self):
        from services.tenant_management import maintenance_windows

        starts = datetime.now(UTC) + timedelta(days=1)
        with (
            patch.object(maintenance_windows, "execute_with_tenant", return_value=[{"id": "other"}]),
            pytest.raises(BusinessRuleViolationError) as err,
        ):
            maintenance_windows.request_window(
                _platform(),
                starts_at=starts,
                ends_at=starts + timedelta(hours=1),
                mode="read_only",
                message="x",
                notice_hours=0,
                confirm=None,
            )
        assert err.value.rule_id == "MAINTENANCE_WINDOW_OVERLAP"

    def test_the_executor_inserts_and_evicts(self):
        from services.tenant_management import maintenance_windows

        starts = datetime.now(UTC) + timedelta(hours=1)
        payload = {
            "starts_at": starts.isoformat(),
            "ends_at": (starts + timedelta(hours=1)).isoformat(),
            "mode": "read_only",
            "message": "Upgrade",
            "notice_hours": 24,
            "requested_by": PLATFORM_USER,
        }
        with (
            patch.object(maintenance_windows, "execute_write_with_tenant", return_value={"id": WINDOW_ID}) as write,
            patch.object(
                maintenance_windows,
                "execute_with_tenant",
                return_value=[_row(starts_at=starts, ends_at=starts + timedelta(hours=1))],
            ),
            patch("shared.auth.evict_maintenance_cache") as evict,
            patch.object(maintenance_windows, "insert_platform_audit") as audit,
        ):
            view = maintenance_windows.execute_window(payload, SUBJECT, None)
        assert write.call_args.args[2]["created_by"] == PLATFORM_USER
        evict.assert_called_once()
        assert view["state"] == "upcoming"
        assert audit.call_args.kwargs["action"] == "MAINTENANCE_WINDOW_SCHEDULED"

    def test_the_executor_refuses_a_window_already_over_or_overlapping(self):
        import psycopg2

        from services.tenant_management import maintenance_windows

        past = {"starts_at": (NOW - timedelta(days=2)).isoformat(), "ends_at": (NOW - timedelta(days=1)).isoformat()}
        with pytest.raises(BusinessRuleViolationError) as err:
            maintenance_windows.execute_window(past, SUBJECT, None)
        assert err.value.rule_id == "MAINTENANCE_WINDOW_OVER"
        future = datetime.now(UTC) + timedelta(hours=1)
        payload = {**past, "starts_at": future.isoformat(), "ends_at": (future + timedelta(hours=1)).isoformat()}
        payload.update({"mode": "full", "message": "x", "notice_hours": 0})

        class Exclusion(psycopg2.errors.ExclusionViolation):
            pass

        with (
            patch.object(maintenance_windows, "execute_write_with_tenant", side_effect=Exclusion()),
            pytest.raises(BusinessRuleViolationError) as err,
        ):
            maintenance_windows.execute_window(payload, SUBJECT, None)
        assert err.value.rule_id == "MAINTENANCE_WINDOW_OVERLAP"

    def test_cancel_withdraws_the_notice(self):
        from services.tenant_management import maintenance_windows

        with (
            patch.object(maintenance_windows, "execute_write_with_tenant", return_value={"id": WINDOW_ID}) as write,
            patch.object(maintenance_windows, "execute_with_tenant", return_value=[_row(status="cancelled")]),
            patch("shared.auth.evict_maintenance_cache"),
            patch.object(maintenance_windows, "insert_platform_audit"),
        ):
            view = maintenance_windows.cancel_window(_platform(), WINDOW_ID)
        cancel_sql, withdraw_sql = (c.args[1] for c in write.call_args_list)
        assert "starts_at > NOW()" in cancel_sql and "RETURNING" in cancel_sql
        assert "withdrawn" in withdraw_sql
        assert view["state"] == "cancelled"

    def test_cancel_and_end_refuse_the_wrong_state_and_unknown_ids(self):
        from services.tenant_management import maintenance_windows

        with (
            patch.object(maintenance_windows, "execute_write_with_tenant", return_value=None),
            patch.object(maintenance_windows, "execute_with_tenant", return_value=[_row()]),
        ):
            with pytest.raises(BusinessRuleViolationError) as err:
                maintenance_windows.end_window(_platform(), WINDOW_ID)
            assert err.value.rule_id == "MAINTENANCE_WINDOW_NOT_IN_PROGRESS"
        with (
            patch.object(maintenance_windows, "execute_write_with_tenant", return_value=None),
            patch.object(maintenance_windows, "execute_with_tenant", return_value=[]),
            pytest.raises(ResourceNotFoundError),
        ):
            maintenance_windows.cancel_window(_platform(), WINDOW_ID)

    def test_ending_early_expires_the_notice(self):
        from services.tenant_management import maintenance_windows

        with (
            patch.object(maintenance_windows, "execute_write_with_tenant", return_value={"id": WINDOW_ID}) as write,
            patch.object(maintenance_windows, "execute_with_tenant", return_value=[_row(ends_at=NOW, ended_early_at=NOW)]),
            patch("shared.auth.evict_maintenance_cache") as evict,
            patch.object(maintenance_windows, "insert_platform_audit") as audit,
        ):
            maintenance_windows.end_window(_platform(), WINDOW_ID)
        assert "ends_at = NOW()" in write.call_args_list[0].args[1]
        assert "expires_at" in write.call_args_list[1].args[1]
        evict.assert_called_once()
        assert audit.call_args.kwargs["action"] == "MAINTENANCE_WINDOW_ENDED"

    def test_the_notice_is_an_announcement_to_everyone(self):
        from services.tenant_management import maintenance_windows

        window = _row(mode="full")
        with (
            patch.object(maintenance_windows, "execute_with_tenant", side_effect=[[{"id": WINDOW_ID}], [window]]),
            patch.object(
                maintenance_windows, "execute_write_with_tenant", side_effect=[{"id": WINDOW_ID}, {"id": ANN_ID}]
            ) as write,
        ):
            assert maintenance_windows.send_due_notices(NOW) == {"notices_sent": 1, "notices_failed": 0}
        claim, insert = write.call_args_list
        assert "notice_sent_at IS NULL" in claim.args[1]
        params = insert.args[2]
        assert params["severity"] == "critical" and params["expires_at"] == window["ends_at"]
        assert "unavailable" in params["body"] and "Database upgrade" in params["body"]

    def test_a_notice_already_claimed_is_skipped(self):
        from services.tenant_management import maintenance_windows

        with (
            patch.object(maintenance_windows, "execute_with_tenant", return_value=[{"id": WINDOW_ID}]),
            patch.object(maintenance_windows, "execute_write_with_tenant", return_value=None) as write,
        ):
            assert maintenance_windows.send_due_notices(NOW) == {"notices_sent": 0, "notices_failed": 0}
        assert write.call_count == 1

    def test_states(self):
        from services.tenant_management.maintenance_windows import _state

        assert _state(_row(), NOW) == "upcoming"
        assert _state(_row(starts_at=NOW - timedelta(hours=1)), NOW) == "in_progress"
        assert _state(_row(ends_at=NOW), NOW) == "finished"
        assert _state(_row(status="cancelled"), NOW) == "cancelled"


# ---------------------------------------------------------------------------
# Announcements
# ---------------------------------------------------------------------------


def _ann(**overrides):
    return {
        "id": ANN_ID,
        "title": "New billing page",
        "body": "Have a look.",
        "severity": "info",
        "audience": "all",
        "plans": [],
        "tenant_ids": [],
        "send_email": True,
        "starts_at": NOW - timedelta(hours=1),
        "expires_at": None,
        "status": "published",
        "maintenance_window_id": None,
        "emailed_at": None,
        "emailed_count": None,
        "created_at": NOW,
        "withdrawn_at": None,
        "created_by_name": "Ada",
        "tenants_targeted": 3,
        "admins_targeted": 4,
        "reads": 2,
        "tenants_read": 1,
        **overrides,
    }


class TestAnnouncements:
    def _body(self, **overrides):
        from services.tenant_management.models import CreatePlatformAnnouncementRequest

        return CreatePlatformAnnouncementRequest(**{"title": "New billing page", "body": "Have a look.", **overrides})

    def test_create_stores_only_the_chosen_audience(self):
        from services.tenant_management import announcements

        with (
            patch.object(announcements, "execute_write_with_tenant", return_value={"id": ANN_ID}) as write,
            patch.object(announcements, "execute_with_tenant", return_value=[_ann()]),
            patch.object(announcements, "insert_platform_audit") as audit,
        ):
            created = announcements.create_announcement(_platform(), self._body(plans=["business"]))
        params = write.call_args.args[2]
        assert params["plans"] == [] and params["tenant_ids"] == []  # audience "all" ignores stray plans
        assert params["created_by"] == PLATFORM_USER
        assert created["state"] == "live"
        assert audit.call_args.kwargs["action"] == "ANNOUNCEMENT_PUBLISHED"

    def test_named_tenants_must_exist(self):
        from services.tenant_management import announcements

        other = "55555555-5555-5555-5555-555555555555"
        with (
            patch.object(announcements, "execute_with_tenant", return_value=[{"id": TENANT_ID}]),
            pytest.raises(ValidationError) as err,
        ):
            announcements.create_announcement(_platform(), self._body(audience="tenants", tenant_ids=[TENANT_ID, other]))
        assert other in err.value.field_errors["tenant_ids"]

    def test_an_expiry_in_the_past_is_refused(self):
        from services.tenant_management import announcements

        with pytest.raises(ValidationError):
            announcements.create_announcement(_platform(), self._body(expires_at=datetime.now(UTC) - timedelta(minutes=1)))

    def test_withdraw(self):
        from services.tenant_management import announcements

        with (
            patch.object(announcements, "execute_write_with_tenant", return_value=None),
            patch.object(announcements, "execute_with_tenant", return_value=[_ann(status="withdrawn")]),
            pytest.raises(BusinessRuleViolationError) as err,
        ):
            announcements.withdraw_announcement(_platform(), ANN_ID)
        assert err.value.rule_id == "ANNOUNCEMENT_NOT_PUBLISHED"

    def test_states(self):
        from services.tenant_management.announcements import _state

        assert _state(_ann(), NOW) == "live"
        assert _state(_ann(starts_at=NOW + timedelta(hours=1)), NOW) == "scheduled"
        assert _state(_ann(expires_at=NOW), NOW) == "expired"
        assert _state(_ann(status="withdrawn"), NOW) == "withdrawn"

    def test_a_tenant_sees_its_notices_with_read_flags_and_no_targeting(self):
        from services.tenant_management import announcements

        visible = [{"id": ANN_ID, "title": "Hi", "body": "x", "severity": "info", "starts_at": NOW, "expires_at": None}]
        with patch.object(announcements, "execute_with_tenant", side_effect=[visible, [{"announcement_id": ANN_ID}]]) as read:
            notices = announcements.notices_for_tenant(_tenant_admin())
        platform_read, own_read = read.call_args_list
        assert platform_read.args[0] == "PLATFORM" and platform_read.args[2] == {"tenant_id": TENANT_ID}
        assert "t.id = %(tenant_id)s" in platform_read.args[1]
        assert own_read.args[0] == TENANT_ID and own_read.args[2]["user_id"] == ADMIN_ID
        assert notices == [{**visible[0], "read": True}]
        assert "tenant_ids" not in notices[0] and "plans" not in notices[0]

    def test_marking_read_needs_a_notice_aimed_at_this_tenant(self):
        from services.tenant_management import announcements

        with patch.object(announcements, "execute_with_tenant", return_value=[]), pytest.raises(ResourceNotFoundError):
            announcements.mark_read(_tenant_admin(), ANN_ID)
        with (
            patch.object(announcements, "execute_with_tenant", return_value=[{"id": ANN_ID}]),
            patch.object(announcements, "execute_write_with_tenant") as write,
        ):
            assert announcements.mark_read(_tenant_admin(), ANN_ID) == {"id": ANN_ID, "read": True}
        assert write.call_args.args[0] == TENANT_ID and "ON CONFLICT" in write.call_args.args[1]

    def test_emails_go_once_to_each_targeted_admin(self):
        from services.tenant_management import announcements

        admins = {"t1": [{"email": "a@x.test"}, {"email": "b@x.test"}], "t2": [{"email": "c@x.test"}]}
        with (
            patch.object(announcements, "execute_with_tenant", side_effect=[[{"id": ANN_ID}], [{"id": "t1"}, {"id": "t2"}]]),
            patch.object(
                announcements,
                "execute_write_with_tenant",
                side_effect=[{"id": ANN_ID, "title": "Hi", "body": "Hello"}, {"id": ANN_ID}],
            ) as write,
            patch.object(announcements, "active_tenant_admins", side_effect=lambda t, scope: admins[t]),
            patch.object(announcements, "send_platform_email", side_effect=[True, False, True]) as send,
            patch.object(announcements, "app_base_url", return_value="https://app.shipx.test"),
        ):
            result = announcements.send_due_emails()
        assert result == {"announcements_emailed": 1, "announcement_emails": 2, "announcement_email_failures": 0}
        assert send.call_count == 3 and send.call_args.args[1] == "ShipX: Hi"
        assert "https://app.shipx.test/admin" in send.call_args.args[2]
        assert "emailed_at IS NULL" in write.call_args_list[0].args[1]
        assert write.call_args_list[1].args[2]["count"] == 2

    def test_an_announcement_another_run_took_is_skipped(self):
        from services.tenant_management import announcements

        with (
            patch.object(announcements, "execute_with_tenant", return_value=[{"id": ANN_ID}]),
            patch.object(announcements, "execute_write_with_tenant", return_value=None),
            patch.object(announcements, "send_platform_email") as send,
        ):
            assert announcements.send_due_emails()["announcements_emailed"] == 0
        send.assert_not_called()


# ---------------------------------------------------------------------------
# The 15-minute sweep
# ---------------------------------------------------------------------------


class TestSweep:
    def test_runs_notices_and_emails_and_survives_a_failure(self):
        from services.scheduled import platform_approvals as job

        with (
            patch("services.tenant_management.approvals.run_due", return_value={"executed": 0, "failed": 0, "expired": 0}),
            patch("services.tenant_management.suspensions.apply_due", return_value={"applied": 0, "cancelled": 0, "failed": 0}),
            patch("services.tenant_management.maintenance_windows.send_due_notices", side_effect=RuntimeError("x")),
            patch(
                "services.tenant_management.announcements.send_due_emails",
                return_value={"announcements_emailed": 1, "announcement_emails": 3, "announcement_email_failures": 0},
            ),
            patch("shared.job_runs._start", return_value=None),
            patch.object(job, "record_failure") as failure,
        ):
            result = job.lambda_handler({}, None)
        assert result["notices_failed"] == 1 and result["announcement_emails"] == 3
        failure.assert_called_once()


# ---------------------------------------------------------------------------
# Routes and permissions
# ---------------------------------------------------------------------------


def _event(method: str, path: str, body: dict | None = None) -> dict:
    return {
        "requestContext": {"requestId": "r", "http": {"method": method, "path": path}, "identity": {"sourceIp": "1.1.1.1"}},
        "headers": {},
        "body": json.dumps(body) if body is not None else None,
        "queryStringParameters": {},
        "pathParameters": {},
    }


def _call(event: dict, ctx: TenantContext | None = None) -> dict:
    from services.tenant_management import handler

    with patch("services.tenant_management.handler.get_tenant_context", return_value=ctx or _platform()):
        return handler.lambda_handler(event, None)


WINDOW_BODY = {"starts_at": "2026-12-01T01:00:00Z", "ends_at": "2026-12-01T03:00:00Z", "message": "Upgrade"}


class TestRoutes:
    @pytest.mark.parametrize(
        ("method", "path", "permission"),
        [
            ("GET", "/v1/platform/maintenance-windows", "read"),
            ("POST", "/v1/platform/maintenance-windows", "settings"),
            ("POST", f"/v1/platform/maintenance-windows/{WINDOW_ID}/end", "settings"),
            ("GET", "/v1/platform/announcements", "read"),
            ("POST", "/v1/platform/announcements", "settings"),
            ("POST", f"/v1/platform/announcements/{ANN_ID}/withdraw", "settings"),
        ],
    )
    def test_each_route_names_its_permission(self, method, path, permission):
        from services.tenant_management.handler import _required_platform_permission

        assert _required_platform_permission(method, path.strip("/").split("/")) == permission

    def test_scheduling_validates_then_steps_up(self):
        with (
            patch("services.tenant_management.handler.step_up.require_step_up") as step_up,
            patch(
                "services.tenant_management.handler.maintenance_windows.request_window",
                return_value={"outcome": "pending_approval"},
            ) as req,
        ):
            assert _call(_event("POST", "/v1/platform/maintenance-windows", {"message": "x"}))["statusCode"] == 422
            step_up.assert_not_called()
            resp = _call(_event("POST", "/v1/platform/maintenance-windows", WINDOW_BODY))
        assert resp["statusCode"] == 202
        step_up.assert_called_once()
        assert req.call_args.kwargs["mode"] == "read_only"

    def test_support_cannot_schedule_or_announce(self):
        for path, body in (
            ("/v1/platform/maintenance-windows", WINDOW_BODY),
            ("/v1/platform/announcements", {"title": "a", "body": "b"}),
        ):
            assert _call(_event("POST", path, body), _platform("support"))["statusCode"] == 403

    def test_announcement_create_and_withdraw(self):
        with patch("services.tenant_management.handler.announcements.create_announcement", return_value={"id": ANN_ID}) as create:
            resp = _call(_event("POST", "/v1/platform/announcements", {"title": "Hi", "body": "Hello", "send_email": True}))
        assert resp["statusCode"] == 201 and create.call_args.args[1].send_email is True
        with patch("services.tenant_management.handler.announcements.withdraw_announcement", return_value={}) as withdraw:
            assert _call(_event("POST", f"/v1/platform/announcements/{ANN_ID}/withdraw"))["statusCode"] == 200
        assert withdraw.call_args.args[1] == ANN_ID

    def test_bad_ids_are_not_found(self):
        assert _call(_event("POST", "/v1/platform/maintenance-windows/nope/end"))["statusCode"] == 404

    def test_tenant_admins_read_their_notices_and_customers_cannot(self):
        with patch("services.tenant_management.handler.announcements.notices_for_tenant", return_value=[]) as notices:
            assert _call(_event("GET", "/v1/tenant/platform-notices"), _tenant_admin())["statusCode"] == 200
        notices.assert_called_once()
        customer = TenantContext(tenant_id=TENANT_ID, user_id=ADMIN_ID, role=UserRole.CUSTOMER)
        assert _call(_event("GET", "/v1/tenant/platform-notices"), customer)["statusCode"] == 403
        with patch("services.tenant_management.handler.announcements.mark_read", return_value={"read": True}) as read:
            assert _call(_event("POST", f"/v1/tenant/platform-notices/{ANN_ID}/read"), _tenant_admin())["statusCode"] == 200
        assert read.call_args.args[1] == ANN_ID

    def test_the_public_status_needs_no_token(self):
        from services.tenant_management import handler

        with (
            patch("shared.maintenance.public_status", return_value={"current": None, "upcoming": None}),
            patch.object(handler.rate_limit, "hit_for_client") as hit,
            patch("services.tenant_management.handler.get_tenant_context", side_effect=AssertionError("no auth")),
        ):
            resp = handler.lambda_handler(_event("GET", "/v1/status/maintenance"), None)
        assert resp["statusCode"] == 200 and json.loads(resp["body"])["data"] == {"current": None, "upcoming": None}
        assert hit.call_args.args[0].name == "status_ip"

    def test_the_status_route_is_public_everywhere(self):
        from shared.http_routing import PUBLIC_ROUTES, resolve_service

        assert "GET /v1/status/maintenance" in PUBLIC_ROUTES
        assert resolve_service("/v1/status/maintenance") == "tenant_management"
