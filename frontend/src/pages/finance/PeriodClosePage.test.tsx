import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { financeCloseApi } from '../../api/financeClose'
import { SessionContext, type SessionContextValue } from '../../auth/SessionContext'
import type { UserRole } from '../../auth/types'
import { PeriodClosePage } from './PeriodClosePage'

function renderWithRole(role: UserRole) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const sessionValue = {
    status: 'authenticated',
    session: {
      userId: 'user-1',
      tenantId: 'tenant-1',
      role,
      roles: [role],
      email: 'staff@acme.test',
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
        <MemoryRouter>
          <PeriodClosePage />
        </MemoryRouter>
      </SessionContext.Provider>
    </QueryClientProvider>,
  )
}

describe('PeriodClosePage (Phase 5)', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    vi.spyOn(financeCloseApi, 'listPeriods').mockResolvedValue({
      current_period: '2026-12',
      items: [
        {
          id: 'p-1',
          period: '2026-11',
          period_year: 2026,
          period_month: 11,
          status: 'closed',
          closed_by: 'u-fm',
          closed_by_name: 'Kemi FM',
          closed_at: '2026-12-01T10:00:00Z',
          close_notes: 'Reconciled',
          reopened_by: null,
          reopened_by_name: null,
          reopened_at: null,
          reopen_reason: null,
        },
      ],
    })
    vi.spyOn(financeCloseApi, 'getTaxSummary').mockResolvedValue({
      period: '2026-12',
      period_start: '2026-12-01',
      period_end: '2026-12-31',
      period_status: 'open',
      invoice_count: 14,
      gross_service_revenue_ngn: '3000000.00',
      credit_notes_ngn: '100000.00',
      debit_notes_ngn: '0.00',
      pass_through_customs_duty_ngn: '500000.00',
      taxable_revenue_base_ngn: '2400000.00',
      vat_rate_pct: '7.50',
      output_vat_ngn: '180000.00',
      operating_costs_ngn: '200000.00',
      vendor_costs_total_ngn: '700000.00',
      wht_payable_ngn: '10000.00',
      wht_by_category: { clearing_agent: '10000.00' },
    })
    vi.spyOn(financeCloseApi, 'listNotes').mockResolvedValue({ items: [] })
  })

  it('shows Nigeria VAT/WHT summary and hides Close/Reopen for accounting_staff', async () => {
    renderWithRole('accounting_staff')
    await waitFor(() => expect(screen.getByText(/Output VAT \(7\.5%\)/i)).toBeInTheDocument())
    expect(screen.queryByRole('button', { name: /Close 20/i })).not.toBeInTheDocument()
    expect(screen.queryByText(/Reopen \(Admin\)/i)).not.toBeInTheDocument()
  })

  it('allows finance_manager to close a period but hides Reopen (Admin)', async () => {
    renderWithRole('finance_manager')
    await waitFor(() => expect(screen.getByRole('button', { name: /Close 20/i })).toBeInTheDocument())
    expect(screen.queryByText(/Reopen \(Admin\)/i)).not.toBeInTheDocument()
  })

  it('allows tenant_admin to reopen a closed period and trigger 1-click ERP export', async () => {
    const exportSpy = vi.spyOn(financeCloseApi, 'exportErpPack').mockResolvedValue(undefined)
    const user = userEvent.setup()
    renderWithRole('tenant_admin')
    await waitFor(() => expect(screen.getByText(/Reopen \(Admin\)/i)).toBeInTheDocument())
    await user.click(screen.getByRole('button', { name: /Download .* pack/i }))
    await waitFor(() => expect(exportSpy).toHaveBeenCalled())
  })
})
