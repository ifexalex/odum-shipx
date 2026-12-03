"""Platform admin audit, Phase 5b: data requests in one list, and the onboarding pipeline (C-27, C-33, PA-18, PA-21)."""

import json
from contextlib import nullcontext
from datetime import UTC, date, datetime
from unittest.mock import patch

import pytest
from pydantic import ValidationError as PydanticValidationError

from shared.exceptions import ResourceNotFoundError, ValidationError
from shared.tenant_context import TenantContext, UserRole

SUBJECT = "00000000-0000-0000-0000-00000000000a"
PLATFORM_USER = "aaaaaaaa-0000-0000-0000-000000000001"
OWNER = "aaaaaaaa-0000-0000-0000-000000000002"
TENANT_ID = "11111111-1111-1111-1111-111111111111"
LEAD = "33333333-3333-3333-3333-333333333333"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _platform(role: str = "owner") -> TenantContext:
    return TenantContext(
        tenant_id="PLATFORM", user_id=SUBJECT, role=UserRole.PLATFORM_ADMIN, platform_user_id=PLATFORM_USER, platform_role=role
    )


# ---------------------------------------------------------------------------
# Data requests
# ---------------------------------------------------------------------------


class TestDataRequests:
    def test_one_list_from_every_source_with_counts_unaffected_by_the_kind_filter(self):
        from services.tenant_management import data_requests

        rows = [{"kind": "customer_erasure", "tenant_id": TENANT_ID, "subject_id": "c1", "requested_at": NOW}]
        with patch.object(
            data_requests,
            "execute_with_tenant",
            side_effect=[rows, [{"kind": "customer_erasure", "n": 1}, {"kind": "tenant_export", "n": 2}]],
        ) as read:
            result = data_requests.list_requests(kind="customer_erasure", tenant_id=TENANT_ID, date_to=date(2026, 12, 1))
        list_sql, list_params = read.call_args_list[0].args[1:]
        for source in ("audit_log", "tenant_offboarding_export", "deletion_scheduled_at", "TENANT_DATA_DELETED"):
            assert source in list_sql
        assert "(a.after_state ->> 'anonymised') = 'true'" in list_sql
        assert list_params["kind"] == "customer_erasure" and list_params["limit"] == data_requests.LIMIT
        count_sql, count_params = read.call_args_list[1].args[1:]
        assert "r.kind = %(kind)s" not in count_sql and "kind" not in count_params
        assert result["counts"] == {"customer_export": 0, "customer_erasure": 1, "tenant_export": 2, "tenant_deletion": 0}
        assert result["requests"][0]["tenant_id"] == TENANT_ID

    def test_no_names_or_emails_are_selected(self):
        from services.tenant_management.data_requests import _REQUESTS_SQL

        for column in ("email", "full_name", "phone", "contact_name"):
            assert column not in _REQUESTS_SQL

    def test_a_deleted_tenant_is_recorded_in_the_platform_audit_log(self):
        from services.scheduled import data_cleanup

        with (
            patch.object(data_cleanup, "_delete_s3_prefix"),
            patch.object(data_cleanup, "tenant_transaction", return_value=nullcontext()),
            patch.object(data_cleanup, "execute_write_with_tenant", return_value={"id": TENANT_ID}),
            patch.object(data_cleanup, "execute_write_with_tenant_many", return_value=[]),
            patch.object(data_cleanup, "_delete_cognito_users"),
            patch.object(data_cleanup, "insert_platform_audit") as audit,
        ):
            data_cleanup._delete_tenant(TENANT_ID, {"offboarded_at": NOW})
        kwargs = audit.call_args.kwargs
        assert kwargs["action"] == "TENANT_DATA_DELETED" and kwargs["target_tenant_id"] is None
        assert kwargs["details"]["tenant_id"] == TENANT_ID


# ---------------------------------------------------------------------------
# Onboarding pipeline
# ---------------------------------------------------------------------------


class TestOnboardingModels:
    def test_update_needs_something(self):
        from services.tenant_management.models import UpdateOnboardingRequest

        with pytest.raises(PydanticValidationError):
            UpdateOnboardingRequest()
        with pytest.raises(PydanticValidationError):
            UpdateOnboardingRequest(rejection_reason="only a reason")
        with pytest.raises(PydanticValidationError):
            UpdateOnboardingRequest(status=None)
        assert UpdateOnboardingRequest(owner_id=None).model_dump(exclude_unset=True) == {"owner_id": None}
        assert UpdateOnboardingRequest(next_step="   ").next_step is None

    def test_note_body(self):
        from services.tenant_management.models import AddOnboardingNoteRequest

        with pytest.raises(PydanticValidationError):
            AddOnboardingNoteRequest(body="  ")
        assert AddOnboardingNoteRequest(body=" Call Tuesday ").body == "Call Tuesday"


class TestOnboardingPipeline:
    def test_assigning_an_owner_checks_they_are_active_and_audits_before_and_after(self):
        from services.tenant_management import onboarding_pipeline
        from services.tenant_management.models import UpdateOnboardingRequest

        def read(scope, sql, params):
            if "FROM platform_user WHERE id" in sql:
                return [{"?column?": 1}]
            return [{"id": LEAD, "status": "new", "owner_id": None, "next_step": None}]

        with (
            patch.object(onboarding_pipeline, "execute_with_tenant", side_effect=read),
            patch.object(onboarding_pipeline, "execute_write_with_tenant", return_value={"id": LEAD}) as write,
            patch.object(onboarding_pipeline, "insert_platform_audit") as audit,
            patch.object(onboarding_pipeline, "get_request", return_value={"id": LEAD}),
        ):
            onboarding_pipeline.update(_platform(), LEAD, UpdateOnboardingRequest(owner_id=OWNER, next_step="Send pricing"))
        sql, params = write.call_args.args[1:]
        assert "owner_id = %(owner_id)s" in sql and "next_step = %(next_step)s" in sql and "RETURNING id" in sql
        assert params == {"owner_id": OWNER, "next_step": "Send pricing", "id": LEAD}
        kwargs = audit.call_args.kwargs
        assert kwargs["action"] == "ONBOARDING_REQUEST_UPDATED"
        assert kwargs["before_state"] == {"owner_id": None, "next_step": None}
        assert kwargs["after_state"] == {"owner_id": OWNER, "next_step": "Send pricing"}

    def test_an_inactive_owner_is_refused(self):
        from services.tenant_management import onboarding_pipeline
        from services.tenant_management.models import UpdateOnboardingRequest

        def read(scope, sql, params):
            return (
                []
                if "FROM platform_user WHERE id" in sql
                else [{"id": LEAD, "status": "new", "owner_id": None, "next_step": None}]
            )

        with patch.object(onboarding_pipeline, "execute_with_tenant", side_effect=read), pytest.raises(ValidationError):
            onboarding_pipeline.update(_platform(), LEAD, UpdateOnboardingRequest(owner_id=OWNER))

    def test_a_status_change_keeps_the_existing_rules(self):
        from services.tenant_management import onboarding_pipeline, tenants
        from services.tenant_management.models import UpdateOnboardingRequest

        with (
            patch.object(
                onboarding_pipeline,
                "execute_with_tenant",
                return_value=[{"id": LEAD, "status": "new", "owner_id": None, "next_step": None}],
            ),
            patch.object(tenants, "update_onboarding_request_status") as status_change,
            patch.object(onboarding_pipeline, "get_request", return_value={"id": LEAD}),
        ):
            onboarding_pipeline.update(
                _platform(), LEAD, UpdateOnboardingRequest(status="rejected", rejection_reason="Out of corridor")
            )
        update_body = status_change.call_args.args[1]
        assert update_body.status == "rejected" and update_body.rejection_reason == "Out of corridor"

    def test_notes_are_added_by_the_admin_and_audited(self):
        from services.tenant_management import onboarding_pipeline

        with (
            patch.object(onboarding_pipeline, "_exists", return_value={"id": LEAD}),
            patch.object(onboarding_pipeline, "execute_write_with_tenant", return_value={"id": "n1"}) as write,
            patch.object(onboarding_pipeline, "insert_platform_audit") as audit,
            patch.object(onboarding_pipeline, "list_notes", return_value=[{"id": "n1"}]),
        ):
            result = onboarding_pipeline.add_note(_platform(), LEAD, "Called, sending pricing")
        assert write.call_args.args[2] == {"id": LEAD, "by": PLATFORM_USER, "body": "Called, sending pricing"}
        assert audit.call_args.kwargs["action"] == "ONBOARDING_REQUEST_NOTE_ADDED"
        assert result == {"request_id": LEAD, "team_notes": [{"id": "n1"}]}

    def test_an_unknown_lead(self):
        from services.tenant_management import onboarding_pipeline

        with patch.object(onboarding_pipeline, "execute_with_tenant", return_value=[]), pytest.raises(ResourceNotFoundError):
            onboarding_pipeline.add_note(_platform(), LEAD, "x")

    def test_pipeline_numbers(self):
        from services.tenant_management import onboarding_pipeline

        def read(scope, sql, params):
            if "FROM onboarding_request_stage" in sql:
                return [{"status": "new", "median_days": 1.25}]
            if "received" in sql:
                return [{"received": 10, "provisioned": 3, "rejected": 1, "median_days_to_provision": 12.04}]
            return [{"status": "contacted", "leads": 4, "median_days_in_stage": 6.5, "unowned": 1}]

        with patch.object(onboarding_pipeline, "execute_with_tenant", side_effect=read):
            data = onboarding_pipeline.pipeline(NOW)
        stages = {s["status"]: s for s in data["stages"]}
        assert stages["contacted"] == {
            "status": "contacted",
            "open": 4,
            "unowned": 1,
            "median_days_in_stage": 6.5,
            "median_days_spent": None,
        }
        assert stages["new"]["median_days_spent"] == round(1.25, 1)
        assert data["conversion_rate"] == 75.0  # 3 provisioned of 4 decided
        assert data["median_days_to_provision"] == 12.0
        assert data["received"] == 10


# ---------------------------------------------------------------------------
# Routes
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
            ("GET", "/v1/platform/data-requests", "read"),
            ("GET", "/v1/platform/onboarding-requests/pipeline", "read"),
            ("POST", f"/v1/platform/onboarding-requests/{LEAD}/notes", "support"),
            ("PATCH", f"/v1/platform/onboarding-requests/{LEAD}", "support"),
        ],
    )
    def test_each_route_names_its_permission(self, method, path, permission):
        from services.tenant_management.handler import _required_platform_permission

        assert _required_platform_permission(method, path.strip("/").split("/")) == permission

    def test_data_requests_validates_its_filters(self):
        with patch("services.tenant_management.handler.data_requests.list_requests", return_value={}) as listed:
            assert (
                _call(_event("GET", "/v1/platform/data-requests", query={"kind": "customer_erasure"}), "finance")["statusCode"]
                == 200
            )
            assert _call(_event("GET", "/v1/platform/data-requests", query={"kind": "everything"}))["statusCode"] == 422
        assert listed.call_args.kwargs["kind"] == "customer_erasure"

    def test_pipeline_notes_and_an_unknown_id(self):
        with patch("services.tenant_management.handler.onboarding_pipeline.pipeline", return_value={}):
            assert _call(_event("GET", "/v1/platform/onboarding-requests/pipeline"))["statusCode"] == 200
        with patch("services.tenant_management.handler.onboarding_pipeline.add_note", return_value={"team_notes": []}) as add:
            resp = _call(_event("POST", f"/v1/platform/onboarding-requests/{LEAD}/notes", {"body": "Called"}))
        assert resp["statusCode"] == 201 and add.call_args.args[2] == "Called"
        assert _call(_event("GET", "/v1/platform/onboarding-requests/not-a-lead"))["statusCode"] == 404
        assert (
            _call(_event("POST", f"/v1/platform/onboarding-requests/{LEAD}/notes", {"body": "x"}), "finance")["statusCode"] == 403
        )
