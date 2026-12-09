/**
 * The customer's refund cards (journey audit CU-09) and the banner that sends them to one waiting for their answer
 * (JD-3).
 */
import { render, screen } from '@testing-library/react'
import type { JSX } from 'react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import type { Refund } from '../../api/refunds'
import { RefundList, RefundWaitingBanner } from './RefundList'

function refund(overrides: Partial<Refund> = {}): Refund {
  return {
    id: 'r1', status: 'processed', refund_type: 'overpayment', amount_requested_ngn: '5000.00',
    amount_approved_ngn: '4000.00', customer_choice: 'immediate_refund', customer_choice_at: '2026-12-02T10:00:00Z',
    awaiting_customer: false, customer_id: 'c1', billing_id: 'b1', damage_claim_id: null, invoice_number: 'INV-7',
    reason: null, rejection_reason: null, approval_level: null, debt_check_passed: null, debt_check_notes: null,
    created_at: '2026-12-01T10:00:00Z',
    ...overrides,
  }
}

const inRouter = (ui: JSX.Element) => render(<MemoryRouter>{ui}</MemoryRouter>)

describe('RefundList', () => {
  it('renders nothing when the customer has no refunds', () => {
    const { container } = inRouter(<RefundList refunds={[]} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('shows the approved amount, what the refund is for, and its status', () => {
    inRouter(<RefundList refunds={[refund()]} />)
    const card = screen.getByRole('link', { name: /of ₦4,000/ })
    expect(card).toHaveAttribute('href', '/my-refunds/r1')
    expect(screen.getByText('· Invoice INV-7')).toBeInTheDocument()
  })

  it('names the claim for a compensation, and leaves the source out where the page already says it', () => {
    const compensation = refund({ id: 'r2', billing_id: null, damage_claim_id: 'dc1', claim_reference: 'CLM-9', refund_type: 'damage_or_loss' })
    const { unmount } = inRouter(<RefundList refunds={[compensation]} />)
    expect(screen.getByText('· Claim CLM-9')).toBeInTheDocument()
    unmount()
    inRouter(<RefundList refunds={[refund()]} hideSource />)
    expect(screen.queryByText(/Invoice INV-7/)).toBeNull()
  })

  it('shows missing and seized item references instead of omitting source', () => {
    const missing = refund({
      id: 'r3',
      billing_id: null,
      invoice_number: null,
      refund_type: 'missing_item',
      missing_item_id: 'mi1',
      missing_item_reference: 'CTN-009',
    })
    const seized = refund({
      id: 'r4',
      billing_id: null,
      invoice_number: null,
      refund_type: 'seized_item',
      seized_item_id: 'si1',
      seized_item_reference: 'CTN-010',
    })
    inRouter(<RefundList refunds={[missing, seized]} />)
    expect(screen.getByText('· Missing item CTN-009')).toBeInTheDocument()
    expect(screen.getByText('· Seized item CTN-010')).toBeInTheDocument()
  })

  it('puts the refunds waiting for an answer first', () => {
    inRouter(<RefundList refunds={[refund(), refund({ id: 'r9', status: 'pending_review', awaiting_customer: true })]} />)
    expect(screen.getAllByRole('link').map((a) => a.getAttribute('href'))).toEqual(['/my-refunds/r9', '/my-refunds/r1'])
    expect(screen.getByText('1 waiting for your answer')).toBeInTheDocument()
    expect(screen.getByText('Answer needed')).toBeInTheDocument()
  })
})

describe('RefundWaitingBanner', () => {
  it('renders nothing when no refund waits', () => {
    const { container } = inRouter(<RefundWaitingBanner refunds={[refund()]} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('links to the refund waiting for the answer', () => {
    inRouter(<RefundWaitingBanner refunds={[refund(), refund({ id: 'r9', awaiting_customer: true, amount_approved_ngn: null })]} />)
    expect(screen.getByRole('link', { name: 'Choose how to get it back' })).toHaveAttribute('href', '/my-refunds/r9')
    expect(screen.getByText('₦5,000')).toBeInTheDocument()
  })
})
