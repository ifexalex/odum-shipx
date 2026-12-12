import type { UserRole } from '../auth/types'
import type { Billing, CBMDispute, UnbilledCustomer } from './billing'

const _PAYMENT_RECORD_ROLES: UserRole[] = ['accounting_staff', 'finance_manager', 'tenant_admin']
const _CANCEL_ROLES: UserRole[] = ['finance_manager', 'tenant_admin']
const _CARRYOVER_APPLY_ROLES: UserRole[] = ['accounting_staff', 'finance_manager', 'tenant_admin']
const _ACKNOWLEDGE_ROLES: UserRole[] = ['nigeria_office_staff', 'accounting_staff', 'finance_manager', 'tenant_admin']
const _DISPUTE_RESOLVE_ROLES: UserRole[] = ['nigeria_office_staff', 'china_office_staff', 'accounting_staff', 'finance_manager', 'tenant_admin']
const _DISPUTE_REPRICE_ROLES: UserRole[] = ['accounting_staff', 'finance_manager', 'tenant_admin']
const _GENERATE_INVOICE_ROLES: UserRole[] = ['accounting_staff', 'finance_manager', 'tenant_admin']

/** Who may run invoice generation (`POST /v1/billing`) and read the unbilled queue. */
export function canGenerateInvoices(role: UserRole): boolean {
  return _GENERATE_INVOICE_ROLES.includes(role)
}

/** Invoice statuses that still owe money, so staff can record a payment against them. */
const _OWING_STATUSES: ReadonlySet<Billing['payment_status']> = new Set(['unpaid', 'partially_paid', 'released_with_outstanding'])

/**
 * Whether staff can record a payment on this invoice: any payment made outside ShipX, such as a transfer straight into
 * the tenant's own bank account or cash. Always allowed while money is owed, whatever the plan or the tenant's DVA set-up
 * (owner's decision 2026-12-06), so a customer paying the old way is never blocked. The backend
 * (`POST /v1/payments/{id}/confirm`) refuses cancelled and waived invoices, and one whose debt a carryover moved.
 */
export function canRecordPayment(billing: Billing, role: UserRole): boolean {
  return _PAYMENT_RECORD_ROLES.includes(role) && _OWING_STATUSES.has(billing.payment_status) && !isCarriedOver(billing)
}

/** Whether a carryover moved this invoice's debt onto another invoice, so nothing can be paid on it here (CU-08). */
export function isCarriedOver(billing: Billing): boolean {
  return billing.carried_over_to != null
}

/**
 * Each container's live invoice, from a newest-first list: the newest one that is not cancelled, else the newest
 * cancelled one. A container can carry a cancelled invoice and its reissue; taking the last one seen used to show
 * the oldest, often the cancelled one, with its old balance as owed (CU-03).
 */
export function liveInvoiceByContainer(billing: readonly Billing[]): Map<string, Billing> {
  const map = new Map<string, Billing>()
  for (const b of billing) {
    const seen = map.get(b.container_id)
    if (!seen || (seen.payment_status === 'cancelled' && b.payment_status !== 'cancelled')) map.set(b.container_id, b)
  }
  return map
}

export function canCancelBilling(billing: Billing, role: UserRole): boolean {
  return (
    _CANCEL_ROLES.includes(role) &&
    (billing.payment_status === 'unpaid' || billing.payment_status === 'partially_paid')
  )
}

export function canApplyCarryover(billing: Billing, role: UserRole): boolean {
  return (
    _CARRYOVER_APPLY_ROLES.includes(role) &&
    billing.payment_status !== 'cancelled' &&
    billing.payment_status !== 'waived'
  )
}

export function canAcknowledgeDispute(dispute: CBMDispute, role: UserRole): boolean {
  return _ACKNOWLEDGE_ROLES.includes(role) && dispute.status === 'submitted'
}

export function canResolveDispute(dispute: CBMDispute, role: UserRole): boolean {
  const resolvableStatuses = ['acknowledged', 'investigating', 'escalated_china']
  return _DISPUTE_RESOLVE_ROLES.includes(role) && resolvableStatuses.includes(dispute.status)
}

/** Whether this role may reprice an invoice via `resolved_adjusted` on a CBM dispute (G6). */
export function canRepriceDispute(role: UserRole): boolean {
  return _DISPUTE_REPRICE_ROLES.includes(role)
}

export function canRejectDispute(dispute: CBMDispute, role: UserRole): boolean {
  const rejectableStatuses = ['submitted', 'acknowledged', 'investigating', 'escalated_china']
  return _DISPUTE_RESOLVE_ROLES.includes(role) && rejectableStatuses.includes(dispute.status)
}

export function isTerminalDisputeStatus(status: CBMDispute['status']): boolean {
  return status === 'resolved_adjusted' || status === 'resolved_no_change' || status === 'closed'
}

export interface UnbilledContainer {
  containerId: string
  containerNumber: string
  customers: Array<{ id: string; name: string; cbm: number }>
  totalCbm: number
}

/** Group the unbilled-customer rows under their container, in the order the API returned them. */
export function groupUnbilledByContainer(rows: UnbilledCustomer[]): UnbilledContainer[] {
  const groups = new Map<string, UnbilledContainer>()
  for (const row of rows) {
    const group = groups.get(row.container_id) ?? {
      containerId: row.container_id,
      containerNumber: row.container_number,
      customers: [],
      totalCbm: 0,
    }
    const cbm = Number(row.total_cbm) || 0
    group.customers.push({ id: row.customer_id, name: row.customer_name ?? 'Customer', cbm })
    group.totalCbm += cbm
    groups.set(row.container_id, group)
  }
  return [...groups.values()]
}
