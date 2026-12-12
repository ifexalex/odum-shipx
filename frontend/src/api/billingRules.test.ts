import { describe, expect, it } from 'vitest'
import {
  canAcknowledgeDispute,
  canApplyCarryover,
  canCancelBilling,
  canGenerateInvoices,
  canRecordPayment,
  canRejectDispute,
  canRepriceDispute,
  canResolveDispute,
  groupUnbilledByContainer,
  isTerminalDisputeStatus,
  liveInvoiceByContainer,
} from './billingRules'
import type { Billing, CBMDispute, UnbilledCustomer } from './billing'

function makeBilling(overrides: Partial<Billing> = {}): Billing {
  return {
    id: 'b1',
    container_id: 'c1',
    container_number: 'ACME-001',
    total_cbm: '2.5',
    cbm_rate_usd: '45',
    dollar_rate: '1550',
    subtotal_usd: '112.50',
    subtotal_ngn: '174375',
    misc_fees: [],
    misc_fees_ngn: 0,
    adjustments_ngn: '0',
    carryover_ngn: 0,
    storage_fees_ngn: 0,
    total_due_ngn: '174375',
    total_paid_ngn: '0',
    outstanding_ngn: '174375',
    amount_due_ngn: '174375',
    payment_status: 'unpaid',
    released_with_outstanding: false,
    billed_at: null,
    payments: [],
    carryovers: [],
    _active_disputes: [],
    ...overrides,
  }
}

function makeDispute(overrides: Partial<CBMDispute> = {}): CBMDispute {
  return {
    id: 'd1',
    billing_id: 'b1',
    original_cbm: '2.5',
    corrected_cbm: null,
    status: 'submitted',
    submitted_at: '2026-06-01T10:00:00Z',
    ...overrides,
  }
}

describe('canRecordPayment', () => {
  it('allows accounting_staff and finance_manager on unpaid billing', () => {
    expect(canRecordPayment(makeBilling({ payment_status: 'unpaid' }), 'accounting_staff')).toBe(true)
    expect(canRecordPayment(makeBilling({ payment_status: 'unpaid' }), 'finance_manager')).toBe(true)
  })
  it('blocks nigeria_office_staff after clean finance cutover', () => {
    expect(canRecordPayment(makeBilling({ payment_status: 'unpaid' }), 'nigeria_office_staff')).toBe(false)
  })
  it('allows tenant_admin on partially_paid billing', () => {
    expect(canRecordPayment(makeBilling({ payment_status: 'partially_paid' }), 'tenant_admin')).toBe(true)
  })
  it('allows recording what is still owed after release (a direct transfer to the tenant, 2026-12-06)', () => {
    expect(canRecordPayment(makeBilling({ payment_status: 'released_with_outstanding' }), 'accounting_staff')).toBe(true)
  })
  it('blocks recording on an invoice whose debt a carryover moved: the backend refuses it (CU-08)', () => {
    const moved = makeBilling({
      payment_status: 'released_with_outstanding',
      carried_over_to: { billing_id: 'b2', invoice_number: 'INV-2' },
    })
    expect(canRecordPayment(moved, 'accounting_staff')).toBe(false)
  })
  it('blocks finance on paid billing', () => {
    expect(canRecordPayment(makeBilling({ payment_status: 'paid' }), 'accounting_staff')).toBe(false)
  })
  it('blocks china_office_staff always', () => {
    expect(canRecordPayment(makeBilling({ payment_status: 'unpaid' }), 'china_office_staff')).toBe(false)
  })
})

describe('canCancelBilling', () => {
  it('allows finance_manager and tenant_admin on unpaid', () => {
    expect(canCancelBilling(makeBilling({ payment_status: 'unpaid' }), 'finance_manager')).toBe(true)
    expect(canCancelBilling(makeBilling({ payment_status: 'unpaid' }), 'tenant_admin')).toBe(true)
  })
  it('blocks accounting_staff and nigeria_office_staff on unpaid', () => {
    expect(canCancelBilling(makeBilling({ payment_status: 'unpaid' }), 'accounting_staff')).toBe(false)
    expect(canCancelBilling(makeBilling({ payment_status: 'unpaid' }), 'nigeria_office_staff')).toBe(false)
  })
  it('blocks on paid', () => expect(canCancelBilling(makeBilling({ payment_status: 'paid' }), 'finance_manager')).toBe(false))
  it('blocks on waived', () => expect(canCancelBilling(makeBilling({ payment_status: 'waived' }), 'tenant_admin')).toBe(false))
})

describe('canApplyCarryover', () => {
  it('allows finance and admin on unpaid', () => {
    expect(canApplyCarryover(makeBilling({ payment_status: 'unpaid' }), 'accounting_staff')).toBe(true)
    expect(canApplyCarryover(makeBilling({ payment_status: 'unpaid' }), 'finance_manager')).toBe(true)
    expect(canApplyCarryover(makeBilling({ payment_status: 'unpaid' }), 'nigeria_office_staff')).toBe(false)
  })
  it('blocks on cancelled', () => expect(canApplyCarryover(makeBilling({ payment_status: 'cancelled' }), 'accounting_staff')).toBe(false))
  it('blocks on waived', () => expect(canApplyCarryover(makeBilling({ payment_status: 'waived' }), 'tenant_admin')).toBe(false))
})

describe('canAcknowledgeDispute', () => {
  it('allows nigeria on submitted dispute', () => expect(canAcknowledgeDispute(makeDispute({ status: 'submitted' }), 'nigeria_office_staff')).toBe(true))
  it('blocks nigeria on acknowledged dispute', () => expect(canAcknowledgeDispute(makeDispute({ status: 'acknowledged' }), 'nigeria_office_staff')).toBe(false))
  it('allows tenant_admin on submitted dispute', () => expect(canAcknowledgeDispute(makeDispute({ status: 'submitted' }), 'tenant_admin')).toBe(true))
  it('blocks china_office_staff on submitted dispute', () => expect(canAcknowledgeDispute(makeDispute({ status: 'submitted' }), 'china_office_staff')).toBe(false))
})

describe('canResolveDispute', () => {
  it('blocks nigeria on submitted until acknowledged', () => expect(canResolveDispute(makeDispute({ status: 'submitted' }), 'nigeria_office_staff')).toBe(false))
  it('allows nigeria on acknowledged', () => expect(canResolveDispute(makeDispute({ status: 'acknowledged' }), 'nigeria_office_staff')).toBe(true))
  it('allows china on escalated_china', () => expect(canResolveDispute(makeDispute({ status: 'escalated_china' }), 'china_office_staff')).toBe(true))
  it('allows tenant_admin on investigating', () => expect(canResolveDispute(makeDispute({ status: 'investigating' }), 'tenant_admin')).toBe(true))
  it('blocks on resolved_no_change (terminal)', () => expect(canResolveDispute(makeDispute({ status: 'resolved_no_change' }), 'nigeria_office_staff')).toBe(false))
})

describe('canRejectDispute', () => {
  it('matches canResolve for eligible roles/statuses', () => {
    expect(canRejectDispute(makeDispute({ status: 'submitted' }), 'nigeria_office_staff')).toBe(true)
    expect(canRejectDispute(makeDispute({ status: 'closed' }), 'nigeria_office_staff')).toBe(false)
  })
})

describe('isTerminalDisputeStatus', () => {
  it('flags terminal statuses', () => {
    expect(isTerminalDisputeStatus('resolved_adjusted')).toBe(true)
    expect(isTerminalDisputeStatus('resolved_no_change')).toBe(true)
    expect(isTerminalDisputeStatus('closed')).toBe(true)
    expect(isTerminalDisputeStatus('submitted')).toBe(false)
    expect(isTerminalDisputeStatus('investigating')).toBe(false)
  })
})

describe('canRepriceDispute (G6)', () => {
  it.each(['accounting_staff', 'finance_manager', 'tenant_admin'] as const)('allows %s', (role) => {
    expect(canRepriceDispute(role)).toBe(true)
  })
  it.each(['nigeria_office_staff', 'china_office_staff', 'warehouse_attendant', 'customer'] as const)('refuses %s', (role) => {
    expect(canRepriceDispute(role)).toBe(false)
  })
})

describe('canGenerateInvoices', () => {
  it.each(['accounting_staff', 'finance_manager', 'tenant_admin'] as const)('allows %s', (role) => {
    expect(canGenerateInvoices(role)).toBe(true)
  })

  it.each(['nigeria_office_staff', 'china_office_staff', 'warehouse_attendant', 'customer'] as const)('refuses %s', (role) => {
    expect(canGenerateInvoices(role)).toBe(false)
  })
})

describe('groupUnbilledByContainer', () => {
  function row(overrides: Partial<UnbilledCustomer>): UnbilledCustomer {
    return {
      container_id: 'k1',
      container_number: 'ACME001',
      container_status: 'cleared',
      customer_id: 'c1',
      customer_name: 'Alice',
      total_cbm: '2.000',
      ...overrides,
    }
  }

  it('returns nothing for no rows', () => {
    expect(groupUnbilledByContainer([])).toEqual([])
  })

  it('groups customers under their container and totals the CBM', () => {
    const groups = groupUnbilledByContainer([
      row({}),
      row({ container_id: 'k2', container_number: 'ACME002', customer_id: 'c3', customer_name: 'Chi', total_cbm: 4 }),
      row({ customer_id: 'c2', customer_name: 'Bob', total_cbm: '1.500' }),
    ])

    expect(groups).toEqual([
      {
        containerId: 'k1',
        containerNumber: 'ACME001',
        customers: [
          { id: 'c1', name: 'Alice', cbm: 2 },
          { id: 'c2', name: 'Bob', cbm: 1.5 },
        ],
        totalCbm: 3.5,
      },
      { containerId: 'k2', containerNumber: 'ACME002', customers: [{ id: 'c3', name: 'Chi', cbm: 4 }], totalCbm: 4 },
    ])
  })

  it('names a customer with no name, and counts unparseable CBM as zero', () => {
    const groups = groupUnbilledByContainer([row({ customer_name: null, total_cbm: 'n/a' })])

    expect(groups).toEqual([
      { containerId: 'k1', containerNumber: 'ACME001', customers: [{ id: 'c1', name: 'Customer', cbm: 0 }], totalCbm: 0 },
    ])
  })
})

describe('liveInvoiceByContainer (CU-03)', () => {
  it("takes each container's newest invoice that is not cancelled, from a newest-first list", () => {
    const reissue = makeBilling({ id: 'new', container_id: 'k1', payment_status: 'unpaid' })
    const cancelled = makeBilling({ id: 'old', container_id: 'k1', payment_status: 'cancelled' })
    const other = makeBilling({ id: 'k2-only', container_id: 'k2', payment_status: 'paid' })
    const map = liveInvoiceByContainer([reissue, cancelled, other])
    expect(map.get('k1')?.id).toBe('new')
    expect(map.get('k2')?.id).toBe('k2-only')
  })

  it('prefers a live invoice even when a cancelled one is newer', () => {
    const cancelled = makeBilling({ id: 'cancelled', container_id: 'k1', payment_status: 'cancelled' })
    const live = makeBilling({ id: 'live', container_id: 'k1', payment_status: 'partially_paid' })
    expect(liveInvoiceByContainer([cancelled, live]).get('k1')?.id).toBe('live')
  })

  it('falls back to the newest cancelled invoice when the container has nothing else', () => {
    const newer = makeBilling({ id: 'newer', container_id: 'k1', payment_status: 'cancelled' })
    const older = makeBilling({ id: 'older', container_id: 'k1', payment_status: 'cancelled' })
    expect(liveInvoiceByContainer([newer, older]).get('k1')?.id).toBe('newer')
  })
})
