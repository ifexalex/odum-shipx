/**
 * API types and bindings for the Billing service.
 *
 * Wire-format notes:
 *  - DB Decimal columns (total_cbm, cbm_rate_usd, dollar_rate, subtotal_usd,
 *    subtotal_ngn, total_due_ngn, total_paid_ngn, outstanding_ngn,
 *    adjustments_ngn, payments[].amount_ngn) → always JSON string.
 *  - misc_fees_ngn / carryover_ngn / storage_fees_ngn are computed with
 *    Python's sum() which returns int 0 for empty iterables, so they come
 *    back as JSON number 0 when empty, or JSON string for non-zero values.
 *    Type as string | number and coerce with Number() before display.
 *  - released_with_outstanding → JSON boolean.
 *  - _active_disputes array is embedded on the billing response by
 *    _enrich_billing() — no separate fetch needed for dispute status display.
 */

import { apiDownloadFile, apiRequest, apiRequestList, type ExportFormat, type DataExportFormat } from './client'

// ---------------------------------------------------------------------------
// Enums
// ---------------------------------------------------------------------------

export type PaymentStatus =
  | 'unpaid'
  | 'partially_paid'
  | 'paid'
  | 'overpaid'
  | 'waived'
  | 'released_with_outstanding'
  | 'cancelled'

export type CBMDisputeStatus =
  | 'submitted'
  | 'acknowledged'
  | 'investigating'
  | 'escalated_china'
  | 'resolved_adjusted'
  | 'resolved_no_change'
  | 'closed'

export type CarryoverStatus = 'outstanding' | 'applied' | 'exempted' | 'expired'

// ---------------------------------------------------------------------------
// Response shapes
// ---------------------------------------------------------------------------

export interface MiscFee {
  description: string
  amount_ngn: string
}

export interface PaymentRecord {
  id: string
  amount_ngn: string
  payment_method: string | null
  payment_reference: string | null
  confirmed_at: string
}

export interface CarryoverRecord {
  id: string
  amount_ngn: string
  source_billing_id: string
  created_at: string
}

/**
 * A decided CBM dispute as the invoice shows it to the customer (journey audit CU-16). The CBMs and totals are set
 * only for `resolved_adjusted` (totals are null for disputes decided before migration 114); `refund` is the
 * `cbm_correction` refund a correction opened when it left the invoice overpaid. Staff notes are never included.
 */
export interface DisputeOutcome {
  dispute_id: string
  status: 'resolved_adjusted' | 'resolved_no_change' | 'rejected' | 'closed'
  original_cbm: string | null
  corrected_cbm: string | null
  total_before_ngn: string | null
  total_after_ngn: string | null
  decided_at: string | null
  refund: { id: string; amount_ngn: string; status: string } | null
}

export interface CBMDispute {
  id: string
  billing_id: string
  original_cbm: string | null
  corrected_cbm: string | null
  status: CBMDisputeStatus
  submitted_at: string
  /** Which customer, invoice and container the dispute is about: on the list (`GET /v1/billing/disputes`) only. */
  customer_name?: string | null
  invoice_number?: string | null
  container_number?: string | null
  reason?: string | null
  customer_measured_cbm?: string | null
  acknowledged_at?: string | null
  /** 24h after submitted_at — SLA for first acknowledgement. */
  acknowledge_due_by?: string | null
  /** 5 days after acknowledged_at — SLA for investigation completion. */
  investigate_due_by?: string | null
  /** 7 days after acknowledged_at — SLA for full resolution. */
  resolve_due_by?: string | null
  /** updated_at proxy when status transitioned to escalated/escalated_china. */
  auto_escalated_at?: string | null
}

/** One measurement line a customer's CBM was summed from (`GET /v1/billing/disputes/{id}`). */
export interface DisputeMeasurementLine {
  reference: string | null
  carton_tag: string
  description: string
  quantity: number
  package_unit: string | null
  cbm: string
  length_cm: string | null
  width_cm: string | null
  height_cm: string | null
  weight_kg: string | null
}

/**
 * A dispute with the measurement data around it. Deliberately has no amount, rate or payment: China staff
 * resolve disputes but may not read invoices, so this is what they get instead.
 */
export interface DisputeDetail extends CBMDispute {
  customer_name: string | null
  container_number: string | null
  reason: string | null
  customer_measured_cbm: string | null
  billed_cbm: string | null
  resolution_notes: string | null
  lines: DisputeMeasurementLine[]
}

export interface BillingPackingListSummary {
  id: string
  reference: string | null
  total_cbm: string
  carton_count: number
  carton_tags?: string[]
}

export interface Billing {
  id: string
  invoice_number?: string | null
  customer_id?: string | null
  customer_name?: string | null
  customer_phone?: string | null
  customer_email?: string | null
  container_id: string
  container_number: string | null
  total_cbm: string
  total_cartons?: number
  /** Always a USD-equivalent figure, whatever currency the tenant actually
   *  priced this invoice in (cbm_rate_currency) — see cbm_breakdown for the
   *  real per-package-type detail in that currency. */
  cbm_rate_usd: string
  /** 'USD' | 'NGN' — the tenant's configured CBM currency at billing time. */
  cbm_rate_currency?: string
  /** 'flat' | 'per_package_type' — whether the tenant priced this invoice
   *  with one rate or separate carton/bag/bale rates. */
  cbm_rate_mode?: string
  /** Per-package-type CBM/rate/subtotal, in cbm_rate_currency — always
   *  present, but only worth rendering as a breakdown when cbm_rate_mode
   *  is 'per_package_type' (flat invoices show the single rate line as
   *  before). Becomes historical record only if a CBM dispute later
   *  adjusts total_cbm (disputes are whole-invoice, never per-type). */
  cbm_breakdown?: Record<'carton' | 'bag' | 'bale', { cbm: string; rate: string; subtotal: string }> | null
  packing_lists?: BillingPackingListSummary[]
  dollar_rate: string
  /**
   * Where `dollar_rate` came from (audit BE-11, migration 068): `live` from the market feed, or `last_known` when the
   * feed was down and the last fetched rate was used. Staff detail read only; null for invoices issued before
   * 2026-11-17 and absent on customer reads.
   */
  exchange_rate_source?: 'live' | 'last_known' | 'hardcoded' | null
  /** When that market rate was fetched (ISO). */
  exchange_rate_fetched_at?: string | null
  subtotal_usd: string
  subtotal_ngn: string
  misc_fees: MiscFee[]
  misc_fees_ngn: string | number
  adjustments_ngn: string
  carryover_ngn: string | number
  storage_fees_ngn: string | number
  total_due_ngn: string
  total_paid_ngn: string
  /** The raw balance (total − paid). Stays on a cancelled, waived or carried-over invoice: not what is owed. */
  outstanding_ngn: string
  /**
   * What the customer can still pay on this invoice (journey audit CU-03): the balance while it is owed, else "0" —
   * cancelled, waived, paid, overpaid, or carried over to another invoice. Use this, not `outstanding_ngn`, for
   * "owed" figures and to decide whether to offer payment.
   */
  amount_due_ngn: string
  payment_status: PaymentStatus
  pending_payment_claims_count?: number
  has_resolved_dispute?: boolean
  /**
   * Whether the customer can dispute the CBM now (journey audit JD-8): never on a cancelled or waived invoice, not
   * while a dispute is open or after one was resolved, and on a paid invoice only until `cbm_dispute_closes_on`.
   */
  can_dispute_cbm?: boolean
  /** The last day a paid invoice can be disputed (`cbm_dispute.paid_window_days` after the invoice date). */
  cbm_dispute_closes_on?: string | null
  /** What the last decided dispute changed, once no other dispute is open (CU-16). */
  dispute_outcome?: DisputeOutcome | null
  released_with_outstanding: boolean
  /**
   * Set once a carryover moved this invoice's debt onto another invoice (journey audit CU-08). The balance stays on
   * this invoice, but it can no longer take a payment: pay, record and quote against `carried_over_to` instead.
   */
  carried_over_to?: { billing_id: string; invoice_number: string | null } | null
  billed_at: string | null
  // Set once a release note is issued for this billing's container — used to
  // compute the 14-day storage-fee grace-period countdown.
  release_note_issued_at?: string | null
  payments: PaymentRecord[]
  carryovers: CarryoverRecord[]
  _active_disputes: CBMDispute[]
}

export interface Carryover {
  id: string
  customer_id: string
  customer_name: string | null
  source_billing_id: string
  source_container_number: string | null
  target_billing_id: string | null
  amount_ngn: string
  status: CarryoverStatus
  created_at: string
}

export type PaymentClaimStatus = 'pending' | 'confirmed' | 'rejected'

/**
 * A customer's "I've made this payment" submission for a manual bank
 * transfer — evidence is mandatory (services/payment_release/models.py's
 * SubmitPaymentClaimRequest rejects a request without it), so a claim can
 * never reach staff without proof attached.
 */
export interface PaymentClaim {
  id: string
  tenant_id: string
  billing_id: string
  customer_id: string
  amount_ngn: string
  evidence_file_key: string
  evidence_file_name: string
  customer_note: string | null
  status: PaymentClaimStatus
  rejection_reason: string | null
  reviewed_by: string | null
  reviewed_at: string | null
  payment_record_id: string | null
  submitted_at: string
}

// ---------------------------------------------------------------------------
// Query params
// ---------------------------------------------------------------------------

/** The invoice list's filters and sort, as the list sends them: what an export of that list is filtered by. */
export type BillingExportParams = Pick<BillingListParams, 'status' | 'q' | 'created_after' | 'created_before' | 'sort' | 'direction'>

export interface BillingListParams {
  /** Comma-separated for multi-select (Filters panel) — a single value is fine too. */
  status?: PaymentStatus | string
  customer_id?: string
  q?: string
  /** ISO date (YYYY-MM-DD) — filters on `billed_at`, inclusive. */
  created_after?: string
  created_before?: string
  /** Only invoices owed for over 30 days: what the list's "Overdue" stat opens (FD-18). */
  overdue?: boolean
  /** Only invoices with an unpaid balance not moved by carryover (matches summary open_invoice_count). */
  open_only?: boolean
  /** Only invoices settled or waived (excludes cancelled and unpaid carried-over source invoices). */
  settled_only?: boolean
  /** Only invoices with a pending customer bank-transfer payment claim awaiting review. */
  has_pending_claim?: boolean
  cursor?: string
  limit?: number
  /** Column to sort by — must match shared/pagination.py's ALLOWED_SORT_FIELDS. */
  sort?: string
  direction?: 'asc' | 'desc'
}

export interface DisputeListParams {
  status?: CBMDisputeStatus
  customer_id?: string
  cursor?: string
  limit?: number
}

export interface CarryoverListParams {
  status?: CarryoverStatus
  customer_id?: string
  cursor?: string
  limit?: number
}

/** GET /v1/billing/payments row — §6.1 recent-payments dashboard feed (P2-5). */
/** Period report aggregates from GET /v1/billing/report (SQL-computed). Money
 *  fields are strings (Decimal-safe); the page parses them with Number(). */
export interface TenantReport {
  overview: {
    total_revenue_ngn: string
    total_cbm: string
    revenue_paid: string
    revenue_partially_paid: string
    revenue_unpaid: string
    revenue_released_with_outstanding: string
    revenue_waived: string
    containers_processed: number
    active_customers: number
  }
  claims: { total: number; open: number; resolved: number }
  container_pipeline: Array<{ week: string; cn: number; transit: number; arrived: number; released: number }>
  top_customers: Array<{ name: string; amount: string }>
  container_billing: Array<{
    container_number: string
    customers: number
    cbm: string
    billed: string
    collected: string
    outstanding: string
    cbm_rate_usd: string
    dollar_rate: string
  }>
}

/**
 * One customer's totals over all their invoices, from GET /v1/billing/summary (journey audit CU-03). SQL-computed, so
 * it is right past the first page of invoices. Cancelled and waived invoices bill nothing; a carried-over debt counts
 * once, on the invoice it moved to.
 */
export interface CustomerBillingSummary {
  /** Invoices that were not cancelled. */
  invoice_count: number
  /** Invoices with something still due. */
  open_invoice_count: number
  /** Invoices settled (paid, overpaid, or waived), excluding cancelled and carried-over unpaid sources. */
  settled_invoice_count?: number
  total_billed_ngn: string
  total_paid_ngn: string
  /** Owed now: the sum of every invoice's `amount_due_ngn`. */
  amount_due_ngn: string
}

/** Tenant-wide billing aggregates from GET /v1/billing/stats (SQL-computed). */
export interface BillingStats {
  outstanding_ngn: string
  paid_this_month_ngn: string
  overdue: number
  total: number
  unpaid: number
  partially_paid: number
  paid: number
  overpaid: number
  waived: number
  released_with_outstanding: number
  pending_payment_claims?: number
}

export interface RecentPayment {
  id: string
  billing_id: string
  customer_name: string | null
  amount_ngn: string
  // Nullable at the DB level (migration 008 dropped NOT NULL specifically to
  // support RecordPaymentInput.payment_method being optional) — this was
  // typed as a plain `string`, hiding a real crash from tsc: Dashboard.tsx
  // called `.replace()` on it directly and threw on any payment recorded
  // without a method.
  payment_method: string | null
  reference_number: string | null
  payment_date: string | null
  created_at: string
}

// ---------------------------------------------------------------------------
// Request bodies
// ---------------------------------------------------------------------------

export interface RecordPaymentInput {
  amount_ngn: string
  payment_method?: string
  payment_reference?: string
}

export interface ResolveCBMDisputeInput {
  status: 'resolved_adjusted' | 'resolved_no_change'
  corrected_cbm?: string
  resolution_notes: string
}

// ---------------------------------------------------------------------------
// API bindings
// ---------------------------------------------------------------------------

/** Outcome of invoicing one customer on a cleared container (`POST /v1/billing`, and `billing_summary` on clearing). */
export interface InvoiceResult {
  customer_id: string
  customer_name: string | null
  status: 'created' | 'existing' | 'skipped' | 'failed'
  billing_id: string | null
  invoice_number: string | null
  /** Rule id when `status` is `skipped` or `failed`, e.g. `NO_CBM`, `RATE_CONFIG_MISSING`, `RATE_UNAVAILABLE`, `GENERATION_ERROR`. */
  reason: string | null
  detail: string | null
}

/** A customer on a cleared container who has cargo to bill and no invoice (`GET /v1/billing/unbilled`). */
export interface UnbilledCustomer {
  container_id: string
  container_number: string
  container_status: string
  customer_id: string
  customer_name: string | null
  total_cbm: string | number
}

/**
 * A Paystack card checkout (migration 098, card_checkout.py). `amount_ngn` is the charge; `breakdown` is what it is
 * made of: the invoice (what the shipping company receives), ShipX's payment verification fee (the same as on an
 * instant transfer) and Paystack's card fee, both on top.
 */
export interface CardCheckoutSession {
  authorization_url: string
  reference: string
  access_code: string
  amount_ngn: string
  breakdown: {
    invoice_ngn: string
    verification_fee_ngn: string
    card_fee_ngn: string
    total_ngn: string
  }
}

export const billingApi = {
  /** Staff only. Feeds the dashboard queue; the fix is `generateForContainer`. */
  unbilled: () => apiRequest<UnbilledCustomer[]>({ method: 'GET', path: '/v1/billing/unbilled' }),

  /**
   * Invoice every customer on a cleared container who has no invoice yet. Safe to repeat:
   * customers already invoiced come back as `existing` and nothing is created or sent twice.
   */
  generateForContainer: (containerId: string) =>
    apiRequest<{ container_id: string; results: InvoiceResult[] }>({
      method: 'POST',
      path: '/v1/billing',
      body: { container_id: containerId },
    }),

  list: (params: BillingListParams = {}) =>
    apiRequestList<Billing>({
      method: 'GET',
      path: '/v1/billing',
      query: params as Record<string, string | number | undefined>,
    }),

  listForCustomer: (customerId: string) =>
    apiRequest<Billing[]>({ method: 'GET', path: `/v1/billing/${customerId}` }),

  /**
   * One billing record by its own id. Note the `/detail` suffix: the bare
   * `/v1/billing/{id}` shape is `listForCustomer` above (a *customer* id), and
   * both ids are UUIDs, so the single-record read needs its own path. Before
   * this existed BillingDetail had to fetch page 1 of the list and search it
   * client-side, which silently failed for any record past the first page.
   */
  get: (billingId: string) =>
    apiRequest<Billing>({ method: 'GET', path: `/v1/billing/${billingId}/detail` }),

  /** Tenant-wide aggregates for the list stats row + status chips — staff only,
   *  SQL-computed so it stays correct as billing grows past a single page. */
  stats: () => apiRequest<BillingStats>({ method: 'GET', path: '/v1/billing/stats' }),

  /** One customer's billing totals over all their invoices (CU-03). A customer always gets their own; staff pass
   *  `customerId`. */
  summary: (customerId?: string) =>
    apiRequest<CustomerBillingSummary>({
      method: 'GET',
      path: '/v1/billing/summary',
      query: customerId ? { customer_id: customerId } : undefined,
    }),

  /** Period report aggregates for the TenantReports page — tenant-admin only,
   *  SQL-computed (revenue, CBM, by-status, top customers, per-container). */
  report: (params: { created_after?: string; created_before?: string } = {}) =>
    apiRequest<TenantReport>({
      method: 'GET',
      path: '/v1/billing/report',
      query: params as Record<string, string | undefined>,
    }),

  /** Recent payments across all billings — staff only (§6.1 dashboard, P2-5). */
  recentPayments: (limit = 8) =>
    apiRequest<RecentPayment[]>({ method: 'GET', path: '/v1/billing/payments', query: { limit } }),

  /**
   * B12 — customer Paystack checkout. Returns the hosted-checkout URL to
   * redirect to; the payment itself is recorded by the HMAC-verified gateway
   * webhook (POST /v1/webhooks/payment) — but see verifyPayment below for
   * why that alone isn't enough.
   */
  initializePayment: (billingId: string, callbackUrl: string) =>
    apiRequest<CardCheckoutSession>({
      method: 'POST',
      path: `/v1/payments/${billingId}/initialize`,
      body: { callback_url: callbackUrl },
    }),

  /**
   * Ground-truth gap found live: the webhook above is the *primary* source
   * of truth, but Paystack's servers can never reach a local dev URL at
   * all, and even in production a webhook can be delayed or lost — a
   * customer would see Paystack's own "successful" page, click "View
   * invoice", and find the bill still unpaid with "Pay" still live. Called
   * from PaymentSuccess.tsx with the `reference` Paystack appends to the
   * callback URL — reconciles the payment directly against Paystack's own
   * API instead of only ever trusting the redirect or waiting on a webhook.
   * Safe to call more than once (e.g. a refreshed success page): the
   * backend shares the exact same idempotent confirmation path the webhook
   * uses.
   */
  verifyPayment: (billingId: string, reference: string) =>
    apiRequest<{
      gateway_status: string
      new_payment_status?: string
      outstanding_ngn?: string
      release_note_available?: boolean
      auto_release_note?: { id: string; release_note_number?: string | null } | null
      auto_release_skipped_reason?: string | null
    }>({
      method: 'POST',
      path: `/v1/payments/${billingId}/verify`,
      body: { reference },
    }),

  getDvaQuote: (billingIds: string[]) =>
    apiRequest<{
      provider_mode: 'odum_managed' | 'byo_paystack'
      account_number: string
      account_name: string
      bank_name: string
      billing_ids: string[]
      invoice_subtotal_ngn: string
      verification_fee_ngn: string
      total_to_transfer_ngn: string
    }>({
      method: 'POST',
      path: '/v1/payments/dva-quote',
      body: { billing_ids: billingIds },
    }),

  recordPayment: (billingId: string, body: RecordPaymentInput, idempotencyKey: string) =>
    apiRequest<{ new_payment_status: string; amount_ngn: string }>({
      method: 'POST',
      path: `/v1/payments/${billingId}/confirm`,
      body,
      idempotencyKey,
    }),

  cancel: (billingId: string, body: { cancel_reason: string }) =>
    apiRequest<Billing>({ method: 'PATCH', path: `/v1/billing/${billingId}/cancel`, body }),

  applyCarryover: (billingId: string, carryoverId: string) =>
    apiRequest<{ billing_id: string; carryover_id: string; new_total_ngn: string; new_balance_ngn: string }>({
      method: 'PATCH',
      path: `/v1/billing/${billingId}/apply-carryover`,
      body: { carryover_id: carryoverId },
    }),

  /**
   * Export a single billing record — xlsx/csv for staff analysis, or pdf for
   * a printable invoice. `GET /v1/billing/{id}/export` allows the customer
   * role too (own record only, enforced server-side), so this doubles as
   * the customer-facing "Download invoice" action.
   */
  export: (id: string, format: DataExportFormat) =>
    apiDownloadFile(`/v1/billing/${id}/export`, format, `billing-${id}.${format}`),

  /** A payment's receipt as a PDF (FD-43), opened in a new tab. A customer may open their own. */
  receiptPdf: (paymentId: string) =>
    apiDownloadFile(`/v1/payments/${paymentId}/receipt/pdf`, 'pdf', `receipt-${paymentId}.pdf`),

  /** The invoice as a branded PDF (FD-39), opened in a new tab. A customer may open their own. */
  invoicePdf: (id: string) => apiDownloadFile(`/v1/billing/${id}/pdf`, 'pdf', `invoice-${id}.pdf`),

  /**
   * xlsx or csv export of the invoice list: every invoice matching the same filters and sort the list is showing
   * (not just the loaded page). Staff only. Refused with 422 EXPORT_TOO_LARGE past 10,000 rows.
   */
  exportList: (params: BillingExportParams, format: Exclude<ExportFormat, 'pdf'>) =>
    apiDownloadFile('/v1/billing/export', format, `invoices.${format}`, params as Record<string, string | undefined>),

  /**
   * xlsx or csv of the reports page's billing by container, every container billed in the period (the page lists the
   * top 200). Tenant admin only. Refused with 422 EXPORT_TOO_LARGE past 10,000 containers.
   */
  exportReport: (params: { created_after?: string; created_before?: string }, format: Exclude<ExportFormat, 'pdf'>) =>
    apiDownloadFile('/v1/billing/report/export', format, `billing-by-container.${format}`, params),

  /** xlsx or csv export for all billing records in a container. */
  exportByContainer: (containerId: string, format: Exclude<ExportFormat, 'pdf'>) =>
    apiDownloadFile(`/v1/containers/${containerId}/billing/export`, format, `billing-container-${containerId}.${format}`),

  listStorageFees: (billingId: string) =>
    apiRequest<StorageFeeEntry[]>({ method: 'GET', path: `/v1/billing/${billingId}/storage-fees` }),

  /** Full misc-charge rows (with ids) — richer than the embedded misc_fees display list. */
  listMiscCharges: (billingId: string) =>
    apiRequest<MiscCharge[]>({ method: 'GET', path: `/v1/billing/${billingId}/charges` }),

  addMiscCharge: (billingId: string, body: AddMiscChargeInput) =>
    apiRequest<MiscCharge>({ method: 'POST', path: `/v1/billing/${billingId}/charges`, body }),

  /** tenant_admin only; billing must still be unpaid. */
  deleteMiscCharge: (billingId: string, chargeId: string) =>
    apiRequest<undefined>({ method: 'DELETE', path: `/v1/billing/${billingId}/charges/${chargeId}` }),

  waiveStorageFees: (billingId: string, reason: string) =>
    apiRequest<Billing>({ method: 'POST', path: `/v1/billing/${billingId}/storage-fees/waive`, body: { reason } }),

  /** Receivables ageing buckets and per-customer debtor list (Phase 2, TC-06). */
  receivables: () =>
    apiRequest<ReceivablesResponse>({ method: 'GET', path: '/v1/billing/receivables' }),

  /** Formula-safe Excel/CSV export of the receivables debtor list (Phase 2, TC-06). */
  exportReceivables: (format: Exclude<ExportFormat, 'pdf'>) =>
    apiDownloadFile('/v1/billing/receivables/export', format, `receivables.${format}`),
}

/**
 * Bank-transfer payment claims already submitted ("I've made this payment", with a receipt), reviewed by staff.
 * Customers can no longer submit one (owner's decision 2026-12-06): they pay by instant bank transfer (DVA) or card,
 * so ODUM's fee is never bypassed. See services/payment_release/service.py's payment-claim functions.
 */
export const paymentClaimApi = {
  listForBilling: (billingId: string) =>
    apiRequest<PaymentClaim[]>({ method: 'GET', path: `/v1/payments/${billingId}/claims` }),

  confirm: (claimId: string) =>
    apiRequest<PaymentClaim>({ method: 'PATCH', path: `/v1/payments/claims/${claimId}/confirm` }),

  reject: (claimId: string, reason: string) =>
    apiRequest<PaymentClaim>({ method: 'PATCH', path: `/v1/payments/claims/${claimId}/reject`, body: { reason } }),

  /** Presigned GET for the evidence file itself — staff need to actually see the receipt before confirming. */
  getEvidenceUrl: (claimId: string) =>
    apiRequest<{ url: string }>({ method: 'GET', path: `/v1/payments/claims/${claimId}/evidence-url` }),
}

export interface StorageFeeEntry {
  id: string
  day_number: number
  carton_count: number
  daily_rate_ngn: string
  fee_amount_ngn: string
  accrual_date: string
}

export interface MiscCharge {
  id: string
  billing_id: string
  charge_type: string
  description: string
  amount_usd: string | null
  amount_ngn: string
  created_at: string
}

export interface AddMiscChargeInput {
  description: string
  amount_ngn: string
  charge_type?: string
  /** Configured charge_type row this charge came from — attributes it for usage counts (§4.4). */
  charge_type_id?: string
  amount_usd?: string
}

export interface FileDisputeInput {
  customer_measured_cbm?: string
  disputed_cbm?: string
  reason: string
}

export const disputeApi = {
  list: (params: DisputeListParams = {}) =>
    apiRequestList<CBMDispute>({
      method: 'GET',
      path: '/v1/billing/disputes',
      query: params as Record<string, string | number | undefined>,
    }),

  /** Measurement data only; open to China staff as well as Nigeria staff and admins. */
  get: (disputeId: string) =>
    apiRequest<DisputeDetail>({ method: 'GET', path: `/v1/billing/disputes/${disputeId}` }),

  file: (billingId: string, body: FileDisputeInput) =>
    apiRequest<CBMDispute>({
      method: 'POST',
      path: `/v1/billing/${billingId}/dispute`,
      body,
    }),

  acknowledge: (disputeId: string) =>
    apiRequest<CBMDispute>({
      method: 'PATCH',
      path: `/v1/billing/disputes/${disputeId}/acknowledge`,
      body: {},
    }),

  resolve: (disputeId: string, body: ResolveCBMDisputeInput) =>
    apiRequest<CBMDispute>({ method: 'PATCH', path: `/v1/billing/disputes/${disputeId}/resolve`, body }),

  reject: (disputeId: string, reason: string) =>
    apiRequest<CBMDispute>({
      method: 'PATCH',
      path: `/v1/billing/disputes/${disputeId}/reject`,
      body: { reason },
    }),
}

export interface ReceivablesBucket {
  key: '0_30' | '31_60' | '61_90' | '90_plus'
  label: string
  amount_ngn: string
  invoice_count: number
}

export interface ReceivablesDebtor {
  customer_id: string
  customer_name: string
  customer_phone: string | null
  total_owed_ngn: string
  invoice_count: number
  oldest_invoice_date: string | null
  oldest_days_overdue: number
  goods_on_credit_count: number
  credit_carryover_ngn: string
  earliest_credit_due_date: string | null
  past_due_credit: boolean
  last_payment_at: string | null
  effective_credit_limit_ngn: string
  over_limit: boolean
}

export interface ReceivablesResponse {
  as_of_date: string
  total_outstanding_ngn: string
  total_invoices: number
  total_debtors: number
  buckets: ReceivablesBucket[]
  debtors: ReceivablesDebtor[]
}

export const carryoverApi = {
  list: (params: CarryoverListParams = {}) =>
    apiRequestList<Carryover>({
      method: 'GET',
      path: '/v1/billing/carryovers',
      query: params as Record<string, string | number | undefined>,
    }),

  exempt: (carryoverId: string, notes?: string) =>
    apiRequest<Carryover>({
      method: 'PATCH',
      path: `/v1/billing/carryovers/${carryoverId}/exempt`,
      body: { notes },
    }),
}
