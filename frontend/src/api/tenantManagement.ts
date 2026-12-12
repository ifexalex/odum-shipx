import { apiDownloadFile, apiRequest, apiRequestList, apiRequestText } from './client'
import type { ProtectedOutcome } from './platformSecurity'

// ---------------------------------------------------------------------------
// Customer types (partially defined here since 7.1 pulled customersApi forward)
// ---------------------------------------------------------------------------

export interface CustomerCreditSummary {
  credit_limit_ngn: string | null
  credit_terms_days: number | null
  effective_credit_limit_ngn: string
  effective_credit_terms_days: number
  using_tenant_default_limit: boolean
  using_tenant_default_terms: boolean
  unpaid_billing_ngn: string
  active_carryover_ngn: string
  current_exposure_ngn: string
  available_credit_ngn: string
  over_limit: boolean
}

export interface Customer {
  id: string
  tenant_id: string
  name: string | null
  phone: string | null
  email: string | null
  whatsapp: string | null
  address: string | null
  anonymised_at: string | null
  user_id: string | null
  consent_given_at: string | null
  created_at?: string
  notification_consent: string[] | null
  /** Notification language (migration 029) — selects the EN/ZH template set for SMS/WhatsApp/email. */
  locale?: 'en' | 'zh' | null
  // Derived aggregate: lifetime packing lists (shipments) for this customer.
  // Present on the list endpoint (GET /v1/customers); may be absent on single-get.
  shipment_count?: number
  // Expiry of this customer's current unconsumed account-creation invite, if
  // any — null when there's no login (no invite ever sent, or it expired)
  // and when the customer already has an active login (user_id set).
  pending_invite_expires_at?: string | null
  credit_limit_ngn?: string | null
  credit_terms_days?: number | null
  credit_summary?: CustomerCreditSummary
}

export interface CustomerListParams {
  q?: string
  cursor?: string
  limit?: number
}

export interface CustomerExport {
  customer: Customer
  billing: unknown[]
  shipments: unknown[]
  damage_claims: unknown[]
  exported_at: string
}

export interface CustomerInvite {
  id: string
  customer_id: string
  expires_at: string
  sent_channel: 'sms' | 'whatsapp' | 'email'
  sent_to_masked: string | null
}

/** Aggregate customer counts for stat cards — computed server-side so they
 *  stay correct regardless of how many rows the list endpoint returns. */
export interface CustomerStats {
  total: number
  active: number
  anonymised: number
  with_whatsapp: number
  shipments: number
}

export type ContactChangeField = 'phone' | 'whatsapp'

export interface ContactChangeRequested {
  field: ContactChangeField
  /** The new number, masked: `+23480****678`. */
  sent_to_masked: string
  expires_at: string
}

export const customersApi = {
  list: (params: CustomerListParams = {}) =>
    apiRequestList<Customer>({
      method: 'GET',
      path: '/v1/customers',
      query: params as Record<string, string | number | undefined>,
    }),

  stats: () =>
    apiRequest<CustomerStats>({ method: 'GET', path: '/v1/customers/stats' }),

  get: (id: string) =>
    apiRequest<Customer>({ method: 'GET', path: `/v1/customers/${id}` }),

  create: (body: { name: string; phone?: string; email?: string; address?: string; whatsapp?: string; notification_consent?: string[] }) =>
    apiRequest<Customer>({ method: 'POST', path: '/v1/customers', body }),

  update: (id: string, body: { name?: string; phone?: string; email?: string; address?: string; whatsapp?: string; delivery_address?: string; notification_consent?: string[]; locale?: 'en' | 'zh' }) =>
    apiRequest<Customer>({ method: 'PATCH', path: `/v1/customers/${id}`, body }),

  /** GDPR Art. 17 — Right to erasure. Returns 204 (undefined). */
  anonymise: (id: string) =>
    apiRequest<undefined>({ method: 'DELETE', path: `/v1/customers/${id}` }),

  /** GDPR Art. 20 — Data portability export. */
  export: (id: string) =>
    apiRequest<CustomerExport>({ method: 'GET', path: `/v1/customers/${id}/export` }),

  /**
   * Issue (or resend) an account-creation invite. Resending invalidates
   * any previously unconsumed link for this customer.
   */
  invite: (id: string) =>
    apiRequest<CustomerInvite>({ method: 'POST', path: `/v1/customers/${id}/invite` }),

  /**
   * A customer asks to change their own phone or WhatsApp number (journey audit CU-22). A code goes by SMS to
   * the new number; nothing changes until `confirmContactChange` gets it.
   */
  requestContactChange: (id: string, body: { field: ContactChangeField; value: string }) =>
    apiRequest<ContactChangeRequested>({ method: 'POST', path: `/v1/customers/${id}/contact-change`, body }),

  /** Apply the pending number change with the code; returns the updated customer. */
  confirmContactChange: (id: string, code: string) =>
    apiRequest<Customer>({ method: 'POST', path: `/v1/customers/${id}/contact-change/confirm`, body: { code } }),

  /** Set or reset a customer's per-customer credit limit and payment terms (tenant_admin only, TC-04). */
  updateCredit: (id: string, body: { credit_limit_ngn: number | null; credit_terms_days: number | null }) =>
    apiRequest<Customer>({ method: 'PATCH', path: `/v1/customers/${id}/credit`, body }),

  /** Customer running-balance statement (Phase 2, TC-07). */
  statement: (id: string) =>
    apiRequest<CustomerStatement>({ method: 'GET', path: `/v1/customers/${id}/statement` }),

  statementPdf: (id: string) =>
    apiDownloadFile(`/v1/customers/${id}/statement/pdf`, 'pdf', `customer-statement-${id}.pdf`),

  /** Internal customer notes (Phase 2, TC-10). */
  listNotes: (id: string) =>
    apiRequest<CustomerNote[]>({ method: 'GET', path: `/v1/customers/${id}/notes` }),

  createNote: (id: string, body: string) =>
    apiRequest<CustomerNote>({ method: 'POST', path: `/v1/customers/${id}/notes`, body: { body } }),

  deleteNote: (customerId: string, noteId: string) =>
    apiRequest<void>({ method: 'DELETE', path: `/v1/customers/${customerId}/notes/${noteId}` }),

  /** Preview (dry_run: true) or execute duplicate customer merge (Phase 3, TC-11). */
  merge: (body: { source_customer_id: string; target_customer_id: string; dry_run?: boolean }) =>
    apiRequest<CustomerMergeResult>({ method: 'POST', path: '/v1/customers/merge', body }),
}

export interface CustomerStatementEntry {
  date: string
  type: 'invoice' | 'payment' | 'credit' | 'refund'
  reference: string
  description: string
  debit_ngn: string
  credit_ngn: string
  running_balance_ngn: string
  entity_id: string
}

export interface CustomerStatement {
  customer: {
    id: string
    name: string | null
    email: string | null
    phone: string | null
    credit_summary?: CustomerCreditSummary | null
  }
  summary: {
    total_invoiced_ngn: string
    total_paid_ngn: string
    total_credits_ngn: string
    total_refunded_ngn: string
    closing_balance_ngn: string
    open_invoice_balance_ngn: string
  }
  entries: CustomerStatementEntry[]
}

export interface CustomerNote {
  id: string
  customer_id: string
  author_id: string | null
  author_name: string | null
  body: string
  created_at: string
}

// ---------------------------------------------------------------------------
// Container capacity presets — ten well-known defaults (read-only) + tenant
// custom presets. Drives the create-container capacity picker and the
// utilization bar's capacity denominator.
// ---------------------------------------------------------------------------

export interface ContainerCapacity {
  /** `default:<name>` for built-ins, a UUID for custom ones. */
  id: string
  name: string
  capacity_cbm: number
  recommended_cbm: number | null
  is_custom: boolean
}

export interface CreateContainerCapacityInput {
  name: string
  capacity_cbm: number
  recommended_cbm?: number
}

/** Editable fields. For a default preset only `recommended_cbm` applies
 *  (name/capacity are physical constants); custom presets accept all three.
 *  `recommended_cbm: null` on a default reverts it to the built-in value. */
export interface UpdateContainerCapacityInput {
  name?: string
  capacity_cbm?: number
  recommended_cbm?: number | null
}

export const containerCapacitiesApi = {
  list: () =>
    apiRequest<ContainerCapacity[]>({ method: 'GET', path: '/v1/tenant/container-capacities' }),

  create: (body: CreateContainerCapacityInput) =>
    apiRequest<ContainerCapacity>({ method: 'POST', path: '/v1/tenant/container-capacities', body }),

  update: (id: string, body: UpdateContainerCapacityInput) =>
    apiRequest<ContainerCapacity>({
      method: 'PATCH',
      path: `/v1/tenant/container-capacities/${encodeURIComponent(id)}`,
      body,
    }),

  remove: (id: string) =>
    apiRequest<undefined>({
      method: 'DELETE',
      path: `/v1/tenant/container-capacities/${encodeURIComponent(id)}`,
    }),
}

// ---------------------------------------------------------------------------
// Tenant users (staff management)
// ---------------------------------------------------------------------------

export type TenantUserRole =
  | 'tenant_admin'
  | 'china_office_staff'
  | 'nigeria_office_staff'
  | 'accounting_staff'
  | 'finance_manager'
  | 'warehouse_attendant'
  | 'customer'

export interface TenantUser {
  id: string
  tenant_id: string
  email: string
  full_name: string
  /** Primary role — kept for every existing single-role consumer (badges, reports). */
  role: TenantUserRole
  /** Every role assigned to this user (multi-role staff support). Always includes `role`. */
  roles: TenantUserRole[]
  /** Only these two exist. The DB CHECK constraint on `tenant_user.status`
   *  is `('active','deactivated')` — this said `'inactive'`, a value the
   *  database can never contain, so anything comparing against it never
   *  matched real data. */
  status: 'active' | 'deactivated'
  /** Notification template language — 'en' (default) or 'zh'. Only relevant for China Office Staff. */
  locale: 'en' | 'zh' | null
  /** Last recorded sign-in timestamp (Phase 3, TC-12). */
  last_sign_in_at?: string | null
  /** Whether the user has enrolled multi-factor authentication (Phase 3, TC-13). */
  mfa_enrolled?: boolean
  created_at: string
}

/** The recovery route's last path segment (POST /v1/platform/tenants/{id}/users/{user_id}/{action}). */
export type TenantAdminRecoveryAction = 'resend-invite' | 'reset-password' | 'sign-out'

export interface TenantAdminRecoveryResult {
  user_id: string
  action: TenantAdminRecoveryAction
  done_at: string
  message: string
}

export interface TransferTenantAdminInput {
  to_user_id: string
  /** An admin who loses the rights once the new admin has them; leave out to add an admin and keep the others. */
  from_user_id?: string
  /** Required when the previous admin has no other staff role. */
  deactivate_previous?: boolean
  reason: string
  /** The tenant's slug; read only from a sole platform admin. */
  confirm?: string
}

/** A person in a transfer result: no email or other contact details. */
export interface TransferPerson {
  id: string
  full_name: string
  roles: TenantUserRole[]
  status: 'active' | 'deactivated'
}

export interface TransferTenantAdminResult {
  tenant_id: string
  new_admin: TransferPerson
  previous_admin: (TransferPerson & { outcome: 'role_removed' | 'deactivated' }) | null
}

export interface UserSessionEvent {
  id: string
  action: string
  actor_id: string | null
  ip_address: string | null
  created_at: string | null
}

export interface UserSessionsResponse {
  user_id: string
  email: string | null
  status: string
  last_sign_in_at: string | null
  mfa_enrolled: boolean
  mfa_required_for_user: boolean
  session_timeout_minutes: number
  last_sign_out_at: string | null
  recent_events: UserSessionEvent[]
}

export interface TenantSecuritySettings {
  require_mfa_admins: boolean
  require_mfa_staff: boolean
  session_timeout_minutes: number
  updated_at?: string | null
  mfa_enforcement_active?: boolean
  coverage?: {
    admins_total: number
    admins_with_mfa: number
    staff_total: number
    staff_with_mfa: number
  }
}

export type WebhookDeliveryStatus = 'delivered' | 'retrying' | 'failed' | 'exhausted'

export interface WebhookDelivery {
  id: string
  event_type: string
  endpoint_host: string
  attempt_number: number
  status_code: number | null
  latency_ms: number | null
  error_message: string | null
  status: WebhookDeliveryStatus
  next_retry_at: string | null
  delivered_at: string | null
  created_at: string | null
}

export interface CustomerMergeResult {
  dry_run: boolean
  source_customer_id?: string
  target_customer_id?: string
  source_customer?: { id: string; name: string | null; phone: string | null; email: string | null }
  target_customer?: { id: string; name: string | null; phone: string | null; email: string | null }
  moved_counts: Record<string, number>
  total_moved: number
  portal_login_action: string
  backfill_fields: string[]
}

// Breaking change (2026-07-20): `role` (singular) → `roles` + `primary_role` —
// mirrors services/tenant_management/models.py CreateTenantUserRequest /
// UpdateTenantUserRequest. No dual-path back-compat; there are no production
// tenants yet.
export interface CreateUserInput {
  email: string
  full_name: string
  roles: TenantUserRole[]
  /** Defaults server-side to roles[0] when omitted. */
  primary_role?: TenantUserRole
}

export interface UpdateUserInput {
  full_name?: string
  roles?: TenantUserRole[]
  /** Must be one of `roles` when both are present; defaults to roles[0] when omitted. */
  primary_role?: TenantUserRole
  locale?: 'en' | 'zh'
}

export const usersApi = {
  list: () =>
    apiRequest<TenantUser[]>({ method: 'GET', path: '/v1/tenant/users' }),

  get: (id: string) =>
    apiRequest<TenantUser>({ method: 'GET', path: `/v1/tenant/users/${id}` }),

  create: (body: CreateUserInput) =>
    apiRequest<TenantUser>({ method: 'POST', path: '/v1/tenant/users', body }),

  update: (id: string, body: UpdateUserInput) =>
    apiRequest<TenantUser>({ method: 'PATCH', path: `/v1/tenant/users/${id}`, body }),

  /** Returns 204 with no body — the caller gets `undefined`, not a row. This
   *  was typed `TenantUser`, which let a caller believe it could read the new
   *  status off the result; the only honest source for that is the next fetch
   *  or an optimistic value. `reactivate` below does return the updated row. */
  deactivate: (id: string) =>
    apiRequest<void>({ method: 'DELETE', path: `/v1/tenant/users/${id}` }),

  /** Undo a deactivation: re-enables the identity and sets status back to
   *  active. Refused with 429 when the tenant is at its seat limit, by the
   *  same rule that blocks creating a user. */
  reactivate: (id: string) =>
    apiRequest<TenantUser>({ method: 'POST', path: `/v1/tenant/users/${id}/reactivate`, body: {} }),

  resendInvite: (id: string) =>
    apiRequest<{ message: string }>({ method: 'POST', path: `/v1/tenant/users/${id}/resend-invite`, body: {} }),

  resetPassword: (id: string) =>
    apiRequest<{ message: string }>({ method: 'POST', path: `/v1/tenant/users/${id}/reset-password`, body: {} }),

  /** Re-send the ShipX account-activation (set-password) link to a provisioned user. */
  resendActivation: (id: string) =>
    apiRequest<{ message: string; email: string }>({
      method: 'POST',
      path: `/v1/tenant/users/${id}/resend-activation`,
      body: {},
    }),

  /** Self-service: update the calling user's own locale. Uses PATCH /v1/tenant/me. */
  updateMe: (locale: 'en' | 'zh') =>
    apiRequest<TenantUser>({ method: 'PATCH', path: '/v1/tenant/me', body: { locale } }),

  /** Sign-in history, MFA status, and recent session audit events (Phase 3, TC-12). */
  getSessions: (id: string) =>
    apiRequest<UserSessionsResponse>({ method: 'GET', path: `/v1/tenant/users/${id}/sessions` }),

  /** Revoke every active session for this user across all devices (Phase 3, TC-12). */
  signOutEverywhere: (id: string) =>
    apiRequest<{ user_id: string; signed_out_at: string; message: string }>({
      method: 'POST',
      path: `/v1/tenant/users/${id}/sign-out`,
      body: {},
    }),
}

// ---------------------------------------------------------------------------
// Tenant config — rates, charge types, notification templates
// ---------------------------------------------------------------------------

export interface RateHistoryEntry {
  id: string
  rate_type: string
  /** JSONB — e.g. {"rate": 1650} for dollar_rate, {"currency", "rate_mode",
   *  "carton_rate", "bag_rate", "bale_rate"} for cbm_rate. */
  rate_value: Record<string, unknown>
  previous_value: Record<string, unknown> | null
  changed_by: string | null
  effective_from: string
  created_at: string
}

export interface TenantActivityEntry {
  id: string
  /**
   * The four generic actions, or a named one written by a specific operation
   * (e.g. `EXPORT`, `BULK_APPROVE`, `PASSWORD_RESET_SENT`): `audit_log.action`
   * has had no CHECK since migration 045.
   */
  action: 'CREATE' | 'UPDATE' | 'DELETE' | 'STATUS_CHANGE' | (string & {})
  entity_type: string
  entity_id: string
  actor_id: string | null
  actor_role: string | null
  actor_name: string | null
  /** What the record looked like before this action — null for CREATE. */
  before_state: Record<string, unknown> | null
  /** What changed — the actual amounts/statuses/reasons, not just that
   *  something happened. Sensitive fields (id_number, account_number,
   *  account_name, delegate_phone) are masked server-side before storage. */
  after_state: Record<string, unknown> | null
  created_at: string
}

export interface DollarRateConfig {
  /** Effective rate (base_rate with the tenant's markup applied) — what customers are billed at. */
  rate: number
  /** Raw Bybit P2P black-market rate, before markup. */
  base_rate: number
  markup_type: 'percentage' | 'flat'
  markup_value: number
  /** The market feed: always "bybit_p2p" today. */
  source: string
  /**
   * Where this base rate came from (audit BE-11): `live` (fetched within the 10-minute cache), `last_known` (the feed
   * is down; the last fetched rate), or `hardcoded` (no rate has ever been fetched; invoicing refuses it).
   */
  rate_source: 'live' | 'last_known' | 'hardcoded'
  /** When the underlying Bybit rate was fetched; null for the hard-coded value, which never was. */
  fetched_at: string | null
  currency_pair: string
  /** When the markup was last changed by an admin — "" if never changed. */
  effective_from: string
}

export interface UpdateDollarRateMarkupInput {
  markup_type: 'percentage' | 'flat'
  markup_value: number
}

export type CbmRateCurrency = 'usd' | 'ngn'
export type CbmRateMode = 'flat' | 'per_package_type'

export interface CbmRateConfig {
  currency: CbmRateCurrency
  rate_mode: CbmRateMode
  /** "flat" mode means bag_rate/bale_rate always equal carton_rate — the
   *  backend enforces this, not just the form. */
  carton_rate: number
  bag_rate: number
  bale_rate: number
  effective_from: string
  /** Minimum billable CBM per line item (floor applied at packing-list entry). */
  min_cbm_per_item: number
}

export interface UpdateCbmRateInput {
  currency: CbmRateCurrency
  rate_mode: CbmRateMode
  carton_rate: number
  bag_rate?: number
  bale_rate?: number
  /** Omit to leave the current minimum CBM unchanged. */
  min_cbm_per_item?: number
}

export interface ChargeType {
  id: string
  name: string
  description: string | null
  amount_ngn: string
  is_active: boolean
  /** Misc charges attributed to this type via charge_type_id (§4.4 usage analytics). */
  usage_count?: number
}

/** Where a message's wording comes from (platform audit Phase 5c): the tenant's own, ShipX's default, or built in. */
export type TemplateSource = 'tenant' | 'platform' | 'built_in'

/**
 * One event and channel as the tenant's customers get it now. Since platform audit Phase 5c the list holds every event,
 * not only the ones the tenant saved; `default_*` is what "Reset to default" goes back to. For WhatsApp the body is the
 * name of a Meta-approved template.
 */
export interface NotificationTemplate {
  id?: string | null
  tenant_id?: string
  event_type: string
  channel: 'sms' | 'whatsapp' | 'email'
  template_body: string
  subject: string | null
  updated_at?: string | null
  source?: TemplateSource
  default_body?: string | null
  default_subject?: string | null
  default_source?: Exclude<TemplateSource, 'tenant'> | null
  /** The `{variable}` names this event provides. */
  placeholders?: string[]
}

export type WebhookEventType =
  | 'container.status_updated'
  | 'billing.payment_due'
  | 'release_note.generated'
  | 'packing_list.approved'

export interface WebhookConfig {
  endpoint_url: string
  enabled: boolean
  events: WebhookEventType[]
  /** Always `"****"` from the API — only the last 4 chars of the real secret are shown. */
  secret: string
  auto_paused_at?: string | null
  auto_paused_reason?: string | null
}

/**
 * Tenant branding + document identity (prototype 4.1 — Company Settings).
 * Stored as free-form JSONB in `tenant.branding_config` via
 * PUT /v1/tenant/config {branding} — this interface is the canonical shape the
 * frontend writes and every consumer (print documents, ThemeProvider, sidebar
 * TenantBrand) reads. All fields optional: absent = fall back to defaults.
 */
/** A presigned direct-to-storage upload: PUT the file to `upload_url` with `upload_headers`, then use `file_key`. */
export interface PresignedUpload {
  file_key: string
  upload_url: string
  upload_method?: string
  upload_headers?: Record<string, string>
}

export interface BrandingConfig {
  /** Company name as shown on documents and the portal (may differ from the legal `tenant.company_name`). */
  display_name?: string
  /** Optional strapline under the logo on documents. */
  tagline?: string
  /** Hex colour driving the tenant-scoped theme (ThemeProvider derives shades). */
  primary_color?: string
  /**
   * A short-lived link to the uploaded logo (FD-29), or absent for the initials tile. Read-only: the logo is set through
   * `configApi.setLogo`, and the API ignores this field on a branding save.
   */
  logo_url?: string
  /** Multiline pickup address printed on release notes. */
  warehouse_address?: string
  pickup_hours?: string
  pickup_phone?: string
  support_email?: string
  support_whatsapp?: string
  /** Optional China origin warehouse identity for Loading Receipts & Packing Lists (ENG-1). */
  chinese_display_name?: string
  china_warehouse_address?: string
  china_warehouse_phone?: string
  /** Multiline boilerplate at the bottom of generated documents. */
  document_footer?: string
  /** Server-derived entitlement: true on Enterprise plans to hide Powered by ShipX. */
  white_label?: boolean
}

/**
 * Multi-tenant Paystack (2026-07-19) — each tenant connects their own
 * Paystack account so customer payments land directly with them; there is
 * no platform-wide key. The secret key itself is never returned by the API
 * (encrypted at rest, unlike webhook_config.secret's masked-plaintext) —
 * only enough to render a status card. `null` (or the key absent from
 * `TenantConfig`) means the tenant hasn't connected one yet, and "Pay
 * online" is unavailable for their customers until they do.
 */
export interface PaystackConfig {
  /** For staff and customers: whether customers can pay now, by DVA or card. For the admin: whether it is set up. */
  enabled: boolean
  /**
   * Admin only: whether customers can pay now (card_checkout.accepting_payments). False when the tenant's own key
   * was saved on Enterprise and the tenant has since left it: it then connects a payout account for ODUM's DVA.
   */
  accepting_payments?: boolean
  mode?: 'odum_managed' | 'byo_paystack'
  last4?: string | null
  environment?: 'test' | 'live' | null
  subaccount_code?: string | null
  bank_code?: string | null
  bank_name?: string | null
  account_name?: string | null
  account_number_last4?: string | null
  odum_subaccount_code?: string | null
  odum_flat_fee_ngn?: string | null
  configured_by?: string | null
  configured_at?: string | null
}

export interface NigerianBank {
  name: string
  code: string
}

export interface TenantConfig {
  webhook_config: WebhookConfig | null
  branding_config?: BrandingConfig | null
  paystack_config?: PaystackConfig | null
  /** Default transit duration in days used to compute ETA when a container moves to In Transit (default 45). */
  default_transit_days?: number
}

export interface WebhookTestResult {
  success: boolean
  status_code: number | null
  error: string | null
}

export interface PaystackTestResult {
  success: boolean
  environment: 'test' | 'live' | null
}

/** The company-facing view of the public customer signup link. */
export interface RegistrationLinkSettings {
  /** False means the public signup route refuses this tenant. */
  enabled: boolean
  /** The tenant's URL slug — the `{slug}` in /register/{slug}. */
  slug: string | null
  updated_at?: string | null
}

export const configApi = {
  getRegistrationLink: () =>
    apiRequest<RegistrationLinkSettings>({ method: 'GET', path: '/v1/tenant/registration-link' }),

  setRegistrationLinkEnabled: (enabled: boolean) =>
    apiRequest<RegistrationLinkSettings>({
      method: 'PATCH',
      path: '/v1/tenant/registration-link',
      body: { enabled },
    }),

  getDollarRate: () =>
    apiRequest<DollarRateConfig>({ method: 'GET', path: '/v1/tenant/dollar-rate' }),

  updateDollarRate: (body: UpdateDollarRateMarkupInput) =>
    apiRequest<DollarRateConfig>({ method: 'PUT', path: '/v1/tenant/dollar-rate', body }),

  getCbmRate: () =>
    apiRequest<CbmRateConfig>({ method: 'GET', path: '/v1/tenant/cbm-rate' }),

  updateCbmRate: (body: UpdateCbmRateInput) =>
    apiRequest<CbmRateConfig>({ method: 'PUT', path: '/v1/tenant/cbm-rate', body }),

  listChargeTypes: () =>
    apiRequest<ChargeType[]>({ method: 'GET', path: '/v1/tenant/charge-types' }),

  createChargeType: (body: { name: string; amount_ngn: string; description?: string }) =>
    apiRequest<ChargeType>({ method: 'POST', path: '/v1/tenant/charge-types', body }),

  updateChargeType: (id: string, body: { name?: string; amount_ngn?: string; description?: string }) =>
    apiRequest<ChargeType>({ method: 'PUT', path: `/v1/tenant/charge-types/${id}`, body }),

  deactivateChargeType: (id: string) =>
    apiRequest<ChargeType>({ method: 'DELETE', path: `/v1/tenant/charge-types/${id}` }),

  listNotificationTemplates: () =>
    apiRequest<NotificationTemplate[]>({ method: 'GET', path: '/v1/tenant/notification-templates' }),

  /** Drop the tenant's own wording: its customers get ShipX's default (or the built-in text) again (Phase 5c). */
  resetNotificationTemplate: (eventType: string, channel: string) =>
    apiRequest<NotificationTemplate>({ method: 'DELETE', path: `/v1/tenant/notification-templates/${eventType}/${channel}` }),

  upsertNotificationTemplate: (eventType: string, channel: string, body: { template_body: string; subject?: string }) =>
    apiRequest<NotificationTemplate>({
      method: 'PUT',
      path: `/v1/tenant/notification-templates/${eventType}/${channel}`,
      body,
    }),

  /** Append-only audit of dollar/cbm rate changes (migration 025).
   *  Ground-truth fix: the backend has always written rate_type="cbm_rate"
   *  (services/tenant_management/service.py::update_cbm_rate) — this used
   *  to query "cbm_rate_per_unit" (the tenant_config *key*, not the
   *  rate_history *rate_type*), so the CBM rate-history table/chart never
   *  matched any row. */
  rateHistory: (rateType: 'dollar_rate' | 'cbm_rate', limit = 20) =>
    apiRequestList<RateHistoryEntry>({
      method: 'GET',
      path: '/v1/tenant/rate-history',
      query: { rate_type: rateType, limit },
    }),

  /**
   * B6 — tenant-scoped activity feed (audit gap). Admin-only. `actorId` narrows
   * to one staff member (staff-profile activity table, prototype 3.4).
   *
   * Full filter set added 2026-09-07 for the Activity Log page: `entityTypes`
   * (one or more — a category maps to several at once, comma-joined on the
   * wire, same contract as GET /v1/containers's multi-status filter), `action`,
   * `q` (matches the actor's name or the record's id — paste a UUID to find
   * every action ever taken on that specific record), `createdAfter`/
   * `createdBefore` (ISO dates), `sort` ('asc' | 'desc', default 'desc').
   */
  activity: (params: {
    actorId?: string
    entityTypes?: string[]
    action?: string
    q?: string
    createdAfter?: string
    createdBefore?: string
    sort?: 'asc' | 'desc'
    limit?: number
    cursor?: string
  } = {}) =>
    apiRequestList<TenantActivityEntry>({
      method: 'GET',
      path: '/v1/tenant/activity',
      query: {
        actor_id: params.actorId,
        entity_type: params.entityTypes?.length ? params.entityTypes.join(',') : undefined,
        action: params.action,
        q: params.q,
        created_after: params.createdAfter,
        created_before: params.createdBefore,
        sort: params.sort,
        limit: params.limit,
        cursor: params.cursor,
      },
    }),

  getConfig: () =>
    apiRequest<TenantConfig>({ method: 'GET', path: '/v1/tenant/config' }),

  /** Presign the logo upload (FD-29): PNG, JPEG or WebP, at most 5 MB. */
  getLogoUploadUrl: (body: { filename: string; content_type: string; size_bytes: number }) =>
    apiRequest<PresignedUpload>({ method: 'POST', path: '/v1/tenant/config/logo/upload-url', body }),

  /** Use the uploaded file as the logo; returns the branding with its new `logo_url`. */
  setLogo: (fileKey: string) =>
    apiRequest<BrandingConfig>({ method: 'PUT', path: '/v1/tenant/config/logo', body: { file_key: fileKey } }),

  /** Stop using a logo: documents go back to the initials tile. */
  removeLogo: () => apiRequest<BrandingConfig>({ method: 'DELETE', path: '/v1/tenant/config/logo' }),

  updateConfig: (body: {
    webhook_config?: Partial<Omit<WebhookConfig, 'secret'>>
    branding?: BrandingConfig
    default_transit_days?: number
  }) => apiRequest<TenantConfig>({ method: 'PUT', path: '/v1/tenant/config', body }),

  rotateWebhookSecret: () =>
    apiRequest<{ secret: string }>({ method: 'POST', path: '/v1/tenant/config/webhook/rotate-secret', body: {} }),

  testWebhook: () =>
    apiRequest<WebhookTestResult>({ method: 'POST', path: '/v1/tenant/config/webhook/test', body: {} }),

  /** List Nigerian banks for 1-step ODUM-Managed payout onboarding (Option S1). */
  listNigerianBanks: () =>
    apiRequest<NigerianBank[]>({ method: 'GET', path: '/v1/tenant/config/banks' }),

  /** Connect a Nigerian payout bank account for ODUM-Managed Paystack DVAs (Option S1). */
  savePayoutAccount: (body: { bank_code: string; bank_name: string; account_number: string }) =>
    apiRequest<PaystackConfig>({ method: 'PUT', path: '/v1/tenant/config/payout-account', body }),

  /** Connect (or replace) this tenant's own Paystack secret key. Always a
   * full replace — there's nothing to partially merge, unlike webhook_config. */
  updatePaystackConfig: (secretKey: string) =>
    apiRequest<PaystackConfig>({ method: 'PUT', path: '/v1/tenant/config/paystack', body: { secret_key: secretKey } }),

  /** Live connectivity check against the stored key — proves it actually works, not just present. */
  testPaystackConnection: () =>
    apiRequest<PaystackTestResult>({ method: 'POST', path: '/v1/tenant/config/paystack/test', body: {} }),

  /** Effective-dated tenant business policies and append-only change history (Phase 1, TC-01). */
  getPolicies: () =>
    apiRequest<TenantPoliciesResponse>({ method: 'GET', path: '/v1/tenant/policies' }),

  updatePolicy: (body: { policy_key: PolicyKey; value: Record<string, unknown>; effective_date?: string }) =>
    apiRequest<TenantPoliciesResponse>({ method: 'PUT', path: '/v1/tenant/policies', body }),

  /** Unified tenant admin approvals inbox (Phase 1, TC-02). */
  getApprovals: (params: { type?: TenantApprovalType; counts_only?: boolean } = {}) =>
    apiRequest<TenantApprovalsResponse>({
      method: 'GET',
      path: '/v1/tenant/approvals',
      query: {
        type: params.type,
        counts_only: params.counts_only ? 'true' : undefined,
      },
    }),

  /** Server-served role-to-capability matrix (Phase 1, TC-05). */
  getPermissions: () =>
    apiRequest<TenantPermissionsResponse>({ method: 'GET', path: '/v1/tenant/permissions' }),

  /** Aggregated Tenant Admin Dashboard summary (Phase 2, TC-08 & TC-09). */
  getAdminDashboard: () =>
    apiRequest<AdminDashboardSummary>({ method: 'GET', path: '/v1/tenant/dashboard' }),

  /** Tenant MFA & session security settings (Phase 3, TC-13, D6). */
  getSecurity: () =>
    apiRequest<TenantSecuritySettings>({ method: 'GET', path: '/v1/tenant/security' }),

  updateSecurity: (body: {
    require_mfa_admins: boolean
    require_mfa_staff: boolean
    session_timeout_minutes: number
  }) =>
    apiRequest<TenantSecuritySettings>({ method: 'PUT', path: '/v1/tenant/security', body }),

  /** Tenant admin re-authentication for step-up protected actions (Phase 3/4). */
  stepUp: (body: { password?: string; mfa_code?: string; id_token?: string }) =>
    apiRequest<{ step_up_token: string; expires_at: number }>({
      method: 'POST',
      path: '/v1/tenant/auth/step-up',
      body,
    }),

  /** Outbound webhook delivery log & manual retry (Phase 3, TC-16). */
  listWebhookDeliveries: (params: { limit?: number; event_type?: string; status?: string } = {}) =>
    apiRequest<WebhookDelivery[]>({
      method: 'GET',
      path: '/v1/tenant/webhooks/deliveries',
      query: {
        limit: params.limit,
        event_type: params.event_type,
        status: params.status,
      },
    }),

  retryWebhookDelivery: (deliveryId: string) =>
    apiRequest<WebhookDelivery>({
      method: 'POST',
      path: `/v1/tenant/webhooks/deliveries/${deliveryId}/retry`,
      body: {},
    }),

  /** Deeper tenant reports with equal-length previous-period deltas (Phase 4, TC-18). */
  getDeeperReport: (
    kind: DeeperReportKind,
    params: { created_after?: string; created_before?: string } = {},
  ) =>
    apiRequest<DeeperReportResponse>({
      method: 'GET',
      path: `/v1/tenant/reports/${kind}`,
      query: {
        created_after: params.created_after,
        created_before: params.created_before,
      },
    }),

  /** Scheduled weekly/monthly report digests (Phase 4, TC-19). */
  listScheduledReports: () =>
    apiRequest<ScheduledReport[]>({ method: 'GET', path: '/v1/tenant/scheduled-reports' }),

  createScheduledReport: (body: {
    report_kind: ScheduledReportKind
    frequency: 'weekly' | 'monthly'
    recipient_user_ids?: string[]
    enabled?: boolean
  }) =>
    apiRequest<ScheduledReport>({ method: 'POST', path: '/v1/tenant/scheduled-reports', body }),

  updateScheduledReport: (
    id: string,
    body: { frequency?: 'weekly' | 'monthly'; recipient_user_ids?: string[]; enabled?: boolean },
  ) =>
    apiRequest<ScheduledReport>({ method: 'PATCH', path: `/v1/tenant/scheduled-reports/${id}`, body }),

  deleteScheduledReport: (id: string) =>
    apiRequest<void>({ method: 'DELETE', path: `/v1/tenant/scheduled-reports/${id}` }),

  /** Full tenant data export (Phase 4, TC-21, D7). */
  getDataExport: () =>
    apiRequest<TenantDataExportStatus>({ method: 'GET', path: '/v1/tenant/export' }),

  requestDataExport: () =>
    apiRequest<TenantDataExportStatus>({ method: 'POST', path: '/v1/tenant/export', body: {} }),

  createDataExportLink: () =>
    apiRequest<TenantDataExportLink>({ method: 'POST', path: '/v1/tenant/export/link', body: {} }),
}

export type DeeperReportKind = 'receivables' | 'sla' | 'team' | 'claims_refunds' | 'storage_fees'
export type ScheduledReportKind = 'summary' | DeeperReportKind

export interface DeeperReportMetric {
  key: string
  label: string
  current: number
  previous: number
  delta: number
  delta_pct: number | null
  unit: 'ngn' | 'pct' | 'hours' | 'count'
}

export interface DeeperReportResponse {
  kind: DeeperReportKind
  period: { start: string; end: string }
  previous_period: { start: string; end: string }
  metrics: DeeperReportMetric[]
  rows: Record<string, unknown>[]
}

export interface ScheduledReport {
  id: string
  report_kind: ScheduledReportKind
  frequency: 'weekly' | 'monthly'
  recipient_user_ids: string[]
  enabled: boolean
  last_sent_at: string | null
  created_by: string | null
  created_at: string | null
}

export interface TenantDataExportStatus {
  status: OffboardingExportStatus
  export_id: string | null
  requested_at: string | null
  completed_at: string | null
  size_bytes: number | null
  sha256: string | null
  row_count: number | null
  can_request: boolean
  next_allowed_at: string | null
  link_expires_seconds: number
}

export interface TenantDataExportLink {
  download_url: string
  expires_at: string
  filename: string
  size_bytes: number | null
  sha256: string | null
}

export interface AdminDashboardAttentionItem {
  code: string
  severity: 'error' | 'warning' | 'info'
  label: string
  detail: string
  to: string
  count: number
}

export interface AdminDashboardSummary {
  kpis: {
    billed_this_month_ngn: string
    collected_this_month_ngn: string
    outstanding_ngn: string
    overdue_30d_ngn: string
    overdue_30d_count: number
    approvals_waiting: number
    active_customers: number
    open_claims: number
  }
  approvals: {
    total: number
    credit_release: number
    refund: number
    claim: number
    announcement: number
  }
  weekly_trend: {
    week_start: string
    billed_ngn: string
    collected_ngn: string
  }[]
  attention: AdminDashboardAttentionItem[]
}

export type PolicyKey =
  | 'storage_fee'
  | 'refund_threshold_usd'
  | 'credit_defaults'
  | 'dispute_escalation'
  | 'reminder_days'
  | 'claims'
  | 'release_note'
  | 'cbm_dispute'

export interface PolicyHistoryEntry {
  id: string
  policy_key: PolicyKey
  old_value: Record<string, unknown> | null
  new_value: Record<string, unknown>
  effective_date: string
  changed_by: string | null
  changed_by_name: string | null
  created_at: string
}

export interface TenantPoliciesResponse {
  policies: {
    storage_fee: { enabled: boolean; grace_period_days: number; daily_fee_per_carton_ngn: number }
    refund_threshold_usd: { staff_limit: number; requires_manager_above: number }
    credit_defaults: { default_credit_limit_ngn: number; default_credit_terms_days: number }
    dispute_escalation: { enabled: boolean; auto_escalate_days: number }
    /** The final reminder always goes on the last free day (journey audit CU-18); a stored final day is ignored. */
    reminder_days: { storage_first_reminder: number; storage_final_reminder?: number }
    /** Days after the customer's last collection in which they may file a damage claim (CU-13, JD-5). */
    claims: { window_days: number }
    /** Days a release note stays valid; `null` follows the free storage grace period (NS-04). */
    release_note: { validity_days: number | null }
    /** Days after the invoice date in which a paid invoice can still have its CBM disputed (JD-8). */
    cbm_dispute: { paid_window_days: number }
  }
  scheduled: Partial<Record<PolicyKey, PolicyHistoryEntry>>
  history: PolicyHistoryEntry[]
  default_effective_date: string
}

export type TenantApprovalType = 'credit_release' | 'refund' | 'claim' | 'announcement'

export interface TenantApprovalItem {
  id: string
  type: TenantApprovalType
  title: string
  summary: string
  amount_ngn: string | null
  customer_id: string | null
  customer_name: string | null
  customer_outstanding_ngn: string | null
  customer_credit_limit_ngn: string | null
  exceeds_credit_limit: boolean
  /** True when only tenant_admin (not finance_manager) may approve this item (e.g. over-limit credit release). */
  requires_tenant_admin?: boolean
  requested_by: string | null
  requested_by_name: string | null
  self_requested: boolean
  reason: string
  created_at: string
  entity_id: string
  detail_path: string
  metadata: Record<string, unknown>
}

export interface TenantApprovalsResponse {
  counts: {
    credit_release: number
    refund: number
    claim: number
    announcement: number
    total: number
  }
  staff_limit_usd: number
  staff_limit_ngn: number
  items: TenantApprovalItem[]
}

export interface RoleCapabilityItem {
  key: string
  domain: string
  label: string
  allowed: boolean
}

export interface TenantPermissionsResponse {
  roles: Record<string, RoleCapabilityItem[]>
  capabilities: { key: string; domain: string; label: string; roles: string[] }[]
}

// ---------------------------------------------------------------------------
// Platform admin — tenant management
// ---------------------------------------------------------------------------

export type TenantStatus = 'active' | 'suspended' | 'offboarded'
export type SubscriptionTier = 'starter' | 'business' | 'enterprise'

export interface Tenant {
  id: string
  company_name: string
  slug: string
  primary_contact_email: string
  primary_contact_phone: string | null
  subscription_tier: SubscriptionTier
  status: TenantStatus
  created_at: string
  offboarded_at: string | null
  reactivated_at: string | null
  /** Staff seats in use: active users who are not customer portal accounts (shared/seats.py) — list endpoint only. */
  user_count?: number
  /** Effective users limit (tier ⊕ plan ⊕ tenant override) — list endpoint only. */
  users_limit?: number | null
  // List endpoint only, since platform audit Phase 2a:
  /** 0–100 (shared/tenant_health.py); null until the hourly job has scored the tenant. */
  health_score?: number | null
  health_band?: TenantHealthBand | null
  health_factors?: TenantHealthFactor[] | null
  last_activity_at?: string | null
  containers_this_month?: number
  storage_bytes?: number
  deletion_scheduled_at?: string | null
  /** The tenant's latest offboarding data export, if any. */
  export_status?: string | null
  // List endpoint only, since platform audit Phase 4b:
  subscription_status?: 'trialing' | 'active' | 'expired' | 'cancelled' | null
  trial_ends_at?: string | null
  overdue_invoices?: number
}

export type TenantHealthBand = 'healthy' | 'watch' | 'at_risk'

/** One reason a tenant's health score is below 100, shown beside the score. */
export interface TenantHealthFactor {
  key: 'inactivity' | 'usage_drop' | 'delivery_failures' | 'limit_pressure'
  label: string
  /** Points taken off (negative). */
  impact: number
  detail: string
}

export type TenantListSort = 'created_at' | 'company_name' | 'health_score' | 'last_activity_at' | 'deletion_scheduled_at'

// ─── Tenant 360 (platform audit Phase 2b) ────────────────────────────────────

/** trial_ended is applied when a trial ends unconverted (Phase 4b); never chosen in the suspend form. */
export type SuspensionCategory = 'non_payment' | 'abuse' | 'security' | 'tenant_request' | 'other' | 'trial_ended'

/** One suspension of a tenant (tenant_suspension, migration 084). `reason` is internal: notices name the category. */
export interface TenantSuspension {
  id: string
  tenant_id: string
  category: SuspensionCategory
  category_label: string
  reason: string
  /** scheduled → active → ended; a scheduled one can be cancelled. */
  status: 'scheduled' | 'active' | 'ended' | 'cancelled'
  effective_at: string
  notify_tenant: boolean
  requested_by_name: string | null
  requested_at: string
  started_at: string | null
  ended_at: string | null
  ended_by_name: string | null
  end_reason: 'lifted' | 'cancelled' | 'offboarded' | 'tenant_not_active' | null
}

export interface SuspendTenantInput {
  category: SuspensionCategory
  reason: string
  /** ISO 8601 with a timezone. Omit to suspend now; a future time schedules it (at most 90 days ahead). */
  effective_at?: string
  /** Email the tenant's admins and send the suspension notice (default true). */
  notify_tenant?: boolean
}

export interface TenantOpenIssue {
  kind: 'suspended' | 'suspension_scheduled' | 'deletion_scheduled' | 'open_approvals' | 'seat_limit'
  severity: 'error' | 'warning' | 'info'
  label: string
  at: string | null
}

export interface TenantTimelineEntry {
  id: string
  action: string
  at: string
  actor_name: string | null
  category: SuspensionCategory | null
  effective_at: string | null
}

/** GET /v1/platform/tenants/{id}/summary: the Tenant 360 header and Overview tab in one call. */
export interface TenantSummary {
  tenant: Pick<
    Tenant,
    | 'id'
    | 'company_name'
    | 'slug'
    | 'status'
    | 'subscription_tier'
    | 'primary_contact_email'
    | 'primary_contact_phone'
    | 'created_at'
    | 'offboarded_at'
    | 'reactivated_at'
    | 'deletion_scheduled_at'
    | 'export_status'
  >
  health: { score: number; band: TenantHealthBand; factors: TenantHealthFactor[]; computed_at: string | null } | null
  usage: {
    staff_seats: number
    seat_limit: number | null
    containers_this_month: number
    storage_bytes: number
    last_activity_at: string | null
  }
  primary_contact: {
    id: string | null
    name: string | null
    role: TenantContactRole | null
    email: string | null
    phone: string | null
    /** `contact` when one is marked primary; `tenant` for the address on the tenant record. */
    source: 'contact' | 'tenant'
  } | null
  suspension: TenantSuspension | null
  open_issues: TenantOpenIssue[]
  timeline: TenantTimelineEntry[]
  counts: { notes: number; contacts: number; impersonation_sessions: number; open_approvals: number }
}

export interface TenantNote {
  id: string
  body: string
  pinned: boolean
  author_id: string | null
  author_name: string | null
  created_at: string
  updated_at: string
}

export type TenantContactRole = 'owner' | 'billing' | 'technical' | 'operations' | 'other'

export interface TenantContact {
  id: string
  name: string
  role: TenantContactRole
  email: string | null
  phone: string | null
  is_primary: boolean
  notes: string | null
  created_at: string
  updated_at: string
}

export interface TenantContactInput {
  name: string
  role: TenantContactRole
  email?: string | null
  phone?: string | null
  is_primary?: boolean
  notes?: string | null
}

export interface ImpersonationSession {
  id: string
  admin_name: string | null
  started_at: string
  expires_at: string
  ended_at: string | null
  end_reason: string | null
  read_only: boolean
  target_role: string | null
  /** Why it was opened, and the support ticket (platform audit Phase 3c); null for sessions from before. */
  reason: string | null
  ticket_ref: string | null
  ended_by_name: string | null
  active: boolean
}

/** One request a support session made: the route has its ids replaced by `{id}` (impersonation audit IM-09). */
export interface SupportSessionAccess {
  method: string
  route: string
  status: number
  created_at: string
}

/** A support session as the console's Support area lists it, across every tenant (Phase 3c). */
export interface PlatformSupportSession extends Omit<ImpersonationSession, 'target_role'> {
  target_tenant_id: string
  tenant_name: string
  tenant_slug: string
}

/** One tenant a lookup found (Phase 3c, C-25): the tenant and what kind of record matched, never the record. */
export interface PlatformLookupMatch {
  tenant_id: string
  company_name: string
  slug: string
  status: TenantStatus
  record_types: Array<'user' | 'customer' | 'shipment' | 'invoice' | 'release_note'>
}

export interface MetricSeries {
  metric: string
  tenant_id: string | null
  points: { date: string; value: number }[]
}

/** GET /v1/platform/overview (services/tenant_management/overview.py). */
export interface PlatformOverview {
  generated_at: string
  kpis: {
    active_tenants: number
    suspended_tenants: number
    offboarded_tenants: number
    at_risk_tenants: number
    open_leads: number
    open_approvals: number
    staff_seats: number
    containers_30d: number
    api_calls_30d: number
    failed_jobs: number
  }
  /** Every rule, including those at zero; `link` opens the filtered list behind the count. */
  attention: {
    rule: string
    label: string
    count: number
    link: string | null
    items?: { job: string; started_at: string }[]
  }[]
  /** One point per day for the last 90 days, oldest first. */
  trends: { date: string; api_calls: number; containers_created: number; messages_failed: number; active_tenants: number }[]
}

// Matches services/tenant_management/models.py CreateTenantRequest — note the
// nested initial_admin (the previous flat shape failed backend validation).
export interface CreateTenantInput {
  company_name: string
  primary_contact_email: string
  primary_contact_phone?: string
  subscription_tier: SubscriptionTier
  initial_admin: { email: string; full_name: string }
  /** Set when provisioning from a company onboarding lead — links + closes it. */
  onboarding_request_id?: string
  /** Start on a trial of this many days (1–365; platform audit Phase 4b). Omitted: paid from the start. */
  trial_days?: number
}

export type OnboardingRequestStatus = 'new' | 'contacted' | 'approved' | 'rejected' | 'provisioned'

export interface OnboardingRequest {
  id: string
  company_name: string
  contact_name: string
  contact_email: string
  contact_phone: string | null
  origin_country: string
  destination_country: string
  monthly_volume: string | null
  notes: string | null
  status: OnboardingRequestStatus
  rejection_reason: string | null
  tenant_id: string | null
  created_at: string
  // The pipeline (platform audit Phase 5b, C-27):
  /** The platform admin following the lead up. */
  owner_id?: string | null
  owner_name?: string | null
  next_step?: string | null
  /** When it entered its current stage, and hours since. */
  stage_changed_at?: string
  hours_in_stage?: number
  provisioned_at?: string | null
  notes_count?: number
  last_note_at?: string | null
}

export interface OnboardingNote {
  id: string
  body: string
  created_at: string
  author_name: string | null
}

/** One lead with the team's notes (newest first) and the stages it has been through (oldest first). `notes` stays the
 * lead's own message from the public form. */
export interface OnboardingRequestDetail extends OnboardingRequest {
  team_notes: OnboardingNote[]
  stages: Array<{ status: OnboardingRequestStatus; entered_at: string; left_at: string | null }>
}

export interface OnboardingPipeline {
  window_days: number
  stages: Array<{
    status: 'new' | 'contacted' | 'approved'
    open: number
    unowned: number
    median_days_in_stage: number | null
    median_days_spent: number | null
  }>
  received: number
  provisioned: number
  rejected: number
  /** Provisioned over decided (provisioned + rejected), for leads received in the window; null when none decided. */
  conversion_rate: number | null
  median_days_to_provision: number | null
}

export interface UpdateOnboardingInput {
  status?: OnboardingRequestStatus
  rejection_reason?: string
  /** A platform admin's id, or null to unassign. */
  owner_id?: string | null
  next_step?: string | null
}

/** Server-side filters of GET /v1/platform/tenants (audit PA-02). */
export interface TenantListParams {
  status?: TenantStatus
  tier?: SubscriptionTier
  q?: string
  health?: TenantHealthBand
  factor?: TenantHealthFactor['key']
  /** Billing views (platform audit Phase 4b): a running trial, or an overdue subscription invoice. */
  billing?: 'trial' | 'past_due'
  sort?: TenantListSort
  direction?: 'asc' | 'desc'
  cursor?: string
  limit?: number
}

/** Page size the fetch-all helper asks for: the API's maximum. */
const TENANT_PAGE_LIMIT = 100
/** Stops a runaway loop if the API ever kept returning a cursor: 50 pages of 100 is far past any real tenant count. */
const MAX_TENANT_PAGES = 50

/** PATCH /v1/platform/tenants/{id}/reactivate (services/tenant_management/tenants.py reactivate_tenant). */
export interface TenantReactivation {
  tenant: Tenant
  /** Notices the platform admin must relay to the tenant before processing resumes, each "CODE: sentence". */
  notices: string[]
}

export const platformApi = {
  /** One page of tenants, filtered and searched on the server. */
  listTenants: (params: TenantListParams = {}) =>
    apiRequestList<Tenant>({
      method: 'GET',
      path: '/v1/platform/tenants',
      query: params as Record<string, string | number | undefined>,
    }),

  /**
   * Every tenant, following the cursor page by page. For views that need the whole set at once (the dashboard's
   * health table, the audit log's tenant filter); the Tenants page itself pages on the server.
   */
  listAllTenants: async (): Promise<Tenant[]> => {
    const all: Tenant[] = []
    let cursor: string | undefined
    for (let page = 0; page < MAX_TENANT_PAGES; page += 1) {
      const result = await platformApi.listTenants({ limit: TENANT_PAGE_LIMIT, ...(cursor ? { cursor } : {}) })
      all.push(...result.data)
      const { has_more: hasMore, next_cursor: next } = result.meta.pagination
      if (!hasMore || !next) return all
      cursor = next
    }
    return all
  },

  /** Edit a tenant's name, contact or plan (PATCH /v1/platform/tenants/{id}). */
  updateTenant: (id: string, body: { company_name?: string; primary_contact_email?: string; subscription_tier?: SubscriptionTier }) =>
    apiRequest<Tenant>({ method: 'PATCH', path: `/v1/platform/tenants/${id}`, body }),

  /** Bring an offboarded tenant back within its 90 days, under a new agreement. */
  reactivateTenant: (id: string) =>
    apiRequest<TenantReactivation>({ method: 'PATCH', path: `/v1/platform/tenants/${id}/reactivate`, body: {} }),

  getTenant: (id: string) =>
    apiRequest<Tenant>({ method: 'GET', path: `/v1/platform/tenants/${id}` }),

  createTenant: (body: CreateTenantInput) =>
    apiRequest<{ tenant: Tenant; admin_user: TenantUser }>({
      method: 'POST',
      path: '/v1/platform/tenants',
      body,
    }),

  // Shipping-company onboarding leads (admin review queue).
  listOnboardingRequests: (status?: OnboardingRequestStatus) =>
    apiRequest<OnboardingRequest[]>({
      method: 'GET',
      path: status ? `/v1/platform/onboarding-requests?status=${status}` : '/v1/platform/onboarding-requests',
    }),

  getOnboardingRequest: (id: string) =>
    apiRequest<OnboardingRequestDetail>({ method: 'GET', path: `/v1/platform/onboarding-requests/${id}` }),

  /** Status, owner and next step; only what is sent changes (owner and next step since platform Phase 5b). */
  updateOnboardingRequest: (id: string, body: UpdateOnboardingInput) =>
    apiRequest<OnboardingRequestDetail>({
      method: 'PATCH',
      path: `/v1/platform/onboarding-requests/${id}`,
      body,
    }),

  /** Stage counts and ages, and conversion over the last 90 days (platform Phase 5b, C-27). */
  onboardingPipeline: () =>
    apiRequest<OnboardingPipeline>({ method: 'GET', path: '/v1/platform/onboarding-requests/pipeline' }),

  addOnboardingNote: (id: string, body: string) =>
    apiRequest<{ request_id: string; team_notes: OnboardingNote[] }>({
      method: 'POST',
      path: `/v1/platform/onboarding-requests/${id}/notes`,
      body: { body },
    }),

  /** Suspend now, or schedule it with a future `effective_at` (Phase 2b). Needs re-authentication. */
  suspendTenant: (id: string, body: SuspendTenantInput) =>
    apiRequest<{ tenant: Tenant; suspension: TenantSuspension }>({
      method: 'PATCH',
      path: `/v1/platform/tenants/${id}/suspend`,
      body,
    }),

  /** Cancel a scheduled suspension before it starts. */
  cancelScheduledSuspension: (id: string) =>
    apiRequest<TenantSuspension>({ method: 'DELETE', path: `/v1/platform/tenants/${id}/suspension` }),

  tenantSuspensions: (id: string) =>
    apiRequest<TenantSuspension[]>({ method: 'GET', path: `/v1/platform/tenants/${id}/suspensions` }),

  /** The Tenant 360 header and Overview tab in one call. */
  tenantSummary: (id: string) =>
    apiRequest<TenantSummary>({ method: 'GET', path: `/v1/platform/tenants/${id}/summary` }),

  impersonationSessions: (id: string) =>
    apiRequest<ImpersonationSession[]>({ method: 'GET', path: `/v1/platform/tenants/${id}/impersonation-sessions` }),

  /** One tenant metric per day (GET /v1/platform/metrics); omit tenantId for the platform total. */
  metricSeries: (metric: string, days: number, tenantId?: string) =>
    apiRequest<MetricSeries>({
      method: 'GET',
      path: '/v1/platform/metrics',
      query: { metric, days, ...(tenantId ? { tenant_id: tenantId } : {}) },
    }),

  tenantNotes: (id: string) => apiRequest<TenantNote[]>({ method: 'GET', path: `/v1/platform/tenants/${id}/notes` }),

  addTenantNote: (id: string, body: { body: string; pinned?: boolean }) =>
    apiRequest<TenantNote>({ method: 'POST', path: `/v1/platform/tenants/${id}/notes`, body }),

  updateTenantNote: (id: string, noteId: string, body: { body?: string; pinned?: boolean }) =>
    apiRequest<TenantNote>({ method: 'PATCH', path: `/v1/platform/tenants/${id}/notes/${noteId}`, body }),

  deleteTenantNote: (id: string, noteId: string) =>
    apiRequest<{ id: string; deleted: boolean }>({ method: 'DELETE', path: `/v1/platform/tenants/${id}/notes/${noteId}` }),

  tenantContacts: (id: string) =>
    apiRequest<TenantContact[]>({ method: 'GET', path: `/v1/platform/tenants/${id}/contacts` }),

  addTenantContact: (id: string, body: TenantContactInput) =>
    apiRequest<TenantContact>({ method: 'POST', path: `/v1/platform/tenants/${id}/contacts`, body }),

  /** Only the fields sent change; an email or phone sent as '' is cleared. */
  updateTenantContact: (id: string, contactId: string, body: Partial<TenantContactInput>) =>
    apiRequest<TenantContact>({ method: 'PATCH', path: `/v1/platform/tenants/${id}/contacts/${contactId}`, body }),

  removeTenantContact: (id: string, contactId: string) =>
    apiRequest<{ id: string; deleted: boolean }>({
      method: 'DELETE',
      path: `/v1/platform/tenants/${id}/contacts/${contactId}`,
    }),

  /**
   * Tenant admin recovery (Phase 2c): resend the invite, send a password reset, or sign out of every device. Tenant
   * admins only; needs re-authentication and a reason (it goes on the platform audit row).
   */
  resendTenantAdminInvite: (id: string, userId: string, reason: string) =>
    apiRequest<TenantAdminRecoveryResult>({
      method: 'POST',
      path: `/v1/platform/tenants/${id}/users/${userId}/resend-invite`,
      body: { reason },
    }),

  resetTenantAdminPassword: (id: string, userId: string, reason: string) =>
    apiRequest<TenantAdminRecoveryResult>({
      method: 'POST',
      path: `/v1/platform/tenants/${id}/users/${userId}/reset-password`,
      body: { reason },
    }),

  signOutTenantAdmin: (id: string, userId: string, reason: string) =>
    apiRequest<TenantAdminRecoveryResult>({
      method: 'POST',
      path: `/v1/platform/tenants/${id}/users/${userId}/sign-out`,
      body: { reason },
    }),

  /**
   * Give a staff member admin rights, optionally taking them from another admin. Needs a second platform admin
   * (decision D4): the answer says whether it waits for one or ran now (sole admin, `confirm` = the tenant's slug).
   */
  transferTenantAdmin: (id: string, body: TransferTenantAdminInput) =>
    apiRequest<ProtectedOutcome<TransferTenantAdminResult>>({
      method: 'POST',
      path: `/v1/platform/tenants/${id}/transfer-admin`,
      body,
    }),

  activateTenant: (id: string) =>
    apiRequest<Tenant>({ method: 'PATCH', path: `/v1/platform/tenants/${id}/activate`, body: {} }),

  /**
   * Offboard needs a second platform admin (decision D4): the answer says whether it waits for one, waits 24 hours
   * (sole admin), or ran now. `confirm` is the tenant's slug, required only from a sole admin.
   */
  offboardTenant: (id: string, reason: string, confirm?: string) =>
    apiRequest<ProtectedOutcome<Tenant>>({
      method: 'DELETE',
      path: `/v1/platform/tenants/${id}`,
      body: { reason, ...(confirm ? { confirm } : {}) },
    }),

  impersonate: (id: string, body: { reason: string; ticket_ref?: string }) =>
    // Wire shape from services/tenant_management/impersonation.py. Since impersonation audit Phase 3 (2026-12-08) there
    // is no token: tenant requests name `session_id` in X-Support-Session beside the admin's own sign-in.
    apiRequest<{
      session_id: string
      expires_at: string
      target_tenant_id: string
      read_only: boolean
      /** For the support banner (impersonation audit IM-13, 2026-12-07). */
      tenant_name: string | null
      started_by_name: string | null
    }>({
      method: 'POST',
      path: `/v1/platform/tenants/${id}/impersonate`,
      // Every session states why (platform audit Phase 3c, decision D5).
      body: { reason: body.reason, ...(body.ticket_ref ? { ticket_ref: body.ticket_ref } : {}) },
    }),

  /** Support sessions across every tenant: the live ones, or (`active: false`) the latest 100 (Phase 3c). */
  supportSessions: (active: boolean) =>
    apiRequest<PlatformSupportSession[]>({ method: 'GET', path: '/v1/platform/impersonation', query: { active: String(active) } }),

  /** Which tenant holds this email, tracking code, invoice number or release-note reference (Phase 3c, C-25). */
  lookup: (q: string) =>
    apiRequest<{ query_kind: 'email' | 'reference'; matches: PlatformLookupMatch[] }>({
      method: 'GET',
      path: '/v1/platform/lookup',
      query: { q },
    }),

  /**
   * Revoke an active impersonation session server-side and record IMPERSONATION_END. `abandoned` is for a session a
   * page reload left open (IM-13); the default records an admin ending it.
   */
  endImpersonation: (sessionId: string, reason: 'manual' | 'abandoned' = 'manual') =>
    apiRequest<{ session_id: string; ended_at?: string }>({
      method: 'DELETE',
      path: `/v1/platform/impersonation/${sessionId}`,
      ...(reason === 'abandoned' ? { query: { reason } } : {}),
    }),

  /** What a support session opened: one entry per request, oldest first (impersonation audit IM-09). */
  supportSessionAccess: (sessionId: string) =>
    apiRequest<SupportSessionAccess[]>({ method: 'GET', path: `/v1/platform/impersonation/${sessionId}/access` }),

  /** KPIs, attention queue and 90-day trends for the Overview, in one call (platform audit Phase 2a). */
  overview: () => apiRequest<PlatformOverview>({ method: 'GET', path: '/v1/platform/overview' }),

  /** The tenant list's rows for its filters as CSV text (up to 5,000; formulas neutralised by the server). */
  exportTenantsCsv: (params: Omit<TenantListParams, 'cursor' | 'limit'> = {}) =>
    apiRequestText({
      method: 'GET',
      path: '/v1/platform/tenants/export',
      query: params as Record<string, string | number | undefined>,
    }),

  /** Cross-tenant aggregates for the platform dashboard (2.1). */
  dashboard: () =>
    apiRequest<PlatformDashboardStats>({ method: 'GET', path: '/v1/platform/dashboard' }),

  /** Cross-tenant audit log: tenant and action filters (14.7); actor, date range and search since platform Phase 5a. */
  auditLog: (params: PlatformAuditParams & { cursor?: string; limit?: number } = {}) =>
    apiRequestList<PlatformAuditEntry>({
      method: 'GET',
      path: '/v1/platform/audit-log',
      query: params as Record<string, string | number | undefined>,
    }),

  /** The audit log for the same filters as CSV, at most 10,000 rows, formulas neutralised; the export is audited. */
  exportAuditLog: (params: PlatformAuditParams = {}) =>
    apiRequestText({
      method: 'GET',
      path: '/v1/platform/audit-log/export',
      query: params as Record<string, string | number | undefined>,
    }),

  /** Staff users within a tenant (TenantDetail Users tab). */
  tenantUsers: (id: string) =>
    apiRequest<TenantUser[]>({ method: 'GET', path: `/v1/platform/tenants/${id}/users` }),

  /** Read-only tenant config view (TenantDetail Config tab). Secrets masked server-side. */
  tenantConfig: (id: string) =>
    apiRequest<Record<string, unknown>>({ method: 'GET', path: `/v1/platform/tenants/${id}/config` }),

  /** Usage + effective limits (metering service). */
  tenantUsage: (id: string, period?: string) =>
    apiRequest<TenantUsage>({
      method: 'GET',
      path: `/v1/platform/tenants/${id}/usage`,
      query: period ? { period } : undefined,
    }),

  /** Where the offboarded tenant's data export stands (audit BE-10). */
  offboardingExport: (id: string) =>
    apiRequest<OffboardingExport>({ method: 'GET', path: `/v1/platform/tenants/${id}/offboarding-export` }),

  /** Queue an export for an offboarded tenant with none, or whose export gave up. */
  queueOffboardingExport: (id: string) =>
    apiRequest<OffboardingExport>({ method: 'POST', path: `/v1/platform/tenants/${id}/offboarding-export`, body: {} }),

  /** A five-minute download link to the completed archive. Each one is recorded in the platform audit log. */
  offboardingExportLink: (id: string) =>
    apiRequest<OffboardingExportLink>({
      method: 'POST',
      path: `/v1/platform/tenants/${id}/offboarding-export/link`,
      body: {},
    }),
}

/** `none`: nothing is queued for the tenant's current offboarding. */
export type OffboardingExportStatus = 'none' | 'pending' | 'running' | 'completed' | 'failed' | 'cancelled'

/** GET /v1/platform/tenants/{id}/offboarding-export (audit BE-10). */
export interface OffboardingExport {
  tenant_status: TenantStatus
  status: OffboardingExportStatus
  export_id: string | null
  requested_at: string | null
  completed_at: string | null
  size_bytes: number | null
  sha256: string | null
  row_count: number | null
  attempts: number
  max_attempts: number
  /** Failed, with attempts left: the hourly job will try again. */
  retrying: boolean
  /** A platform admin may queue a new export now. */
  can_queue: boolean
  /** When the 90-day cleanup deletes the tenant, the archive with it. */
  deletion_scheduled_at: string | null
}

export interface OffboardingExportLink {
  download_url: string
  expires_at: string
  filename: string
  size_bytes: number | null
  sha256: string | null
}

export interface PlatformDashboardStats {
  tenants: {
    active_tenants: number
    suspended_tenants: number
    offboarded_tenants: number
    starter_tenants: number
    business_tenants: number
    enterprise_tenants: number
  }
  total_users: number
  total_containers: number
}

export interface PlatformSettingsMap {
  default_subscription_tier?: string
  max_tenants?: number
  maintenance_mode?: boolean
  platform_email_from?: string
  platform_name?: string
  support_email?: string
  default_trial_days?: number
  /** USD per message, per channel; the Delivery view's spend estimate (platform audit Phase 3a). null: no estimate. */
  notification_unit_costs?: Partial<Record<'sms' | 'whatsapp' | 'email', number | null>>
  [key: string]: unknown
}

export interface GatewayConfigs {
  sms: { api_key?: string; sender_id?: string; [k: string]: unknown }
  whatsapp: { access_token?: string; phone_number_id?: string; [k: string]: unknown }
  email: { server_token?: string; from_email?: string; [k: string]: unknown }
}

export type GatewayKind = keyof GatewayConfigs

export type PlanFeatureKey =
  | 'automated_storage_fees'
  | 'receivables_ageing'
  | 'approvals_inbox'
  | 'customer_360_merge'
  | 'pdf_statements'
  | 'deeper_reports'
  | 'scheduled_reports'
  | 'custom_branding'
  | 'custom_notification_templates'
  | 'bulk_announcements'
  | 'staff_session_controls'
  | 'unlimited_charge_types'
  | 'byo_paystack'
  | 'enforced_mfa'
  | 'outbound_webhooks'
  | 'full_data_export'
  | 'white_label'

export type TierFeatureMap = Record<string, boolean>

export interface GatewayTestResult {
  channel: GatewayKind
  provider: string
  success: boolean
  /** Masked, e.g. `+23481****253`. */
  destination: string
  message_id: string | null
  error: string | null
  tested_at: string
}
export interface PlanLimits {
  users: number
  containers_per_month: number
  storage_gb: number
  warehouses?: number
  messages_per_month?: number
}

/** A tier's price from its active plan version (migration 096: the plan versions are the one source of prices). */
export interface PlanPricing {
  name: string
  /** The active version; absent when the versions could not be read and the default catalogue is shown. */
  version?: number
  /** Null when the version has no naira price set. */
  monthly_price_ngn: number | null
  /** Null when the version is not priced in USD. */
  monthly_price_usd: number | null
  description: string
}

export interface PlatformPlansResponse {
  plans: Record<SubscriptionTier, PlanLimits>
  pricing?: Record<SubscriptionTier, PlanPricing>
  features?: Record<SubscriptionTier, TierFeatureMap>
}

export interface TenantUsage {
  tenant_id: string
  period: string
  subscription_tier: SubscriptionTier
  limits: {
    users: { used: number; max: number }
    containers_per_month: { used: number; max: number }
    storage_gb: { used: number; max: number }
    warehouses?: { used: number; max: number }
    messages_per_month?: { used: number; max: number }
  }
  features?: TierFeatureMap
  api_calls: number
  notifications: { sms_sent: number; whatsapp_sent: number; emails_sent: number }
}

export const platformSettingsApi = {
  get: () => apiRequest<PlatformSettingsMap>({ method: 'GET', path: '/v1/platform/settings' }),
  update: (body: Partial<PlatformSettingsMap>) =>
    apiRequest<PlatformSettingsMap>({ method: 'PUT', path: '/v1/platform/settings', body }),
  /** Turning maintenance on needs a second admin (decision D4); sent on its own. `confirm`: "maintenance". */
  enableMaintenance: (confirm?: string) =>
    apiRequest<ProtectedOutcome>({
      method: 'PUT',
      path: '/v1/platform/settings',
      body: { maintenance_mode: true, ...(confirm ? { confirm } : {}) },
    }),

  getGateways: () => apiRequest<GatewayConfigs>({ method: 'GET', path: '/v1/platform/settings/gateways' }),
  /** A new secret value needs a second admin (decision D4) and answers with a ProtectedOutcome; other edits apply. */
  updateGateway: (kind: GatewayKind, body: Record<string, unknown>) =>
    apiRequest<Partial<GatewayConfigs> | ProtectedOutcome>({
      method: 'PUT',
      path: `/v1/platform/settings/${kind}-gateway`,
      body,
    }),
  /**
   * Sends a real test message through the provider that delivers `kind` in this deployment, to a number or address
   * the admin types (platform audit Phase 3a, C-20). A provider refusal is a result (`success: false`), not an error.
   */
  testGateway: (kind: GatewayKind, destination: string) =>
    apiRequest<GatewayTestResult>({
      method: 'POST',
      path: `/v1/platform/settings/${kind}-gateway/test`,
      body: { destination },
    }),

  getPlans: () => apiRequest<PlatformPlansResponse>({ method: 'GET', path: '/v1/platform/plans' }),
  /** Limits, name and description as a new plan version. Prices are refused (PLAN_PRICE_NEEDS_APPROVAL): use the plan versions. */
  updatePlan: (tier: SubscriptionTier, body: Partial<PlanLimits> & { name?: string; description?: string }) =>
    apiRequest<PlatformPlansResponse>({ method: 'PUT', path: `/v1/platform/plans/${tier}`, body }),
}

/** Filters of the platform audit log and its export (platform audit Phase 5a, C-31). */
export interface PlatformAuditParams {
  tenant_id?: string
  action?: string
  /** A platform admin's directory id. */
  actor?: string
  date_from?: string
  date_to?: string
  /** Searches the action, details, tenant name and request id (2 to 100 characters). */
  q?: string
}

export interface PlatformAuditEntry {
  id: string
  action: string
  /** The platform admin's identity subject; null for a platform job. */
  actor_id: string | null
  /** The actor's name and role from the platform admin directory (Phase 1); null for a job or a removed admin. */
  actor_name?: string | null
  actor_role?: string | null
  /** What changed, secrets masked (Phase 1; older rows have neither). */
  before_state?: Record<string, unknown> | null
  after_state?: Record<string, unknown> | null
  request_id?: string | null
  target_tenant_id: string | null
  /** The tenant's name, joined by the server, so a row never needs the whole tenant list to be labelled. */
  target_tenant_name?: string | null
  details: Record<string, unknown> | null
  ip_address: string | null
  created_at: string
}

// ---------------------------------------------------------------------------
// Tenant quota
// ---------------------------------------------------------------------------

export interface QuotaDimension {
  used: number
  max: number
}

export interface TenantQuota {
  tenant_id: string
  period: string
  subscription_tier: SubscriptionTier
  /** Days of activity log the plan shows (null = all); older records are kept, not deleted (2026-12-06). */
  audit_log_days?: number | null
  limits: {
    users: QuotaDimension
    containers_per_month: QuotaDimension
    storage_gb: QuotaDimension
    warehouses?: QuotaDimension
    messages_per_month?: QuotaDimension
  }
  features?: TierFeatureMap
  api_calls: number
  notifications: {
    sms_sent: number
    whatsapp_sent: number
    emails_sent: number
  }
}

export interface TenantPlanCatalogItem {
  tier: SubscriptionTier
  name: string
  /** Since platform audit Phase 4a: the tier's current plan version, in its currency (USD list prices, D10). */
  version: number
  price_minor: number
  currency: string
  billing_cycle: 'monthly' | 'annual'
  monthly_price_usd: number | null
  monthly_price_ngn: number | null
  description: string
  limits: {
    users: number
    containers_per_month: number
    storage_gb: number
    warehouses?: number
    messages_per_month?: number
  }
  features?: TierFeatureMap | string[]
  is_current: boolean
}

export interface TenantPlanUpgradeRequest {
  current_tier: SubscriptionTier
  requested_tier: SubscriptionTier
  notes: string | null
  status: string
  requested_by: string | null
  requested_by_name: string | null
  requested_at: string
}

export type TenantAddonKind = 'extra_containers' | 'extra_seats'

export type TenantBillingCycle = 'monthly' | 'quarterly' | 'annual'

export interface TenantAddonOffer {
  kind: TenantAddonKind
  unit_price_minor: number
  recurring: boolean
  dimension: 'users' | 'containers_per_month'
  max_quantity: number
  currency: 'NGN'
}

export interface TenantAddon {
  id: string
  kind: TenantAddonKind
  quantity: number
  unit_price_minor: number
  recurring: boolean
  status: 'pending_payment' | 'active'
  starts_on: string | null
  ends_on: string | null
}

export interface TenantPlanSummary {
  tenant_id: string
  company_name: string | null
  subscription_tier: SubscriptionTier
  plan_name: string
  /** The version the tenant is on (it keeps it until moved) and its monthly amount in minor units (Phase 4a). */
  plan_version: number | null
  price_minor: number
  currency: string
  monthly_price_usd: number | null
  monthly_price_ngn: number | null
  billing_cycle: string
  /** Null while on a trial: a trial ends rather than renews (platform audit Phase 4b). */
  renewal_date: string | null
  subscription_status: 'trialing' | 'active' | 'expired' | 'cancelled' | null
  trial_ends_at: string | null
  limits: TenantQuota['limits']
  features?: TierFeatureMap
  period: string
  api_calls: number
  notifications: TenantQuota['notifications']
  available_plans: TenantPlanCatalogItem[]
  /** The invoices the platform recorded for the tenant (Phase 4a); `status` is issued, overdue or paid. */
  invoices: Array<{
    id: string
    period: string
    amount_minor: number
    currency: string
    amount_usd: number | null
    amount_ngn: number | null
    status: 'issued' | 'overdue' | 'paid'
    issued_at: string | null
    due_at: string | null
    paid_at: string | null
    /** Migration 099: the invoice's own id (`id` above is its number), used to pay it. */
    invoice_id: string
    /** An open naira invoice: payable on this page through Paystack. */
    payable_online: boolean
    /** `auto` when ShipX issued it each period; `manual` when a ShipX admin recorded it. */
    source: 'auto' | 'manual'
    line_items: Array<{ kind: string; description: string; amount_minor: number }>
  }>
  pending_upgrade_request: TenantPlanUpgradeRequest | null
  /**
   * Migration 100: messages over the monthly quota are never held back; they come out of these credits, else are
   * charged at `overage_rate_minor` (kobo per message) on the next invoice. `null` when it could not be read.
   */
  message_credits: {
    balance: number
    pack_size: number
    pack_price_minor: number
    overage_rate_minor: number
    pending_overage_minor: number
    currency: 'NGN'
  } | null
  /** Migration 102: the cycle paid on, a pending switch (from the next period), and the cycles offered. */
  billing: {
    billing_cycle: TenantBillingCycle
    pending_billing_cycle: TenantBillingCycle | null
    options: Array<{ cycle: TenantBillingCycle; price_minor: number; saving_minor: number }>
    currency: 'NGN'
  } | null
  /** Migration 101: what this plan can buy, and the tenant's pending or running add-ons. `null` when unreadable. */
  addons: {
    offers: TenantAddonOffer[]
    held: TenantAddon[]
  } | null
}

export const quotaApi = {
  getMyQuota: () => apiRequest<TenantQuota>({ method: 'GET', path: '/v1/tenants/me/quota' }),

  /** Current plan, limits, usage, renewal date, ShipX invoices & upgrade requests (Phase 4, TC-20). */
  getMyPlan: () => apiRequest<TenantPlanSummary>({ method: 'GET', path: '/v1/tenants/me/plan' }),

  requestPlanUpgrade: (body: { requested_tier: SubscriptionTier; notes?: string }) =>
    apiRequest<TenantPlanUpgradeRequest>({
      method: 'POST',
      path: '/v1/tenants/me/plan/upgrade-request',
      body,
    }),

  /** Open a Paystack checkout for a ShipX invoice (migration 099); redirect to `authorization_url`. */
  payInvoice: (invoiceId: string, callbackUrl: string) =>
    apiRequest<{ authorization_url: string; reference: string; invoice_number: string }>({
      method: 'POST',
      path: `/v1/tenants/me/plan/invoices/${invoiceId}/pay`,
      body: { callback_url: callbackUrl },
    }),

  /** Pay monthly, quarterly or yearly from the next billing period (migration 102); the current cycle cancels a switch. */
  setBillingCycle: (billingCycle: TenantBillingCycle) =>
    apiRequest<{ billing_cycle: TenantBillingCycle; pending_billing_cycle: TenantBillingCycle | null }>({
      method: 'POST',
      path: '/v1/tenants/me/plan/billing-cycle',
      body: { billing_cycle: billingCycle },
    }),

  /** Buy a paid add-on (migration 101): raises a purchase invoice; it starts when paid with `payInvoice`. */
  buyAddon: (kind: TenantAddonKind, quantity: number) =>
    apiRequest<{ invoice_id: string; number: string; addon_id: string; amount_minor: number; currency: 'NGN' }>({
      method: 'POST',
      path: '/v1/tenants/me/plan/addons',
      body: { kind, quantity },
    }),

  /** Stop recurring seats at the end of the current billing period (no refund). */
  cancelAddon: (addonId: string) =>
    apiRequest<{ id: string; ends_on: string }>({
      method: 'POST',
      path: `/v1/tenants/me/plan/addons/${addonId}/cancel`,
    }),

  /** Buy message credit packs (migration 100): raises a purchase invoice; pay it with `payInvoice`. */
  buyMessageCredits: (packs: number) =>
    apiRequest<{ invoice_id: string; number: string; amount_minor: number; currency: 'NGN'; credits: number }>({
      method: 'POST',
      path: '/v1/tenants/me/plan/message-credits',
      body: { packs },
    }),

  /** Settle the payment Paystack returned from, by asking Paystack directly (the webhook may be late). */
  verifyInvoicePayment: (invoiceId: string, reference: string) =>
    apiRequest<{ gateway_status: string; status: string }>({
      method: 'POST',
      path: `/v1/tenants/me/plan/invoices/${invoiceId}/verify`,
      body: { reference },
    }),
}
