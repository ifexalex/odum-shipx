"""Tenant Management Lambda handler.

Dispatches all 25+ routes for platform admin, tenant admin, and customer
management. Follows the standard handler pattern from
00_CROSS_CUTTING_STANDARDS.md.

Route groups:
  /v1/platform/*     — platform_admin only
  /v1/tenant/*       — tenant_admin only
  /v1/customers/*    — all staff roles + customer (own record only)
"""

import json
import logging
import time
import uuid
from collections.abc import Callable
from typing import Any

from shared import feature_flags, rate_limit, support_session
from shared.auth import get_tenant_context
from shared.client_ip import client_ip
from shared.exceptions import BusinessRuleViolationError, LogisticsBaseError, ResourceNotFoundError, ValidationError
from shared.idempotency import check_idempotency, get_idempotency_key, store_idempotency
from shared.logging_config import bind_log_context, clear_log_context, setup_logging
from shared.metering import record_usage
from shared.observability import init_tracing
from shared.pagination import parse_pagination_params
from shared.platform_roles import PlatformPermission
from shared.responses import (
    accepted,
    created,
    csv_file,
    error_response,
    no_content,
    paginated,
    success,
)
from shared.tenant_context import PLATFORM_TENANT_ID, UserRole
from shared.validation import parse_validated

from . import (
    admin_recovery,
    announcements,
    approvals,
    branding_logo,
    data_requests,
    dunning,
    flags,
    gateway_test,
    impersonation,
    limit_overrides,
    lookup,
    maintenance_windows,
    notification_defaults,
    onboarding_pipeline,
    operations,
    overview,
    plan_catalog,
    platform,
    platform_admins,
    platform_security_views,
    service,
    step_up,
    subscriptions,
    tenant360,
    tenant_support,
    tenants,
    trials,
)
from .models import (
    AcceptCustomerInviteRequest,
    ActivateAccountRequest,
    AddLimitOverrideRequest,
    AddOnboardingNoteRequest,
    ApprovalDecisionRequest,
    ApprovalListQuery,
    BillingCycleRequest,
    BuyAddonRequest,
    BuyMessageCreditsRequest,
    ConfirmContactChangeRequest,
    ConvertTrialRequest,
    CreateCustomerNoteRequest,
    CreateFeatureFlagRequest,
    CreateOnboardingRequest,
    CreatePlatformAnnouncementRequest,
    CreateScheduledReportRequest,
    CreateTenantContactRequest,
    CreateTenantNoteRequest,
    CreateTenantRequest,
    CreateTenantUserRequest,
    CustomerRegistrationRequest,
    DataRequestQuery,
    DeliveryQuery,
    EndImpersonationQuery,
    ExtendTrialRequest,
    GatewayTestRequest,
    ImpersonationListQuery,
    InvitePlatformAdminRequest,
    JobRerunRequest,
    JobRunsQuery,
    LogoUploadRequest,
    MarkInvoicePaidRequest,
    MergeCustomersRequest,
    MetricSeriesQuery,
    OffboardTenantRequest,
    OverrideRegisterQuery,
    PayInvoiceRequest,
    PaystackConfigRequest,
    PlanUpgradeRequest,
    PlanVersionRequest,
    PlatformAuditQuery,
    PlatformLookupQuery,
    PlatformNotificationTemplateRequest,
    ProposeSuspensionRequest,
    RecordSubscriptionInvoiceRequest,
    RemoveLimitOverrideRequest,
    RequestContactChangeRequest,
    ScheduleMaintenanceWindowRequest,
    SecurityEventQuery,
    SelfRegistrationUpdateRequest,
    SetLogoRequest,
    SetTenantFeatureFlagRequest,
    StartImpersonationRequest,
    StepUpRequest,
    SuspendTenantRequest,
    TenantAdminRecoveryRequest,
    TenantListQuery,
    TransferTenantAdminRequest,
    UpdateCbmRateRequest,
    UpdateCustomerCreditRequest,
    UpdateDollarRateMarkupRequest,
    UpdateFeatureFlagRequest,
    UpdateOnboardingRequest,
    UpdatePlatformAdminRequest,
    UpdatePolicyRequest,
    UpdateScheduledReportRequest,
    UpdateTenantConfigRequest,
    UpdateTenantContactRequest,
    UpdateTenantNoteRequest,
    UpdateTenantRequest,
    UpdateTenantSecurityRequest,
    UpdateTenantUserRequest,
    UpsertNotificationTemplateRequest,
    VerifyInvoicePaymentRequest,
)

# Module-level init (runs once on cold start)
setup_logging()
init_tracing()

logger = logging.getLogger(__name__)

# Roles allowed to access tenant staff endpoints (platform_admin must impersonate a tenant_admin)
_STAFF_ROLES = (
    UserRole.TENANT_ADMIN,
    UserRole.FINANCE_MANAGER,
    UserRole.ACCOUNTING_STAFF,
    UserRole.CHINA_OFFICE_STAFF,
    UserRole.NIGERIA_OFFICE_STAFF,
    UserRole.WAREHOUSE_ATTENDANT,
)
_FINANCE_ROLES = (
    UserRole.TENANT_ADMIN,
    UserRole.FINANCE_MANAGER,
    UserRole.ACCOUNTING_STAFF,
)
_FINANCE_APPROVER_ROLES = (
    UserRole.TENANT_ADMIN,
    UserRole.FINANCE_MANAGER,
)
# Financial entity types visible to Finance roles in /v1/tenant/activity (admin sees all types).
_FINANCE_ACTIVITY_ENTITY_TYPES = frozenset(
    {
        "billing",
        "payment_record",
        "payment_claim",
        "refund_request",
        "carryover_ledger",
        "cbm_dispute",
        "credit_release_request",
        "misc_charge",
        "storage_fee",
        "damage_claim",
    }
)
# Deeper report kinds readable by Finance roles (sla & team remain tenant_admin only).
_FINANCE_REPORT_KINDS = frozenset({"receivables", "claims_refunds", "storage_fees"})

# POST responses that carry a bearer credential. The idempotency store keeps the response body in the
# database for replay, so storing one of these would leave a live token at rest and hand it to anyone who
# replays the key (impersonation audit IM-14). A retried start simply opens a new session.
_UNSTORABLE_POST_SUFFIXES = ("/impersonate",)


def _storable(path: str) -> bool:
    """Whether a successful POST response to ``path`` may be kept for idempotent replay."""
    return not path.rstrip("/").endswith(_UNSTORABLE_POST_SUFFIXES)


# ---------------------------------------------------------------------------
# Lambda entry point
# ---------------------------------------------------------------------------


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    start_time = time.time()
    request_id = event.get("requestContext", {}).get("requestId") or str(uuid.uuid4())
    clear_log_context()
    bind_log_context(request_id=request_id)
    http = event.get("requestContext", {}).get("http", {})
    method = http.get("method", "")
    path = http.get("path", "")
    ip_address = client_ip(event)

    # Public routes — no JWT required; must be checked before get_tenant_context
    public_parts = path.strip("/").split("/")
    if method == "GET" and path.strip("/") == "v1/health":
        return _health_response(request_id)
    # Maintenance status — public, so the sign-in page and a blocked app can show it (platform audit Phase 3b).
    if method == "GET" and path.strip("/") == "v1/status/maintenance":
        return _maintenance_status_response(event, request_id)
    # Company (shipping-company) onboarding lead — public, NOT customer sign-up:
    # creates no account/tenant, just records a lead for a platform admin to provision.
    if method == "POST" and path == "/v1/onboarding-requests":
        return _handle_create_onboarding_request(event, request_id, ip_address)
    if method == "POST" and path == "/v1/register":
        return _handle_self_register(event, request_id, ip_address, slug=None)
    if method == "POST" and len(public_parts) == 3 and public_parts[:2] == ["v1", "register"]:
        return _handle_self_register(event, request_id, ip_address, slug=public_parts[2])
    if len(public_parts) >= 3 and public_parts[:2] == ["v1", "invites"]:
        token = public_parts[2]
        if method == "GET" and len(public_parts) == 3:
            return _handle_get_invite(token, request_id)
        if method == "POST" and len(public_parts) == 4 and public_parts[3] == "accept":
            return _handle_accept_invite(event, token, request_id, ip_address)
    # Account activation — public (no JWT): a provisioned staff/admin sets their
    # own password via the ShipX welcome link.
    if method in ("GET", "POST") and len(public_parts) == 3 and public_parts[:2] == ["v1", "activate"]:
        token = public_parts[2]
        if method == "GET":
            return _handle_get_activation(token, request_id)
        return _handle_activate_account(event, token, request_id, ip_address)

    try:
        tenant_ctx = get_tenant_context(event)
        logger.info(
            "→ %s %s",
            method,
            path,
            extra={"request_id": request_id, "tenant_id": tenant_ctx.tenant_id},
        )

        # Idempotency for POST requests
        idempotency_key = None
        if method == "POST":
            idempotency_key = get_idempotency_key(event)
            cached = check_idempotency(
                idempotency_key,
                tenant_ctx.tenant_id,
                actor_id=tenant_ctx.user_id,
                method=method,
                path=path,
                body=event.get("body"),
            )
            if cached:
                return cached

        response: dict[str, Any] = _dispatch(event, method, path, tenant_ctx, request_id, ip_address)

        if method == "POST" and idempotency_key and response.get("statusCode", 500) < 400 and _storable(path):
            store_idempotency(
                idempotency_key,
                response,
                tenant_ctx.tenant_id,
                actor_id=tenant_ctx.user_id,
                method=method,
                path=path,
                body=event.get("body"),
            )

        record_usage(tenant_ctx.tenant_id, "api_calls", request_id=request_id)
        return response

    except LogisticsBaseError as exc:
        logger.warning("Business error: %s - %s", exc.error_code, exc.message)
        return error_response(exc, instance=path, request_id=request_id)
    except Exception:
        logger.exception("Unhandled error")
        return error_response(
            LogisticsBaseError("Internal server error", "INTERNAL_ERROR", 500),
            instance=path,
            request_id=request_id,
        )
    finally:
        duration_ms = (time.time() - start_time) * 1000
        logger.info(
            "← %s %s %.0fms",
            method,
            path,
            duration_ms,
            extra={"request_id": request_id, "duration_ms": duration_ms},
        )


# ---------------------------------------------------------------------------
# Dispatch helpers
# ---------------------------------------------------------------------------


def _dispatch(
    event: dict[str, Any],
    method: str,
    path: str,
    ctx: Any,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    parts = path.strip("/").split("/")

    if len(parts) >= 2 and parts[0] == "v1":
        section = parts[1]

        if section == "platform":
            ctx.assert_role(UserRole.PLATFORM_ADMIN)
            return _platform_routes(event, parts, method, ctx, request_id, ip_address)

        # /v1/tenants is a shorthand alias for /v1/platform/tenants
        if section == "tenants":
            # GET /v1/tenants/me/quota — accessible to tenant staff roles only (not customers or platform admin)
            if len(parts) == 4 and parts[2] == "me" and parts[3] == "quota" and method == "GET":
                ctx.assert_role(*_STAFF_ROLES)
                if ctx.tenant_id == PLATFORM_TENANT_ID:
                    raise ResourceNotFoundError("tenant", "me")
                result = service.get_tenant_quota(ctx.tenant_id)
                return success(result, request_id=request_id)

            # GET /v1/tenants/me/features — the feature flags on for the caller's tenant (platform audit Phase 4c, C-16).
            # Any tenant user, customers included: the app hides what is off. Keys only, never the reasons.
            if len(parts) == 4 and parts[2] == "me" and parts[3] == "features" and method == "GET":
                if ctx.tenant_id == PLATFORM_TENANT_ID:
                    raise ResourceNotFoundError("tenant", "me")
                return success({"enabled": feature_flags.enabled_keys(ctx.tenant_id)}, request_id=request_id)

            # GET /v1/tenants/me/plan & POST /v1/tenants/me/plan/upgrade-request (Phase 4, TC-20)
            if len(parts) >= 4 and parts[2] == "me" and parts[3] == "plan":
                ctx.assert_role(UserRole.TENANT_ADMIN)
                if ctx.tenant_id == PLATFORM_TENANT_ID:
                    raise ResourceNotFoundError("tenant", "me")
                if len(parts) == 4 and method == "GET":
                    return success(service.get_tenant_plan(ctx.tenant_id), request_id=request_id)
                if len(parts) == 5 and parts[4] == "upgrade-request" and method == "POST":
                    req_upg = parse_validated(PlanUpgradeRequest, _parse_body(event))
                    result = service.request_plan_upgrade(
                        ctx.tenant_id,
                        req_upg,
                        actor_id=ctx.user_id,
                        ip_address=ip_address,
                    )
                    return success(result, request_id=request_id)
                # POST /v1/tenants/me/plan/billing-cycle — pay monthly, quarterly (10% off) or yearly (two months free)
                # from the next billing period (migration 102).
                if len(parts) == 5 and parts[4] == "billing-cycle" and method == "POST":
                    from . import invoicing

                    req_cycle = parse_validated(BillingCycleRequest, _parse_body(event))
                    return success(invoicing.request_cycle_change(ctx.tenant_id, req_cycle.billing_cycle), request_id=request_id)
                # POST /v1/tenants/me/plan/addons and …/addons/{id}/cancel — paid add-ons (migration 101): buying raises
                # a purchase invoice and the add-on starts when it is paid; cancelling ends recurring seats at the end
                # of the billing period.
                if len(parts) >= 5 and parts[4] == "addons" and method == "POST":
                    from shared.tier_limits import get_tenant_tier

                    from . import addons

                    if len(parts) == 5:
                        req_addon = parse_validated(BuyAddonRequest, _parse_body(event))
                        result = addons.buy(
                            ctx.tenant_id, req_addon.kind, req_addon.quantity, tier=get_tenant_tier(ctx.tenant_id)
                        )
                        return created(result, location="/v1/tenants/me/plan", request_id=request_id)
                    if len(parts) == 7 and parts[6] == "cancel":
                        if not _is_uuid(parts[5]):
                            raise ResourceNotFoundError("addon", parts[5])
                        return success(addons.cancel(ctx.tenant_id, parts[5]), request_id=request_id)
                # POST /v1/tenants/me/plan/message-credits — buy credit packs: raises a purchase invoice, paid like any
                # other; the credits are granted when it is paid (migration 100).
                if len(parts) == 5 and parts[4] == "message-credits" and method == "POST":
                    from shared.tier_limits import get_tenant_tier

                    from . import usage_billing

                    req_credits = parse_validated(BuyMessageCreditsRequest, _parse_body(event))
                    result = usage_billing.buy_credit_packs(ctx.tenant_id, req_credits.packs, tier=get_tenant_tier(ctx.tenant_id))
                    return created(result, location="/v1/tenants/me/plan", request_id=request_id)
                # POST /v1/tenants/me/plan/invoices/{id}/pay|verify — pay a ShipX invoice through ODUM's Paystack
                # (migration 099). Own tenant only: the invoice is looked up with the caller's tenant id.
                if len(parts) == 7 and parts[4] == "invoices" and parts[6] in ("pay", "verify") and method == "POST":
                    invoice_id = parts[5]
                    if not _is_uuid(invoice_id):
                        raise ResourceNotFoundError("invoice", invoice_id)
                    from . import invoicing

                    if parts[6] == "pay":
                        req_pay = parse_validated(PayInvoiceRequest, _parse_body(event))
                        result = invoicing.start_payment(
                            ctx.tenant_id, invoice_id, callback_url=req_pay.callback_url, request_id=request_id
                        )
                        return success(result, request_id=request_id)
                    req_verify = parse_validated(VerifyInvoicePaymentRequest, _parse_body(event))
                    result = invoicing.confirm_payment(ctx.tenant_id, invoice_id, req_verify.reference, ip_address=ip_address)
                    return success(result, request_id=request_id)
                raise ResourceNotFoundError("route", path)

            ctx.assert_role(UserRole.PLATFORM_ADMIN)
            # Handle POST directly — body is passed as dict (flexible schema)
            if method == "POST" and len(parts) == 2:
                ctx.assert_platform_permission(PlatformPermission.TENANT_LIFECYCLE)
                body = _parse_body(event)
                req = parse_validated(CreateTenantRequest, body)
                result = service.create_tenant(
                    req,
                    actor_id=ctx.user_id,
                    request_id=request_id,
                    ip_address=ip_address,
                )
                return created(result, location="/v1/tenants", request_id=request_id)
            aliased_parts = ["v1", "platform", "tenants", *parts[2:]]
            return _platform_routes(event, aliased_parts, method, ctx, request_id, ip_address)

        if section == "tenant":
            # PATCH /v1/tenant/me — self-service locale update for any authenticated role.
            # Must be checked BEFORE the tenant_admin assert_role below.
            if len(parts) >= 3 and parts[2] == "me" and method == "PATCH":
                return _self_update_profile(event, ctx, request_id, ip_address)

            # GET /v1/tenant/dollar-rate and /v1/tenant/cbm-rate are readable by
            # office and finance staff too (not just tenant_admin): the China packing-list
            # wizard shows a live shipping-price estimate computed from the CBM
            # rate + FX rate, and Finance/Nigeria staff view the active rates.
            # Least-privilege read-only widening — writes (PUT) stay tenant_admin
            # only (the blanket assert below still guards every other method/path).
            if len(parts) == 3 and parts[2] in ("dollar-rate", "cbm-rate") and method == "GET":
                ctx.assert_role(
                    UserRole.TENANT_ADMIN,
                    UserRole.FINANCE_MANAGER,
                    UserRole.ACCOUNTING_STAFF,
                    UserRole.CHINA_OFFICE_STAFF,
                    UserRole.NIGERIA_OFFICE_STAFF,
                )
                return _tenant_admin_routes(event, parts, method, ctx, request_id, ip_address)

            # GET /v1/tenant/config (exact path, read-only) is readable by all
            # staff roles and CUSTOMER (response masks secrets; writes stay tenant_admin only).
            if len(parts) == 3 and parts[2] == "config" and method == "GET":
                ctx.assert_role(*_STAFF_ROLES, UserRole.CUSTOMER)
                return _tenant_admin_routes(event, parts, method, ctx, request_id, ip_address)

            # GET /v1/tenant/users (list only — not create/edit/delete) is
            # readable by finance, nigeria_office_staff, and warehouse_attendant
            # as a name-only lookup (no secrets in the response).
            if len(parts) == 3 and parts[2] == "users" and method == "GET":
                ctx.assert_role(
                    UserRole.TENANT_ADMIN,
                    UserRole.FINANCE_MANAGER,
                    UserRole.ACCOUNTING_STAFF,
                    UserRole.NIGERIA_OFFICE_STAFF,
                    UserRole.WAREHOUSE_ATTENDANT,
                )
                return _tenant_admin_routes(event, parts, method, ctx, request_id, ip_address)

            # GET /v1/tenant/container-capacities (list only) is readable by all
            # staff roles: writes (POST/PATCH/DELETE) stay tenant_admin only.
            if len(parts) == 3 and parts[2] == "container-capacities" and method == "GET":
                ctx.assert_role(*_STAFF_ROLES)
                return _tenant_admin_routes(event, parts, method, ctx, request_id, ip_address)

            # GET /v1/tenant/permissions — server-served role capability matrix (TC-05).
            if len(parts) == 3 and parts[2] == "permissions" and method == "GET":
                ctx.assert_role(*_STAFF_ROLES)
                return _tenant_admin_routes(event, parts, method, ctx, request_id, ip_address)

            # Read-only Finance widening: rates history, charge types (G10), business
            # policies, financial reports, and Money-only audit activity. Every write
            # (PUT/POST/DELETE) still falls through to the tenant_admin assert below.
            if len(parts) == 3 and parts[2] in ("rate-history", "charge-types", "policies", "activity") and method == "GET":
                ctx.assert_role(*_FINANCE_ROLES)
                return _tenant_admin_routes(event, parts, method, ctx, request_id, ip_address)

            if parts[2] == "reports" and len(parts) in (3, 4) and method == "GET":
                report_kind = parts[3] if len(parts) == 4 else None
                if report_kind is None or report_kind in _FINANCE_REPORT_KINDS:
                    ctx.assert_role(*_FINANCE_ROLES)
                    return _tenant_admin_routes(event, parts, method, ctx, request_id, ip_address)

            # GET /v1/tenant/approvals — Finance Manager reviews financial approvals
            # (credit releases, HoF refunds, high-value claims); announcements stay tenant_admin only.
            if len(parts) == 3 and parts[2] == "approvals" and method == "GET":
                ctx.assert_role(*_FINANCE_APPROVER_ROLES)
                return _tenant_admin_routes(event, parts, method, ctx, request_id, ip_address)

            ctx.assert_role(UserRole.TENANT_ADMIN)
            return _tenant_admin_routes(event, parts, method, ctx, request_id, ip_address)

        if section == "customers":
            return _customer_routes(event, parts, method, ctx, request_id, ip_address)

    raise ResourceNotFoundError("route", path)


def _parse_body(event: dict[str, Any]) -> dict[str, Any]:
    raw = event.get("body") or "{}"
    try:
        return json.loads(raw)  # type: ignore[no-any-return]
    except json.JSONDecodeError:
        return {}


def _query_dict(event: dict[str, Any], model: Any) -> dict[str, Any]:
    """The query-string values a query model declares, blanks left out (the model validates them)."""
    params = event.get("queryStringParameters") or {}
    return {name: params[name] for name in model.model_fields if params.get(name) not in (None, "")}


def _qp(event: dict[str, Any], key: str, default: Any = None) -> Any:
    return (event.get("queryStringParameters") or {}).get(key, default)


# ---------------------------------------------------------------------------
# Self-service profile (any authenticated role)
# ---------------------------------------------------------------------------


def _self_update_profile(
    event: dict[str, Any],
    ctx: Any,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    """PATCH /v1/tenant/me — let any authenticated user update their own locale."""
    from shared.exceptions import ValidationError

    body = _parse_body(event)
    locale = body.get("locale")
    if locale is None:
        raise ValidationError(
            "Request validation failed",
            field_errors={"locale": "locale is required"},
        )
    # Resolve caller's tenant_user record from their Cognito sub
    user = service.get_user_by_cognito_sub(ctx.tenant_id, ctx.user_id)
    result = service.update_user(
        ctx.tenant_id,
        str(user["id"]),
        {"locale": locale},
        actor_id=ctx.user_id,
        actor_role=ctx.role.value,
        ip_address=ip_address,
    )
    return success(result, request_id=request_id)


# ---------------------------------------------------------------------------
# Public routes (no auth)
# ---------------------------------------------------------------------------


def _handle_self_register(
    event: dict[str, Any],
    request_id: str,
    ip_address: str | None,
    slug: str | None,
) -> dict[str, Any]:
    """POST /v1/register/{slug} (or legacy POST /v1/register) — customer self-registration (no JWT)."""
    try:
        rate_limit.hit_for_client(rate_limit.REGISTER_IP, event)
        body = _parse_body(event)
        req = parse_validated(CustomerRegistrationRequest, body)
        host = (event.get("headers") or {}).get("host") or (event.get("headers") or {}).get("Host", "")
        service.self_register_customer(req, slug=slug, host=host, request_id=request_id, ip_address=ip_address)
        # The same answer whether the email was new or already had an account: see self_register_customer.
        return accepted({"status": "received"}, request_id=request_id)
    except LogisticsBaseError as exc:
        path = (event.get("requestContext", {}).get("http", {}) or {}).get("path", "/v1/register")
        return error_response(exc, instance=path, request_id=request_id)
    except Exception:
        logger.exception("Unhandled error in self-register")
        return error_response(
            LogisticsBaseError("Internal server error", "INTERNAL_ERROR", 500),
            instance="/v1/register",
            request_id=request_id,
        )


def _handle_get_invite(token: str, request_id: str) -> dict[str, Any]:
    """GET /v1/invites/{token} — public preview (no JWT) for the claim page."""
    try:
        result = service.get_customer_invite_public(token)
        return success(result, request_id=request_id)
    except LogisticsBaseError as exc:
        return error_response(exc, instance=f"/v1/invites/{token}", request_id=request_id)
    except Exception:
        logger.exception("Unhandled error resolving invite")
        return error_response(
            LogisticsBaseError("Internal server error", "INTERNAL_ERROR", 500),
            instance=f"/v1/invites/{token}",
            request_id=request_id,
        )


def _handle_accept_invite(
    event: dict[str, Any],
    token: str,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    """POST /v1/invites/{token}/accept — public (no JWT) claim of an invite."""
    try:
        body = _parse_body(event)
        req = parse_validated(AcceptCustomerInviteRequest, body)
        result = service.accept_customer_invite(token, req, ip_address=ip_address)
        return success(result, request_id=request_id)
    except LogisticsBaseError as exc:
        return error_response(exc, instance=f"/v1/invites/{token}/accept", request_id=request_id)
    except Exception:
        logger.exception("Unhandled error accepting invite")
        return error_response(
            LogisticsBaseError("Internal server error", "INTERNAL_ERROR", 500),
            instance=f"/v1/invites/{token}/accept",
            request_id=request_id,
        )


def _handle_get_activation(token: str, request_id: str) -> dict[str, Any]:
    """GET /v1/activate/{token} — public preview (no JWT) for the set-password page."""
    try:
        return success(service.get_activation_preview(token), request_id=request_id)
    except LogisticsBaseError as exc:
        return error_response(exc, instance=f"/v1/activate/{token}", request_id=request_id)
    except Exception:
        logger.exception("Unhandled error resolving activation")
        return error_response(
            LogisticsBaseError("Internal server error", "INTERNAL_ERROR", 500),
            instance=f"/v1/activate/{token}",
            request_id=request_id,
        )


def _handle_activate_account(
    event: dict[str, Any],
    token: str,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    """POST /v1/activate/{token} — public (no JWT): set the user's chosen password."""
    try:
        req = parse_validated(ActivateAccountRequest, _parse_body(event))
        return success(service.activate_account(token, req.password), request_id=request_id)
    except LogisticsBaseError as exc:
        return error_response(exc, instance=f"/v1/activate/{token}", request_id=request_id)
    except Exception:
        logger.exception("Unhandled error activating account")
        return error_response(
            LogisticsBaseError("Internal server error", "INTERNAL_ERROR", 500),
            instance=f"/v1/activate/{token}",
            request_id=request_id,
        )


def _handle_create_onboarding_request(event: dict[str, Any], request_id: str, ip_address: str | None) -> dict[str, Any]:
    """POST /v1/onboarding-requests — a shipping COMPANY requests onboarding (no JWT).

    Records a lead only; no account or tenant is created (that's customer sign-up's
    job, deliberately kept separate). A platform admin provisions it later.
    """
    try:
        rate_limit.hit_for_client(rate_limit.ONBOARDING_IP, event)
        req = parse_validated(CreateOnboardingRequest, _parse_body(event))
        result = service.create_onboarding_request(req, request_id=request_id, ip_address=ip_address)
        return created(result, location=f"/v1/platform/onboarding-requests/{result['id']}", request_id=request_id)
    except LogisticsBaseError as exc:
        return error_response(exc, instance="/v1/onboarding-requests", request_id=request_id)
    except Exception:
        logger.exception("Unhandled error creating onboarding request")
        return error_response(
            LogisticsBaseError("Internal server error", "INTERNAL_ERROR", 500),
            instance="/v1/onboarding-requests",
            request_id=request_id,
        )


# ---------------------------------------------------------------------------
# Platform admin routes  /v1/platform/...
# ---------------------------------------------------------------------------


def _is_uuid(value: str | None) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


def _platform_routes(
    event: dict[str, Any],
    parts: list[str],
    method: str,
    ctx: Any,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    # parts: ["v1", "platform", <resource>, ...]
    resource = parts[2] if len(parts) > 2 else ""

    # Every platform route asks the caller's directory role for one permission (platform audit Phase 1, C-28).
    ctx.assert_platform_permission(_required_platform_permission(method, parts))

    if resource in ("me", "auth", "admins", "approvals"):
        return _platform_security_routes(event, parts, method, ctx, request_id, ip_address)

    # GET /v1/platform/overview — KPIs, attention queue and 90-day trends in one call (platform audit Phase 2a)
    if resource == "overview" and method == "GET":
        return success(overview.get_overview(), request_id=request_id)

    # GET /v1/platform/metrics?metric=&days=&tenant_id= — one tenant metric per day
    if resource == "metrics" and method == "GET":
        series_query = parse_validated(MetricSeriesQuery, {k: v for k in ("metric", "days", "tenant_id") if (v := _qp(event, k))})
        series = overview.get_metric_series(series_query.metric, series_query.days, series_query.tenant_id)
        return success(series, request_id=request_id)

    # GET /v1/platform/dashboard
    if resource == "dashboard" and method == "GET":
        data = service.get_platform_dashboard()
        return success(data, request_id=request_id)

    # GET /v1/platform/audit-log?tenant_id=&action=&actor=&date_from=&date_to=&q= (date range, actor and search since
    # Phase 5a, C-31) and GET /v1/platform/audit-log/export (CSV, formulas neutralised, the export itself audited)
    if resource == "audit-log" and method == "GET":
        audit_query = parse_validated(PlatformAuditQuery, _query_dict(event, PlatformAuditQuery))
        if len(parts) == 4 and parts[3] == "export":
            content = platform_security_views.export_audit_csv(ctx, audit_query.filters(), ip_address=ip_address)
            return csv_file(content, f"shipx-platform-audit-{time.strftime('%Y-%m-%d')}.csv", request_id=request_id)
        if len(parts) == 3:
            cursor, limit = parse_pagination_params(event.get("queryStringParameters"), default_limit=50)
            page, next_cursor, has_more = service.list_platform_audit_log(limit=limit, cursor=cursor, **audit_query.filters())
            return paginated(page, next_cursor, has_more, request_id=request_id)

    # GET /v1/platform/security-events[?kind=&tenant_id=&date_from=&date_to=&ip=] and …/summary (Phase 5a, C-32)
    if resource == "security-events" and method == "GET":
        if len(parts) == 4 and parts[3] == "summary":
            return success(platform_security_views.summary(), request_id=request_id)
        if len(parts) == 3:
            events_query = parse_validated(SecurityEventQuery, _query_dict(event, SecurityEventQuery))
            cursor, limit = parse_pagination_params(event.get("queryStringParameters"), default_limit=50)
            page, next_cursor, has_more = platform_security_views.list_events(
                limit=limit,
                cursor=cursor,
                kind=events_query.kind,
                tenant_id=str(events_query.tenant_id) if events_query.tenant_id else None,
                date_from=events_query.date_from,
                date_to=events_query.date_to,
                ip_address=events_query.ip,
            )
            return paginated(page, next_cursor, has_more, request_id=request_id)

    # /v1/platform/onboarding-requests[/{id}] — shipping-company onboarding leads
    # Owner, next step, notes, age in stage and the pipeline's numbers since Phase 5b (C-27).
    if resource == "onboarding-requests":
        req_id = parts[3] if len(parts) > 3 else None
        sub = parts[4] if len(parts) > 4 else None
        if method == "GET" and req_id is None:
            status_filter = _qp(event, "status") or None
            if status_filter and status_filter not in ("new", "contacted", "approved", "rejected", "provisioned"):
                raise ValidationError("Unknown status", field_errors={"status": "Unknown status"})
            return success(onboarding_pipeline.list_requests(status=status_filter), request_id=request_id)
        if method == "GET" and req_id == "pipeline" and sub is None:
            return success(onboarding_pipeline.pipeline(), request_id=request_id)
        if req_id and not _is_uuid(req_id):
            raise ResourceNotFoundError("onboarding_request", req_id)
        if method == "GET" and req_id and sub is None:
            return success(onboarding_pipeline.get_request(req_id), request_id=request_id)
        if method == "PATCH" and req_id and sub is None:
            update_body = parse_validated(UpdateOnboardingRequest, _parse_body(event))
            return success(onboarding_pipeline.update(ctx, req_id, update_body, ip_address=ip_address), request_id=request_id)
        if req_id and sub == "notes" and len(parts) == 5:
            if method == "GET":
                return success(onboarding_pipeline.list_notes(req_id), request_id=request_id)
            if method == "POST":
                note_body = parse_validated(AddOnboardingNoteRequest, _parse_body(event))
                return created(
                    onboarding_pipeline.add_note(ctx, req_id, note_body.body, ip_address=ip_address),
                    location=f"/v1/platform/onboarding-requests/{req_id}/notes",
                    request_id=request_id,
                )

    # GET /v1/platform/data-requests?kind=&tenant_id=&date_from=&date_to= — GDPR exports and erasures, tenant exports and
    # deletions across tenants, in one list (Phase 5b, C-33)
    if resource == "data-requests" and method == "GET" and len(parts) == 3:
        data_query = parse_validated(DataRequestQuery, _query_dict(event, DataRequestQuery))
        return success(
            data_requests.list_requests(
                kind=data_query.kind,
                tenant_id=str(data_query.tenant_id) if data_query.tenant_id else None,
                date_from=data_query.date_from,
                date_to=data_query.date_to,
            ),
            request_id=request_id,
        )

    # GET /v1/platform/plans · PUT /v1/platform/plans/{tier}
    if resource == "plans":
        tier = parts[3] if len(parts) > 3 else None
        if method == "GET" and tier is None:
            return success(service.get_plans(), request_id=request_id)
        if method == "PUT" and tier and len(parts) == 4:
            body = _parse_body(event)
            data = service.update_plan(
                tier, body, actor_id=ctx.user_id, ip_address=ip_address, platform_user_id=ctx.platform_user_id
            )
            return success(data, request_id=request_id)
        # POST /v1/platform/plans/{tier}/move-subscribers — every tenant on an older version moves to the current one
        if method == "POST" and tier and len(parts) == 5 and parts[4] == "move-subscribers":
            step_up.require_step_up(event, ctx)
            return success(
                plan_catalog.move_subscribers(tier, actor_id=ctx.user_id, ip_address=ip_address), request_id=request_id
            )

    # GET /v1/platform/plan-versions, POST /v1/platform/plan-versions/{tier} — the plan catalogue (Phase 4a, C-12)
    if resource == "plan-versions":
        tier = parts[3] if len(parts) > 3 else None
        if method == "GET" and tier is None:
            return success(plan_catalog.list_catalog(), request_id=request_id)
        if method == "POST" and tier and len(parts) == 4:
            version_body = parse_validated(PlanVersionRequest, _parse_body(event))
            step_up.require_step_up(event, ctx)
            outcome = plan_catalog.request_version(
                ctx, tier, version_body.changes(), confirm=version_body.confirm, ip_address=ip_address
            )
            return success(outcome, status_code=200 if outcome["outcome"] == "executed" else 202, request_id=request_id)

    # /v1/platform/notification-templates[/{event_type}/{channel}] — ShipX's default templates (Phase 5c, C-35)
    if resource == "notification-templates":
        event_type = parts[3] if len(parts) > 3 else None
        channel = parts[4] if len(parts) > 4 else None
        if event_type is None and method == "GET":
            return success(notification_defaults.list_platform(), request_id=request_id)
        if event_type and channel and len(parts) == 5:
            if method == "PUT":
                template_body = parse_validated(PlatformNotificationTemplateRequest, _parse_body(event))
                return success(
                    notification_defaults.set_platform(
                        ctx, event_type, channel, template_body.template_body, template_body.subject, ip_address=ip_address
                    ),
                    request_id=request_id,
                )
            if method == "DELETE":
                return success(
                    notification_defaults.reset_platform(ctx, event_type, channel, ip_address=ip_address),
                    request_id=request_id,
                )

    # GET /v1/platform/overrides?expiring_days= — the overrides register across tenants (Phase 4c, C-15)
    if resource == "overrides" and method == "GET" and len(parts) == 3:
        register_query = parse_validated(
            OverrideRegisterQuery, {k: v for k, v in {"expiring_days": _qp(event, "expiring_days")}.items() if v}
        )
        return success(limit_overrides.register(expiring_days=register_query.expiring_days), request_id=request_id)

    # /v1/platform/feature-flags[/{key}] — the flag catalogue (Phase 4c, C-16)
    if resource == "feature-flags":
        return _feature_flag_routes(event, parts, method, ctx, request_id, ip_address)

    # GET /v1/platform/revenue — MRR, ARR, churn, subscriptions by plan, open invoices (Phase 4a, C-13)
    if resource == "revenue" and method == "GET" and len(parts) == 3:
        return success(subscriptions.revenue_summary(), request_id=request_id)

    # /v1/platform/maintenance-windows[/{id}/cancel|end] and /v1/platform/announcements[/{id}/withdraw] (Phase 3b)
    if resource in ("maintenance-windows", "announcements"):
        return _maintenance_and_announcement_routes(event, parts, method, ctx, request_id, ip_address)

    # /v1/platform/ops/* — Operations: status, scheduled jobs, notification delivery (platform audit Phase 3a)
    if resource == "ops":
        return _ops_routes(event, parts, method, ctx, request_id, ip_address)

    # /v1/platform/settings[/{kind}-gateway[/test]]
    if resource == "settings":
        sub = parts[3] if len(parts) > 3 else None  # "sms-gateway" | "gateways" | None
        sub_action = parts[4] if len(parts) > 4 else None  # "test"

        # GET /v1/platform/settings/gateways — all three, secrets masked
        if sub == "gateways" and method == "GET":
            return success(service.get_gateway_settings(), request_id=request_id)

        # PUT /v1/platform/settings/{sms|whatsapp|email}-gateway (+ POST …/test)
        if sub and sub.endswith("-gateway"):
            kind = sub.removesuffix("-gateway")
            if sub_action == "test" and method == "POST":
                # A real send through the provider that delivers this channel, to a destination the admin typed
                # (platform audit Phase 3a, C-20); it was a field check before.
                test = parse_validated(GatewayTestRequest, _parse_body(event))
                return success(gateway_test.send_test(ctx, kind, test.destination, ip_address=ip_address), request_id=request_id)
            if sub_action is None and method == "PUT":
                body = _parse_body(event)
                confirm = body.pop("confirm", None)
                plain, secrets = platform.split_gateway_update(kind, body)
                if secrets:
                    # A new provider key needs re-authentication and a second admin (decision D4).
                    step_up.require_step_up(event, ctx)
                    protected = approvals.ProtectedAction(
                        action=approvals.ApprovalAction.GATEWAY_SECRET_CHANGE,
                        target_label=kind,
                        summary=f"Change the {kind} gateway's secret",
                        confirm_text=kind,
                        payload={"kind": kind, "body": plain, "secret_fields": sorted(secrets)},
                        secret=secrets,
                    )
                    return _protected_response(ctx, protected, confirm, ip_address, request_id)
                data = service.update_gateway_settings(kind, body, actor_id=ctx.user_id, ip_address=ip_address)
                return success(data, request_id=request_id)

        if sub is None and method == "GET":
            data = service.get_platform_settings()
            return success(data, request_id=request_id)
        if sub is None and method == "PUT":
            body = _parse_body(event)
            confirm = body.pop("confirm", None)
            if body.get("maintenance_mode") is True and not service.get_platform_settings().get("maintenance_mode"):
                # Turning maintenance on takes every tenant offline: re-authentication and a second admin (D4).
                if set(body) != {"maintenance_mode"}:
                    raise ValidationError(
                        "Turn maintenance mode on by itself, then save the other settings.",
                        field_errors={"maintenance_mode": "Save on its own"},
                    )
                step_up.require_step_up(event, ctx)
                protected = approvals.ProtectedAction(
                    action=approvals.ApprovalAction.MAINTENANCE_ON,
                    target_label="maintenance_mode",
                    summary="Turn maintenance mode on for every tenant",
                    confirm_text="maintenance",
                )
                return _protected_response(ctx, protected, confirm, ip_address, request_id)
            data = service.update_platform_settings(body, actor_id=ctx.user_id, ip_address=ip_address)
            return success(data, request_id=request_id)

    # GET /v1/platform/lookup?q= — which tenant holds this email, tracking code, invoice or release note (Phase 3c)
    if resource == "lookup" and method == "GET" and len(parts) == 3:
        lookup_query = parse_validated(PlatformLookupQuery, {k: v for k in ("q",) if (v := _qp(event, k))})
        return success(lookup.find(ctx, lookup_query.q, ip_address=ip_address), request_id=request_id)

    # /v1/platform/impersonation[/{session_id}]
    if resource == "impersonation":
        session_id = parts[3] if len(parts) > 3 else None
        # GET /v1/platform/impersonation?active=true — support sessions across every tenant (Phase 3c, C-23)
        if session_id is None and method == "GET":
            list_query = parse_validated(ImpersonationListQuery, {k: v for k in ("active", "limit") if (v := _qp(event, k))})
            sessions = impersonation.list_sessions(active_only=list_query.active, limit=list_query.limit)
            return success(sessions, request_id=request_id)
        if session_id is not None:
            try:
                uuid.UUID(session_id)
            except ValueError:
                raise ResourceNotFoundError("impersonation_session", session_id) from None
        # GET /v1/platform/impersonation/{session_id}/access — what the session opened (impersonation audit IM-09)
        if session_id and len(parts) == 5 and parts[4] == "access" and method == "GET":
            return success(support_session.list_access(session_id), request_id=request_id)
        # DELETE /v1/platform/impersonation/{session_id}[?reason=abandoned] — end a session; any platform admin may end
        # anyone's. The console sends reason=abandoned for one a page reload left open (IM-13).
        if session_id and len(parts) == 4 and method == "DELETE":
            end_query = parse_validated(EndImpersonationQuery, {k: v for k in ("reason",) if (v := _qp(event, k))})
            result = impersonation.end_impersonation(
                session_id=session_id,
                platform_admin_id=ctx.user_id,
                end_reason=end_query.reason,
                ip_address=ip_address,
                ended_by=ctx.platform_user_id,
            )
            return success(result, request_id=request_id)

    # /v1/platform/tenants[/{id}[/suspend|activate|impersonate]]
    if resource == "tenants":
        tenant_id = parts[3] if len(parts) > 3 else None
        action = parts[4] if len(parts) > 4 else None

        if not tenant_id:
            # POST /v1/platform/tenants
            if method == "POST":
                body = _parse_body(event)
                req = parse_validated(CreateTenantRequest, body)
                result = service.create_tenant(
                    req,
                    actor_id=ctx.user_id,
                    request_id=request_id,
                    ip_address=ip_address,
                )
                tenant_id_new = str(result["tenant"]["id"])
                return created(
                    result,
                    location=f"/v1/platform/tenants/{tenant_id_new}",
                    request_id=request_id,
                )
            # GET /v1/platform/tenants?status=&tier=&q=&health=&factor=&billing=&sort=&direction=&cursor=&limit=
            # Paginated (audit PA-02); health, usage columns, sort and saved views since Phase 2a.
            if method == "GET":
                cursor, limit = parse_pagination_params(event.get("queryStringParameters"), default_limit=50)
                filters = _tenant_list_query(event)
                page, next_cursor, has_more, total = service.list_tenants(
                    limit=limit,
                    cursor=cursor,
                    status=filters.status,
                    tier=filters.tier,
                    q=filters.q,
                    health=filters.health,
                    factor=filters.factor,
                    billing=filters.billing,
                    sort=filters.sort.value,
                    direction=filters.direction,
                )
                return paginated(page, next_cursor, has_more, total_count=total, request_id=request_id)

        elif tenant_id == "export" and action is None and method == "GET":
            # GET /v1/platform/tenants/export — the list's rows for its filters as CSV (up to 5,000)
            filters = _tenant_list_query(event)
            content = tenants.export_tenants_csv(
                filters.status, filters.tier, filters.q, filters.health, filters.factor, filters.billing
            )
            return csv_file(content, f"shipx-tenants-{time.strftime('%Y-%m-%d')}.csv", request_id=request_id)

        else:
            if action in _TENANT_360_ACTIONS:
                return _tenant_360_routes(event, parts, method, ctx, request_id, ip_address)

            # Subscription and invoices (Phase 4a, C-13): GET …/subscription; POST …/invoices; POST …/invoices/{id}/paid|void
            # Trials and dunning (Phase 4b): POST …/subscription/convert|extend-trial; POST …/dunning/propose-suspension
            if action in ("subscription", "invoices", "dunning"):
                return _subscription_routes(event, parts, method, ctx, tenant_id, request_id, ip_address)

            # PATCH /v1/platform/tenants/{id}/suspend — body {category, reason, effective_at?, notify_tenant?}
            # Returns {"tenant", "suspension"}; an effective_at in the future schedules it (Phase 2b, C-05).
            if action == "suspend" and method == "PATCH":
                body = _parse_body(event)
                req = parse_validated(SuspendTenantRequest, body)
                # Takes the whole tenant offline, now or later: re-authenticate first (C-29).
                step_up.require_step_up(event, ctx)
                result = service.suspend_tenant(
                    tenant_id,
                    req.reason,
                    actor_id=ctx.user_id,
                    ip_address=ip_address,
                    category=req.category,
                    effective_at=req.effective_at,
                    notify_tenant=req.notify_tenant,
                    platform_user_id=ctx.platform_user_id,
                )
                return success(result, request_id=request_id)

            # DELETE /v1/platform/tenants/{id}/suspension — cancel a scheduled suspension before it starts
            if action == "suspension" and method == "DELETE":
                result = service.cancel_scheduled_suspension(
                    tenant_id, actor_id=ctx.user_id, ip_address=ip_address, platform_user_id=ctx.platform_user_id
                )
                return success(result, request_id=request_id)

            # PATCH /v1/platform/tenants/{id}/activate
            if action == "activate" and method == "PATCH":
                result = service.activate_tenant(
                    tenant_id, actor_id=ctx.user_id, ip_address=ip_address, platform_user_id=ctx.platform_user_id
                )
                return success(result, request_id=request_id)

            # PATCH /v1/platform/tenants/{id}/reactivate
            if action == "reactivate" and method == "PATCH":
                result = service.reactivate_tenant(tenant_id, actor_id=ctx.user_id, ip_address=ip_address)
                return success(result, request_id=request_id)

            # /v1/platform/tenants/{id}/offboarding-export[/link] — the tenant's data export (audit BE-10)
            if action == "offboarding-export":
                if not _is_uuid(tenant_id):
                    raise ResourceNotFoundError("tenant", tenant_id or "")
                export_action = parts[5] if len(parts) > 5 else None
                if export_action is None and method == "GET":
                    return success(service.get_offboarding_export(tenant_id), request_id=request_id)
                if export_action is None and method == "POST":
                    result = service.queue_offboarding_export(tenant_id, actor_id=ctx.user_id, ip_address=ip_address)
                    return success(result, request_id=request_id)
                if export_action == "link" and method == "POST":
                    result = service.create_offboarding_export_link(tenant_id, actor_id=ctx.user_id, ip_address=ip_address)
                    return success(result, request_id=request_id)

            # POST /v1/platform/tenants/{id}/users/{user_id}/resend-invite | reset-password | sign-out — body {reason}
            # Tenant admin recovery (Phase 2c, C-24): tenant admins only, re-authentication first, audited both sides.
            if action == "users" and method == "POST" and len(parts) == 7:
                user_id, verb = parts[5], parts[6]
                if not _is_uuid(tenant_id):
                    raise ResourceNotFoundError("tenant", tenant_id or "")
                if not _is_uuid(user_id):
                    raise ResourceNotFoundError("user", user_id)
                try:
                    recovery = admin_recovery.RecoveryAction(verb)
                except ValueError:
                    raise ResourceNotFoundError("route", "/".join(parts)) from None
                recovery_req = parse_validated(TenantAdminRecoveryRequest, _parse_body(event))
                step_up.require_step_up(event, ctx)
                result = admin_recovery.recover_tenant_admin(
                    tenant_id, user_id, recovery, reason=recovery_req.reason, actor_id=ctx.user_id, ip_address=ip_address
                )
                return success(result, request_id=request_id)

            # POST /v1/platform/tenants/{id}/transfer-admin — body {to_user_id, from_user_id?, deactivate_previous?,
            # reason, confirm?}: re-authentication and a second admin (decision D4); 202 while it waits, 200 when it ran.
            if action == "transfer-admin" and method == "POST":
                if not _is_uuid(tenant_id):
                    raise ResourceNotFoundError("tenant", tenant_id or "")
                transfer_req = parse_validated(TransferTenantAdminRequest, _parse_body(event))
                step_up.require_step_up(event, ctx)
                outcome = admin_recovery.request_admin_transfer(ctx, tenant_id, transfer_req, ip_address)
                status_code = 200 if outcome["outcome"] == "executed" else 202
                return success(outcome, status_code=status_code, request_id=request_id)

            # GET /v1/platform/tenants/{id}/users — staff users of that tenant
            if action == "users" and method == "GET":
                return success(service.list_users(tenant_id), request_id=request_id)

            # GET /v1/platform/tenants/{id}/config — read-only config view
            if action == "config" and method == "GET":
                return success(service.get_tenant_config(tenant_id), request_id=request_id)

            # Overrides register and a tenant's feature flags (Phase 4c, C-15, C-16). The overrides replace
            # POST …/quota-override (a setting with no reason or expiry), removed with migration 092.
            if action in ("overrides", "features"):
                return _overrides_and_flags_routes(event, parts, method, ctx, tenant_id, request_id, ip_address)

            # POST /v1/platform/tenants/{id}/impersonate — start impersonation session
            if action == "impersonate" and method == "POST":
                # Entering a tenant's data is the most sensitive platform action, so it needs a fresh
                # re-authentication like the other destructive actions (impersonation audit IM-04, IMD-3).
                step_up.require_step_up(event, ctx)
                # A stated reason, and an optional support ticket, for every session (Phase 3c, decision D5).
                start = parse_validated(StartImpersonationRequest, _parse_body(event))
                result = impersonation.start_impersonation(
                    platform_admin_id=ctx.user_id,
                    target_tenant_id=tenant_id,
                    ip_address=ip_address,
                    reason=start.reason,
                    ticket_ref=start.ticket_ref,
                    platform_user_id=ctx.platform_user_id,
                )
                return created(result, location=f"/v1/platform/impersonation/{result['session_id']}", request_id=request_id)

            if action is None:
                # GET /v1/platform/tenants/{id}
                if method == "GET":
                    return success(service.get_tenant(tenant_id), request_id=request_id)

                # PATCH /v1/platform/tenants/{id}
                if method == "PATCH":
                    body = _parse_body(event)
                    req = parse_validated(UpdateTenantRequest, body)
                    result = service.update_tenant(tenant_id, req, actor_id=ctx.user_id, ip_address=ip_address)
                    return success(result, request_id=request_id)

                # DELETE /v1/platform/tenants/{id} — body {"reason", "confirm"?}: re-authentication and a second
                # admin (decision D4); a sole admin's offboarding runs 24 hours later unless cancelled.
                if method == "DELETE":
                    offboard_req = parse_validated(OffboardTenantRequest, _parse_body(event))
                    step_up.require_step_up(event, ctx)
                    tenant = service.get_tenant(tenant_id)
                    if tenant["status"] == "offboarded":
                        raise BusinessRuleViolationError("Tenant is already offboarded")
                    protected = approvals.ProtectedAction(
                        action=approvals.ApprovalAction.OFFBOARD_TENANT,
                        target_label=str(tenant["id"]),
                        target_tenant_id=str(tenant["id"]),
                        summary=f"Offboard {tenant['company_name']}",
                        confirm_text=str(tenant["slug"]),
                        payload={"tenant_id": str(tenant["id"]), "reason": offboard_req.reason},
                        reason=offboard_req.reason,
                    )
                    return _protected_response(ctx, protected, offboard_req.confirm, ip_address, request_id)

    raise ResourceNotFoundError("route", "/".join(parts))


# ---------------------------------------------------------------------------
# Tenant 360: summary, suspensions, support sessions, notes and contacts (platform audit Phase 2b)
# ---------------------------------------------------------------------------

_TENANT_360_ACTIONS = frozenset({"summary", "suspensions", "impersonation-sessions", "notes", "contacts"})


def _tenant_360_routes(
    event: dict[str, Any],
    parts: list[str],
    method: str,
    ctx: Any,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    # parts: ["v1", "platform", "tenants", <tenant_id>, <action>, <item_id>?]
    tenant_id = parts[3]
    action = parts[4]
    item_id = parts[5] if len(parts) > 5 else None
    if not _is_uuid(tenant_id):
        raise ResourceNotFoundError("tenant", tenant_id)
    if item_id is not None and not _is_uuid(item_id):
        raise ResourceNotFoundError(action.rstrip("s"), item_id)

    if item_id is None and method == "GET":
        # GET /v1/platform/tenants/{id}/summary | suspensions | impersonation-sessions | notes | contacts
        readers: dict[str, Callable[[str], Any]] = {
            "summary": tenant360.get_summary,
            "suspensions": service.list_suspensions,
            "impersonation-sessions": tenant360.list_impersonation_sessions,
            "notes": tenant_support.list_notes,
            "contacts": tenant_support.list_contacts,
        }
        return success(readers[action](tenant_id), request_id=request_id)

    if action == "notes":
        if item_id is None and method == "POST":
            note_req = parse_validated(CreateTenantNoteRequest, _parse_body(event))
            note = tenant_support.add_note(tenant_id, note_req, ctx, ip_address)
            return created(note, location=f"/v1/platform/tenants/{tenant_id}/notes/{note['id']}", request_id=request_id)
        if item_id and method == "PATCH":
            note_update = parse_validated(UpdateTenantNoteRequest, _parse_body(event))
            return success(tenant_support.update_note(tenant_id, item_id, note_update, ctx, ip_address), request_id=request_id)
        if item_id and method == "DELETE":
            return success(tenant_support.delete_note(tenant_id, item_id, ctx, ip_address), request_id=request_id)

    if action == "contacts":
        if item_id is None and method == "POST":
            contact_req = parse_validated(CreateTenantContactRequest, _parse_body(event))
            contact = tenant_support.add_contact(tenant_id, contact_req, ctx, ip_address)
            location = f"/v1/platform/tenants/{tenant_id}/contacts/{contact['id']}"
            return created(contact, location=location, request_id=request_id)
        if item_id and method == "PATCH":
            contact_update = parse_validated(UpdateTenantContactRequest, _parse_body(event))
            result = tenant_support.update_contact(tenant_id, item_id, contact_update, ctx, ip_address)
            return success(result, request_id=request_id)
        if item_id and method == "DELETE":
            return success(tenant_support.remove_contact(tenant_id, item_id, ctx, ip_address), request_id=request_id)

    raise ResourceNotFoundError("route", "/".join(parts))


# ---------------------------------------------------------------------------
# Platform security: the caller, step-up, the admin directory and approvals (platform audit Phase 1)
# ---------------------------------------------------------------------------

_PLATFORM_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _tenant_list_query(event: dict[str, Any]) -> TenantListQuery:
    """The tenant list's filters and sort from the query string (shared by the list and its CSV export)."""
    keys = ("status", "tier", "q", "health", "factor", "sort", "direction")
    query: TenantListQuery = parse_validated(TenantListQuery, {k: v for k in keys if (v := _qp(event, k))})
    return query


def _required_platform_permission(method: str, parts: list[str]) -> PlatformPermission:
    """The one permission a platform route needs. Reads need READ; each write names its own.

    Unknown writes need ADMINS, the narrowest grant, so a route added without an entry here is owner-only until it is
    given one (fail-closed).
    """
    resource = parts[2] if len(parts) > 2 else ""
    action = parts[4] if len(parts) > 4 else None
    if resource == "auth":  # re-authenticating is open to every platform role
        return PlatformPermission.READ
    if resource == "lookup":  # finding which tenant holds a person or record is a support task (C-25)
        return PlatformPermission.SUPPORT
    if method in _PLATFORM_READ_METHODS:
        return PlatformPermission.READ
    if resource == "impersonation":  # ending a support session is a safety stop, open to every platform role (C-23)
        return PlatformPermission.READ
    if resource == "approvals":
        verb = parts[4] if len(parts) > 4 else None
        # Cancel is checked in approvals.cancel (requester or owner); approve and reject need APPROVE.
        return PlatformPermission.READ if verb == "cancel" else PlatformPermission.APPROVE
    if resource == "tenants":
        if action == "impersonate":
            return PlatformPermission.SUPPORT
        if action in ("overrides", "features"):  # the overrides register and per-tenant flags (Phase 4c)
            return PlatformPermission.PLANS
        if action in ("notes", "contacts"):  # Tenant 360 Support tab (Phase 2b)
            return PlatformPermission.SUPPORT
        if action == "users":  # tenant admin recovery: resend invite, reset password, sign out (Phase 2c)
            return PlatformPermission.SUPPORT
        if action in ("invoices", "subscription"):  # invoices (Phase 4a); converting or extending a trial (Phase 4b)
            return PlatformPermission.PLANS
        # "dunning" (proposing a non-payment suspension, Phase 4b) falls through to TENANT_LIFECYCLE, like suspending.
        return PlatformPermission.TENANT_LIFECYCLE
    return {
        "admins": PlatformPermission.ADMINS,
        "plans": PlatformPermission.PLANS,
        "plan-versions": PlatformPermission.PLANS,  # Phase 4a
        "overrides": PlatformPermission.PLANS,  # Phase 4c (the register itself is a GET: read)
        "feature-flags": PlatformPermission.PLANS,  # Phase 4c
        "notification-templates": PlatformPermission.SETTINGS,  # Phase 5c: ShipX's default templates
        "settings": PlatformPermission.SETTINGS,
        "ops": PlatformPermission.SETTINGS,  # starting a job run (Phase 3a); every ops read needs READ only
        "maintenance-windows": PlatformPermission.SETTINGS,  # Phase 3b
        "announcements": PlatformPermission.SETTINGS,  # Phase 3b
        "impersonation": PlatformPermission.SUPPORT,
        "onboarding-requests": PlatformPermission.SUPPORT,
    }.get(resource, PlatformPermission.ADMINS)


def _overrides_and_flags_routes(
    event: dict[str, Any],
    parts: list[str],
    method: str,
    ctx: Any,
    tenant_id: str,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    """A tenant's limit overrides and feature flags (platform audit Phase 4c)."""
    action = parts[4]
    if action == "overrides":
        if method == "GET" and len(parts) == 5:
            return success(limit_overrides.list_for_tenant(tenant_id), request_id=request_id)
        if method == "POST" and len(parts) == 5:
            add_body = parse_validated(AddLimitOverrideRequest, _parse_body(event))
            return created(
                limit_overrides.add(ctx, tenant_id, add_body, ip_address=ip_address),
                location=f"/v1/platform/tenants/{tenant_id}/overrides",
                request_id=request_id,
            )
        if method == "POST" and len(parts) == 7 and parts[6] == "remove":
            if not _is_uuid(parts[5]):
                raise ResourceNotFoundError("override", parts[5])
            remove_body = parse_validated(RemoveLimitOverrideRequest, _parse_body(event))
            return success(
                limit_overrides.remove(ctx, tenant_id, parts[5], remove_body.reason, ip_address=ip_address),
                request_id=request_id,
            )
    if action == "features":
        if method == "GET" and len(parts) == 5:
            return success(flags.tenant_flags(tenant_id), request_id=request_id)
        if len(parts) == 6 and method == "PUT":
            set_body = parse_validated(SetTenantFeatureFlagRequest, _parse_body(event))
            return success(
                flags.set_tenant_flag(ctx, tenant_id, parts[5], set_body.enabled, set_body.reason, ip_address=ip_address),
                request_id=request_id,
            )
        if len(parts) == 6 and method == "DELETE":
            return success(flags.clear_tenant_flag(ctx, tenant_id, parts[5], ip_address=ip_address), request_id=request_id)
    raise ResourceNotFoundError("route", "/".join(parts))


def _feature_flag_routes(
    event: dict[str, Any],
    parts: list[str],
    method: str,
    ctx: Any,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    """The feature flag catalogue: list, create, change, delete (platform audit Phase 4c)."""
    key = parts[3] if len(parts) > 3 else None
    if key is None and method == "GET":
        return success(flags.list_flags(), request_id=request_id)
    if key is None and method == "POST":
        create_body = parse_validated(CreateFeatureFlagRequest, _parse_body(event))
        return created(
            flags.create_flag(ctx, create_body, ip_address=ip_address),
            location=f"/v1/platform/feature-flags/{create_body.key}",
            request_id=request_id,
        )
    if key is not None and len(parts) == 4:
        if method == "GET":
            return success(flags.get_flag(key), request_id=request_id)
        if method == "PATCH":
            update_body = parse_validated(UpdateFeatureFlagRequest, _parse_body(event))
            return success(flags.update_flag(ctx, key, update_body, ip_address=ip_address), request_id=request_id)
        if method == "DELETE":
            flags.delete_flag(ctx, key, ip_address=ip_address)
            return no_content(request_id=request_id)
    raise ResourceNotFoundError("route", "/".join(parts))


def _subscription_routes(
    event: dict[str, Any],
    parts: list[str],
    method: str,
    ctx: Any,
    tenant_id: str,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    """A tenant's subscription, its trial, the invoices the platform records for it and their dunning (platform audit
    Phases 4a and 4b)."""
    action = parts[4]
    if action == "subscription" and method == "GET" and len(parts) == 5:
        service.get_tenant(tenant_id)
        data = {"subscription": subscriptions.get_subscription(tenant_id), "invoices": subscriptions.list_invoices(tenant_id)}
        return success(data, request_id=request_id)
    if action == "subscription" and method == "POST" and len(parts) == 6 and parts[5] == "convert":
        convert_body = parse_validated(ConvertTrialRequest, _parse_body(event))
        return success(trials.convert(ctx, tenant_id, convert_body.note, ip_address=ip_address), request_id=request_id)
    if action == "subscription" and method == "POST" and len(parts) == 6 and parts[5] == "extend-trial":
        extend_body = parse_validated(ExtendTrialRequest, _parse_body(event))
        return success(
            trials.extend(ctx, tenant_id, extend_body.trial_ends_at, extend_body.reason, ip_address=ip_address),
            request_id=request_id,
        )
    if action == "dunning" and method == "POST" and len(parts) == 6 and parts[5] == "propose-suspension":
        propose_body = parse_validated(ProposeSuspensionRequest, _parse_body(event))
        # Leads to the tenant being taken offline: re-authenticate first, like suspending (C-29).
        step_up.require_step_up(event, ctx)
        outcome = dunning.propose(ctx, tenant_id, propose_body.reason, confirm=propose_body.confirm, ip_address=ip_address)
        return success(outcome, status_code=200 if outcome["outcome"] == "executed" else 202, request_id=request_id)
    if action == "invoices" and method == "POST" and len(parts) == 5:
        invoice_body = parse_validated(RecordSubscriptionInvoiceRequest, _parse_body(event))
        invoice = subscriptions.record_invoice(ctx, tenant_id, invoice_body, ip_address=ip_address)
        return created(invoice, location=f"/v1/platform/tenants/{tenant_id}/subscription", request_id=request_id)
    if action == "invoices" and method == "POST" and len(parts) == 7 and parts[6] in ("paid", "void"):
        try:
            uuid.UUID(parts[5])
        except ValueError as exc:
            raise ResourceNotFoundError("invoice", parts[5]) from exc
        if parts[6] == "paid":
            paid_body = parse_validated(MarkInvoicePaidRequest, _parse_body(event))
            return success(
                subscriptions.mark_paid(ctx, tenant_id, parts[5], paid_body, ip_address=ip_address), request_id=request_id
            )
        return success(subscriptions.void_invoice(ctx, tenant_id, parts[5], ip_address=ip_address), request_id=request_id)
    raise ResourceNotFoundError("route", "/".join(parts))


def _maintenance_and_announcement_routes(
    event: dict[str, Any],
    parts: list[str],
    method: str,
    ctx: Any,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    """Maintenance windows (schedule needs step-up and approval) and announcements to tenant admins (Phase 3b)."""
    resource = parts[2]
    item = parts[3] if len(parts) > 3 else None
    verb = parts[4] if len(parts) > 4 else None
    if item is not None:
        try:
            uuid.UUID(item)
        except ValueError as exc:
            raise ResourceNotFoundError(resource, item) from exc

    if resource == "maintenance-windows":
        if item is None and method == "GET":
            return success(maintenance_windows.list_windows(), request_id=request_id)
        if item is None and method == "POST":
            body = parse_validated(ScheduleMaintenanceWindowRequest, _parse_body(event))
            step_up.require_step_up(event, ctx)
            outcome = maintenance_windows.request_window(
                ctx,
                starts_at=body.starts_at,
                ends_at=body.ends_at,
                mode=body.mode,
                message=body.message,
                notice_hours=body.notice_hours,
                confirm=body.confirm,
                ip_address=ip_address,
            )
            return success(outcome, status_code=200 if outcome["outcome"] == "executed" else 202, request_id=request_id)
        if item and verb == "cancel" and method == "POST" and len(parts) == 5:
            return success(maintenance_windows.cancel_window(ctx, item, ip_address=ip_address), request_id=request_id)
        if item and verb == "end" and method == "POST" and len(parts) == 5:
            return success(maintenance_windows.end_window(ctx, item, ip_address=ip_address), request_id=request_id)

    if resource == "announcements":
        if item is None and method == "GET":
            return success(announcements.list_announcements(), request_id=request_id)
        if item is None and method == "POST":
            body = parse_validated(CreatePlatformAnnouncementRequest, _parse_body(event))
            created_row = announcements.create_announcement(ctx, body, ip_address=ip_address)
            return created(created_row, location=f"/v1/platform/announcements/{created_row['id']}", request_id=request_id)
        if item and verb == "withdraw" and method == "POST" and len(parts) == 5:
            return success(announcements.withdraw_announcement(ctx, item, ip_address=ip_address), request_id=request_id)

    raise ResourceNotFoundError("route", "/".join(parts))


def _maintenance_status_response(event: dict[str, Any], request_id: str) -> dict[str, Any]:
    """``GET /v1/status/maintenance``: the window in force and the next one, for any caller (no tenant data)."""
    from shared import maintenance

    try:
        rate_limit.hit_for_client(rate_limit.STATUS_IP, event)
        return success(maintenance.public_status(), request_id=request_id)
    except LogisticsBaseError as exc:
        return error_response(exc, request_id=request_id)


def _ops_routes(
    event: dict[str, Any],
    parts: list[str],
    method: str,
    ctx: Any,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    """``/v1/platform/ops/…``: status, providers, jobs and their runs, a job re-run, delivery counts."""
    sub = parts[3] if len(parts) > 3 else None
    job = parts[4] if len(parts) > 4 else None
    verb = parts[5] if len(parts) > 5 else None

    if method == "GET" and len(parts) == 4:
        # GET /v1/platform/ops/status — cloud metrics, ShipX's own checks, providers in use
        if sub == "status":
            return success(operations.system_status(), request_id=request_id)
        # GET /v1/platform/ops/providers — which provider sends each channel, and whether it is configured
        if sub == "providers":
            return success(gateway_test.provider_status(), request_id=request_id)
        # GET /v1/platform/ops/jobs — every scheduled job with its last run and state
        if sub == "jobs":
            return success(operations.list_jobs(), request_id=request_id)
        # GET /v1/platform/ops/notifications?days=7 — delivery counts by channel, provider and tenant
        if sub == "notifications":
            query = parse_validated(DeliveryQuery, {k: v for k in ("days",) if (v := _qp(event, k))})
            return success(operations.delivery_summary(query.days), request_id=request_id)

    if sub == "jobs" and job and len(parts) == 6:
        # GET /v1/platform/ops/jobs/{job}/runs?limit=&before=
        if verb == "runs" and method == "GET":
            query = parse_validated(JobRunsQuery, {k: v for k in ("limit", "before") if (v := _qp(event, k))})
            return success(operations.list_job_runs(job, limit=query.limit, before=query.before), request_id=request_id)
        # POST /v1/platform/ops/jobs/{job}/run — an extra run now; a second admin approves (decision D4)
        if verb == "run" and method == "POST":
            body = parse_validated(JobRerunRequest, _parse_body(event))
            step_up.require_step_up(event, ctx)
            outcome = operations.request_job_rerun(ctx, job, reason=body.reason, confirm=body.confirm, ip_address=ip_address)
            status_code = 200 if outcome["outcome"] == "executed" else 202
            return success(outcome, status_code=status_code, request_id=request_id)

    raise ResourceNotFoundError("route", "/".join(parts))


def _protected_response(
    ctx: Any,
    protected: approvals.ProtectedAction,
    confirm: str | None,
    ip_address: str | None,
    request_id: str,
) -> dict[str, Any]:
    """Run a protected action through approvals: 202 while it waits, 200 when it ran (sole admin)."""
    outcome = approvals.request_protected_action(ctx, protected, confirm=confirm, ip_address=ip_address)
    status_code = 200 if outcome["outcome"] == "executed" else 202
    return success(outcome, status_code=status_code, request_id=request_id)


def _platform_security_routes(
    event: dict[str, Any],
    parts: list[str],
    method: str,
    ctx: Any,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    resource = parts[2]
    item = parts[3] if len(parts) > 3 else None
    verb = parts[4] if len(parts) > 4 else None

    # GET /v1/platform/me — the caller's directory row and permissions
    if resource == "me" and item is None and method == "GET":
        return success(platform_admins.get_me(ctx), request_id=request_id)

    # POST /v1/platform/auth/step-up — re-authenticate; returns a 5-minute step-up token
    if resource == "auth" and item == "step-up" and method == "POST":
        req = parse_validated(StepUpRequest, _parse_body(event))
        me = platform_admins.get_me(ctx)
        result = step_up.step_up(
            ctx,
            str(me["email"]),
            password=req.password,
            mfa_code=req.mfa_code,
            id_token=req.id_token,
            ip_address=ip_address,
        )
        return success(result, request_id=request_id)

    if resource == "admins":
        if item is None and method == "GET":
            return success(platform_admins.list_admins(), request_id=request_id)
        if item is None and method == "POST":
            invite = parse_validated(InvitePlatformAdminRequest, _parse_body(event))
            step_up.require_step_up(event, ctx)
            created_admin = platform_admins.invite_admin(ctx, invite, ip_address=ip_address)
            return created(created_admin, location=f"/v1/platform/admins/{created_admin['id']}", request_id=request_id)
        if item and verb is None and method == "PATCH":
            if not _is_uuid(item):
                raise ResourceNotFoundError("platform admin", item)
            update = parse_validated(UpdatePlatformAdminRequest, _parse_body(event))
            step_up.require_step_up(event, ctx)
            return success(platform_admins.update_admin(ctx, item, update, ip_address=ip_address), request_id=request_id)

    if resource == "approvals":
        if item is None and method == "GET":
            query = parse_validated(
                ApprovalListQuery,
                {k: v for k, v in {"status": _qp(event, "status"), "limit": _qp(event, "limit")}.items() if v},
            )
            return success(approvals.list_approvals(query.status, query.limit), request_id=request_id)
        if item and not _is_uuid(item):
            raise ResourceNotFoundError("approval", item)
        if item and verb is None and method == "GET":
            return success(approvals.get_approval(item), request_id=request_id)
        if item and method == "POST" and verb in ("approve", "reject", "cancel"):
            decision = parse_validated(ApprovalDecisionRequest, _parse_body(event))
            if verb == "approve":
                step_up.require_step_up(event, ctx)
                return success(approvals.approve(ctx, item, decision.note, ip_address), request_id=request_id)
            if verb == "reject":
                step_up.require_step_up(event, ctx)
                return success(approvals.reject(ctx, item, decision.note, ip_address), request_id=request_id)
            return success(approvals.cancel(ctx, item, decision.note, ip_address), request_id=request_id)

    raise ResourceNotFoundError("route", "/".join(parts))


# ---------------------------------------------------------------------------
# Tenant admin routes  /v1/tenant/...
# ---------------------------------------------------------------------------


def _tenant_admin_routes(
    event: dict[str, Any],
    parts: list[str],
    method: str,
    ctx: Any,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    tenant_id = ctx.tenant_id
    resource = parts[2] if len(parts) > 2 else ""

    # GET /v1/tenant/platform-notices, POST /v1/tenant/platform-notices/{id}/read — notices from ShipX to the tenant's
    # admins (platform audit Phase 3b, C-22). Tenant admins only (the blanket check above).
    if resource == "platform-notices":
        if len(parts) == 3 and method == "GET":
            return success(announcements.notices_for_tenant(ctx), request_id=request_id)
        if len(parts) == 5 and parts[4] == "read" and method == "POST":
            try:
                uuid.UUID(parts[3])
            except ValueError as exc:
                raise ResourceNotFoundError("announcement", parts[3]) from exc
            return success(announcements.mark_read(ctx, parts[3]), request_id=request_id)

    # GET /v1/tenant/reports
    if resource == "reports" and method == "GET":
        report_kind = parts[3] if len(parts) > 3 else None
        if report_kind:
            if report_kind not in _FINANCE_REPORT_KINDS:
                ctx.assert_role(UserRole.TENANT_ADMIN)
            from shared.tier_limits import require_tier_feature

            require_tier_feature(tenant_id, "deeper_reports")
            data = service.get_deeper_report(
                tenant_id,
                report_kind,
                created_after=_qp(event, "created_after") or None,
                created_before=_qp(event, "created_before") or None,
            )
            return success(data, request_id=request_id)
        data = service.get_tenant_report(tenant_id)
        return success(data, request_id=request_id)

    # /v1/tenant/scheduled-reports[/{id}] — weekly/monthly report digests (Phase 4, TC-19)
    if resource == "scheduled-reports":
        ctx.assert_role(UserRole.TENANT_ADMIN)
        sched_id = parts[3] if len(parts) > 3 else None
        if not sched_id:
            if method == "GET":
                return success(service.list_scheduled_reports(tenant_id), request_id=request_id)
            if method == "POST":
                from shared.tier_limits import require_tier_feature

                require_tier_feature(tenant_id, "scheduled_reports")
                req_sched = parse_validated(CreateScheduledReportRequest, _parse_body(event))
                result = service.create_scheduled_report(tenant_id, req_sched, actor_id=ctx.user_id, ip_address=ip_address)
                return created(result, location=f"/v1/tenant/scheduled-reports/{result['id']}", request_id=request_id)
        else:
            if method == "PATCH":
                from shared.tier_limits import require_tier_feature

                require_tier_feature(tenant_id, "scheduled_reports")
                req_upd = parse_validated(UpdateScheduledReportRequest, _parse_body(event))
                result = service.update_scheduled_report(
                    tenant_id, sched_id, req_upd, actor_id=ctx.user_id, ip_address=ip_address
                )
                return success(result, request_id=request_id)
            if method == "DELETE":
                from shared.tier_limits import require_tier_feature

                require_tier_feature(tenant_id, "scheduled_reports")
                service.delete_scheduled_report(tenant_id, sched_id, actor_id=ctx.user_id, ip_address=ip_address)
                return no_content(request_id=request_id)

    # /v1/tenant/export[/link] — full tenant data export with step-up re-auth (Phase 4, TC-21, D7)
    if resource == "export":
        ctx.assert_role(UserRole.TENANT_ADMIN)
        export_sub = parts[3] if len(parts) > 3 else None
        if export_sub is None and method == "GET":
            return success(service.get_tenant_data_export_status(tenant_id), request_id=request_id)
        if export_sub is None and method == "POST":
            step_up.require_step_up(event, ctx)
            from shared.tier_limits import require_tier_feature

            require_tier_feature(tenant_id, "full_data_export")
            result = service.request_tenant_data_export(tenant_id, actor_id=ctx.user_id, ip_address=ip_address)
            return accepted(result, request_id=request_id)
        if export_sub == "link" and method == "POST":
            step_up.require_step_up(event, ctx)
            from shared.tier_limits import require_tier_feature

            require_tier_feature(tenant_id, "full_data_export")
            result = service.create_tenant_data_export_link(tenant_id, actor_id=ctx.user_id, ip_address=ip_address)
            return success(result, request_id=request_id)

    # GET /v1/tenant/dashboard — aggregated admin dashboard KPIs, 12w trend, attention rules (Phase 2, TC-08/09)
    if resource == "dashboard" and method == "GET":
        ctx.assert_role(UserRole.TENANT_ADMIN)
        data = service.get_admin_dashboard(tenant_id, actor_id=ctx.user_id)
        return success(data, request_id=request_id)

    # GET/PUT /v1/tenant/policies — effective-dated business policies (Phase 1, TC-01, D4)
    if resource == "policies":
        if method == "GET":
            return success(service.get_tenant_policies(tenant_id), request_id=request_id)
        if method == "PUT":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            from shared.tier_limits import require_tier_feature

            require_tier_feature(tenant_id, "automated_storage_fees")
            req = parse_validated(UpdatePolicyRequest, _parse_body(event))
            result = service.update_tenant_policy(
                tenant_id,
                req.policy_key,
                req.value,
                req.effective_date,
                actor_id=ctx.user_id,
                ip_address=ip_address,
            )
            return success(result, request_id=request_id)

    # GET /v1/tenant/approvals — unified approvals inbox read model (Phase 1, TC-02, D5)
    # tenant_admin sees all queues; finance_manager sees financial queues only (no announcements).
    if resource == "approvals" and method == "GET":
        ctx.assert_role(*_FINANCE_APPROVER_ROLES)
        counts_only = str(_qp(event, "counts_only", "")).lower() in ("1", "true", "yes")
        if not counts_only:
            from shared.tier_limits import require_tier_feature

            require_tier_feature(tenant_id, "approvals_inbox")
        data = service.get_tenant_approvals(
            tenant_id,
            actor_id=ctx.user_id,
            item_type=_qp(event, "type") or None,
            counts_only=counts_only,
            include_announcements=ctx.has_role(UserRole.TENANT_ADMIN),
        )
        return success(data, request_id=request_id)

    # GET /v1/tenant/permissions — server-served role-to-action map (Phase 1, TC-05)
    if resource == "permissions" and method == "GET":
        from shared.role_permissions import get_role_permissions_payload

        return success(get_role_permissions_payload(), request_id=request_id)

    # GET/PUT /v1/tenant/security — tenant MFA & session policy (Phase 3, TC-13, D6)
    if resource == "security":
        if method == "GET":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            return success(service.get_tenant_security_settings(tenant_id), request_id=request_id)
        if method == "PUT":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            from shared.tier_limits import require_tier_feature

            require_tier_feature(tenant_id, "enforced_mfa")
            req_sec = parse_validated(UpdateTenantSecurityRequest, _parse_body(event))
            result = service.update_tenant_security_settings(
                tenant_id,
                req_sec,
                actor_id=ctx.user_id,
                ip_address=ip_address,
            )
            return success(result, request_id=request_id)

    # POST /v1/tenant/auth/step-up — tenant admin re-authentication (Phase 3/4, TC-13, TC-21, D7)
    if resource == "auth" and len(parts) == 4 and parts[3] == "step-up" and method == "POST":
        ctx.assert_role(UserRole.TENANT_ADMIN)
        req_su = parse_validated(StepUpRequest, _parse_body(event))
        caller = service.get_user(tenant_id, ctx.user_id)
        result = step_up.tenant_step_up(
            ctx,
            str(caller.get("email") or ""),
            password=req_su.password,
            mfa_code=req_su.mfa_code,
            id_token=req_su.id_token,
            ip_address=ip_address,
        )
        return success(result, request_id=request_id)

    # /v1/tenant/webhooks/deliveries[/{id}/retry] — delivery log & retry (Phase 3, TC-16)
    if resource == "webhooks" and len(parts) >= 4 and parts[3] == "deliveries":
        ctx.assert_role(UserRole.TENANT_ADMIN)
        delivery_id = parts[4] if len(parts) > 4 else None
        delivery_action = parts[5] if len(parts) > 5 else None
        if not delivery_id and method == "GET":
            raw_limit = _qp(event, "limit")
            try:
                limit = int(raw_limit) if raw_limit else 50
            except (TypeError, ValueError):
                limit = 50
            items = service.list_webhook_deliveries(
                tenant_id,
                limit=limit,
                event_type=_qp(event, "event_type") or None,
                status=_qp(event, "status") or None,
            )
            return success(items, request_id=request_id)
        if delivery_id and delivery_action == "retry" and method == "POST":
            from shared.tier_limits import require_tier_feature

            require_tier_feature(tenant_id, "outbound_webhooks")
            result = service.retry_webhook_delivery(tenant_id, delivery_id, request_id=request_id)
            return success(result, request_id=request_id)

    # GET /v1/tenant/activity — tenant-scoped audit feed (audit gap B6).
    # ?actor_id= narrows to one staff member (staff-profile 3.4).
    # ?entity_type= narrows to one or more kinds of record — comma-separated
    # for a category filter (e.g. every money-related type at once), same
    # contract as GET /v1/containers's comma-separated ?status=.
    # ?action=, ?q= (actor name or record id), ?created_after=/?created_before=,
    # ?sort= (asc|desc) round out real filtering/search/sort for the
    # tenant-admin Activity Log page.
    if resource == "activity" and method == "GET":
        cursor, limit = parse_pagination_params(event.get("queryStringParameters"), default_limit=20)
        entity_type_param = _qp(event, "entity_type")
        requested_types = [t for t in entity_type_param.split(",") if t] if entity_type_param else None
        if not ctx.has_role(UserRole.TENANT_ADMIN):
            if requested_types is None:
                requested_types = sorted(_FINANCE_ACTIVITY_ENTITY_TYPES)
            else:
                requested_types = [t for t in requested_types if t in _FINANCE_ACTIVITY_ENTITY_TYPES]
                if not requested_types:
                    return paginated([], None, False, request_id=request_id)
        page, next_cursor, has_more = service.list_tenant_activity(
            tenant_id,
            limit=limit,
            cursor=cursor,
            actor_id=_qp(event, "actor_id") or None,
            entity_type=requested_types,
            action=_qp(event, "action") or None,
            q=_qp(event, "q") or None,
            created_after=_qp(event, "created_after") or None,
            created_before=_qp(event, "created_before") or None,
            sort_direction=_qp(event, "sort", "desc"),
        )
        return paginated(page, next_cursor, has_more, request_id=request_id)

    # /v1/tenant/registration-link — the company-facing view of the public
    # customer signup link, and the switch that governs it.
    #
    # Read is open to any staff role: knowing your own company's signup link is
    # not privileged, and staff share it. Changing it is tenant_admin only,
    # because turning it on opens an unauthenticated route into the tenant.
    if resource == "registration-link":
        if method == "GET":
            return success(service.get_self_registration_setting(tenant_id), request_id=request_id)

        if method == "PATCH":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            body = _parse_body(event)
            req = parse_validated(SelfRegistrationUpdateRequest, body)
            result = service.set_self_registration_enabled(
                tenant_id,
                req.enabled,
                actor_id=ctx.user_id,
                actor_role=ctx.role.value if ctx.role else "",
                ip_address=ip_address,
            )
            return success(result, request_id=request_id)

    # /v1/tenant/config[/webhook/(rotate-secret|test)][/paystack[/test]]
    if resource == "config":
        config_sub = parts[3] if len(parts) > 3 else None  # "webhook" | "paystack"
        config_action = parts[4] if len(parts) > 4 else None  # "rotate-secret" | "test"

        # POST /v1/tenant/config/logo/upload-url — presign the logo upload (FD-29)
        if config_sub == "logo" and config_action == "upload-url" and method == "POST":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            from shared.tier_limits import require_tier_feature

            require_tier_feature(tenant_id, "custom_branding")
            req_upload = parse_validated(LogoUploadRequest, _parse_body(event))
            result = branding_logo.create_logo_upload(
                tenant_id, req_upload.filename, req_upload.content_type, req_upload.size_bytes
            )
            return success(result, request_id=request_id, status_code=201)

        # PUT /v1/tenant/config/logo — use the uploaded file as the logo
        if config_sub == "logo" and config_action is None and method == "PUT":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            from shared.tier_limits import require_tier_feature

            require_tier_feature(tenant_id, "custom_branding")
            req_logo = parse_validated(SetLogoRequest, _parse_body(event))
            result = branding_logo.set_logo(tenant_id, req_logo.file_key, actor_id=ctx.user_id, ip_address=ip_address)
            return success(result, request_id=request_id)

        # DELETE /v1/tenant/config/logo — back to the initials tile
        if config_sub == "logo" and config_action is None and method == "DELETE":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            result = branding_logo.remove_logo(tenant_id, actor_id=ctx.user_id, ip_address=ip_address)
            return success(result, request_id=request_id)

        # POST /v1/tenant/config/webhook/rotate-secret
        if config_sub == "webhook" and config_action == "rotate-secret" and method == "POST":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            from shared.tier_limits import require_tier_feature

            require_tier_feature(tenant_id, "outbound_webhooks")
            result = service.rotate_webhook_secret(tenant_id, actor_id=ctx.user_id, ip_address=ip_address)
            return success(result, request_id=request_id)

        # POST /v1/tenant/config/webhook/test
        if config_sub == "webhook" and config_action == "test" and method == "POST":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            from shared.tier_limits import require_tier_feature

            require_tier_feature(tenant_id, "outbound_webhooks")
            result = service.test_webhook_delivery(tenant_id, actor_id=ctx.user_id, request_id=request_id)
            return success(result, request_id=request_id)

        # GET /v1/tenant/config/banks — Nigerian bank list for payout onboarding
        if config_sub == "banks" and config_action is None and method == "GET":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            return success(service.list_nigerian_banks(), request_id=request_id)

        # PUT /v1/tenant/config/payout-account — Option S1 1-step subaccount onboarding (all tiers, step-up protected: G4)
        if config_sub == "payout-account" and config_action is None and method == "PUT":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            step_up.require_step_up(event, ctx)
            from .models import PayoutAccountRequest

            req_payout = parse_validated(PayoutAccountRequest, _parse_body(event))
            result = service.configure_payout_account(tenant_id, req_payout, actor_id=ctx.user_id, ip_address=ip_address)
            return success(result, request_id=request_id)

        # PUT /v1/tenant/config/paystack — connect/replace this tenant's own key (step-up protected: G4)
        if config_sub == "paystack" and config_action is None and method == "PUT":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            step_up.require_step_up(event, ctx)
            from shared.tier_limits import require_tier_feature

            require_tier_feature(tenant_id, "byo_paystack")
            body = _parse_body(event)
            req = parse_validated(PaystackConfigRequest, body)
            result = service.update_paystack_config(tenant_id, req, actor_id=ctx.user_id, ip_address=ip_address)
            return success(result, request_id=request_id)

        # POST /v1/tenant/config/paystack/test — live connectivity check
        if config_sub == "paystack" and config_action == "test" and method == "POST":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            result = service.test_paystack_connection(tenant_id, actor_id=ctx.user_id, request_id=request_id)
            return success(result, request_id=request_id)

        if config_sub is None:
            if method == "GET":
                return success(service.get_tenant_config(tenant_id, ctx=ctx), request_id=request_id)
            if method == "PUT":
                body = _parse_body(event)
                if body.get("webhook_config") is not None:
                    from shared.tier_limits import require_tier_feature

                    require_tier_feature(tenant_id, "outbound_webhooks")
                branding = body.get("branding") or body.get("branding_config")
                if isinstance(branding, dict) and any(
                    isinstance((val := branding.get(k)), str) and bool(val.strip())
                    for k in ("primary_color", "secondary_color", "accent_color")
                ):
                    from shared.tier_limits import require_tier_feature

                    require_tier_feature(tenant_id, "custom_branding")
                req = parse_validated(UpdateTenantConfigRequest, body)
                result = service.update_tenant_config(tenant_id, req, actor_id=ctx.user_id, ip_address=ip_address)
                return success(result, request_id=request_id)

    # /v1/tenant/dollar-rate
    if resource == "dollar-rate":
        if method == "GET":
            return success(service.get_dollar_rate(tenant_id), request_id=request_id)
        if method == "PUT":
            body = _parse_body(event)
            req = parse_validated(UpdateDollarRateMarkupRequest, body)
            result = service.update_dollar_rate(tenant_id, req, actor_id=ctx.user_id, ip_address=ip_address)
            return success(result, request_id=request_id)

    # /v1/tenant/cbm-rate
    if resource == "cbm-rate":
        if method == "GET":
            return success(service.get_cbm_rate(tenant_id), request_id=request_id)
        if method == "PUT":
            body = _parse_body(event)
            req = parse_validated(UpdateCbmRateRequest, body)
            result = service.update_cbm_rate(tenant_id, req, actor_id=ctx.user_id, ip_address=ip_address)
            return success(result, request_id=request_id)

    # /v1/tenant/users[/{id}]
    if resource == "users":
        user_id = parts[3] if len(parts) > 3 else None

        if not user_id:
            if method == "POST":
                body = _parse_body(event)
                req = parse_validated(CreateTenantUserRequest, body)
                user = service.create_user(
                    tenant_id,
                    req,
                    actor_id=ctx.user_id,
                    request_id=request_id,
                    ip_address=ip_address,
                )
                return created(
                    user,
                    location=f"/v1/tenant/users/{user['id']}",
                    request_id=request_id,
                )
            if method == "GET":
                users = service.list_users(tenant_id)
                if not ctx.has_role(UserRole.TENANT_ADMIN):
                    users = [
                        {
                            "id": u.get("id"),
                            "full_name": u.get("full_name"),
                            "role": u.get("role"),
                            "roles": u.get("roles"),
                            "status": u.get("status"),
                        }
                        for u in users
                    ]
                return success(users, request_id=request_id)
        else:
            action = parts[4] if len(parts) > 4 else None
            if action == "resend-invite" and method == "POST":
                service.resend_user_invite(
                    tenant_id, user_id, actor_id=ctx.user_id, actor_role=ctx.role.value, ip_address=ip_address
                )
                return success({"message": "Invite resent"}, request_id=request_id)
            if action == "reset-password" and method == "POST":
                service.reset_user_password(
                    tenant_id, user_id, actor_id=ctx.user_id, actor_role=ctx.role.value, ip_address=ip_address
                )
                return success({"message": "Password reset email sent"}, request_id=request_id)
            if action == "reactivate" and method == "POST":
                # POST sub-action rather than reusing PATCH: deactivation is a
                # DELETE, so its inverse is a deliberate named action, not a
                # field someone could flip by accident in a partial update.
                result = service.reactivate_user(tenant_id, user_id, actor_id=ctx.user_id, ip_address=ip_address)
                return success(result, request_id=request_id)
            if action == "resend-activation" and method == "POST":
                result = service.resend_activation(
                    tenant_id,
                    user_id,
                    actor_id=ctx.user_id,
                    request_id=request_id,
                    actor_role=ctx.role.value,
                    ip_address=ip_address,
                )
                return success(result, request_id=request_id)
            if action == "sessions" and method == "GET":
                result = service.get_user_sessions(tenant_id, user_id)
                return success(result, request_id=request_id)
            if action == "sign-out" and method == "POST":
                from shared.tier_limits import require_tier_feature

                require_tier_feature(tenant_id, "staff_session_controls")
                result = service.sign_out_user_everywhere(
                    tenant_id,
                    user_id,
                    actor_id=ctx.user_id,
                    ip_address=ip_address,
                )
                return success(result, request_id=request_id)
            if action is None:
                if method == "GET":
                    return success(service.get_user(tenant_id, user_id), request_id=request_id)
                if method == "PATCH":
                    body = _parse_body(event)
                    req = parse_validated(UpdateTenantUserRequest, body)
                    # exclude_none, not exclude_unset: the model's after-validator
                    # defaults primary_role to roles[0] via direct attribute
                    # assignment, which pydantic doesn't mark as "set" — only a
                    # None-based filter reliably keeps that default in the dump.
                    updates = req.model_dump(exclude_none=True)
                    result = service.update_user(
                        tenant_id,
                        user_id,
                        updates,
                        actor_id=ctx.user_id,
                        actor_role=ctx.role.value,
                        ip_address=ip_address,
                    )
                    return success(result, request_id=request_id)
                if method == "DELETE":
                    service.deactivate_user(
                        tenant_id,
                        user_id,
                        actor_id=ctx.user_id,
                        actor_role=ctx.role.value,
                        ip_address=ip_address,
                    )
                    return no_content(request_id=request_id)

    # /v1/tenant/notification-templates[/{event_type}/{channel}]
    if resource == "notification-templates":
        event_type = parts[3] if len(parts) > 3 else None
        channel = parts[4] if len(parts) > 4 else None

        if not event_type:
            if method == "GET":
                # Every event and channel with the text customers get now and where it comes from (Phase 5c): before,
                # only the rows the tenant had saved, so a new tenant saw nothing to edit.
                return success(notification_defaults.list_for_tenant(tenant_id), request_id=request_id)
        elif event_type and channel:
            if method == "DELETE":
                # Back to ShipX's default (or the built-in text). Open to any plan: it only removes customisation.
                result = notification_defaults.reset_for_tenant(
                    tenant_id, event_type, channel, actor_id=ctx.user_id, ip_address=ip_address
                )
                return success(result, request_id=request_id)
            if method == "GET":
                result = service.get_notification_template(tenant_id, event_type, channel)
                return success(result, request_id=request_id)
            if method == "PUT":
                from shared.tier_limits import require_tier_feature

                require_tier_feature(tenant_id, "custom_notification_templates")
                body = _parse_body(event)
                req = parse_validated(UpsertNotificationTemplateRequest, body)
                result = service.upsert_notification_template(
                    tenant_id,
                    event_type,
                    channel,
                    req,
                    actor_id=ctx.user_id,
                    ip_address=ip_address,
                )
                return success(result, request_id=request_id)

    # GET /v1/tenant/rate-history
    if resource == "rate-history" and method == "GET":
        cursor, limit = parse_pagination_params(event.get("queryStringParameters"), default_limit=50)
        page, next_cursor, has_more = service.list_rate_history(
            tenant_id,
            rate_type=_qp(event, "rate_type") or None,
            limit=limit,
            cursor=cursor,
        )
        return paginated(page, next_cursor, has_more, request_id=request_id)

    # /v1/tenant/charge-types[/{id}]
    if resource == "charge-types":
        charge_type_id = parts[3] if len(parts) > 3 else None

        if not charge_type_id:
            if method == "POST":
                body = _parse_body(event)
                result = service.create_charge_type(tenant_id, body, actor_id=ctx.user_id, ip_address=ip_address)
                return created(
                    result,
                    location=f"/v1/tenant/charge-types/{result['id']}",
                    request_id=request_id,
                )
            if method == "GET":
                return success(service.list_charge_types(tenant_id), request_id=request_id)
        else:
            if method == "PUT":
                body = _parse_body(event)
                result = service.update_charge_type(tenant_id, charge_type_id, body, actor_id=ctx.user_id, ip_address=ip_address)
                return success(result, request_id=request_id)
            if method == "DELETE":
                service.deactivate_charge_type(tenant_id, charge_type_id, actor_id=ctx.user_id, ip_address=ip_address)
                return no_content(request_id=request_id)

    # /v1/tenant/container-capacities[/{id}]
    # GET is role-widened to all staff in the dispatcher; POST/DELETE are
    # tenant_admin-only (blanket assert before this function).
    if resource == "container-capacities":
        capacity_id = parts[3] if len(parts) > 3 else None

        if not capacity_id:
            if method == "GET":
                return success(service.list_container_capacities(tenant_id), request_id=request_id)
            if method == "POST":
                body = _parse_body(event)
                result = service.create_container_capacity(tenant_id, body, actor_id=ctx.user_id, ip_address=ip_address)
                return created(
                    result,
                    location=f"/v1/tenant/container-capacities/{result['id']}",
                    request_id=request_id,
                )
        else:
            if method == "PATCH":
                body = _parse_body(event)
                result = service.update_container_capacity(
                    tenant_id, capacity_id, body, actor_id=ctx.user_id, ip_address=ip_address
                )
                return success(result, request_id=request_id)
            if method == "DELETE":
                service.delete_container_capacity(tenant_id, capacity_id, actor_id=ctx.user_id, ip_address=ip_address)
                return no_content(request_id=request_id)

    # Warehouse CRUD lives on the payment_release service's /v1/warehouses
    # surface (the one the frontend uses); a duplicate /v1/tenant/warehouses
    # implementation that lived here was removed — it was never wired to the
    # frontend, Terraform, or Postman.

    raise ResourceNotFoundError("route", "/".join(parts))


# ---------------------------------------------------------------------------
# Customer routes  /v1/customers[/{id}]
# ---------------------------------------------------------------------------


def _customer_routes(
    event: dict[str, Any],
    parts: list[str],
    method: str,
    ctx: Any,
    request_id: str,
    ip_address: str | None,
) -> dict[str, Any]:
    tenant_id = ctx.tenant_id
    customer_id = parts[2] if len(parts) > 2 else None
    action = parts[3] if len(parts) > 3 else None
    customer_read_staff = (
        UserRole.TENANT_ADMIN,
        UserRole.FINANCE_MANAGER,
        UserRole.ACCOUNTING_STAFF,
        UserRole.CHINA_OFFICE_STAFF,
        UserRole.NIGERIA_OFFICE_STAFF,
        UserRole.WAREHOUSE_ATTENDANT,
    )
    customer_write_staff = (
        UserRole.TENANT_ADMIN,
        UserRole.CHINA_OFFICE_STAFF,
        UserRole.NIGERIA_OFFICE_STAFF,
    )
    customer_note_write_staff = (
        *customer_write_staff,
        UserRole.FINANCE_MANAGER,
        UserRole.ACCOUNTING_STAFF,
    )
    customer_finance_read_staff = (
        UserRole.TENANT_ADMIN,
        UserRole.FINANCE_MANAGER,
        UserRole.ACCOUNTING_STAFF,
    )

    # POST /v1/customers/merge — preview or execute duplicate customer merge (Phase 3, TC-11)
    if customer_id == "merge" and action is None:
        if method == "POST":
            ctx.assert_role(UserRole.TENANT_ADMIN)
            from shared.tier_limits import require_tier_feature

            require_tier_feature(tenant_id, "customer_360_merge")
            req_merge = parse_validated(MergeCustomersRequest, _parse_body(event))
            result = service.merge_customers(
                tenant_id,
                req_merge.source_customer_id,
                req_merge.target_customer_id,
                dry_run=req_merge.dry_run,
                actor_id=ctx.user_id,
                ip_address=ip_address,
            )
            return success(result, request_id=request_id)
        raise ResourceNotFoundError("route", "/".join(parts))

    # GET /v1/customers/stats — tenant-wide customer aggregates for the list
    # stats row (SQL-computed). Staff only; checked before the {id} branch.
    if customer_id == "stats" and action is None:
        if method == "GET":
            ctx.assert_role(*customer_read_staff)
            return success(service.get_customer_stats(tenant_id), request_id=request_id)
        raise ResourceNotFoundError("route", "/".join(parts))

    if not customer_id:
        # POST /v1/customers — office staff & tenant admin only
        if method == "POST":
            ctx.assert_role(*customer_write_staff)
            body = _parse_body(event)
            result = service.create_customer(
                tenant_id,
                body,
                actor_id=ctx.user_id,
                request_id=request_id,
                ip_address=ip_address,
                actor_role=ctx.role.value,
            )
            return created(
                result,
                location=f"/v1/customers/{result['id']}",
                request_id=request_id,
            )

        # GET /v1/customers — staff see the full list; a customer sees only
        # their own record (this doubles as the portal's "who am I" lookup —
        # there is no separate /v1/customers/me endpoint).
        if method == "GET":
            ctx.assert_role(*customer_read_staff, UserRole.CUSTOMER)
            if ctx.must_scope_to_customer(*customer_read_staff):
                own = service.get_customer_for_user(tenant_id, ctx.user_id)
                return paginated([own] if own else [], None, False, request_id=request_id)
            q = _qp(event, "q")
            cursor, limit = parse_pagination_params(event.get("queryStringParameters"), default_limit=50)
            page, next_cursor, has_more = service.list_customers(tenant_id, q=q, limit=limit, cursor=cursor)
            return paginated(page, next_cursor, has_more, request_id=request_id)

    else:
        if action is None:
            # GET /v1/customers/{id}
            if method == "GET":
                ctx.assert_role(*customer_read_staff, UserRole.CUSTOMER)
                is_cust = ctx.must_scope_to_customer(*customer_read_staff)
                result = service.get_customer(
                    tenant_id,
                    customer_id,
                    requesting_user_id=ctx.user_id,
                    is_customer_role=is_cust,
                    include_credit_summary=(not is_cust and ctx.has_role(*customer_finance_read_staff)),
                )
                return success(result, request_id=request_id)

            # PATCH /v1/customers/{id} — office staff/admin (full field set, excluding user_id)
            # or the customer themselves (own record, restricted self-service fields only)
            if method == "PATCH":
                ctx.assert_role(*customer_write_staff, UserRole.CUSTOMER)
                body = _parse_body(event)
                if ctx.must_scope_to_customer(*customer_write_staff):
                    # Ownership check — 404s when the record is not theirs.
                    service.get_customer(
                        tenant_id,
                        customer_id,
                        requesting_user_id=ctx.user_id,
                        is_customer_role=True,
                    )
                    # Self-service surface: contact channels, consent, and
                    # notification language only. Never name/email (identity),
                    # contract_details, or user_id.
                    allowed = {"phone", "whatsapp", "delivery_address", "notification_consent", "locale"}
                    body = {k: v for k, v in body.items() if k in allowed}
                    # A new phone or WhatsApp number is confirmed by a code sent to it (CU-22): POST
                    # .../contact-change. Here only an unchanged value passes, or clearing WhatsApp (which falls
                    # back to the phone already on file).
                    body = service.drop_unchanged_contact_fields(tenant_id, customer_id, body)
                result = service.update_customer(
                    tenant_id,
                    customer_id,
                    body,
                    actor_id=ctx.user_id,
                    actor_role=ctx.role.value,
                    ip_address=ip_address,
                )
                return success(result, request_id=request_id)

            # DELETE /v1/customers/{id} — GDPR/NDPR Art. 17 erasure.
            # tenant_admin, or the customer exercising their own right to be
            # forgotten (ownership verified; billing/shipment rows are kept but
            # de-linked by the anonymise routine).
            if method == "DELETE":
                ctx.assert_role(UserRole.TENANT_ADMIN, UserRole.CUSTOMER)
                is_self_erasure = ctx.must_scope_to_customer(UserRole.TENANT_ADMIN)
                if is_self_erasure:
                    service.get_customer(
                        tenant_id,
                        customer_id,
                        requesting_user_id=ctx.user_id,
                        is_customer_role=True,
                    )
                anonymised = service.anonymise_customer(
                    tenant_id,
                    customer_id,
                    actor_id=ctx.user_id,
                    actor_role="customer" if is_self_erasure else "tenant_admin",
                    ip_address=ip_address,
                )
                return success(anonymised or {}, request_id=request_id)

        else:
            # PATCH /v1/customers/{id}/credit — tenant_admin only (Phase 1, TC-04, D3)
            if action == "credit" and method == "PATCH":
                ctx.assert_role(UserRole.TENANT_ADMIN)
                req = parse_validated(UpdateCustomerCreditRequest, _parse_body(event))
                result = service.update_customer_credit(
                    tenant_id,
                    customer_id,
                    credit_limit_ngn=req.credit_limit_ngn,
                    credit_terms_days=req.credit_terms_days,
                    actor_id=ctx.user_id,
                    ip_address=ip_address,
                )
                return success(result, request_id=request_id)

            # GET /v1/customers/{id}/statement — running-balance ledger (Phase 2, TC-07; G7 finance/customer isolation)
            if action == "statement" and len(parts) == 4 and method == "GET":
                ctx.assert_role(*customer_finance_read_staff, UserRole.CUSTOMER)
                from shared.tier_limits import require_tier_feature

                require_tier_feature(tenant_id, "pdf_statements")
                is_cust = ctx.must_scope_to_customer(*customer_finance_read_staff)
                result = service.get_customer_statement(
                    tenant_id,
                    customer_id,
                    requesting_user_id=ctx.user_id,
                    is_customer_role=is_cust,
                )
                return success(result, request_id=request_id)

            # GET/POST /v1/customers/{id}/notes & DELETE /v1/customers/{id}/notes/{note_id} (Phase 2, TC-10)
            if action == "notes":
                note_id = parts[4] if len(parts) > 4 else None
                if note_id is None:
                    if method == "GET":
                        ctx.assert_role(*customer_read_staff)
                        return success(service.list_customer_notes(tenant_id, customer_id), request_id=request_id)
                    if method == "POST":
                        ctx.assert_role(*customer_note_write_staff)
                        from shared.tier_limits import require_tier_feature

                        require_tier_feature(tenant_id, "customer_360_merge")
                        note_req = parse_validated(CreateCustomerNoteRequest, _parse_body(event))
                        result = service.create_customer_note(
                            tenant_id,
                            customer_id,
                            note_req.body,
                            actor_id=ctx.user_id,
                            actor_role=ctx.role.value,
                            ip_address=ip_address,
                        )
                        return created(
                            result,
                            location=f"/v1/customers/{customer_id}/notes/{result['id']}",
                            request_id=request_id,
                        )
                elif method == "DELETE":
                    ctx.assert_role(*customer_note_write_staff)
                    from shared.tier_limits import require_tier_feature

                    require_tier_feature(tenant_id, "customer_360_merge")
                    service.delete_customer_note(
                        tenant_id,
                        customer_id,
                        note_id,
                        ctx=ctx,
                        ip_address=ip_address,
                    )
                    return no_content(request_id=request_id)

            # POST /v1/customers/{id}/contact-change — the customer asks to change their phone or WhatsApp number;
            # a code goes to the new number. POST .../contact-change/confirm applies it (journey audit CU-22).
            if action == "contact-change" and method == "POST":
                ctx.assert_role(UserRole.CUSTOMER)
                service.get_customer(tenant_id, customer_id, requesting_user_id=ctx.user_id, is_customer_role=True)
                sub_action = parts[4] if len(parts) > 4 else None
                if sub_action is None:
                    change = parse_validated(RequestContactChangeRequest, _parse_body(event))
                    result = service.request_contact_change(
                        tenant_id,
                        customer_id,
                        change.field,
                        change.value,
                        actor_id=ctx.user_id,
                        request_id=request_id,
                        ip_address=ip_address,
                    )
                    return success(result, request_id=request_id)
                if sub_action == "confirm":
                    confirm = parse_validated(ConfirmContactChangeRequest, _parse_body(event))
                    result = service.confirm_contact_change(
                        tenant_id, customer_id, confirm.code, actor_id=ctx.user_id, request_id=request_id, ip_address=ip_address
                    )
                    return success(result, request_id=request_id)

            # POST /v1/customers/{id}/invite — office staff & tenant admin only;
            # issues a new invite, or resends (which invalidates any prior unconsumed one).
            if action == "invite" and method == "POST":
                ctx.assert_role(*customer_write_staff)
                result = service.issue_customer_invite(tenant_id, customer_id, actor_id=ctx.user_id, request_id=request_id)
                return created(result, location=f"/v1/customers/{customer_id}", request_id=request_id)

            # GET /v1/customers/{id}/export — tenant_admin or the customer themselves
            if action == "export" and method == "GET":
                ctx.assert_role(UserRole.TENANT_ADMIN, UserRole.CUSTOMER)
                is_customer_export = ctx.must_scope_to_customer(UserRole.TENANT_ADMIN)
                result = service.export_customer_data(
                    tenant_id,
                    customer_id,
                    requesting_user_id=ctx.user_id,
                    is_customer_role=is_customer_export,
                    ip_address=ip_address,
                )
                return success(result, request_id=request_id)

    raise ResourceNotFoundError("route", "/".join(parts))


# ---------------------------------------------------------------------------
# Health check (no auth)
# ---------------------------------------------------------------------------


def _health_response(request_id: str) -> dict[str, Any]:
    import datetime
    import json as _json

    return {
        "statusCode": 200,
        "headers": {"Content-Type": "application/json", "X-Request-Id": request_id},
        "body": _json.dumps(
            {
                "status": "healthy",
                "timestamp": datetime.datetime.now(datetime.UTC).isoformat(),
            }
        ),
    }
