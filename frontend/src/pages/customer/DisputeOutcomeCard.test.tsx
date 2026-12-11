import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import type { DisputeOutcome } from '../../api/billing'
import { DisputeOutcomeCard } from './DisputeOutcomeCard'

const ADJUSTED: DisputeOutcome = {
  dispute_id: 'd1',
  status: 'resolved_adjusted',
  original_cbm: '2.000000',
  corrected_cbm: '1.500000',
  total_before_ngn: '100000.00',
  total_after_ngn: '75000.00',
  decided_at: '2026-12-10T09:00:00Z',
  refund: { id: 'r1', amount_ngn: '25000.00', status: 'pending_review' },
}

function renderCard(outcome: DisputeOutcome) {
  render(
    <MemoryRouter>
      <DisputeOutcomeCard outcome={outcome} />
    </MemoryRouter>,
  )
}

describe('DisputeOutcomeCard (journey audit CU-16)', () => {
  it('a correction shows both CBMs, the totals before and after, and the refund', () => {
    renderCard(ADJUSTED)
    expect(screen.getByRole('heading', { name: 'Your CBM was corrected' })).toBeInTheDocument()
    expect(screen.getByText('2.000')).toBeInTheDocument()
    expect(screen.getByText('1.500')).toBeInTheDocument()
    expect(screen.getByText(/₦100,000 → ₦75,000/)).toBeInTheDocument()
    expect(screen.getByText('₦25,000')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'See the refund' })).toHaveAttribute('href', '/my-refunds/r1')
  })

  it('a correction decided before the totals were kept leaves them out', () => {
    renderCard({ ...ADJUSTED, total_before_ngn: null, total_after_ngn: null, refund: null })
    expect(screen.queryByText('Invoice total')).toBeNull()
    expect(screen.queryByRole('link', { name: 'See the refund' })).toBeNull()
  })

  it.each(['resolved_no_change', 'rejected'] as const)('%s says the invoiced CBM stands', (status) => {
    renderCard({ ...ADJUSTED, status, corrected_cbm: null, total_before_ngn: null, total_after_ngn: null, refund: null })
    expect(screen.getByRole('heading', { name: 'Your CBM dispute was reviewed' })).toBeInTheDocument()
    expect(screen.getByText(/stays as it/)).toBeInTheDocument()
    expect(screen.getByText('2.000')).toBeInTheDocument()
  })
})
