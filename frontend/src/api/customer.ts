/**
 * Customer-facing API bindings.
 *
 * Covers:
 *  - Public shipment tracking (no auth — /v1/shipments/:code?phone=...)
 *  - Customer self-profile (read from session; no dedicated GET /v1/customers/me endpoint exists)
 *
 * Customer billing, release-notes, claims, and refunds use the same shared
 * API modules (billing.ts, releaseNotes.ts, claims.ts, refunds.ts) — those
 * endpoints auto-scope to the authenticated customer's own records.
 *
 * Security note: never log or debug-print account_number, account_name,
 * delegate_id_number, or any PII fields in this module.
 */

import { apiRequest } from './client'

// ---------------------------------------------------------------------------
// Public tracking (no JWT required)
// ---------------------------------------------------------------------------

export interface TrackingStageEvent {
  stage: string
  occurred_at: string
  notes: string | null
}

export interface PublicTrackingResult {
  tracking_code: string
  current_stage: string
  company_name: string | null
  /** The shipping company's brand colour (#rrggbb), or null for ShipX's own (FD-28). */
  brand_color?: string | null
  stage_history: TrackingStageEvent[]
  estimated_stages: null
}

export const publicTrackingApi = {
  /**
   * Requires tracking_code + phone for ownership verification.
   * No Authorization header sent — backend accepts without JWT.
   */
  // Ground-truth fix (2026-07-12): this hit /v1/track/{code}, which has no
  // backend route (API Gateway + local_server only serve
  // GET /v1/shipments/{code}?phone=) — every public lookup 404'd.
  lookup: (trackingCode: string, phone: string) =>
    apiRequest<PublicTrackingResult>({
      method: 'GET',
      path: `/v1/shipments/${encodeURIComponent(trackingCode)}`,
      query: { phone },
    }),
}

// ---------------------------------------------------------------------------
// Stage labels: the API's TrackingStage values (services/tracking/models.py). The page expected packing / arrived /
// customs / warehouse / released, so from arrival to pickup it showed nothing (journey audit CU-07).
// tests/unit/test_tracking_stages.py keeps PUBLIC_STAGE_ORDER equal to the API's PUBLIC_TRACKING_STAGES.
// ---------------------------------------------------------------------------

/** The public stages in the order a shipment passes through them, for the tracking page's stepper (FD-28). */
export const PUBLIC_STAGE_ORDER = ['received_china', 'in_transit', 'arrived_nigeria', 'customs_clearance', 'cleared', 'ready_for_pickup', 'picked_up'] as const

export type PublicStage = (typeof PUBLIC_STAGE_ORDER)[number]

const STAGE_LABELS: Record<PublicStage, string> = {
  received_china: 'Received in China',
  in_transit: 'In transit',
  arrived_nigeria: 'Arrived in Nigeria',
  customs_clearance: 'In customs',
  cleared: 'Cleared customs',
  ready_for_pickup: 'Ready for pickup',
  picked_up: 'Picked up',
}

export function stageLabelFor(stage: string): string {
  return STAGE_LABELS[stage as PublicStage] ?? stage.replace(/_/g, ' ')
}

// ---------------------------------------------------------------------------
// Customer self-registration (no JWT — POST /v1/register)
// ---------------------------------------------------------------------------

export interface SelfRegisterInput {
  name: string
  email: string
  phone: string
  whatsapp?: string
  /** Channels the customer consents to be notified on: 'sms' | 'whatsapp' | 'email'. */
  notification_consent?: string[]
}

/**
 * The answer to a registration, which is the same whether the email was new or already had an
 * account. The endpoint is public, so any difference would let anyone test who is a customer of a
 * given company. An existing account's owner is told by email instead.
 */
export interface SelfRegisterResult {
  status: 'received'
}

export const registerApi = {
  /**
   * Registers a new customer against the tenant identified by `slug`
   * (POST /v1/register/{slug}). For a new email the backend provisions the
   * Cognito user, which emails a temporary password — the customer then signs
   * in and is prompted to set a permanent one (NEW_PASSWORD_REQUIRED
   * challenge). For an email that already has an account it creates nothing and
   * emails the owner instead; the response is `202` and identical in both cases.
   */
  selfRegister: (slug: string, body: SelfRegisterInput) =>
    apiRequest<SelfRegisterResult>({ method: 'POST', path: `/v1/register/${encodeURIComponent(slug)}`, body }),
}

// ---------------------------------------------------------------------------
// Shipping-company onboarding lead (no JWT — POST /v1/onboarding-requests)
// This is for COMPANIES (tenants), NOT customers: it creates no account and no
// tenant, just records a lead a platform admin reviews and provisions. Kept
// deliberately separate from registerApi so the two flows are never conflated.
// ---------------------------------------------------------------------------

export interface CompanyOnboardingInput {
  company_name: string
  contact_name: string
  contact_email: string
  contact_phone?: string
  origin_country?: string
  destination_country?: string
  monthly_volume?: string
  notes?: string
}

export interface CompanyOnboardingResult {
  id: string
  status: string
}

export const companyOnboardingApi = {
  /** Submit a shipping-company onboarding request (lead). No account is created. */
  requestOnboarding: (body: CompanyOnboardingInput) =>
    apiRequest<CompanyOnboardingResult>({ method: 'POST', path: '/v1/onboarding-requests', body }),
}

// ---------------------------------------------------------------------------
// Customer account-creation invites (no JWT — public claim page)
// ---------------------------------------------------------------------------

export interface InviteDetail {
  company_name: string | null
  customer_name: string | null
  expires_at: string
}

export interface AcceptInviteInput {
  email: string
  password: string
}

export interface AcceptInviteResult {
  id: string
  name: string | null
  email: string | null
  user_id: string | null
}

export const inviteApi = {
  /** GET /v1/invites/{token} — company + customer name + expiry only, no other PII. */
  get: (token: string) =>
    apiRequest<InviteDetail>({ method: 'GET', path: `/v1/invites/${encodeURIComponent(token)}` }),

  /** POST /v1/invites/{token}/accept — claims the invite, creating the customer's login. */
  accept: (token: string, body: AcceptInviteInput) =>
    apiRequest<AcceptInviteResult>({
      method: 'POST',
      path: `/v1/invites/${encodeURIComponent(token)}/accept`,
      body,
    }),
}

// Account activation — operator-provisioned staff/admins set their own password.
export interface ActivationDetail {
  email: string
  full_name: string | null
}

export const activationApi = {
  /** GET /v1/activate/{token} — the email being activated (public preview). */
  get: (token: string) =>
    apiRequest<ActivationDetail>({ method: 'GET', path: `/v1/activate/${encodeURIComponent(token)}` }),

  /** POST /v1/activate/{token} — set the chosen password for the account. */
  activate: (token: string, body: { password: string }) =>
    apiRequest<{ email: string }>({
      method: 'POST',
      path: `/v1/activate/${encodeURIComponent(token)}`,
      body,
    }),
}
