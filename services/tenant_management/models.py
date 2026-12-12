"""Pydantic models for the Tenant Management service."""

import re
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from shared.url_safety import UnsafeUrlError, validate_public_https_url

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------


class SubscriptionTier(StrEnum):
    starter = "starter"
    business = "business"
    enterprise = "enterprise"


class TenantStatus(StrEnum):
    active = "active"
    suspended = "suspended"
    offboarded = "offboarded"


class TenantUserRole(StrEnum):
    tenant_admin = "tenant_admin"
    china_office_staff = "china_office_staff"
    nigeria_office_staff = "nigeria_office_staff"
    accounting_staff = "accounting_staff"
    finance_manager = "finance_manager"
    warehouse_attendant = "warehouse_attendant"
    customer = "customer"


class TenantUserStatus(StrEnum):
    active = "active"
    deactivated = "deactivated"


class OnboardingRequestStatus(StrEnum):
    new = "new"
    contacted = "contacted"
    approved = "approved"
    rejected = "rejected"
    provisioned = "provisioned"


# ---------------------------------------------------------------------------
# Nested input models
# ---------------------------------------------------------------------------


class InitialAdminInput(BaseModel):
    email: str
    full_name: str = Field(min_length=1)


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------


class CreateTenantRequest(BaseModel):
    company_name: str = Field(min_length=1)
    primary_contact_email: str
    primary_contact_phone: str | None = None
    origin_country: str = "China"
    destination_country: str = "Nigeria"
    subscription_tier: SubscriptionTier
    initial_admin: InitialAdminInput
    # When provisioning from a company onboarding lead: links the tenant back to
    # the request and flips it to 'provisioned' (see service.create_tenant).
    onboarding_request_id: str | None = None
    # Start the subscription as a trial of this many days (platform audit Phase 4b, C-04). Omitted: a paid subscription
    # from the start. The console fills it from the default_trial_days setting.
    trial_days: int | None = Field(default=None, ge=1, le=365)


# ---------------------------------------------------------------------------
# Company onboarding (shipping-company leads — NOT customer sign-up)
# ---------------------------------------------------------------------------


class CreateOnboardingRequest(BaseModel):
    """Public lead form for a shipping COMPANY requesting onboarding.

    Deliberately collects no password and no tenant slug, and creates no account
    — a platform admin reviews and provisions later. This shape is what keeps it
    from being confused with customer self-registration (CustomerRegistrationRequest).
    """

    company_name: str = Field(min_length=1, max_length=200)
    contact_name: str = Field(min_length=1, max_length=200)
    contact_email: str = Field(min_length=3, max_length=320)
    contact_phone: str | None = Field(default=None, max_length=40)
    origin_country: str = Field(default="China", max_length=100)
    destination_country: str = Field(default="Nigeria", max_length=100)
    monthly_volume: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=2000)


class OnboardingRequestStatusUpdate(BaseModel):
    status: OnboardingRequestStatus
    rejection_reason: str | None = Field(default=None, max_length=2000)


class UpdateTenantRequest(BaseModel):
    company_name: str | None = Field(default=None, min_length=1)
    primary_contact_email: str | None = None
    subscription_tier: SubscriptionTier | None = None
    branding_config: dict[str, Any] | None = None
    notification_preferences: dict[str, Any] | None = None


class SuspensionCategory(StrEnum):
    """Why a tenant is suspended (platform audit Phase 2b, C-05)."""

    non_payment = "non_payment"
    abuse = "abuse"
    security = "security"
    tenant_request = "tenant_request"
    other = "other"
    # Applied by the subscription_billing job when a trial ends unconverted (Phase 4b, C-04); never chosen by hand.
    trial_ended = "trial_ended"


class SuspendTenantRequest(BaseModel):
    """Body of ``PATCH /v1/platform/tenants/{id}/suspend``.

    ``effective_at`` in the future schedules the suspension (a grace period) instead of applying it now; the
    ``platform_approvals`` job applies it when due. ``category`` defaults to ``other`` so a caller written before
    Phase 2b keeps working.
    """

    model_config = ConfigDict(extra="forbid")

    category: SuspensionCategory = SuspensionCategory.other
    reason: str = Field(min_length=1, max_length=2000)
    effective_at: datetime | None = None
    # Email the tenant's admins (and send the tenant_suspended notice). Off for, e.g., a security case.
    notify_tenant: bool = True

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("reason must not be blank")
        return stripped

    @field_validator("effective_at")
    @classmethod
    def _effective_at_aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("effective_at must include a timezone")
        return value

    @field_validator("category")
    @classmethod
    def _not_system_category(cls, value: SuspensionCategory) -> SuspensionCategory:
        if value == SuspensionCategory.trial_ended:
            raise ValueError("trial_ended is applied when a trial ends; choose another category")
        return value


class OffboardTenantRequest(BaseModel):
    """Body of ``DELETE /v1/platform/tenants/{id}``: why the tenant is being offboarded.

    Stored on the ``TENANT_OFFBOARDED`` platform audit row. Before 2026-11-28 the console asked for a reason and the
    route never read it (audit PA-04).
    """

    reason: str = Field(min_length=1, max_length=2000)
    # Typed confirmation (the tenant's slug). Required only when the caller is the sole platform admin able to act,
    # which replaces the second approver (decision D4); otherwise ignored.
    confirm: str | None = Field(default=None, max_length=200)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("reason must not be blank")
        return stripped


# ---------------------------------------------------------------------------
# Platform admin directory, step-up and approvals (platform audit Phase 1)
# ---------------------------------------------------------------------------


class PlatformAdminRole(StrEnum):
    owner = "owner"
    admin = "admin"
    support = "support"
    finance = "finance"


class InvitePlatformAdminRequest(BaseModel):
    """Body of ``POST /v1/platform/admins``."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=5, max_length=320)
    name: str = Field(min_length=1, max_length=200)
    role: PlatformAdminRole

    @field_validator("email")
    @classmethod
    def _email_shape(cls, value: str) -> str:
        email = value.strip().lower()
        local, at, domain = email.partition("@")
        if not at or not local or "." not in domain or " " in email:
            raise ValueError("must be an email address")
        return email

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("name must not be blank")
        return stripped


class UpdatePlatformAdminRequest(BaseModel):
    """Body of ``PATCH /v1/platform/admins/{id}``: a new role, and/or ``disabled`` true or false."""

    model_config = ConfigDict(extra="forbid")

    role: PlatformAdminRole | None = None
    disabled: bool | None = None

    @model_validator(mode="after")
    def _something_to_change(self) -> "UpdatePlatformAdminRequest":
        if self.role is None and self.disabled is None:
            raise ValueError("send role and/or disabled")
        return self


class StepUpRequest(BaseModel):
    """Body of ``POST /v1/platform/auth/step-up``: Cognito sends ``password`` (+ ``mfa_code``), Entra ``id_token``."""

    model_config = ConfigDict(extra="forbid")

    password: str | None = Field(default=None, min_length=1, max_length=256)
    mfa_code: str | None = Field(default=None, pattern=r"^\d{6}$")
    id_token: str | None = Field(default=None, min_length=1, max_length=16384)

    @model_validator(mode="after")
    def _one_proof(self) -> "StepUpRequest":
        if not self.password and not self.id_token:
            raise ValueError("send password or id_token")
        return self


class ApprovalDecisionRequest(BaseModel):
    """Body of ``POST /v1/platform/approvals/{id}/{approve|reject|cancel}``."""

    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=1000)


class ApprovalListQuery(BaseModel):
    """Query string of ``GET /v1/platform/approvals``."""

    status: str | None = Field(default=None, pattern=r"^(open|pending|scheduled|executed|failed|rejected|cancelled|expired)$")
    limit: int = Field(default=50, ge=1, le=200)


class TenantHealthBand(StrEnum):
    healthy = "healthy"
    watch = "watch"
    at_risk = "at_risk"


class TenantListSort(StrEnum):
    """Columns the platform tenant list sorts by (platform audit Phase 2a)."""

    created_at = "created_at"
    company_name = "company_name"
    health_score = "health_score"
    last_activity_at = "last_activity_at"
    deletion_scheduled_at = "deletion_scheduled_at"


class MetricSeriesQuery(BaseModel):
    """Query string of ``GET /v1/platform/metrics`` (platform audit Phase 2a)."""

    metric: str = Field(min_length=1, max_length=64, pattern=r"^[a-z_]+$")
    days: int = Field(default=90, ge=1, le=365)
    tenant_id: str | None = Field(
        default=None, pattern=r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
    )


class TenantListQuery(BaseModel):
    """Query string of ``GET /v1/platform/tenants`` and its CSV export (paging is parsed separately)."""

    status: TenantStatus | None = None
    tier: SubscriptionTier | None = None
    q: str | None = Field(default=None, max_length=200)
    health: TenantHealthBand | None = None
    # A factor that lowered the tenant's health score (shared/tenant_health.py), for the Overview's attention links.
    factor: str | None = Field(default=None, pattern=r"^(inactivity|usage_drop|delivery_failures|limit_pressure)$")
    # The billing views (Phase 4b): a running trial, or an overdue subscription invoice.
    billing: str | None = Field(default=None, pattern=r"^(trial|past_due)$")
    sort: TenantListSort = TenantListSort.created_at
    direction: str = Field(default="desc", pattern=r"^(asc|desc)$")

    @field_validator("q")
    @classmethod
    def _blank_q_is_none(cls, value: str | None) -> str | None:
        stripped = value.strip() if value is not None else None
        return stripped or None


class CreateTenantUserRequest(BaseModel):
    """Create a staff/customer tenant_user.

    Breaking change (2026-07-20): `role` (singular) → `roles` + `primary_role`,
    the natural N=1 case of the general multi-role model — there are no
    production tenants yet, so no dual-path back-compat is kept.
    """

    email: str
    full_name: str = Field(min_length=1)
    roles: list[TenantUserRole] = Field(min_length=1)
    primary_role: TenantUserRole | None = None

    @model_validator(mode="after")
    def _default_and_validate_primary_role(self) -> "CreateTenantUserRequest":
        # Deduplicate while preserving order so duplicate roles cannot violate PK(tenant_user_id, role).
        self.roles = list(dict.fromkeys(self.roles))
        if self.primary_role is None:
            self.primary_role = self.roles[0]
        elif self.primary_role not in self.roles:
            raise ValueError("primary_role must be one of the assigned roles")
        return self


class UpdateTenantUserRequest(BaseModel):
    """Partial update of a tenant_user — all fields optional.

    Replaces the previous unvalidated raw-dict filter in handler.py. When
    `roles` is present, `primary_role` (if also present) must be one of them;
    if absent, it defaults to `roles[0]`.
    """

    full_name: str | None = Field(default=None, min_length=1)
    locale: str | None = None
    roles: list[TenantUserRole] | None = Field(default=None, min_length=1)
    primary_role: TenantUserRole | None = None

    @model_validator(mode="after")
    def _default_and_validate_primary_role(self) -> "UpdateTenantUserRequest":
        if self.roles is not None:
            self.roles = list(dict.fromkeys(self.roles))
            if self.primary_role is None:
                self.primary_role = self.roles[0]
            elif self.primary_role not in self.roles:
                raise ValueError("primary_role must be one of the assigned roles")
        elif self.primary_role is not None:
            raise ValueError("primary_role requires roles to also be provided")
        return self


class WebhookEventType(StrEnum):
    # Every event listed here has an active backend dispatcher verified by
    # tests/unit/test_tenant_admin_phase0.py (TA-01 / TC-15 / D1).
    container_status_updated = "container.status_updated"
    billing_payment_due = "billing.payment_due"
    release_note_generated = "release_note.generated"
    packing_list_approved = "packing_list.approved"


class UpdateTenantSecurityRequest(BaseModel):
    """PUT /v1/tenant/security — tenant MFA and session policy (TC-13 / D6)."""

    require_mfa_admins: bool = True
    require_mfa_staff: bool = False
    session_timeout_minutes: int = Field(default=480, ge=15, le=1440)


class MergeCustomersRequest(BaseModel):
    """POST /v1/customers/merge — preview or execute duplicate customer merge (TC-11)."""

    source_customer_id: str = Field(min_length=1)
    target_customer_id: str = Field(min_length=1)
    dry_run: bool = False


class ScheduledReportKind(StrEnum):
    summary = "summary"
    receivables = "receivables"
    sla = "sla"
    team = "team"
    claims_refunds = "claims_refunds"
    storage_fees = "storage_fees"


class ScheduledReportFrequency(StrEnum):
    weekly = "weekly"
    monthly = "monthly"


class CreateScheduledReportRequest(BaseModel):
    """POST /v1/tenant/scheduled-reports — schedule a recurring report digest (TC-19)."""

    report_kind: ScheduledReportKind = ScheduledReportKind.summary
    frequency: ScheduledReportFrequency = ScheduledReportFrequency.weekly
    recipient_user_ids: list[str] = Field(default_factory=list, max_length=25)
    enabled: bool = True


class UpdateScheduledReportRequest(BaseModel):
    """PATCH /v1/tenant/scheduled-reports/{id} — update a scheduled report (TC-19)."""

    frequency: ScheduledReportFrequency | None = None
    recipient_user_ids: list[str] | None = Field(default=None, max_length=25)
    enabled: bool | None = None


class PlanUpgradeRequest(BaseModel):
    """POST /v1/tenants/me/plan/upgrade-request — request a plan upgrade (TC-20)."""

    requested_tier: SubscriptionTier
    notes: str | None = Field(default=None, max_length=1000)


class WebhookConfigRequest(BaseModel):
    """Webhook configuration update.

    The signing secret is managed server-side. Use the rotate-secret endpoint
    to generate or rotate the HMAC-SHA256 signing key.
    """

    endpoint_url: str = Field(pattern=r"^https://")
    enabled: bool
    events: list[WebhookEventType] = Field(default_factory=list)

    @field_validator("endpoint_url")
    @classmethod
    def _endpoint_must_be_public(cls, value: str) -> str:
        # Syntactic SSRF check only (no DNS at validation time); the delivery
        # path re-resolves and pins the address — see shared/url_safety.py.
        try:
            validate_public_https_url(value)
        except UnsafeUrlError as exc:
            raise ValueError(str(exc)) from exc
        return value


class UpdateTenantConfigRequest(BaseModel):
    branding: dict[str, Any] | None = None
    notification_preferences: dict[str, Any] | None = None
    webhook_config: WebhookConfigRequest | None = None
    default_transit_days: int | None = Field(default=None, ge=1, le=365)


class LogoUploadRequest(BaseModel):
    """Presigned-upload request for the tenant's logo (FD-29)."""

    filename: str = Field(min_length=1, max_length=255)
    content_type: str = Field(min_length=1, max_length=100)
    #: The file's size in bytes; at most 5 MB (shared.uploads.TENANT_LOGO), checked by the upload policy.
    size_bytes: int | None = None


class SetLogoRequest(BaseModel):
    """Use an uploaded file as the tenant's logo (FD-29). The key must be one this tenant's presign returned."""

    file_key: str = Field(min_length=1, max_length=512)


class PaystackConfigRequest(BaseModel):
    """Connect this tenant's own Paystack account (audit gap: multi-tenant
    payment gateway, 2026-07-19).

    Unlike webhook_config, there is nothing to partially merge — a new key
    always fully replaces whatever was stored (same posture as webhook
    secret rotation). The key is validated for shape here; PUT
    /v1/tenant/config/paystack/test proves it actually works against the
    live Paystack API.
    """

    secret_key: str = Field(pattern=r"^sk_(test|live)_[A-Za-z0-9]{20,}$")


class PayoutAccountRequest(BaseModel):
    """1-step Nigerian payout bank account for ODUM-Managed Paystack DVAs (Option S1)."""

    bank_code: str = Field(..., min_length=2, max_length=20)
    bank_name: str = Field(..., min_length=2, max_length=120)
    account_number: str = Field(..., min_length=10, max_length=10)

    @field_validator("account_number")
    @classmethod
    def check_nuban(cls, v: str) -> str:
        v = v.strip()
        if not re.fullmatch(r"\d{10}", v):
            raise ValueError("Account number must be a 10-digit Nigerian NUBAN")
        return v


class MarkupType(StrEnum):
    percentage = "percentage"
    flat = "flat"


class UpdateDollarRateMarkupRequest(BaseModel):
    """The dollar rate is no longer typed in directly — the base rate is
    fetched live from Bybit's P2P order book (shared/fx_rate.py) and a
    tenant only controls the markup layered on top of it. `ge=0` on both:
    a markup discounting below Bybit's own rate isn't a "markup"."""

    markup_type: MarkupType
    markup_value: Decimal = Field(ge=Decimal("0"))


class CbmRateCurrency(StrEnum):
    usd = "usd"
    ngn = "ngn"


class CbmRateMode(StrEnum):
    flat = "flat"
    per_package_type = "per_package_type"


class UpdateCbmRateRequest(BaseModel):
    """CBM rate is priced per package type (carton/bag/bale) — "flat" is
    just the case where all three rates are equal, enforced here rather
    than as a separate code path downstream. Package types other than
    carton/bag/bale (pallet, item, mixed, unspecified, or any other free-
    text value) bill at the carton rate (shared/cbm_rate.py)."""

    currency: CbmRateCurrency
    rate_mode: CbmRateMode
    carton_rate: Decimal = Field(gt=Decimal("0"))
    bag_rate: Decimal | None = Field(default=None, gt=Decimal("0"))
    bale_rate: Decimal | None = Field(default=None, gt=Decimal("0"))
    # Minimum billable CBM per line item (floor applied at packing-list entry).
    # Optional — omit to leave the current value unchanged.
    min_cbm_per_item: Decimal | None = Field(default=None, gt=Decimal("0"))

    @model_validator(mode="after")
    def _resolve_per_type_rates(self) -> "UpdateCbmRateRequest":
        if self.rate_mode == CbmRateMode.flat:
            self.bag_rate = self.carton_rate
            self.bale_rate = self.carton_rate
        elif self.bag_rate is None or self.bale_rate is None:
            raise ValueError("bag_rate and bale_rate are required when rate_mode is per_package_type")
        return self


class NotificationChannel(StrEnum):
    sms = "sms"
    email = "email"
    whatsapp = "whatsapp"


class UpsertNotificationTemplateRequest(BaseModel):
    template_body: str = Field(min_length=1)
    subject: str | None = None


class CustomerRegistrationRequest(BaseModel):
    name: str = Field(min_length=1)
    email: str = Field(min_length=5)
    phone: str = Field(min_length=1)
    whatsapp: str | None = None
    notification_consent: list[str] | None = None
    # Optional so POST /v1/register (body-resolved tenant, kept for backward
    # compatibility) keeps working; POST /v1/register/{slug} supplies the
    # slug via the path instead and this field is ignored there.
    slug: str | None = None


class AcceptCustomerInviteRequest(BaseModel):
    """Body for POST /v1/invites/{token}/accept — claims an invite."""

    email: str = Field(min_length=5)
    password: str = Field(min_length=8)


class RequestContactChangeRequest(BaseModel):
    """Body for POST /v1/customers/{id}/contact-change: the number a customer wants, before it is confirmed (CU-22)."""

    model_config = ConfigDict(extra="forbid")

    field: Literal["phone", "whatsapp"]
    value: str = Field(min_length=4, max_length=32)


class ConfirmContactChangeRequest(BaseModel):
    """Body for POST /v1/customers/{id}/contact-change/confirm: the code sent to the new number (CU-22)."""

    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=6, max_length=12)


class ActivateAccountRequest(BaseModel):
    """Body for POST /v1/activate/{token} — a provisioned staff/admin sets their
    own password via the ShipX activation link."""

    password: str = Field(min_length=8)


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class TenantResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    company_name: str
    primary_contact_email: str
    subscription_tier: SubscriptionTier
    status: TenantStatus
    created_at: datetime


class TenantDetailResponse(TenantResponse):
    branding_config: dict[str, Any] | None = None
    notification_preferences: dict[str, Any] | None = None
    metrics: dict[str, Any] | None = None


class TenantUserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    email: str
    full_name: str
    role: TenantUserRole  # Primary role — kept for every existing single-role consumer
    roles: list[TenantUserRole] = Field(default_factory=list)
    status: TenantUserStatus
    cognito_sub: str | None = None
    created_at: datetime


class UsageLimitsNested(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    users: int
    containers_per_month: int
    storage_gb: float


class NotificationsNested(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sms_sent: int = 0
    whatsapp_sent: int = 0
    emails_sent: int = 0


class TenantUsageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    tenant_id: str
    period: str
    subscription_tier: SubscriptionTier
    limits: UsageLimitsNested
    api_calls: int = 0
    notifications: NotificationsNested


class SelfRegistrationUpdateRequest(BaseModel):
    """Turn customer self-signup on or off for the calling tenant.

    A single required field rather than an optional one: a PATCH that silently
    did nothing when `enabled` was omitted would be indistinguishable, to the
    caller, from one that worked.
    """

    enabled: bool


class UpdatePolicyRequest(BaseModel):
    """PUT /v1/tenant/policies — update a single business policy with an effective date (TC-01, D4)."""

    policy_key: str = Field(min_length=1)
    value: dict[str, Any]
    effective_date: date | None = None


class UpdateCustomerCreditRequest(BaseModel):
    """PATCH /v1/customers/{id}/credit — per-customer credit limit and payment terms (TC-04, D3).

    Supplying ``None`` clears the per-customer override so the customer falls back to the
    tenant default from the Policies page.
    """

    credit_limit_ngn: Decimal | None = Field(default=None, ge=Decimal("0"), allow_inf_nan=False)
    credit_terms_days: int | None = Field(default=None, ge=0, le=365)


class CreateCustomerNoteRequest(BaseModel):
    """POST /v1/customers/{id}/notes — add an internal customer note (Phase 2, TC-10)."""

    body: str = Field(min_length=1, max_length=2000)


# ---------------------------------------------------------------------------
# Tenant 360: internal notes and contacts (platform audit Phase 2b, C-10)
# ---------------------------------------------------------------------------


class CreateTenantNoteRequest(BaseModel):
    """Body of ``POST /v1/platform/tenants/{id}/notes``: an internal note the tenant never sees."""

    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, max_length=5000)
    pinned: bool = False

    @field_validator("body")
    @classmethod
    def _body_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("body must not be blank")
        return stripped


class UpdateTenantNoteRequest(BaseModel):
    """Body of ``PATCH /v1/platform/tenants/{id}/notes/{note_id}``: new text, pin state, or both."""

    model_config = ConfigDict(extra="forbid")

    body: str | None = Field(default=None, min_length=1, max_length=5000)
    pinned: bool | None = None

    @field_validator("body")
    @classmethod
    def _body_not_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("body must not be blank")
        return stripped

    @model_validator(mode="after")
    def _something_to_change(self) -> "UpdateTenantNoteRequest":
        if self.body is None and self.pinned is None:
            raise ValueError("Send body, pinned or both")
        return self


class TenantContactRole(StrEnum):
    owner = "owner"
    billing = "billing"
    technical = "technical"
    operations = "operations"
    other = "other"


def _contact_email(value: str | None) -> str | None:
    if value is None:
        return None
    email = value.strip().lower()
    if not email:
        return None
    local, at, domain = email.partition("@")
    if not at or not local or "." not in domain or " " in email:
        raise ValueError("must be an email address")
    return email


def _contact_phone(value: str | None) -> str | None:
    if value is None:
        return None
    phone = value.strip()
    if not phone:
        return None
    digits = sum(ch.isdigit() for ch in phone)
    if digits < 7 or any(not (ch.isdigit() or ch in "+ -()") for ch in phone):
        raise ValueError("must be a phone number")
    return phone


def _optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    return value.strip() or None


class CreateTenantContactRequest(BaseModel):
    """Body of ``POST /v1/platform/tenants/{id}/contacts``. An email or a phone number is required."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    role: TenantContactRole
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=40)
    is_primary: bool = False
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("email")
    @classmethod
    def _email_shape(cls, value: str | None) -> str | None:
        return _contact_email(value)

    @field_validator("phone")
    @classmethod
    def _phone_shape(cls, value: str | None) -> str | None:
        return _contact_phone(value)

    @field_validator("notes")
    @classmethod
    def _notes_text(cls, value: str | None) -> str | None:
        return _optional_text(value)

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("name must not be blank")
        return stripped

    @model_validator(mode="after")
    def _reachable(self) -> "CreateTenantContactRequest":
        if self.email is None and self.phone is None:
            raise ValueError("Give an email address or a phone number")
        return self


class UpdateTenantContactRequest(BaseModel):
    """Body of ``PATCH /v1/platform/tenants/{id}/contacts/{contact_id}``: only the fields sent change.

    Sending ``email`` or ``phone`` as an empty string clears it; the row must still keep one of the two.
    """

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    role: TenantContactRole | None = None
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=40)
    is_primary: bool | None = None
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("email")
    @classmethod
    def _email_shape(cls, value: str | None) -> str | None:
        return _contact_email(value)

    @field_validator("phone")
    @classmethod
    def _phone_shape(cls, value: str | None) -> str | None:
        return _contact_phone(value)

    @field_validator("notes")
    @classmethod
    def _notes_text(cls, value: str | None) -> str | None:
        return _optional_text(value)

    @field_validator("name")
    @classmethod
    def _name_not_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("name must not be blank")
        return stripped

    @model_validator(mode="after")
    def _something_to_change(self) -> "UpdateTenantContactRequest":
        if not self.model_fields_set:
            raise ValueError("Send at least one field to change")
        return self


# ---------------------------------------------------------------------------
# Tenant admin recovery (platform audit Phase 2c, C-24)
# ---------------------------------------------------------------------------


def _reason_text(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("reason must not be blank")
    return stripped


class TenantAdminRecoveryRequest(BaseModel):
    """Body of ``POST /v1/platform/tenants/{id}/users/{user_id}/resend-invite | reset-password | sign-out``.

    The reason (a ticket number, who asked) goes on the platform audit row; support changes nothing in a tenant
    without saying why.
    """

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        return _reason_text(value)


class TransferTenantAdminRequest(BaseModel):
    """Body of ``POST /v1/platform/tenants/{id}/transfer-admin``: give admin rights to a staff member.

    ``from_user_id`` names an admin who loses the rights once the new admin has them (leave it out to add an admin and
    keep the others). Their other staff roles stay; with none left, ``deactivate_previous`` must be true, as a staff
    account with no staff role cannot do anything. A transfer needs a second platform admin (decision D4); ``confirm``
    (the tenant's slug) is read only from a sole admin.
    """

    model_config = ConfigDict(extra="forbid")

    to_user_id: UUID
    from_user_id: UUID | None = None
    deactivate_previous: bool = False
    reason: str = Field(min_length=1, max_length=2000)
    confirm: str | None = Field(default=None, max_length=200)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        return _reason_text(value)

    @model_validator(mode="after")
    def _two_people(self) -> "TransferTenantAdminRequest":
        if self.from_user_id is not None and self.from_user_id == self.to_user_id:
            raise ValueError("The new admin and the previous admin must be different people")
        if self.deactivate_previous and self.from_user_id is None:
            raise ValueError("deactivate_previous needs from_user_id")
        return self


# ---------------------------------------------------------------------------
# Operations (platform audit Phase 3a)
# ---------------------------------------------------------------------------


class JobRerunRequest(BaseModel):
    """Body of ``POST /v1/platform/ops/jobs/{job}/run``: an extra run of a job, now (a second admin approves).

    ``confirm`` (the job name) is read only from a sole admin, as for the other protected actions.
    """

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)
    confirm: str | None = Field(default=None, max_length=200)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        return _reason_text(value)


class JobRunsQuery(BaseModel):
    """Query of ``GET /v1/platform/ops/jobs/{job}/runs``: ``limit`` runs older than ``before``."""

    model_config = ConfigDict(extra="forbid")

    limit: int = Field(default=25, ge=1, le=100)
    before: datetime | None = None


class DeliveryQuery(BaseModel):
    """Query of ``GET /v1/platform/ops/notifications``: the window in days (1, 7, 30 or 90)."""

    model_config = ConfigDict(extra="forbid")

    days: int = Field(default=7)


class GatewayTestRequest(BaseModel):
    """Body of ``POST /v1/platform/settings/{kind}-gateway/test``: where to send the test message.

    A phone number for SMS and WhatsApp (local ``0…`` numbers take the Nigerian code), an email address for email.
    Typed by the admin; the console never offers customer contacts.
    """

    model_config = ConfigDict(extra="forbid")

    destination: str = Field(min_length=3, max_length=254)


# ---------------------------------------------------------------------------
# Maintenance windows and announcements (platform audit Phase 3b)
# ---------------------------------------------------------------------------


class ScheduleMaintenanceWindowRequest(BaseModel):
    """Body of ``POST /v1/platform/maintenance-windows``: a window a second admin approves (decision D4).

    ``mode`` is ``read_only`` by default (decision D9). Times must carry a timezone. ``confirm`` (``maintenance``) is
    read only from a sole admin.
    """

    model_config = ConfigDict(extra="forbid")

    starts_at: AwareDatetime
    ends_at: AwareDatetime
    mode: Literal["full", "read_only"] = "read_only"
    message: str = Field(min_length=1, max_length=500)
    notice_hours: int = Field(default=24, ge=0, le=168)
    confirm: str | None = Field(default=None, max_length=200)

    @field_validator("message")
    @classmethod
    def _message_not_blank(cls, value: str) -> str:
        return _reason_text(value)


class CreatePlatformAnnouncementRequest(BaseModel):
    """Body of ``POST /v1/platform/announcements``: a notice to tenant admins.

    ``audience``: ``all``, ``plans`` (``plans`` lists subscription tiers) or ``tenants`` (``tenant_ids``). ``starts_at``
    defaults to now; ``expires_at`` is optional.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=120)
    body: str = Field(min_length=1, max_length=2000)
    severity: Literal["info", "warning", "critical"] = "info"
    audience: Literal["all", "plans", "tenants"] = "all"
    plans: list[SubscriptionTier] = Field(default_factory=list, max_length=3)
    tenant_ids: list[UUID] = Field(default_factory=list, max_length=500)
    send_email: bool = False
    starts_at: AwareDatetime | None = None
    expires_at: AwareDatetime | None = None

    @field_validator("title", "body")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        return _reason_text(value)

    @model_validator(mode="after")
    def _audience_has_targets(self) -> "CreatePlatformAnnouncementRequest":
        if self.audience == "plans" and not self.plans:
            raise ValueError("Choose at least one plan")
        if self.audience == "tenants" and not self.tenant_ids:
            raise ValueError("Choose at least one tenant")
        return self


# ---------------------------------------------------------------------------
# Support: accountable impersonation and lookup (platform audit Phase 3c)
# ---------------------------------------------------------------------------


class StartImpersonationRequest(BaseModel):
    """Body of ``POST /v1/platform/tenants/{id}/impersonate``: why support is looking (decision D5)."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)
    ticket_ref: str | None = Field(default=None, max_length=100)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        return _reason_text(value)

    @field_validator("ticket_ref")
    @classmethod
    def _ticket_or_none(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None


class ImpersonationListQuery(BaseModel):
    """Query of ``GET /v1/platform/impersonation``: ``active=true`` (default) for live sessions only."""

    model_config = ConfigDict(extra="forbid")

    active: bool = True
    limit: int = Field(default=100, ge=1, le=200)


class EndImpersonationQuery(BaseModel):
    """Query of ``DELETE /v1/platform/impersonation/{id}``.

    ``reason=abandoned`` is what the console sends for a session a page reload left open (impersonation audit IM-13);
    anything else is an admin ending a session by hand.
    """

    model_config = ConfigDict(extra="forbid")

    reason: Literal["manual", "abandoned"] = "manual"


class PlatformLookupQuery(BaseModel):
    """Query of ``GET /v1/platform/lookup``: an email, tracking code, invoice number or release-note reference."""

    model_config = ConfigDict(extra="forbid")

    q: str = Field(min_length=3, max_length=254)


# ---------------------------------------------------------------------------
# Plans, subscriptions and invoices (platform audit Phase 4a)
# ---------------------------------------------------------------------------


class PlanLimitsBody(BaseModel):
    """Limits a plan version sets; any left out keep the current value."""

    model_config = ConfigDict(extra="forbid")

    users: int | None = Field(default=None, ge=0)
    containers_per_month: int | None = Field(default=None, ge=0)
    storage_gb: float | None = Field(default=None, ge=0)


class PlanVersionRequest(BaseModel):
    """Body of ``POST /v1/platform/plan-versions/{tier}``: what the new version changes. A change to the USD or naira
    price, currency or cycle needs a second admin (decision D4); ``confirm`` (the tier) is read only from a sole admin.
    ``price_ngn_minor`` is the naira list price in kobo, for the same cycle (migration 096)."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=500)
    price_minor: int | None = Field(default=None, ge=0, le=100_000_000)
    price_ngn_minor: int | None = Field(default=None, ge=0, le=100_000_000_000)
    # Paying ahead (migration 102): the naira price for a quarter and for a year of a monthly version.
    price_ngn_quarterly_minor: int | None = Field(default=None, ge=0, le=300_000_000_000)
    price_ngn_annual_minor: int | None = Field(default=None, ge=0, le=1_200_000_000_000)
    currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    billing_cycle: Literal["monthly", "annual"] | None = None
    limits: PlanLimitsBody | None = None
    features: list[str] | None = Field(default=None, max_length=30)
    confirm: str | None = Field(default=None, max_length=200)

    @field_validator("features")
    @classmethod
    def _features(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [f.strip() for f in value if f.strip()]
        if any(len(f) > 120 for f in cleaned):
            raise ValueError("Each feature is at most 120 characters")
        return cleaned

    def changes(self) -> dict[str, Any]:
        """The fields to change, limits as a plain dict without the ones left out."""
        data = self.model_dump(exclude={"confirm"}, exclude_none=True)
        if self.limits is not None:
            data["limits"] = self.limits.model_dump(exclude_none=True)
        return data


class RecordSubscriptionInvoiceRequest(BaseModel):
    """Body of ``POST /v1/platform/tenants/{id}/invoices``: an invoice raised outside ShipX (decision D1), in the
    currency actually billed (D10)."""

    model_config = ConfigDict(extra="forbid")

    period_start: date
    period_end: date
    amount_minor: int = Field(ge=0, le=10_000_000_000)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    issued_at: date | None = None
    due_at: date
    notes: str | None = Field(default=None, max_length=1000)


class MarkInvoicePaidRequest(BaseModel):
    """Body of ``POST /v1/platform/tenants/{id}/invoices/{invoice_id}/paid``."""

    model_config = ConfigDict(extra="forbid")

    paid_at: date | None = None
    payment_reference: str | None = Field(default=None, max_length=120)


class PayInvoiceRequest(BaseModel):
    """Body of ``POST /v1/tenants/me/plan/invoices/{invoice_id}/pay`` (migration 099): where Paystack sends the browser
    back to. Checked against our own origins (``shared.origin_guard.callback_url_allowed``)."""

    model_config = ConfigDict(extra="forbid")

    callback_url: str | None = Field(default=None, max_length=500)


class BillingCycleRequest(BaseModel):
    """Body of ``POST /v1/tenants/me/plan/billing-cycle`` (migration 102): the cycle to pay on from the next period."""

    model_config = ConfigDict(extra="forbid")

    billing_cycle: Literal["monthly", "quarterly", "annual"]


class BuyAddonRequest(BaseModel):
    """Body of ``POST /v1/tenants/me/plan/addons`` (migration 101)."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["extra_containers", "extra_seats"]
    quantity: int = Field(ge=1, le=50)


class BuyMessageCreditsRequest(BaseModel):
    """Body of ``POST /v1/tenants/me/plan/message-credits`` (migration 100): how many packs of 1,000 messages."""

    model_config = ConfigDict(extra="forbid")

    packs: int = Field(ge=1, le=50)


class VerifyInvoicePaymentRequest(BaseModel):
    """Body of ``POST /v1/tenants/me/plan/invoices/{invoice_id}/verify`` (migration 099): the reference Paystack appended
    to the return URL, ``SUB-{invoice id}.{nonce}``."""

    model_config = ConfigDict(extra="forbid")

    reference: str = Field(pattern=r"^SUB-[0-9a-f-]{36}\.[0-9a-f]{1,32}$", max_length=80)


class ExtendTrialRequest(BaseModel):
    """Body of ``POST /v1/platform/tenants/{id}/subscription/extend-trial`` (Phase 4b, C-04).

    Also restarts a trial that has expired: the tenant's trial-ended suspension is lifted.
    """

    model_config = ConfigDict(extra="forbid")

    trial_ends_at: datetime
    reason: str = Field(min_length=1, max_length=500)

    @field_validator("trial_ends_at")
    @classmethod
    def _aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("trial_ends_at must include a timezone")
        return value

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("reason must not be blank")
        return stripped


class ConvertTrialRequest(BaseModel):
    """Body of ``POST /v1/platform/tenants/{id}/subscription/convert`` (Phase 4b, C-04): a trial becomes paid."""

    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=500)


class ProposeSuspensionRequest(BaseModel):
    """Body of ``POST /v1/platform/tenants/{id}/dunning/propose-suspension`` (Phase 4b, C-14).

    ``confirm`` is the tenant's slug, typed only when no other admin could approve (decision D4).
    """

    model_config = ConfigDict(extra="forbid")

    reason: str | None = Field(default=None, max_length=500)
    confirm: str | None = Field(default=None, max_length=120)


# ---------------------------------------------------------------------------
# Overrides register and feature flags (platform audit Phase 4c, C-15, C-16)
# ---------------------------------------------------------------------------

LimitDimension = Literal["users", "containers_per_month", "storage_gb", "warehouses", "messages_per_month"]
_UNLIMITED = 999999


def _not_blank(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("must not be blank")
    return stripped


class AddLimitOverrideRequest(BaseModel):
    """Body of ``POST /v1/platform/tenants/{id}/overrides``: one limit, its value, why, and until when."""

    model_config = ConfigDict(extra="forbid")

    dimension: LimitDimension
    value: float = Field(ge=0, le=_UNLIMITED)
    reason: str = Field(min_length=1, max_length=500)
    expires_at: AwareDatetime

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        return _not_blank(value)

    @model_validator(mode="after")
    def _whole_counts(self) -> "AddLimitOverrideRequest":
        if self.dimension != "storage_gb" and not float(self.value).is_integer():
            raise ValueError(f"{self.dimension} must be a whole number")
        return self


class RemoveLimitOverrideRequest(BaseModel):
    """Body of ``POST /v1/platform/tenants/{id}/overrides/{override_id}/remove``."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        return _not_blank(value)


class OverrideRegisterQuery(BaseModel):
    """Query string of ``GET /v1/platform/overrides``: ``expiring_days`` narrows to those ending that soon."""

    expiring_days: int | None = Field(default=None, ge=1, le=365)


def _plan_values(value: dict[str, bool]) -> dict[str, bool]:
    unknown = set(value) - {tier.value for tier in SubscriptionTier}
    if unknown:
        raise ValueError(f"unknown plans: {', '.join(sorted(unknown))}")
    return value


class CreateFeatureFlagRequest(BaseModel):
    """Body of ``POST /v1/platform/feature-flags``."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=r"^[a-z][a-z0-9_]{2,59}$")
    description: str = Field(min_length=1, max_length=300)
    default_enabled: bool = False
    # Plan → on/off; a plan left out follows the default.
    plan_values: dict[str, bool] = Field(default_factory=dict)

    @field_validator("description")
    @classmethod
    def _description_not_blank(cls, value: str) -> str:
        return _not_blank(value)

    @field_validator("plan_values")
    @classmethod
    def _known_plans(cls, value: dict[str, bool]) -> dict[str, bool]:
        return _plan_values(value)


class UpdateFeatureFlagRequest(BaseModel):
    """Body of ``PATCH /v1/platform/feature-flags/{key}``; only what is sent changes, and ``plan_values`` replaces the
    whole map."""

    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(default=None, min_length=1, max_length=300)
    default_enabled: bool | None = None
    plan_values: dict[str, bool] | None = None

    @field_validator("plan_values")
    @classmethod
    def _plans(cls, value: dict[str, bool] | None) -> dict[str, bool] | None:
        return None if value is None else _plan_values(value)

    @model_validator(mode="after")
    def _something(self) -> "UpdateFeatureFlagRequest":
        if not self.model_fields_set:
            raise ValueError("nothing to change")
        for name in self.model_fields_set:
            if getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class SetTenantFeatureFlagRequest(BaseModel):
    """Body of ``PUT /v1/platform/tenants/{id}/features/{key}``: this tenant's own value, and why."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool
    reason: str = Field(min_length=1, max_length=500)

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        return _not_blank(value)


# ---------------------------------------------------------------------------
# Security area: audit log and security events (platform audit Phase 5a, C-31, C-32)
# ---------------------------------------------------------------------------


class PlatformAuditQuery(BaseModel):
    """Query string of ``GET /v1/platform/audit-log`` and ``…/audit-log/export``."""

    tenant_id: UUID | None = None
    action: str | None = Field(default=None, pattern=r"^[A-Z][A-Z_]{2,59}$")
    actor: UUID | None = None  # a platform_user id
    date_from: date | None = None
    date_to: date | None = None
    q: str | None = Field(default=None, min_length=2, max_length=100)

    @model_validator(mode="after")
    def _range_in_order(self) -> "PlatformAuditQuery":
        if self.date_from and self.date_to and self.date_to < self.date_from:
            raise ValueError("date_to is before date_from")
        return self

    def filters(self) -> dict[str, Any]:
        """The repository's keyword filters."""
        return {
            "target_tenant_id": str(self.tenant_id) if self.tenant_id else None,
            "action": self.action,
            "actor_user_id": str(self.actor) if self.actor else None,
            "date_from": self.date_from,
            "date_to": self.date_to,
            "q": self.q.strip() if self.q else None,
        }


SecurityEventKind = Literal[
    "rate_limited",
    "step_up_failed",
    "cross_tenant_refused",
    "permission_refused",
    "impersonation_started",
    "ended_session_token",
]


class SecurityEventQuery(BaseModel):
    """Query string of ``GET /v1/platform/security-events``."""

    kind: SecurityEventKind | None = None
    tenant_id: UUID | None = None
    date_from: date | None = None
    date_to: date | None = None
    ip: str | None = Field(default=None, max_length=64, pattern=r"^[0-9A-Fa-f:.]+$")


# ---------------------------------------------------------------------------
# Data requests and the onboarding pipeline (platform audit Phase 5b, C-27, C-33)
# ---------------------------------------------------------------------------


class UpdateOnboardingRequest(BaseModel):
    """Body of ``PATCH /v1/platform/onboarding-requests/{id}``: any of status (with a reason to reject), owner (a
    platform admin's id, or null to unassign) and next step (null clears it). Only what is sent changes."""

    model_config = ConfigDict(extra="forbid")

    status: OnboardingRequestStatus | None = None
    rejection_reason: str | None = Field(default=None, max_length=2000)
    owner_id: UUID | None = None
    next_step: str | None = Field(default=None, max_length=300)

    @field_validator("next_step")
    @classmethod
    def _blank_is_none(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None

    @model_validator(mode="after")
    def _something(self) -> "UpdateOnboardingRequest":
        if not self.model_fields_set - {"rejection_reason"}:
            raise ValueError("nothing to change")
        if "status" in self.model_fields_set and self.status is None:
            raise ValueError("status cannot be null")
        return self


class AddOnboardingNoteRequest(BaseModel):
    """Body of ``POST /v1/platform/onboarding-requests/{id}/notes``."""

    model_config = ConfigDict(extra="forbid")

    body: str = Field(min_length=1, max_length=2000)

    @field_validator("body")
    @classmethod
    def _body_not_blank(cls, value: str) -> str:
        return _not_blank(value)


class DataRequestQuery(BaseModel):
    """Query string of ``GET /v1/platform/data-requests``."""

    kind: Literal["customer_export", "customer_erasure", "tenant_export", "tenant_deletion"] | None = None
    tenant_id: UUID | None = None
    date_from: date | None = None
    date_to: date | None = None


# ---------------------------------------------------------------------------
# Default notification templates (platform audit Phase 5c, C-35)
# ---------------------------------------------------------------------------


class PlatformNotificationTemplateRequest(BaseModel):
    """Body of ``PUT /v1/platform/notification-templates/{event_type}/{channel}``: ShipX's default text (or, for
    WhatsApp, a Meta template name). The service checks it renders."""

    model_config = ConfigDict(extra="forbid")

    template_body: str = Field(min_length=1, max_length=20000)
    subject: str | None = Field(default=None, max_length=500)

    @field_validator("template_body")
    @classmethod
    def _body_not_blank(cls, value: str) -> str:
        return _not_blank(value)
