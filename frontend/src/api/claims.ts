/**
 * API types and bindings for the Claims service.
 *
 * Wire-format notes:
 *  - _fmt_claim response is intentionally slim: id, status, cartons_affected[],
 *    upload_urls (always null from list/get), created_at. No container_id,
 *    customer_id, or description — those are stored on the DB row but not
 *    included in the formatted response shape.
 *  - Missing/seized item responses include carton_tags[], description/reason,
 *    and their own status enums (distinct from DamageClaimStatus).
 *  - All Decimal fields (refund_amount_ngn) arrive as strings.
 */

import { apiRequest, apiRequestList } from './client'

// ---------------------------------------------------------------------------
// Enums
// ---------------------------------------------------------------------------

export type DamageClaimStatus =
  | 'filed'
  | 'under_inspection'
  | 'inspection_complete'
  | 'pending_resolution'
  | 'resolved'
  | 'closed'

export type InspectionMethod = 'delegate_visit' | 'customer_evidence'

export type ResolutionType = 'refund' | 'discount' | 'no_action' | 'compensation'

export type MissingItemStatus =
  | 'reported'
  | 'investigating'
  | 'found_and_shipping'
  | 'confirmed_lost'
  | 'resolved'

export type SeizedItemStatus =
  | 'seized'
  | 'recovery_in_progress'
  | 'recovered'
  | 'permanently_lost'

// ---------------------------------------------------------------------------
// Response shapes
// ---------------------------------------------------------------------------

/** One evidence file recorded against a claim. `download_url` is a short-lived link, or null if one could not be made. */
export interface ClaimEvidenceFile {
  id: string
  file_name: string
  file_type: string
  file_size_bytes: number | null
  uploaded_at: string
  uploaded_by_role?: string | null
  uploaded_by_name?: string | null
  download_url: string | null
}

/** What was decided. Who approved it, and at what level, are never part of this (the customer reads it too). */
export interface ClaimResolution {
  resolution_type: ResolutionType
  amount_ngn: string | null
  discount_percentage: string | null
  resolved_at: string
  /**
   * The explanation staff gave. Staff always get it. A customer gets it only when the decision went against them
   * (`no_action`): then they are told why. For a decision in their favour it is null.
   */
  reason?: string | null
}

/** The refund a resolution created. */
export interface ClaimRefund {
  id: string
  status: string
  amount_ngn: string | null
  awaiting_customer?: boolean
}

export interface Claim {
  id: string
  reference: string | null
  status: DamageClaimStatus
  container_id: string | null
  container_number: string | null
  customer_id: string | null
  customer_name: string | null
  description: string | null
  inspection_method: InspectionMethod | null
  cartons_affected: string[]
  /** Filed after the tenant's claim window; staff accepted it with a reason (journey audit CU-13, JD-5). */
  filed_late: boolean
  /** Staff's reason for accepting a late claim. Staff's `GET /v1/claims/{id}` only; never sent to the customer. */
  late_reason?: string | null
  upload_urls: null
  created_at: string
  /** On `GET /v1/claims/{id}` only (not on the list). */
  evidence?: ClaimEvidenceFile[]
  resolution?: ClaimResolution | null
  refund?: ClaimRefund | null
}

export interface MissingItem {
  id: string
  manifest_id: string
  customer_id: string
  customer_name?: string | null
  container_number?: string | null
  carton_tags: string[]
  description: string
  status: MissingItemStatus
  refund_request_id?: string | null
  created_at: string
}

export interface SeizedItem {
  id: string
  container_id: string
  container_number?: string | null
  customer_id: string | null
  customer_name?: string | null
  carton_tags: string[]
  reason: string
  status: SeizedItemStatus
  refund_request_id?: string | null
  created_at: string
}

// ---------------------------------------------------------------------------
// Request bodies
// ---------------------------------------------------------------------------

export interface FileDamageClaimInput {
  container_id: string
  description: string
  cartons_affected?: string[]
  customer_id?: string  // staff-only; omitted when customer files own claim
  /** Staff only: why a claim after the claim window is accepted. The API asks for it (`LATE_REASON_REQUIRED`). */
  late_reason?: string
}

/** `GET /v1/claims/policy`: how long after collecting their goods a customer may file a damage claim. */
export interface ClaimPolicy {
  window_days: number
  starts: 'pickup'
}

export interface StartInspectionInput {
  inspection_method: InspectionMethod
}

export interface ResolveClaimInput {
  resolution_type: ResolutionType
  amount_ngn?: string
  discount_percentage?: string
  reason?: string
  notes?: string
}

export interface LogMissingItemInput {
  manifest_id: string
  customer_id: string
  carton_tags: string[]
  description: string
}

export interface UpdateMissingItemInput {
  status: MissingItemStatus
  notes?: string
  refund_amount_ngn?: string
}

export interface LogSeizedItemInput {
  container_id: string
  customer_id: string
  carton_tags: string[]
  reason: string
}

export interface UpdateSeizedItemInput {
  recovery_status: SeizedItemStatus
  notes?: string
  refund_amount_ngn?: string
}

// ---------------------------------------------------------------------------
// Query params
// ---------------------------------------------------------------------------

export interface ClaimListParams {
  status?: DamageClaimStatus
  /** Staff-only in effect — the backend pins customers to their own record regardless. */
  customer_id?: string
  q?: string
  /** ISO date (YYYY-MM-DD) — filters on `damage_claim.created_at`, inclusive. */
  created_after?: string
  created_before?: string
  cursor?: string
  limit?: number
  /** Column to sort by — must match shared/pagination.py's ALLOWED_SORT_FIELDS. */
  sort?: string
  direction?: 'asc' | 'desc'
}

export interface ItemListParams {
  container_id?: string
  customer_id?: string
  status?: string
  cursor?: string
  limit?: number
}

// ---------------------------------------------------------------------------
// API bindings
// ---------------------------------------------------------------------------

export interface ClaimStats {
  total: number
  open: number
  under_inspection: number
  resolved_30d: number
  filed: number
  pending_resolution: number
  resolved: number
  closed: number
}

/**
 * One of the signed-in customer's own missing or seized items (`GET /v1/claims/my-items`, journey audit CU-17).
 * `status` is a `MissingItemStatus` for `kind: 'missing'` and a `SeizedItemStatus` for `kind: 'seized'`. `refund` is
 * the compensation refund, when staff opened one. Staff notes and names are never included.
 */
export interface CustomerItem {
  id: string
  kind: 'missing' | 'seized'
  container_id: string | null
  container_number: string | null
  carton_tags: string[]
  description: string | null
  status: string
  reported_at: string
  updated_at: string | null
  refund: { id: string; amount_ngn: string; status: string } | null
}

export const claimsApi = {
  list: (params: ClaimListParams = {}) =>
    apiRequestList<Claim>({
      method: 'GET',
      path: '/v1/claims',
      query: params as Record<string, string | number | undefined>,
    }),

  /** Tenant-wide aggregates for the list stats row + status chips — staff only,
   *  SQL-computed so it stays correct as claims grow past a single page. */
  stats: () => apiRequest<ClaimStats>({ method: 'GET', path: '/v1/claims/stats' }),

  get: (id: string) =>
    apiRequest<Claim>({ method: 'GET', path: `/v1/claims/${id}` }),

  /** The tenant's damage claim window, so the portal states the rule the API enforces (journey audit CU-13). */
  policy: () => apiRequest<ClaimPolicy>({ method: 'GET', path: '/v1/claims/policy' }),

  /** The signed-in customer's own missing and seized items, optionally on one container (journey audit CU-17). */
  listMine: (containerId?: string) =>
    apiRequest<CustomerItem[]>({
      method: 'GET',
      path: '/v1/claims/my-items',
      query: containerId ? { container_id: containerId } : undefined,
    }),

  file: (body: FileDamageClaimInput, idempotencyKey: string) =>
    apiRequest<Claim>({ method: 'POST', path: '/v1/claims', body, idempotencyKey }),

  startInspection: (id: string, body: StartInspectionInput) =>
    apiRequest<Claim>({ method: 'PATCH', path: `/v1/claims/${id}/inspect`, body }),

  resolve: (id: string, body: ResolveClaimInput) =>
    apiRequest<Claim>({ method: 'PATCH', path: `/v1/claims/${id}/resolve`, body }),
}

export const missingItemsApi = {
  list: (params: ItemListParams = {}) =>
    apiRequestList<MissingItem>({
      method: 'GET',
      path: '/v1/claims/missing-items',
      query: params as Record<string, string | number | undefined>,
    }),

  get: (id: string) =>
    apiRequest<MissingItem>({ method: 'GET', path: `/v1/claims/missing-items/${id}` }),

  create: (body: LogMissingItemInput, idempotencyKey: string) =>
    apiRequest<MissingItem>({ method: 'POST', path: '/v1/claims/missing-items', body, idempotencyKey }),

  update: (id: string, body: UpdateMissingItemInput) =>
    apiRequest<MissingItem>({ method: 'PATCH', path: `/v1/claims/missing-items/${id}`, body }),
}

export const seizedItemsApi = {
  list: (params: ItemListParams = {}) =>
    apiRequestList<SeizedItem>({
      method: 'GET',
      path: '/v1/claims/seized-items',
      query: params as Record<string, string | number | undefined>,
    }),

  get: (id: string) =>
    apiRequest<SeizedItem>({ method: 'GET', path: `/v1/claims/seized-items/${id}` }),

  create: (body: LogSeizedItemInput, idempotencyKey: string) =>
    apiRequest<SeizedItem>({ method: 'POST', path: '/v1/claims/seized-items', body, idempotencyKey }),

  update: (id: string, body: UpdateSeizedItemInput) =>
    apiRequest<SeizedItem>({ method: 'PATCH', path: `/v1/claims/seized-items/${id}`, body }),
}

export interface PresignedUploadResponse {
  upload_url: string
  upload_method?: string
  upload_headers?: Record<string, string>
  evidence_id: string | null
  file_key: string
}

export const presignedUploadApi = {
  getUrl: (claimId: string, filename: string, contentType: string, sizeBytes: number) =>
    apiRequest<PresignedUploadResponse>({
      method: 'POST',
      path: '/v1/uploads/presigned-url',
      body: { claim_id: claimId, filename, content_type: contentType, size_bytes: sizeBytes },
    }),

  /** After the upload: the API checks the stored size and lists the file on the claim. */
  confirm: (claimId: string, evidenceId: string) =>
    apiRequest<ClaimEvidenceFile>({ method: 'POST', path: `/v1/claims/${claimId}/evidence/${evidenceId}/confirm` }),
}
