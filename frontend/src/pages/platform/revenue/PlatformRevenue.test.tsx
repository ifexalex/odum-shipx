/** Revenue (platform audit Phase 4a, C-13): MRR, ARR, churn, plans and invoices. */
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { platformRevenueApi } from '../../../api/platformRevenue'
import { withQuery } from '../../../test/queryWrapper'
import { PlatformRevenue } from './PlatformRevenue'

vi.mock('../../../api/platformRevenue', () => ({ platformRevenueApi: { revenue: vi.fn() } }))

describe('PlatformRevenue', () => {
  it('shows MRR, ARR, churn and the plans tenants are on', async () => {
    vi.mocked(platformRevenueApi.revenue).mockResolvedValue({
      as_of: '2026-12-01T00:00:00Z',
      mrr_minor: { USD: 44717 },
      arr_minor: { USD: 536604 },
      active_subscriptions: 3,
      by_plan: [{ tier: 'starter', name: 'Starter', version: 1, price_minor: 9900, currency: 'USD', billing_cycle: 'monthly', subscriptions: 2, mrr_minor: 19800 }],
      churn: { days: 30, cancelled: 1, rate: 25, mrr_minor: { USD: 9900 } },
      open_invoices: [{ currency: 'NGN', invoices: 2, amount_minor: 30000000, overdue: 1, overdue_minor: 15000000 }],
      recent_invoices: [
        {
          id: 'i1', tenant_id: 't1', number: 'SX-2026-00001', period_start: '2026-11-01', period_end: '2026-11-30', amount_minor: 15000000,
          currency: 'NGN', status: 'issued', state: 'overdue', issued_at: '2026-11-01', due_at: '2026-11-15', paid_at: null,
          payment_reference: null, notes: null, company_name: 'Acme Logistics',
        },
      ],
    })
    render(withQuery(<MemoryRouter><PlatformRevenue /></MemoryRouter>))
    expect(await screen.findByText('$447.17')).toBeInTheDocument()
    expect(screen.getByText('$5,366.04')).toBeInTheDocument()
    expect(screen.getByText('25%')).toBeInTheDocument()
    expect(screen.getByText('Starter (version 1)')).toBeInTheDocument()
    expect(screen.getAllByText(/₦150,000/).length).toBeGreaterThan(0)
    expect(screen.getByRole('link', { name: 'Acme Logistics' })).toHaveAttribute('href', '/platform/tenants/t1')
  })
})
