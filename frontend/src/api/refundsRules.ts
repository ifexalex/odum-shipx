import type { UserRole } from '../auth/types'
import type { ApprovalLevel, Refund, RefundStatus } from './refunds'

// Roles that can review (accounts team step) — Finance and Tenant Admin
const _REVIEW_ROLES: UserRole[] = ['accounting_staff', 'finance_manager', 'tenant_admin']
// Roles that can approve, reject, or record payout (SoD enforced per step)
const _APPROVE_ROLES: UserRole[] = ['accounting_staff', 'finance_manager', 'tenant_admin']
// Roles with Head of Finance approval authority
const _HOF_ROLES: UserRole[] = ['finance_manager', 'tenant_admin']

export const REFUND_STATUS_ORDER: RefundStatus[] = [
  'pending_review',
  'pending_approval',
  'processed',
]

export function isTerminalRefundStatus(status: RefundStatus): boolean {
  return status === 'processed' || status === 'applied_as_credit' || status === 'rejected'
}

export function isApprovalPending(status: RefundStatus): boolean {
  return status === 'pending_review' || status === 'accounts_reviewed' || status === 'pending_approval'
}

export function canReviewRefund(refund: Refund, role: UserRole): boolean {
  return _REVIEW_ROLES.includes(role) && refund.status === 'pending_review'
}

export function canApproveRefund(refund: Refund, role: UserRole, actorUserId?: string | null): boolean {
  if (!_APPROVE_ROLES.includes(role)) return false
  if (refund.status !== 'pending_approval') return false
  // head_of_finance level requires finance_manager or tenant_admin
  if (refund.approval_level === 'head_of_finance' && !_HOF_ROLES.includes(role)) return false
  // Maker-checker SoD (G5): non-admin reviewer cannot approve their own review
  if (role !== 'tenant_admin' && actorUserId && refund.reviewed_by && refund.reviewed_by === actorUserId) return false
  return true
}

export function canProcessRefund(refund: Refund, role: UserRole, actorUserId?: string | null): boolean {
  if (!_APPROVE_ROLES.includes(role) || refund.status !== 'approved') return false
  // Maker-checker SoD (G5): non-admin approver cannot process/disburse their own approval
  if (role !== 'tenant_admin' && actorUserId && refund.approved_by && refund.approved_by === actorUserId) return false
  return true
}

export function canRejectRefund(refund: Refund, role: UserRole): boolean {
  const rejectableStatuses: RefundStatus[] = ['pending_review', 'pending_approval', 'approved']
  if (!_APPROVE_ROLES.includes(role) || !rejectableStatuses.includes(refund.status)) return false
  if (refund.approval_level === 'head_of_finance' && !_HOF_ROLES.includes(role)) return false
  return true
}

export function approvalLevelLabel(level: ApprovalLevel | null): string {
  if (level === 'head_of_finance') return 'Head of finance approval required'
  if (level === 'manager') return 'Manager approval required'
  return 'Pending approval'
}

/** What a refund is worth to the customer: the approved amount once staff set one, the opened amount before. */
export function refundAmount(refund: Refund): string {
  return refund.amount_approved_ngn ?? refund.amount_requested_ngn
}

export function refundTypeLabel(type: Refund['refund_type']): string {
  switch (type) {
    case 'overpayment': return 'Overpayment refund'
    case 'cbm_correction': return 'CBM correction'
    case 'damage_or_loss': return 'Damage / loss'
    case 'missing_item': return 'Missing item compensation'
    case 'seized_item': return 'Seized item compensation'
    // No default meant a missing/unmapped value returned undefined, which
    // React renders as nothing — RefundDetail.tsx's page <h1> silently went
    // blank for every claim-triggered refund, since
    // create_refund_request_for_claim never set refund_type at all (fixed
    // in services/claims/repository.py). A blank heading is a worse failure
    // mode than a generic label — it looks like the page didn't load.
    default: return 'Refund request'
  }
}

export function customerChoiceLabel(choice: Refund['customer_choice']): string {
  if (choice === 'immediate_refund') return 'Immediate bank refund'
  if (choice === 'credit_next_shipment') return 'Credit on next shipment'
  return '—'
}

/**
 * Why the bank details for a refund to a bank account cannot be sent yet, or null when they can. Mirrors
 * `CreateRefundRequest` (services/refunds/models.py): all three required, the account number 10 digits (NUBAN).
 */
export function bankDetailsProblem(details: { bankName: string; accountNumber: string; accountName: string }): string | null {
  if (details.bankName.trim().length < 2) return 'Enter the name of your bank.'
  if (!/^\d{10}$/.test(details.accountNumber.trim())) return 'Enter your 10-digit account number.'
  if (details.accountName.trim().length < 2) return 'Enter the name on the account.'
  return null
}

