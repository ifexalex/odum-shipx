import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { financePnlApi } from '../../api/financePnl'
import { SessionContext, type SessionContextValue } from '../../auth/SessionContext'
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

describe('FinancePnlPage', () => {
  it('renders portfolio summary and container table', async () => {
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
