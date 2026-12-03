"""Unit tests for shipping-company (tenant) onboarding — admin/sales-led.

Covers the service lead-capture, the public `POST /v1/onboarding-requests` route
(no JWT, no account created), the platform-admin review routes, and the
create_tenant → lead linking. Fully mocked (no DB, no Cognito/Entra)."""

import json
from unittest.mock import MagicMock, patch

import pytest

from services.tenant_management import handler, service
from services.tenant_management.models import (
    CreateOnboardingRequest,
    CreateTenantRequest,
    InitialAdminInput,
    SubscriptionTier,
)
from shared.tenant_context import PLATFORM_TENANT_ID, TenantContext, UserRole
from tests.patching import patch_tenant_management

_LEAD = {"company_name": "Acme Freight", "contact_name": "Ada Obi", "contact_email": "ops@acme.com"}


@pytest.fixture(autouse=True)
def _identity_not_already_taken():
    """create_tenant pre-checks that the admin email isn't already a ShipX user."""
    with patch.object(service.repo, "find_user_across_tenants", return_value=None):
        yield


def _event(method: str, path: str, body: dict | None = None) -> dict:
    return {
        "requestContext": {"requestId": "r1", "http": {"method": method, "path": path}},
        "headers": {},
        "body": json.dumps(body) if body is not None else None,
        "cookies": [],
    }


def _ctx(role: UserRole) -> TenantContext:
    tid = PLATFORM_TENANT_ID if role == UserRole.PLATFORM_ADMIN else "t1"
    platform = role == UserRole.PLATFORM_ADMIN
    return TenantContext(
        tenant_id=tid,
        user_id="actor-1",
        role=role,
        platform_user_id="pu-1" if platform else None,
        platform_role="owner" if platform else None,
    )


# ── Service: lead capture ────────────────────────────────────────────────────
class TestCreateOnboardingRequestService:
    def test_inserts_lead_and_publishes_event(self):
        row = {"id": "req-1", "status": "new"}
        with (
            patch.object(service.repo, "insert_onboarding_request", return_value=row) as ins,
            patch("services.tenant_management.tenants.publish_event") as pub,
        ):
            result = service.create_onboarding_request(CreateOnboardingRequest(**_LEAD))
        assert result == {"id": "req-1", "status": "new"}
        ins.assert_called_once()
        # No account/tenant fields leak back to the public caller.
        assert set(result) == {"id", "status"}
        pub.assert_called_once()

    def test_event_failure_does_not_fail_capture(self):
        row = {"id": "req-2", "status": "new"}
        with (
            patch.object(service.repo, "insert_onboarding_request", return_value=row),
            patch("services.tenant_management.tenants.publish_event", side_effect=RuntimeError("bus down")),
        ):
            result = service.create_onboarding_request(CreateOnboardingRequest(**_LEAD))
        assert result["id"] == "req-2"


# ── Public route: POST /v1/onboarding-requests (no JWT) ──────────────────────
class TestPublicRoute:
    def test_post_needs_no_auth_and_returns_201(self):
        with patch_tenant_management("create_onboarding_request", return_value={"id": "req-1", "status": "new"}) as svc:
            resp = handler.lambda_handler(_event("POST", "/v1/onboarding-requests", _LEAD), None)
        assert resp["statusCode"] == 201
        svc.assert_called_once()

    def test_missing_required_fields_returns_422(self):
        resp = handler.lambda_handler(_event("POST", "/v1/onboarding-requests", {"company_name": "Acme"}), None)
        assert resp["statusCode"] == 422

    def test_no_account_creation_path_invoked(self):
        # The lead route must never touch customer self-registration.
        with (
            patch_tenant_management("create_onboarding_request", return_value={"id": "x", "status": "new"}),
            patch_tenant_management("self_register_customer") as reg,
        ):
            handler.lambda_handler(_event("POST", "/v1/onboarding-requests", _LEAD), None)
        reg.assert_not_called()


# ── Platform routes: review queue (platform_admin only) ──────────────────────
class TestPlatformRoutes:
    def test_list_forbidden_for_non_platform_admin(self):
        with patch.object(handler, "get_tenant_context", return_value=_ctx(UserRole.TENANT_ADMIN)):
            resp = handler.lambda_handler(_event("GET", "/v1/platform/onboarding-requests"), None)
        assert resp["statusCode"] == 403

    def test_list_as_platform_admin(self):
        """The list carries owner, notes and age since platform audit Phase 5b (onboarding_pipeline)."""
        with (
            patch.object(handler, "get_tenant_context", return_value=_ctx(UserRole.PLATFORM_ADMIN)),
            patch.object(handler.onboarding_pipeline, "list_requests", return_value=[{"id": "req-1"}]) as svc,
        ):
            resp = handler.lambda_handler(_event("GET", "/v1/platform/onboarding-requests"), None)
        assert resp["statusCode"] == 200
        svc.assert_called_once_with(status=None)

    def test_patch_status_as_platform_admin(self):
        lead = "33333333-3333-3333-3333-333333333333"
        with (
            patch.object(handler, "get_tenant_context", return_value=_ctx(UserRole.PLATFORM_ADMIN)),
            patch.object(handler.onboarding_pipeline, "update", return_value={"id": lead, "status": "contacted"}) as svc,
        ):
            resp = handler.lambda_handler(
                _event("PATCH", f"/v1/platform/onboarding-requests/{lead}", {"status": "contacted"}), None
            )
        assert resp["statusCode"] == 200
        assert svc.call_args.args[2].status == "contacted"


# ── create_tenant links + closes the lead when provisioned from one ──────────
class TestProvisioningLinksLead:
    def _req(self, onboarding_request_id=None):
        return CreateTenantRequest(
            company_name="Acme Freight",
            primary_contact_email="ops@acme.com",
            subscription_tier=SubscriptionTier.business,
            initial_admin=InitialAdminInput(email="admin@acme.com", full_name="Ada Obi"),
            onboarding_request_id=onboarding_request_id,
        )

    def test_provision_marks_request_provisioned(self):
        tenant = {"id": "tenant-123", "company_name": "Acme Freight"}
        admin_user = {"id": "admin-user-1", "email": "admin@acme.com"}
        mock_idp = MagicMock()
        mock_idp.create_user.return_value = "sub-1"
        with (
            patch_tenant_management("get_identity_provider", return_value=mock_idp),
            # The idempotency guard reads the lead first; an un-provisioned lead
            # lets provisioning proceed.
            patch.object(service.repo, "get_onboarding_request", return_value={"id": "req-1", "status": "new"}),
            patch.object(service.repo, "create_tenant", return_value=tenant),
            patch.object(service.repo, "create_tenant_user", return_value=admin_user),
            patch.object(service.repo, "upsert_config"),
            patch.object(service.repo, "insert_platform_audit"),
            patch("services.tenant_management.tenants.publish_event"),
            patch("shared.notifications.enqueue_notifications"),
            patch.object(service.repo, "update_onboarding_request") as upd,
        ):
            service.create_tenant(self._req(onboarding_request_id="req-1"), actor_id="platform-admin")
        upd.assert_called_once()
        args, _kwargs = upd.call_args
        assert args[0] == "req-1"
        assert args[1]["status"] == "provisioned"
        assert args[1]["tenant_id"] == "tenant-123"

    def test_no_request_id_does_not_touch_leads(self):
        tenant = {"id": "tenant-123", "company_name": "Acme Freight"}
        admin_user = {"id": "admin-user-1", "email": "admin@acme.com"}
        mock_idp = MagicMock()
        mock_idp.create_user.return_value = "sub-1"
        with (
            patch_tenant_management("get_identity_provider", return_value=mock_idp),
            patch.object(service.repo, "create_tenant", return_value=tenant),
            patch.object(service.repo, "create_tenant_user", return_value=admin_user),
            patch.object(service.repo, "upsert_config"),
            patch.object(service.repo, "insert_platform_audit"),
            patch("services.tenant_management.tenants.publish_event"),
            patch("shared.notifications.enqueue_notifications"),
            patch.object(service.repo, "update_onboarding_request") as upd,
        ):
            service.create_tenant(self._req(), actor_id="platform-admin")
        upd.assert_not_called()
