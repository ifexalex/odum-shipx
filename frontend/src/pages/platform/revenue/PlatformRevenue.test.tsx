/** Revenue (platform audit Phase 4a, C-13; Phase 4b, C-04, C-14): MRR, ARR, churn, plans, invoices, past due and trials. */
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
          payment_reference: null, notes: null, company_name: 'Acme Logistics', dunning_stage: 0, dunning_last_at: null,
          dunning_approval_id: null, days_overdue: 16,
        },
      ],
      past_due: [
        {
          id: 'i2', tenant_id: 't2', number: 'SX-2026-00002', period_start: '2026-10-01', period_end: '2026-10-31', amount_minor: 29900,
          currency: 'USD', status: 'issued', state: 'overdue', issued_at: '2026-10-25', due_at: '2026-11-08', paid_at: null,
          payment_reference: null, notes: null, company_name: 'Lagos Cargo', slug: 'lagos', tenant_status: 'active',
          dunning_stage: 4, dunning_last_at: '2026-11-30T10:50:00Z', dunning_approval_id: 'a1', days_overdue: 23,
          proposal_status: 'pending',
        },
      ],
      trialing: 1,
      trials: [
        {
          tenant_id: 't3', company_name: 'Kano Express', slug: 'kano', tenant_status: 'active', tier: 'starter', plan_name: 'Starter',
          status: 'trialing', trial_ends_at: '2026-12-06T12:00:00Z', reminders_sent: 1,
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
    // Past due (Phase 4b): the chase, linked to the approval waiting for a decision
    expect(screen.getByRole('link', { name: 'Lagos Cargo' })).toHaveAttribute('href', '/platform/tenants/t2?tab=subscription')
    expect(screen.getByRole('link', { name: 'Suspension proposed' })).toHaveAttribute('href', '/platform/approvals')
    // Trials
    expect(screen.getByRole('link', { name: 'Kano Express' })).toHaveAttribute('href', '/platform/tenants/t3?tab=subscription')
    expect(screen.getByText('1 of 2')).toBeInTheDocument()
  })
})
