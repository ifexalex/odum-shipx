import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { financePnlApi } from '../../api/financePnl'
import { SessionContext, type SessionContextValue } from '../../auth/SessionContext'
import { ContainerCostsTab } from './ContainerCostsTab'
import { FinancePnlPage } from './FinancePnlPage'

function wrap(ui: React.ReactElement, role: 'accounting_staff' | 'finance_manager', userId = 'u-fm') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const sessionValue = {
    status: 'authenticated',
    session: {
      userId,
      tenantId: 't-1',
      role,
      roles: [role],
      email: 'finance@acme.test',
      name: 'Finance User',
      isPlatformAdmin: false,
      isImpersonating: false,
    },
    error: null,
    login: vi.fn(),
    logout: vi.fn(),
    setActiveRole: vi.fn(),
  } as unknown as SessionContextValue
  return render(
    <QueryClientProvider client={qc}>
      <SessionContext.Provider value={sessionValue}>
        <MemoryRouter>{ui}</MemoryRouter>
      </SessionContext.Provider>
    </QueryClientProvider>,
  )
}

describe('Phase 4 Container Costs & P&L UI', () => {
  it('renders ContainerCostsTab with margin KPIs and enforces FM self-approval lock', async () => {
    vi.spyOn(financePnlApi, 'getContainerPnl').mockResolvedValue({
      container_id: 'c-1',
      container_number: 'ACME001',
      container_status: 'cleared',
      invoice_count: 5,
      total_billed_ngn: '5000000.00',
      total_collected_ngn: '4000000.00',
      total_outstanding_ngn: '1000000.00',
      refunds_deducted_ngn: '0.00',
      net_revenue_ngn: '5000000.00',
      total_costs_ngn: '2000000.00',
      approved_or_paid_costs_ngn: '1500000.00',
      draft_costs_ngn: '500000.00',
      pass_through_duty_ngn: '500000.00',
      operating_costs_ngn: '1500000.00',
      gross_margin_ngn: '3000000.00',
      gross_margin_pct: '60.00',
      cash_margin_ngn: '2500000.00',
      costs_by_category: { ocean_freight: '1500000.00', customs_duty: '500000.00' },
      costs: [
        {
          id: 'cost-1',
          tenant_id: 't-1',
          container_id: 'c-1',
          category: 'customs_duty',
          vendor_name: 'Nigeria Customs',
          description: 'Import duty',
          currency: 'NGN',
          amount_original: '500000.00',
          fx_rate_to_ngn: '1.0000',
          amount_ngn: '500000.00',
          is_pass_through_duty: true,
          wht_rate_pct: '0.00',
          status: 'draft',
          incurred_date: '2026-12-10',
          created_by: 'u-fm',
          created_at: '2026-12-10T10:00:00Z',
          updated_at: '2026-12-10T10:00:00Z',
        },
      ],
    })

    wrap(<ContainerCostsTab containerId="c-1" />, 'finance_manager', 'u-fm')

    expect(await screen.findByText('60.00% of net revenue')).toBeInTheDocument()
    expect(screen.getByText('Pass-through')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled()
  })

  it('renders FinancePnlPage portfolio summary and container table', async () => {
    vi.spyOn(financePnlApi, 'getPortfolioPnl').mockResolvedValue({
      summary: {
        container_count: 1,
        total_billed_ngn: '5000000.00',
        total_collected_ngn: '4500000.00',
        refunds_deducted_ngn: '0.00',
        net_revenue_ngn: '5000000.00',
        total_costs_ngn: '2000000.00',
        pass_through_duty_ngn: '500000.00',
        gross_margin_ngn: '3000000.00',
        gross_margin_pct: '60.00',
      },
      containers: [
        {
          container_id: 'c-1',
          container_number: 'ACME001',
          container_status: 'cleared',
          created_at: '2026-12-01T00:00:00Z',
          total_billed_ngn: '5000000.00',
          total_collected_ngn: '4500000.00',
          refunds_deducted_ngn: '0.00',
          net_revenue_ngn: '5000000.00',
          total_costs_ngn: '2000000.00',
          pass_through_duty_ngn: '500000.00',
          gross_margin_ngn: '3000000.00',
          gross_margin_pct: '60.00',
        },
      ],
    })

    wrap(<FinancePnlPage />, 'accounting_staff')

    expect(await screen.findByText('ACME001')).toBeInTheDocument()
    expect(screen.getByText('60.00% margin')).toBeInTheDocument()
  })
})
