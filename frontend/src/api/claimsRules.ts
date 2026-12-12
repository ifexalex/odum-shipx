import type { UserRole } from '../auth/types'
import type { Claim, MissingItemStatus, SeizedItemStatus } from './claims'

const _INSPECT_ROLES: UserRole[] = ['nigeria_office_staff', 'tenant_admin']
const _RESOLVE_ROLES: UserRole[] = ['accounting_staff', 'finance_manager', 'tenant_admin']
const _FILE_CLAIM_ROLES: UserRole[] = ['nigeria_office_staff', 'tenant_admin', 'customer']
const _ITEM_WRITE_ROLES: UserRole[] = ['nigeria_office_staff', 'tenant_admin']
const _FINANCE_ROLES: UserRole[] = ['accounting_staff', 'finance_manager']
const _COMPENSATE_ROLES: UserRole[] = ['accounting_staff', 'finance_manager', 'tenant_admin']

export function canStartInspection(claim: Claim, role: UserRole): boolean {
  return _INSPECT_ROLES.includes(role) && claim.status === 'filed'
}

export function canResolveClaim(claim: Claim, role: UserRole): boolean {
  const resolvable: Claim['status'][] = ['under_inspection', 'inspection_complete', 'pending_resolution']
  return _RESOLVE_ROLES.includes(role) && resolvable.includes(claim.status)
}

/**
 * Container statuses on which a damage claim may be filed: the cargo has reached Nigeria. Mirrors the complement of
 * `services/claims/service.py::_PRE_ARRIVAL_STATUSES` (loading, sealed, in_transit, cancelled).
 */
export const CLAIMABLE_CONTAINER_STATUSES: readonly string[] = ['arrived', 'customs_clearance', 'cleared', 'at_warehouse', 'fully_released']

export function canFileClaim(role: UserRole): boolean {
  return _FILE_CLAIM_ROLES.includes(role)
}

export function canUpdateItem(role: UserRole): boolean {
  return _ITEM_WRITE_ROLES.includes(role)
}

// ---------------------------------------------------------------------------
// Missing & seized items: what each office may do (audit UX-08, G3 SoD).
// Mirrors services/claims/service.py; the server is the authority.
// ---------------------------------------------------------------------------

/** Statuses the China office may record: that it is being looked into, or that it has been found. */
export const CHINA_MISSING_ITEM_STATUSES: MissingItemStatus[] = ['investigating', 'found_and_shipping']

const _MISSING_ITEM_DECIDED: MissingItemStatus[] = ['confirmed_lost', 'resolved']

/**
 * May this role update this missing item?
 * - Nigeria & Admin: until it is resolved (operational investigation & loss confirmation; Admin may also compensate).
 * - China: until it has been decided (supply/loading check).
 * - Finance: on confirmed_lost items to issue financial compensation (G3).
 */
export function canUpdateMissingItem(role: UserRole, status: MissingItemStatus): boolean {
  if (role === 'nigeria_office_staff' || role === 'tenant_admin') return status !== 'resolved'
  if (role === 'china_office_staff') return !_MISSING_ITEM_DECIDED.includes(status)
  if (_FINANCE_ROLES.includes(role)) return status === 'confirmed_lost'
  return false
}

/** The statuses this role may set on a missing item. */
export function missingItemStatusesFor(role: UserRole): MissingItemStatus[] {
  if (role === 'china_office_staff') return CHINA_MISSING_ITEM_STATUSES
  if (_FINANCE_ROLES.includes(role)) return ['confirmed_lost']
  return ['reported', 'investigating', 'found_and_shipping', 'confirmed_lost', 'resolved']
}

/** Only Finance or Tenant Admin may issue financial compensation for a confirmed-lost item (G3). */
export function canCompensateMissingItem(role: UserRole): boolean {
  return _COMPENSATE_ROLES.includes(role)
}

/** May this role update a seized item (ops/admin for recovery tracking; Finance for compensation on permanently_lost). */
export function canUpdateSeizedItem(role: UserRole, status: SeizedItemStatus): boolean {
  if (role === 'tenant_admin') return status !== 'recovered'
  if (role === 'nigeria_office_staff') return status !== 'recovered' && status !== 'permanently_lost'
  if (_FINANCE_ROLES.includes(role)) return status === 'permanently_lost'
  return false
}

/** Statuses this role may pick when updating a seized item. */
export function seizedItemStatusesFor(role: UserRole): SeizedItemStatus[] {
  if (_FINANCE_ROLES.includes(role)) return ['permanently_lost']
  return ['seized', 'recovery_in_progress', 'recovered', 'permanently_lost']
}

/** Only Finance or Tenant Admin may issue financial compensation for a permanently lost seized item (G3). */
export function canCompensateSeizedItem(role: UserRole): boolean {
  return _COMPENSATE_ROLES.includes(role)
}

export function isTerminalClaimStatus(status: Claim['status']): boolean {
  return status === 'resolved' || status === 'closed'
}

export const CLAIM_STATUS_ORDER: Claim['status'][] = [
  'filed',
  'under_inspection',
  'inspection_complete',
  'pending_resolution',
  'resolved',
  'closed',
]

// ---------------------------------------------------------------------------
// Customer-facing wording (the customer portal's claim pages)
// ---------------------------------------------------------------------------

/** How the claim was checked, in words for the customer. */
export function customerInspectionLabel(method: Claim['inspection_method']): string {
  switch (method) {
    case 'customer_evidence':
      return 'From the photos and videos you provided'
    case 'delegate_visit':
      return 'An agent inspected the goods in person'
    default:
      return 'Not started yet'
  }
}

/** What was decided, in words for the customer. */
export function customerResolutionLabel(resolution: NonNullable<Claim['resolution']>): string {
  switch (resolution.resolution_type) {
    case 'refund':
      return 'Refund'
    case 'compensation':
      return 'Compensation'
    case 'discount':
      return resolution.discount_percentage ? `${Number(resolution.discount_percentage)}% discount` : 'Discount'
    case 'no_action':
      return 'Closed without a payout'
  }
}

/** Where a claim's refund stands, in words for the customer. `refund_request.status` has more values than one person needs. */
export function customerRefundLabel(status: string): string {
  switch (status) {
    case 'pending_review':
    case 'accounts_reviewed':
    case 'pending_approval':
      return 'Being reviewed'
    case 'approved':
      return 'Approved: the payout is being arranged'
    case 'processed':
      return 'Paid'
    case 'applied_as_credit':
      return 'Applied as credit to your account'
    case 'rejected':
      return 'Not approved'
    default:
      return 'Being reviewed'
  }
}

