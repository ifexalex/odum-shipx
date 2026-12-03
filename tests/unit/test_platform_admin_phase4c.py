"""Platform admin audit, Phase 4c: the overrides register and feature flags (C-15, C-16, PA-19).

Overrides carry a reason and an expiry, and lapse by themselves. Feature flags can be set globally, per plan and per
tenant; the most specific wins.
"""

import json
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import psycopg2.errors
import pytest
from pydantic import ValidationError as PydanticValidationError

from shared.exceptions import BusinessRuleViolationError, DuplicateResourceError, ResourceNotFoundError, ValidationError
from shared.tenant_context import TenantContext, UserRole

SUBJECT = "00000000-0000-0000-0000-00000000000a"
PLATFORM_USER = "aaaaaaaa-0000-0000-0000-000000000001"
TENANT_ID = "11111111-1111-1111-1111-111111111111"
OVERRIDE_ID = "55555555-5555-5555-5555-555555555555"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _platform(role: str = "owner") -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM", user_id=SUBJECT, role=UserRole.PLATFORM_ADMIN, platform_user_id=PLATFORM_USER, platform_role=role
    )


# ---------------------------------------------------------------------------
# Evaluating flags
# ---------------------------------------------------------------------------


class TestFlagEvaluation:
    @pytest.mark.parametrize(
        ("default", "plan", "tenant", "expected"),
        [
            (False, None, None, (False, "default")),
            (True, None, None, (True, "default")),
            (False, True, None, (True, "plan")),
            (True, False, None, (False, "plan")),
            (False, True, False, (False, "tenant")),
            (False, None, True, (True, "tenant")),
        ],
    )
    def test_the_most_specific_wins(self, default, plan, tenant, expected):
        from shared.feature_flags import resolve

        assert resolve(default, plan, tenant) == expected

    def test_one_read_per_tenant_cached_and_evicted(self):
        from shared import feature_flags

        feature_flags.evict()
        rows = [
            {"key": "bulk_release", "default_enabled": False, "plan_value": True, "tenant_value": None},
            {"key": "new_billing", "default_enabled": True, "plan_value": None, "tenant_value": False},
        ]
        with patch("shared.db.execute_with_tenant", return_value=rows) as read:
            assert feature_flags.is_enabled("bulk_release", TENANT_ID) is True
            assert feature_flags.is_enabled("new_billing", TENANT_ID) is False
            assert feature_flags.is_enabled("unknown_flag", TENANT_ID) is False
            assert feature_flags.enabled_keys(TENANT_ID) == ["bulk_release"]
            assert read.call_count == 1
            feature_flags.evict(TENANT_ID)
            feature_flags.is_enabled("bulk_release", TENANT_ID)
            assert read.call_count == 2
        assert read.call_args.args[2] == (TENANT_ID,)
        feature_flags.evict()

    def test_a_failed_read_turns_every_flag_off(self):
        from shared import feature_flags

        feature_flags.evict()
        with patch("shared.db.execute_with_tenant", side_effect=RuntimeError("db down")):
            assert feature_flags.evaluate(TENANT_ID) == {}
            assert feature_flags.is_enabled("bulk_release", TENANT_ID) is False


# ---------------------------------------------------------------------------
# Limits read the register
# ---------------------------------------------------------------------------


class TestTierLimitsReadTheRegister:
    def test_overrides_in_force_replace_the_plan_limit(self):
        from shared import tier_limits

        def query(sql, params):
            if "tenant_limit_override" in sql:
                assert "expires_at > NOW()" in sql and "status = 'active'" in sql
                return [
                    {"tenant_id": TENANT_ID, "dimension": "users", "value": Decimal("20")},
                    {"tenant_id": TENANT_ID, "dimension": "storage_gb", "value": Decimal("7.5")},
                ]
            if "tenant_subscription" in sql:
                return [{"tenant_id": TENANT_ID, "tier": "starter", "limits": {"users": 10}}]
            return []

        with patch.object(tier_limits, "_query", side_effect=query):
            limits = tier_limits.get_effective_limits("starter", TENANT_ID)
        assert limits == {**tier_limits.TIER_LIMITS["starter"], "users": 20, "storage_gb": 7.5}
        assert isinstance(limits["users"], int)


# ---------------------------------------------------------------------------
# The overrides register
# ---------------------------------------------------------------------------


def _row(**overrides):
    return {
        "id": OVERRIDE_ID,
        "tenant_id": TENANT_ID,
        "dimension": "users",
        "value": Decimal("20"),
        "reason": "Peak season",
        "expires_at": NOW + timedelta(days=30),
        "status": "active",
        "created_at": NOW,
        "ended_at": None,
        "end_reason": None,
        "created_by_name": "Ada",
        "ended_by_name": None,
        "company_name": "Acme",
        "slug": "acme",
        **overrides,
    }


class TestOverrides:
    def _body(self, **overrides):
        from services.tenant_management.models import AddLimitOverrideRequest

        values = {"dimension": "users", "value": 20, "reason": "Peak season", "expires_at": NOW + timedelta(days=30)}
        return AddLimitOverrideRequest(**{**values, **overrides})

    def test_adding_replaces_the_one_in_force_in_one_transaction_and_audits_both(self):
        from services.tenant_management import limit_overrides, tenants

        writes: list[tuple[str, dict]] = []

        def write(scope, sql, params):
            writes.append((sql, params))
            if "SET status = 'replaced'" in sql:
                return {"value": Decimal("15"), "expires_at": NOW + timedelta(days=3), "reason": "Old"}
            return {"id": OVERRIDE_ID}

        with (
            patch.object(tenants, "get_tenant", return_value={"id": TENANT_ID, "status": "active"}),
            patch.object(limit_overrides, "tenant_transaction", return_value=nullcontext()) as tx,
            patch.object(limit_overrides, "execute_write_with_tenant", side_effect=write),
            patch.object(limit_overrides, "insert_platform_audit") as audit,
            patch.object(limit_overrides, "list_for_tenant", return_value={"overrides": []}),
        ):
            limit_overrides.add(_platform(), TENANT_ID, self._body(), now=NOW)
        tx.assert_called_once_with("PLATFORM")
        assert "SET status = 'replaced'" in writes[0][0] and "INSERT INTO tenant_limit_override" in writes[1][0]
        assert writes[1][1]["by"] == PLATFORM_USER and writes[1][1]["reason"] == "Peak season"
        kwargs = audit.call_args.kwargs
        assert kwargs["action"] == "QUOTA_OVERRIDE_SET"
        assert kwargs["before_state"]["override"]["value"] == 15
        assert kwargs["after_state"]["override"]["value"] == 20

    @pytest.mark.parametrize("ends", [NOW + timedelta(minutes=30), NOW + timedelta(days=366)])
    def test_the_expiry_is_bounded(self, ends):
        from services.tenant_management import limit_overrides, tenants

        with (
            patch.object(tenants, "get_tenant", return_value={"id": TENANT_ID, "status": "active"}),
            pytest.raises(ValidationError),
        ):
            limit_overrides.add(_platform(), TENANT_ID, self._body(expires_at=ends), now=NOW)

    def test_not_for_an_offboarded_tenant(self):
        from services.tenant_management import limit_overrides, tenants

        with (
            patch.object(tenants, "get_tenant", return_value={"id": TENANT_ID, "status": "offboarded"}),
            pytest.raises(BusinessRuleViolationError),
        ):
            limit_overrides.add(_platform(), TENANT_ID, self._body(), now=NOW)

    def test_removing_needs_one_in_force(self):
        from services.tenant_management import limit_overrides

        with (
            patch.object(limit_overrides, "execute_write_with_tenant", return_value=None),
            pytest.raises(ResourceNotFoundError),
        ):
            limit_overrides.remove(_platform(), TENANT_ID, OVERRIDE_ID, "Season over")

    def test_removing_audits_what_ended(self):
        from services.tenant_management import limit_overrides

        with (
            patch.object(
                limit_overrides,
                "execute_write_with_tenant",
                return_value={"dimension": "storage_gb", "value": Decimal("50"), "expires_at": NOW},
            ) as write,
            patch.object(limit_overrides, "insert_platform_audit") as audit,
            patch.object(limit_overrides, "list_for_tenant", return_value={}),
        ):
            limit_overrides.remove(_platform(), TENANT_ID, OVERRIDE_ID, "Season over")
        assert write.call_args.args[2]["reason"] == "Season over"
        assert audit.call_args.kwargs["action"] == "QUOTA_OVERRIDE_CLEARED"
        assert audit.call_args.kwargs["before_state"]["override"]["value"] == 50.0

    def test_lapses_are_recorded_and_each_audited_by_shipx(self):
        from services.tenant_management import limit_overrides

        rows = [
            {"id": "o1", "tenant_id": TENANT_ID, "dimension": "users", "value": Decimal("20"), "expires_at": NOW, "reason": "a"},
            {
                "id": "o2",
                "tenant_id": TENANT_ID,
                "dimension": "storage_gb",
                "value": Decimal("9"),
                "expires_at": NOW,
                "reason": "b",
            },
        ]
        with (
            patch.object(limit_overrides, "execute_write_with_tenant_many", return_value=rows) as write,
            patch.object(limit_overrides, "insert_platform_audit") as audit,
        ):
            assert limit_overrides.lapse_due(NOW) == {"overrides_lapsed": 2}
        assert "SET status = 'lapsed'" in write.call_args.args[1] and "expires_at <= %(now)s" in write.call_args.args[1]
        assert [c.kwargs["action"] for c in audit.call_args_list] == ["QUOTA_OVERRIDE_LAPSED"] * 2
        assert all(c.kwargs["actor_id"] is None for c in audit.call_args_list)

    def test_an_expired_row_not_yet_swept_shows_as_lapsed(self):
        from services.tenant_management.limit_overrides import _public

        assert _public(_row(), NOW)["status"] == "active"
        assert _public(_row(expires_at=NOW - timedelta(minutes=1)), NOW)["status"] == "lapsed"
        assert _public(_row(dimension="storage_gb", value=Decimal("7.5")), NOW)["value"] == 7.5

    def test_the_register_counts_those_ending_soon(self):
        from services.tenant_management import limit_overrides

        rows = [
            _row(expires_at=datetime.now(UTC) + timedelta(days=3)),
            _row(id="o2", expires_at=datetime.now(UTC) + timedelta(days=60)),
        ]
        with patch.object(limit_overrides, "execute_with_tenant", return_value=rows) as read:
            register = limit_overrides.register()
            assert register["expiring_soon"] == 1 and len(register["overrides"]) == 2
            limit_overrides.register(expiring_days=7)
        assert "o.expires_at <= %(until)s" in read.call_args.args[1]

    def test_the_15_minute_job_records_lapses(self):
        from services.scheduled import platform_approvals
        from services.tenant_management import announcements, approvals, limit_overrides, maintenance_windows, suspensions

        with (
            patch.object(approvals, "run_due", return_value={"executed": 0, "failed": 0, "expired": 0}),
            patch.object(suspensions, "apply_due", return_value={"applied": 0, "cancelled": 0, "failed": 0}),
            patch.object(maintenance_windows, "send_due_notices", return_value={"notices_sent": 0, "notices_failed": 0}),
            patch.object(
                announcements,
                "send_due_emails",
                return_value={"announcements_emailed": 0, "announcement_emails": 0, "announcement_email_failures": 0},
            ),
            patch.object(limit_overrides, "lapse_due", return_value={"overrides_lapsed": 3}),
        ):
            result = platform_approvals.lambda_handler({}, SimpleNamespace(aws_request_id="r"))
        assert result["overrides_lapsed"] == 3


# ---------------------------------------------------------------------------
# Managing flags
# ---------------------------------------------------------------------------


def _flag(**overrides):
    return {
        "key": "bulk_release",
        "description": "Release many notes at once.",
        "default_enabled": False,
        "plan_values": {"enterprise": True},
        "created_at": NOW,
        "updated_at": NOW,
        "created_by_name": "Ada",
        "updated_by_name": "Ada",
        "tenants_on": 2,
        "tenants_off": 0,
        **overrides,
    }


class TestFlagAdmin:
    def test_a_duplicate_key_is_refused(self):
        from services.tenant_management import flags
        from services.tenant_management.models import CreateFeatureFlagRequest

        body = CreateFeatureFlagRequest(key="bulk_release", description="d")
        with (
            patch.object(flags, "execute_write_with_tenant", side_effect=psycopg2.errors.UniqueViolation()),
            pytest.raises(DuplicateResourceError),
        ):
            flags.create_flag(_platform(), body)

    def test_creating_audits_the_new_state(self):
        from services.tenant_management import flags
        from services.tenant_management.models import CreateFeatureFlagRequest

        body = CreateFeatureFlagRequest(key="bulk_release", description="d", plan_values={"enterprise": True})
        with (
            patch.object(flags, "execute_write_with_tenant", return_value={"key": "bulk_release"}) as write,
            patch.object(flags, "execute_with_tenant", return_value=[_flag()]),
            patch.object(flags, "insert_platform_audit") as audit,
        ):
            flags.create_flag(_platform(), body)
        assert json.loads(write.call_args.args[2]["plan_values"]) == {"enterprise": True}
        assert audit.call_args.kwargs["action"] == "FEATURE_FLAG_CREATED"
        assert audit.call_args.kwargs["after_state"]["plan_values"] == {"enterprise": True}

    def test_updating_changes_only_what_was_sent_and_evicts(self):
        from services.tenant_management import flags
        from services.tenant_management.models import UpdateFeatureFlagRequest

        with (
            patch.object(flags, "execute_with_tenant", side_effect=[[_flag()], [_flag(default_enabled=True)]]),
            patch.object(flags, "execute_write_with_tenant", return_value={"key": "bulk_release"}) as write,
            patch.object(flags, "insert_platform_audit") as audit,
            patch.object(flags.feature_flags, "evict") as evict,
        ):
            flags.update_flag(_platform(), "bulk_release", UpdateFeatureFlagRequest(default_enabled=True))
        params = write.call_args.args[2]
        assert params["default_enabled"] is True and params["plan_values"] is None and params["description"] is None
        evict.assert_called_once_with()
        assert audit.call_args.kwargs["before_state"]["default_enabled"] is False
        assert audit.call_args.kwargs["after_state"]["default_enabled"] is True

    def test_a_tenant_value_is_upserted_and_audited_with_what_it_was(self):
        from services.tenant_management import flags, tenants

        with (
            patch.object(tenants, "get_tenant", return_value={"id": TENANT_ID}),
            patch.object(flags, "get_flag", return_value=_flag()),
            patch.object(flags, "execute_with_tenant", return_value=[{"enabled": True}]),
            patch.object(flags, "execute_write_with_tenant", return_value={"flag_key": "bulk_release"}) as write,
            patch.object(flags, "insert_platform_audit") as audit,
            patch.object(flags, "tenant_flags", return_value=[]),
            patch.object(flags.feature_flags, "evict") as evict,
        ):
            flags.set_tenant_flag(_platform(), TENANT_ID, "bulk_release", False, "Pilot")
        assert "ON CONFLICT (flag_key, tenant_id) DO UPDATE" in write.call_args.args[1]
        evict.assert_called_once_with(TENANT_ID)
        kwargs = audit.call_args.kwargs
        assert kwargs["action"] == "FEATURE_FLAG_TENANT_SET" and kwargs["target_tenant_id"] == TENANT_ID
        assert kwargs["before_state"] == {"enabled": True} and kwargs["after_state"] == {"enabled": False}

    def test_clearing_needs_a_tenant_value(self):
        from services.tenant_management import flags

        with patch.object(flags, "execute_write_with_tenant", return_value=None), pytest.raises(ResourceNotFoundError):
            flags.clear_tenant_flag(_platform(), TENANT_ID, "bulk_release")

    def test_a_tenants_flags_show_their_source(self):
        from services.tenant_management import flags, tenants

        rows = [
            {"key": "a_flag", "description": "", "default_enabled": False, "plan_value": True, "tenant_value": None},
            {
                "key": "b_flag",
                "description": "",
                "default_enabled": True,
                "plan_value": None,
                "tenant_value": False,
                "reason": "r",
            },
        ]
        with (
            patch.object(tenants, "get_tenant", return_value={"id": TENANT_ID}),
            patch.object(flags, "execute_with_tenant", return_value=rows),
        ):
            result = flags.tenant_flags(TENANT_ID)
        assert [(f["key"], f["enabled"], f["source"]) for f in result] == [("a_flag", True, "plan"), ("b_flag", False, "tenant")]


# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class TestModels:
    def test_override_body(self):
        from services.tenant_management.models import AddLimitOverrideRequest

        ok = {"dimension": "storage_gb", "value": 7.5, "reason": "Archive", "expires_at": NOW}
        assert AddLimitOverrideRequest(**ok).value == 7.5
        # The two limits the tier update (#221) added can be overridden too, as whole numbers.
        assert AddLimitOverrideRequest(**{**ok, "dimension": "warehouses", "value": 8}).dimension == "warehouses"
        with pytest.raises(PydanticValidationError):
            AddLimitOverrideRequest(**{**ok, "dimension": "messages_per_month", "value": 10.5})
        for bad in (
            {**ok, "dimension": "users"},  # a fraction of a seat
            {**ok, "reason": "  "},
            {**ok, "expires_at": datetime(2026, 12, 31, 12, 0)},  # no timezone
            {**ok, "dimension": "api_calls"},
            {**ok, "value": -1},
        ):
            with pytest.raises(PydanticValidationError):
                AddLimitOverrideRequest(**bad)

    def test_flag_bodies(self):
        from services.tenant_management.models import CreateFeatureFlagRequest, UpdateFeatureFlagRequest

        for key in ("Bulk", "ab", "1flag", "has-dash"):
            with pytest.raises(PydanticValidationError):
                CreateFeatureFlagRequest(key=key, description="d")
        with pytest.raises(PydanticValidationError):
            CreateFeatureFlagRequest(key="bulk_release", description="d", plan_values={"gold": True})
        with pytest.raises(PydanticValidationError):
            UpdateFeatureFlagRequest()
        with pytest.raises(PydanticValidationError):
            UpdateFeatureFlagRequest(description=None)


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


def _call(event: dict, ctx: TenantContext | None = None) -> dict:
    from services.tenant_management import handler

    with patch("services.tenant_management.handler.get_tenant_context", return_value=ctx or _platform()):
        return handler.lambda_handler(event, None)


class TestRoutes:
    @pytest.mark.parametrize(
        ("method", "path", "permission"),
        [
            ("GET", "/v1/platform/overrides", "read"),
            ("GET", f"/v1/platform/tenants/{TENANT_ID}/overrides", "read"),
            ("POST", f"/v1/platform/tenants/{TENANT_ID}/overrides", "plans"),
            ("POST", f"/v1/platform/tenants/{TENANT_ID}/overrides/{OVERRIDE_ID}/remove", "plans"),
            ("PUT", f"/v1/platform/tenants/{TENANT_ID}/features/bulk_release", "plans"),
            ("DELETE", f"/v1/platform/tenants/{TENANT_ID}/features/bulk_release", "plans"),
            ("GET", "/v1/platform/feature-flags", "read"),
            ("POST", "/v1/platform/feature-flags", "plans"),
            ("PATCH", "/v1/platform/feature-flags/bulk_release", "plans"),
            ("DELETE", "/v1/platform/feature-flags/bulk_release", "plans"),
        ],
    )
    def test_each_route_names_its_permission(self, method, path, permission):
        from services.tenant_management.handler import _required_platform_permission

        assert _required_platform_permission(method, path.strip("/").split("/")) == permission

    def test_the_old_settings_override_route_is_gone(self):
        assert _call(_event("POST", f"/v1/platform/tenants/{TENANT_ID}/quota-override", {"users": 5}))["statusCode"] == 404

    def test_finance_cannot_add_an_override(self):
        body = {"dimension": "users", "value": 5, "reason": "x", "expires_at": "2026-12-31T00:00:00Z"}
        assert (
            _call(_event("POST", f"/v1/platform/tenants/{TENANT_ID}/overrides", body), _platform("finance"))["statusCode"] == 403
        )

    def test_add_validates_before_calling(self):
        with patch("services.tenant_management.handler.limit_overrides.add") as add:
            resp = _call(_event("POST", f"/v1/platform/tenants/{TENANT_ID}/overrides", {"dimension": "users", "value": 5}))
        assert resp["statusCode"] == 422
        add.assert_not_called()

    def test_the_register_takes_expiring_days(self):
        with patch("services.tenant_management.handler.limit_overrides.register", return_value={}) as register:
            assert _call(_event("GET", "/v1/platform/overrides", query={"expiring_days": "14"}))["statusCode"] == 200
            assert _call(_event("GET", "/v1/platform/overrides", query={"expiring_days": "0"}))["statusCode"] == 422
        register.assert_called_once_with(expiring_days=14)

    def test_flag_routes(self):
        with patch("services.tenant_management.handler.flags.delete_flag") as delete:
            assert _call(_event("DELETE", "/v1/platform/feature-flags/bulk_release"))["statusCode"] == 204
        delete.assert_called_once()
        with patch("services.tenant_management.handler.flags.create_flag", return_value={"key": "bulk_release"}):
            resp = _call(_event("POST", "/v1/platform/feature-flags", {"key": "bulk_release", "description": "d"}))
        assert resp["statusCode"] == 201

    def test_a_tenant_user_gets_the_keys_that_are_on(self):
        ctx = TenantContext(tenant_id=TENANT_ID, user_id=SUBJECT, role=UserRole.CUSTOMER)
        with patch("services.tenant_management.handler.feature_flags.enabled_keys", return_value=["bulk_release"]) as keys:
            resp = _call(_event("GET", "/v1/tenants/me/features"), ctx)
        assert resp["statusCode"] == 200
        assert json.loads(resp["body"])["data"] == {"enabled": ["bulk_release"]}
        keys.assert_called_once_with(TENANT_ID)

    def test_a_platform_admin_has_no_tenant_flags(self):
        assert _call(_event("GET", "/v1/tenants/me/features"))["statusCode"] == 404


class TestRegisters:
    def test_audit_actions_and_tables_are_listed(self):
        from shared.platform_audit import PlatformAuditAction
        from shared.tenant_data import NOT_TENANT_DATA

        for action in ("QUOTA_OVERRIDE_LAPSED", "FEATURE_FLAG_CREATED", "FEATURE_FLAG_TENANT_SET"):
            assert action in PlatformAuditAction.__members__
        assert {"tenant_limit_override", "feature_flag", "feature_flag_tenant"} <= set(NOT_TENANT_DATA)

    def test_the_job_catalog_mentions_lapses(self):
        from shared.job_catalog import get_job

        assert "lapsed limit overrides" in get_job("platform_approvals").description
