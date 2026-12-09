# Task 03 — Pydantic Models & Validation (All Entities)

## Objective

Define all Pydantic v2 models for request validation, response serialization, and internal domain objects across every service. These models are the single source of truth for data shapes.

## Depends On

- Task 01 (project structure)

## Conventions

- All models inherit from a `TenantScopedBase` that includes `tenant_id`
- Request models use `*Request` suffix; response models use `*Response`
- UUID fields use `str` type (not `uuid.UUID`) for JSON serialization simplicity
- Dates use `datetime` or `date` from stdlib; serialized as ISO 8601
- All monetary fields use `Decimal` with explicit precision
- Enums for all status/state fields

## Deliverables

### File: `shared/models.py` — Base Models

```python
from datetime import datetime
from decimal import Decimal
from pydantic import BaseModel, Field, ConfigDict

class TenantScopedBase(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    tenant_id: str

class TimestampMixin(BaseModel):
    created_at: datetime
    updated_at: datetime | None = None

class PaginationMeta(BaseModel):
    cursor: str | None = None
    has_more: bool = False
    total_count: int | None = None
```

### File: `services/tenant_management/models.py`

**Enums:**
- `SubscriptionTier`: starter, business, enterprise
- `TenantStatus`: active, suspended, offboarded
- `TenantUserRole`: tenant_admin, china_office_staff, nigeria_office_staff, warehouse_attendant, customer
- `TenantUserStatus`: active, deactivated

**Request Models:**
- `CreateTenantRequest`: company_name, primary_contact_email, primary_contact_phone?, origin_country (default "China"), destination_country (default "Nigeria"), subscription_tier, initial_admin: { email, full_name }
- `UpdateTenantRequest`: company_name?, primary_contact_email?, subscription_tier?, branding_config?, notification_preferences?
- `SuspendTenantRequest`: reason (required)
- `CreateTenantUserRequest`: email, full_name, role (TenantUserRole)
- `UpdateTenantConfigRequest`: branding?, notification_preferences?
- `UpdateDollarRateRequest`: rate (Decimal), currency_pair (default "USD_NGN")

**Response Models:**
- `TenantResponse`: id, company_name, primary_contact_email, subscription_tier, status, created_at
- `TenantDetailResponse`: extends TenantResponse + branding_config, notification_preferences, metrics
- `TenantUserResponse`: id, email, full_name, role, status, cognito_sub, created_at
- `TenantUsageResponse`: tenant_id, period, subscription_tier, limits (nested), api_calls, notifications (nested)
- `DollarRateResponse`: rate, currency_pair, effective_from, previous_rate

### File: `services/packing_list/models.py`

**Enums:**
- `PackingListStatus`: draft, pending_approval, approved, rejected

**Request Models:**
- `CreatePackingListRequest`: container_id, customer_id, items: list[PackingListItemInput]
- `PackingListItemInput`: description, weight_dispatch_kg?, weight_actual_kg?, length_cm?, width_cm?, height_cm?, received_date?
- `UpdatePackingListRequest`: items: list[UpdatePackingListItemInput] (allows adding/modifying items)
- `ApprovePackingListRequest`: comments?
- `RejectPackingListRequest`: comments (required), item_rejections?: list[{ item_id, reason }]

**Response Models:**
- `PackingListResponse`: id, container_id, customer_id, customer_name, status, items: list[PackingListItemResponse], total_cbm, total_weight_kg, carton_count, created_at
- `PackingListItemResponse`: id, description, weight_dispatch_kg, weight_actual_kg, carton_tag, tracking_code, cbm, length_cm, width_cm, height_cm, received_date

**Auto-generated fields (not in request, computed by service):**
- `carton_tag`: format `{tenant_short_code}-{container_number}-{zero_padded_sequence}`
- `tracking_code`: format `{tenant_short_code}-TRK-{YYYYMMDD}-{sequence}`
- `cbm`: `(length_cm × width_cm × height_cm) / 1_000_000`

### File: `services/manifest/models.py`

**Enums:**
- `VerificationStatus`: pending, verified, discrepancies_found

**Request Models:**
- `VerifyManifestRequest`: verification_status, discrepancies?: list[{ customer_id, carton_tags, type: "missing"|"damaged", notes }]

**Response Models:**
- `ManifestResponse`: id, container_id, container_number, total_customers, total_cartons, total_weight_kg, total_cbm, verification_status, customers: list[ManifestCustomerSummary], created_at
- `ManifestCustomerSummary`: customer_id, customer_name, packing_list_id, carton_count, total_weight_kg, total_cbm, carton_tags

### File: `services/tracking/models.py`

**Enums:**
- `TrackingStage`: received_china, packed, in_transit, arrived_nigeria, customs_clearance, cleared, ready_for_pickup, picked_up

**Request Models:**
- `UpdateShipmentStatusRequest`: stage (TrackingStage), notes?

**Response Models:**
- `TrackingResponse`: tracking_code, current_stage, company_name, stage_history: list[StageEvent], estimated_stages?: list[EstimatedStage]
- `StageEvent`: stage, occurred_at, notes?
- `EstimatedStage`: stage, estimated (date)

### File: `services/billing/models.py`

**Enums:**
- `PaymentStatus`: unpaid, partially_paid, paid, overpaid, waived, released_with_outstanding
- `CBMDisputeStatus`: submitted, acknowledged, investigating, escalated_china, resolved_adjusted, resolved_no_change, closed

**Request Models:**
- `FileCBMDisputeRequest`: reason (required), customer_measured_cbm?
- `ResolveCBMDisputeRequest`: status (resolved_adjusted | resolved_no_change), corrected_cbm? (required if adjusted), resolution_notes (required)

**Response Models:**
- `BillingResponse`: id, container_id, container_number, total_cbm, cbm_rate_usd, dollar_rate, subtotal_usd, subtotal_ngn, misc_fees: list, misc_fees_ngn, adjustments_ngn, carryover_ngn, storage_fees_ngn, total_due_ngn, total_paid_ngn, outstanding_ngn, payment_status, released_with_outstanding, billed_at, payments: list, carryovers: list
- `CBMDisputeResponse`: id, billing_id, original_cbm, corrected_cbm?, status, submitted_at

### File: `services/claims/models.py`

**Enums:**
- `DamageClaimStatus`: filed, under_inspection, inspection_complete, pending_resolution, resolved, closed
- `InspectionMethod`: delegate_visit, customer_evidence
- `ResolutionType`: refund, discount, no_action
- `ApprovalLevel`: nigeria_staff, tenant_admin, head_of_finance
- `MissingItemStatus`: reported, investigating, found_and_shipping, confirmed_lost, resolved
- `SeizedItemStatus`: seized, recovery_in_progress, recovered, permanently_lost

**Request Models:**
- `FileDamageClaimRequest`: container_id, cartons_affected: list[str], description
- `StartInspectionRequest`: inspection_method (InspectionMethod)
- `ResolveClaimRequest`: resolution_type, amount_usd?, amount_ngn?, discount_percentage?, reason (max 2,000 characters; **required, non-blank, when `resolution_type` is `no_action`**, validated by a model validator, because the customer is shown it)
- `LogMissingItemRequest`: manifest_id, customer_id, carton_tags: list[str], description
- `LogSeizedItemRequest`: container_id, customer_id, carton_tags: list[str], reason

**Response Models:**
- `DamageClaimResponse`: id, status, cartons_affected, upload_urls?, created_at
- `ClaimResolutionResponse`: resolution_type, amount_usd?, amount_ngn?, approval_level, refund_request_id?

### File: `services/payment_release/models.py`

**Enums:**
- `ReleaseNoteStatus`: active, picked_up, expired, cancelled
- `DelegateIdType`: national_id, drivers_license, passport

**Request Models:**
- `ConfirmPaymentRequest`: amount_ngn (Decimal), payment_method?, payment_reference?
- `GenerateReleaseNoteRequest`: billing_id, carton_tags: list[str], release_with_outstanding: bool = False, approval_notes? (required if release_with_outstanding)
- `RecordPickupRequest`: cartons_released (int), is_delegate: bool = False, collected_by_name? (required when not a delegate), delegate_name?, delegate_phone?, delegate_id_type?, delegate_id_number?, notes?, pickup_code? (max 20; checked only for a release note that carries a code, UX-09)

**Response Models:**
- `PaymentConfirmationResponse`: payment_id, billing_id, amount_ngn, new_payment_status, outstanding_ngn, release_note_available, confirmed_at
- `ReleaseNoteResponse`: id, reference_number, customer_name, container_number, carton_count, total_cartons_for_customer, is_partial_release, carton_tags, payment_status, status, authorized_at, warehouse_address
- `PickupRecordResponse`: release_note_id, release_note_status, pickup_record_id, pickup_date, pickup_time, attendant_name, remaining_cartons, shipment_status

### File: `services/refunds/models.py`

**Enums:**
- `RefundType`: overpayment, cbm_correction, damage_or_loss
- `RefundStatus`: pending_review, accounts_reviewed, pending_approval, approved, rejected, processed, applied_as_credit
- `CustomerChoice`: immediate_refund, credit_next_shipment

**Request Models:**
- `_BankDetails` (base, 2026-12-08): bank_name? (2–100), account_number? (`^\d{10}$`, NUBAN), account_name? (2–255), whitespace stripped. `_check_bank_details(choice)`, called by each subclass's validator: `immediate_refund` needs all three bank fields; any other choice refuses them (422).
- `CreateRefundRequest(_BankDetails)`: customer_id, billing_id?, damage_claim_id?, refund_type, amount_requested_ngn, customer_choice?, notes?, plus the bank fields
- `CustomerRefundChoiceRequest(_BankDetails)` (journey audit Phase 1c, JD-3): `customer_choice` required, plus the bank fields. Body of `PATCH /v1/refunds/{id}/customer-choice`.
- `UpdateRefundBankDetailsRequest`: bank_name (2–100), account_number (`^\d{10}$`), account_name (2–255), reason (3–500). Body of `PATCH /v1/refunds/{id}/bank-details`.
- `AccountsReviewRequest`: debt_check_passed (bool), debt_check_notes (required)
- `ApproveRefundRequest`: amount_approved_ngn, approval_level

**Response Models:**
- `RefundRequestResponse`: id, status, refund_type, amount_requested_ngn, amount_approved_ngn?, customer_choice, created_at
- Every refund response also carries `customer_choice_at` (timestamp or null) and `awaiting_customer` (bool, `pending_review` with no customer choice yet), since 2026-12-08 (built in `service._fmt_refund`, not a Pydantic model).

### File: `services/notification/models.py`

- `NotificationChannel`: sms, whatsapp, email
- `NotificationEvent`: shipment_update, payment_due, release_note_generated, cbm_dispute_update, damage_claim_update, packing_list_approved, tenant_onboarded, tenant_suspended
- `SendNotificationRequest`: event_type, recipient_phone?, recipient_email?, template_data: dict, tenant_id

### File: `services/metering/models.py`

- `MetricType`: api_calls, containers_processed, storage_bytes, users_active, sms_sent, whatsapp_sent, emails_sent
- `TierLimits`: users (int), containers_per_month (int), storage_gb (float)
- `UsageRecordResponse`: tenant_id, metric_type, value, period_start, period_end

## Acceptance Criteria

- [x] All enums match exactly the CHECK constraints in the database DDL
- [x] All request models have proper Pydantic validators (e.g., positive numbers, non-empty strings)
- [x] CBM auto-calculation in `PackingListItemInput` (`services/packing_list/models.py`) — note it divides by `Decimal("1000000")`, not the literal `1_000_000`, so a grep for the underscored form finds nothing (verified 2026-11-11).
- [x] Monetary fields use `Decimal` with `ge=0` where appropriate
- [x] All response models have `model_config = ConfigDict(from_attributes=True)` for ORM compatibility
- [x] Carton tag and tracking code format patterns are validated via regex where used as input

## `PackingListItemInput` — quantity & declared value (2026-11-12; updated 2026-11-25, PR #174)

```python
quantity: int = Field(default=1, ge=1)
identical_confirmed: bool = False
batch_ref: str | None = None
```

- **2026-11-25 (PR #174):** `MAX_ITEM_QUANTITY = 500` was removed — `quantity` has no artificial upper cap (`ge=1`) because the packing-list service enforces container CBM capacity (`CONTAINER_CAPACITY_EXCEEDED`) directly.
- Each line item is stored as a **single row with a single `carton_tag`** carrying `quantity = N` and line-total `cbm`/weights (no row expansion). `declared_value_usd` is stored **per unit**.
- `identical_confirmed` remains validated by the model whenever `quantity > 1`. See `08_api_packing_list.md`.

## Platform admin models (2026-11-28, platform audit Phase 0)

`services/tenant_management/models.py`:
- `OffboardTenantRequest` — `reason: str` (1–2000 characters; a blank reason is refused). The body of `DELETE /v1/platform/tenants/{id}`, stored on the `TENANT_OFFBOARDED` audit row (PA-04).
- `TenantListQuery` — `status: TenantStatus | None`, `tier: SubscriptionTier | None`, `q: str | None` (≤ 200; blank becomes `None`). The filters of `GET /v1/platform/tenants` (PA-02).
- `OffboardTenantRequest.confirm: str | None` (Phase 1) — the tenant slug, typed by a sole admin in place of a second approver (decision D4).

## Platform security models (2026-11-28, platform audit Phase 1)

All `extra="forbid"`.
- `PlatformAdminRole` (StrEnum) — `owner`, `admin`, `support`, `finance`.
- `InvitePlatformAdminRequest` — `email` (lower-cased, shape-checked), `name` (1–200, not blank), `role`. Body of `POST /v1/platform/admins`.
- `UpdatePlatformAdminRequest` — `role?`, `disabled?`; at least one. Body of `PATCH /v1/platform/admins/{id}`.
- `StepUpRequest` — `password?` (1–256), `mfa_code?` (six digits), `id_token?`; `password` or `id_token` required. Body of `POST /v1/platform/auth/step-up`.
- `ApprovalDecisionRequest` — `note?` (≤ 1000). Body of approve, reject and cancel.
- `ApprovalListQuery` — `status?` (`open` or one approval status), `limit` (1–200, default 50).
- `TenantListQuery` (extended, Phase 2a) — adds `health: TenantHealthBand | None`, `factor` (one of the four health factor keys), `sort: TenantListSort` (default `created_at`) and `direction` (`asc|desc`, default `desc`).
- `SuspensionCategory` (Phase 2b) — `non_payment|abuse|security|tenant_request|other`.
- `SuspendTenantRequest` (extended, Phase 2b) — `extra="forbid"`; `category` (default `other`), `reason` (1–2000, stripped, not blank), `effective_at: datetime | None` (must carry a timezone; the 90-day limit is checked by the service), `notify_tenant` (default `true`).
- `CreateTenantNoteRequest` / `UpdateTenantNoteRequest` (Phase 2b) — `body` (1–5000, not blank), `pinned`; the update needs at least one of them.
- `TenantContactRole` (Phase 2b) — `owner|billing|technical|operations|other`.
- `CreateTenantContactRequest` (Phase 2b) — `name` (1–200), `role`, `email?` (lower-cased, shape-checked), `phone?` (7+ digits, only `+ -()` besides), `is_primary`, `notes?` (≤ 1000); empty strings become `None`; an email or a phone is required.
- `UpdateTenantContactRequest` (Phase 2b) — the same fields, all optional; only the fields sent change (`model_fields_set`), at least one; `""` clears `email` / `phone`.
- `TenantAdminRecoveryRequest` (Phase 2c) — `extra="forbid"`; `reason` (1–500, stripped, not blank). Body of the resend-invite, reset-password and sign-out platform routes.
- `TransferTenantAdminRequest` (Phase 2c) — `extra="forbid"`; `to_user_id: UUID`, `from_user_id: UUID | None`, `deactivate_previous` (default false; needs `from_user_id`), `reason` (1–2000), `confirm` (≤ 200, the slug from a sole admin); the two ids must differ.
- `JobRerunRequest` (Phase 3a) — `extra="forbid"`; `reason` (1–500, stripped, not blank), `confirm` (≤ 200, the job name from a sole admin). Body of `POST /v1/platform/ops/jobs/{job}/run`.
- `JobRunsQuery` (Phase 3a) — `limit` (1–100, default 25), `before: datetime | None`. Query of `GET /v1/platform/ops/jobs/{job}/runs`.
- `DeliveryQuery` (Phase 3a) — `days` (default 7; the service accepts 1, 7, 30 or 90). Query of `GET /v1/platform/ops/notifications`.
- `GatewayTestRequest` (Phase 3a) — `extra="forbid"`; `destination` (3–254). Body of `POST /v1/platform/settings/{kind}-gateway/test`; the service checks it is a phone number or an email address.
- `notification_unit_costs` (Phase 3a) is a general setting validated in `platform._validate_unit_costs`: `{sms, whatsapp, email}`, each a number 0–10 (USD) or null.
- `ScheduleMaintenanceWindowRequest` (Phase 3b) — `extra="forbid"`; `starts_at`, `ends_at` (`AwareDatetime`: a timezone is required), `mode` (`full|read_only`, default `read_only`), `message` (1–500, not blank), `notice_hours` (0–168, default 24), `confirm` (≤ 200). The service checks order, the past and the 72-hour limit.
- `CreatePlatformAnnouncementRequest` (Phase 3b) — `extra="forbid"`; `title` (1–120), `body` (1–2000), `severity` (`info|warning|critical`), `audience` (`all|plans|tenants`), `plans: list[SubscriptionTier]` (≤ 3), `tenant_ids: list[UUID]` (≤ 500), `send_email`, `starts_at` / `expires_at` (aware). The audience must name its plans or tenants.
- `StartImpersonationRequest` (Phase 3c) — `extra="forbid"`; `reason` (1–500, stripped, not blank), `ticket_ref` (≤ 100; blank becomes None). Body of `POST /v1/platform/tenants/{id}/impersonate`, now required.
- `ImpersonationListQuery` (Phase 3c) — `active` (default true), `limit` (1–200, default 100).
- `PlatformLookupQuery` (Phase 3c) — `q` (3–254).
- `PlanLimitsBody` / `PlanVersionRequest` (Phase 4a) — `extra="forbid"`; optional `name` (1–80), `description` (≤ 500), `price_minor` (0–100,000,000), `price_ngn_minor` (0–100,000,000,000 kobo; migration 096, a change counts as a price change), `currency` (`^[A-Z]{3}$`), `billing_cycle` (`monthly|annual`), `limits` (`users`, `containers_per_month`, `storage_gb`, each ≥ 0), `features` (≤ 30, each ≤ 120, blanks dropped), `confirm` (≤ 200). `changes()` returns only what was sent.
- `RecordSubscriptionInvoiceRequest` (Phase 4a) — `extra="forbid"`; `period_start`, `period_end`, `amount_minor` (0–10^10), `currency` (`^[A-Z]{3}$`), `issued_at?`, `due_at`, `notes?` (≤ 1000). The service checks the period and due date order.
- `MarkInvoicePaidRequest` (Phase 4a) — `paid_at?` (default today), `payment_reference?` (≤ 120).
- `CreateTenantRequest.trial_days` (Phase 4b) — optional, 1–365: start the subscription as a trial of that many days.
- `SuspensionCategory.trial_ended` (Phase 4b) — applied by the `subscription_billing` job; `SuspendTenantRequest` rejects it (422), so it is never chosen by hand.
- `ExtendTrialRequest` (Phase 4b) — `extra="forbid"`; `trial_ends_at` (timezone required), `reason` (1–500, not blank). The service bounds the date (1 hour to 365 days ahead).
- `ConvertTrialRequest` (Phase 4b) — `extra="forbid"`; `note?` (≤ 500).
- `ProposeSuspensionRequest` (Phase 4b) — `extra="forbid"`; `reason?` (≤ 500), `confirm?` (the tenant slug, sole admin; ≤ 120).
- `TenantListQuery.billing` (Phase 4b) — `trial|past_due`.
- `AddLimitOverrideRequest` (Phase 4c) — `extra="forbid"`; `dimension` (`users|containers_per_month|storage_gb|warehouses|messages_per_month`), `value` (0–999999; whole except storage; for seats and containers), `reason` (1–500, not blank), `expires_at` (`AwareDatetime`; the service bounds it to 1 hour–365 days ahead).
- `RemoveLimitOverrideRequest` (Phase 4c) — `reason` (1–500, not blank). `OverrideRegisterQuery` — `expiring_days?` (1–365).
- `CreateFeatureFlagRequest` (Phase 4c) — `key` (`^[a-z][a-z0-9_]{2,59}$`), `description` (1–300, not blank), `default_enabled` (false), `plan_values` (tier → bool; unknown tiers refused).
- `UpdateFeatureFlagRequest` (Phase 4c) — any of `description`, `default_enabled`, `plan_values`; at least one, none null.
- `SetTenantFeatureFlagRequest` (Phase 4c) — `enabled`, `reason` (1–500, not blank).
- `PlatformAuditQuery` (Phase 5a) — `tenant_id?` (UUID), `action?` (`^[A-Z][A-Z_]{2,59}$`), `actor?` (platform_user UUID), `date_from?`, `date_to?` (in order), `q?` (2–100). `filters()` gives the repository's keywords.
- `PlatformNotificationTemplateRequest` (Phase 5c) — `extra="forbid"`; `template_body` (1–20000, not blank), `subject?` (≤ 500). `UpsertNotificationTemplateRequest` (tenant) is unchanged, but since 5c the service refuses a body that would not render (422) and an unknown event or channel (404).
- `UpdateOnboardingRequest` (Phase 5b) — `extra="forbid"`; any of `status`, `rejection_reason` (≤ 2000), `owner_id` (UUID or null), `next_step` (≤ 300; blank → null); at least one besides the reason; `status` not null. Replaces `OnboardingRequestStatusUpdate` on the route (still used for the status rules).
- `AddOnboardingNoteRequest` (Phase 5b) — `body` (1–2000, not blank).
- `DataRequestQuery` (Phase 5b) — `kind?` (`customer_export|customer_erasure|tenant_export|tenant_deletion`), `tenant_id?`, `date_from?`, `date_to?`.
- `SecurityEventQuery` (Phase 5a) — `kind?` (one of the six kinds), `tenant_id?`, `date_from?`, `date_to?`, `ip?` (hex digits, `:` and `.`, ≤ 64).
- `MetricSeriesQuery` (Phase 2a) — `metric` (lowercase name; checked against the chartable columns in `overview.SERIES_METRICS`), `days` (1–365, default 90), `tenant_id` (UUID, optional).
