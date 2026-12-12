import { describe, expect, it } from 'vitest'
import {
  CLAIM_STATUS_ORDER,
  canFileClaim,
  canResolveClaim,
  canStartInspection,
  canUpdateItem,
  CHINA_MISSING_ITEM_STATUSES,
  canCompensateMissingItem,
  canUpdateMissingItem,
  customerInspectionLabel,
  missingItemStatusesFor,
  customerRefundLabel,
  customerResolutionLabel,
  isTerminalClaimStatus,
} from './claimsRules'
import type { Claim } from './claims'
import { statusLabel } from '../design/status'

function makeClaim(status: Claim['status']): Claim {
  return {
    id: 'c1',
    reference: 'DC-20260601-001',
    status,
    container_id: null,
    container_number: null,
    customer_id: null,
    customer_name: null,
    description: 'stub',
    inspection_method: null,
    cartons_affected: [],
    filed_late: false,
    upload_urls: null,
    created_at: '2026-06-01T10:00:00Z',
  }
}

describe('canStartInspection', () => {
  it('allows nigeria and tenant_admin on filed claim', () => {
    expect(canStartInspection(makeClaim('filed'), 'nigeria_office_staff')).toBe(true)
    expect(canStartInspection(makeClaim('filed'), 'tenant_admin')).toBe(true)
  })
  it('blocks nigeria on under_inspection', () => expect(canStartInspection(makeClaim('under_inspection'), 'nigeria_office_staff')).toBe(false))
  it('blocks finance roles from physical inspection', () => {
    expect(canStartInspection(makeClaim('filed'), 'accounting_staff')).toBe(false)
    expect(canStartInspection(makeClaim('filed'), 'finance_manager')).toBe(false)
  })
})

describe('canResolveClaim', () => {
  it('allows finance roles and tenant_admin on inspected claims, blocks nigeria_office_staff', () => {
    expect(canResolveClaim(makeClaim('under_inspection'), 'accounting_staff')).toBe(true)
    expect(canResolveClaim(makeClaim('pending_resolution'), 'finance_manager')).toBe(true)
    expect(canResolveClaim(makeClaim('pending_resolution'), 'tenant_admin')).toBe(true)
    expect(canResolveClaim(makeClaim('under_inspection'), 'nigeria_office_staff')).toBe(false)
  })
  it('blocks on filed (not yet inspected)', () => expect(canResolveClaim(makeClaim('filed'), 'accounting_staff')).toBe(false))
  it('blocks on resolved (terminal)', () => expect(canResolveClaim(makeClaim('resolved'), 'finance_manager')).toBe(false))
})

describe('canFileClaim', () => {
  it('allows nigeria', () => expect(canFileClaim('nigeria_office_staff')).toBe(true))
  it('allows customer', () => expect(canFileClaim('customer')).toBe(true))
  it('allows tenant_admin, on behalf of a customer', () => expect(canFileClaim('tenant_admin')).toBe(true))
  it('blocks china', () => expect(canFileClaim('china_office_staff')).toBe(false))
})

describe('canUpdateItem', () => {
  it('allows nigeria', () => expect(canUpdateItem('nigeria_office_staff')).toBe(true))
  it('allows tenant_admin', () => expect(canUpdateItem('tenant_admin')).toBe(true))
  it('blocks china', () => expect(canUpdateItem('china_office_staff')).toBe(false))
})

describe('isTerminalClaimStatus', () => {
  it('flags resolved and closed as terminal', () => {
    expect(isTerminalClaimStatus('resolved')).toBe(true)
    expect(isTerminalClaimStatus('closed')).toBe(true)
    expect(isTerminalClaimStatus('filed')).toBe(false)
    expect(isTerminalClaimStatus('pending_resolution')).toBe(false)
  })
})

describe('customer-facing claim wording (UX-07)', () => {
  it('has a label for every claim status, in progress order', () => {
    expect(CLAIM_STATUS_ORDER.map((s) => statusLabel('claim', s, 'customer'))).toEqual([
      'Filed',
      'Under inspection',
      'Inspection complete',
      'Pending resolution',
      'Resolved',
      'Closed',
    ])
  })

  it('says how a claim was checked, and that it has not been yet', () => {
    expect(customerInspectionLabel('customer_evidence')).toBe('From the photos and videos you provided')
    expect(customerInspectionLabel('delegate_visit')).toBe('An agent inspected the goods in person')
    expect(customerInspectionLabel(null)).toBe('Not started yet')
  })

  it('says what was decided', () => {
    const base = { amount_ngn: null, discount_percentage: null, resolved_at: 'x' }
    expect(customerResolutionLabel({ ...base, resolution_type: 'refund' })).toBe('Refund')
    expect(customerResolutionLabel({ ...base, resolution_type: 'compensation' })).toBe('Compensation')
    expect(customerResolutionLabel({ ...base, resolution_type: 'no_action' })).toBe('Closed without a payout')
    expect(customerResolutionLabel({ ...base, resolution_type: 'discount', discount_percentage: '15.00' })).toBe('15% discount')
    expect(customerResolutionLabel({ ...base, resolution_type: 'discount' })).toBe('Discount')
  })

  it('collapses the refund pipeline into what a customer needs to know', () => {
    for (const review of ['pending_review', 'accounts_reviewed', 'pending_approval']) {
      expect(customerRefundLabel(review)).toBe('Being reviewed')
    }
    expect(customerRefundLabel('approved')).toBe('Approved: the payout is being arranged')
    expect(customerRefundLabel('processed')).toBe('Paid')
    expect(customerRefundLabel('applied_as_credit')).toBe('Applied as credit to your account')
    expect(customerRefundLabel('rejected')).toBe('Not approved')
  })

  it('does not break on a status it has not heard of', () => {
    expect(customerRefundLabel('some_future_status')).toBe('Being reviewed')
  })
})

describe('missing items by office (UX-08)', () => {
  it('lets China record an investigation but not a decision', () => {
    expect(CHINA_MISSING_ITEM_STATUSES).toEqual(['investigating', 'found_and_shipping'])
    expect(missingItemStatusesFor('china_office_staff')).toEqual(['investigating', 'found_and_shipping'])
    expect(missingItemStatusesFor('nigeria_office_staff')).toHaveLength(5)
  })

  it('lets only Finance and Tenant Admin compensate (G3)', () => {
    for (const role of ['accounting_staff', 'finance_manager', 'tenant_admin'] as const) {
      expect(canCompensateMissingItem(role)).toBe(true)
    }
    for (const role of ['nigeria_office_staff', 'china_office_staff', 'warehouse_attendant', 'customer'] as const) {
      expect(canCompensateMissingItem(role)).toBe(false)
    }
  })

  it('stops China at a decision, Nigeria/Admin at resolved, and lets Finance compensate confirmed_lost (G3)', () => {
    expect(canUpdateMissingItem('china_office_staff', 'reported')).toBe(true)
    expect(canUpdateMissingItem('china_office_staff', 'investigating')).toBe(true)
    expect(canUpdateMissingItem('china_office_staff', 'confirmed_lost')).toBe(false)
    expect(canUpdateMissingItem('china_office_staff', 'resolved')).toBe(false)
    expect(canUpdateMissingItem('nigeria_office_staff', 'confirmed_lost')).toBe(true)
    expect(canUpdateMissingItem('nigeria_office_staff', 'resolved')).toBe(false)
    expect(canUpdateMissingItem('tenant_admin', 'reported')).toBe(true)
    expect(canUpdateMissingItem('tenant_admin', 'resolved')).toBe(false)
    expect(canUpdateMissingItem('accounting_staff', 'reported')).toBe(false)
    expect(canUpdateMissingItem('accounting_staff', 'confirmed_lost')).toBe(true)
    expect(canUpdateMissingItem('finance_manager', 'confirmed_lost')).toBe(true)
  })

  it('offers nobody else an update', () => {
    for (const role of ['warehouse_attendant', 'customer', 'platform_admin'] as const) {
      expect(canUpdateMissingItem(role, 'reported')).toBe(false)
    }
  })
})
