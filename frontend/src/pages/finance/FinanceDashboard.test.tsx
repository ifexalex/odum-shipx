import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { billingApi } from '../../api/billing'
import { reconciliationApi } from '../../api/reconciliation'
import { SessionContext } from '../../auth/SessionContext'
import type { SessionContextValue } from '../../auth/SessionContext'
import { FinanceDashboard } from './FinanceDashboard'

function renderWithRole(role: 'accounting_staff' | 'finance_manager') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const sessionValue = {
    status: 'authenticated',
    session: {
      userId: 'u-fin-1',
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
        <MemoryRouter>
          <FinanceDashboard />
        </MemoryRouter>
      </SessionContext.Provider>
    </QueryClientProvider>,
  )
}

describe('FinanceDashboard', () => {
  it('shows reconciled health when queues are empty and hides Approvals link for accounting_staff', async () => {
    vi.spyOn(billingApi, 'stats').mockResolvedValue({
      paid_this_month_ngn: '400000.00',
      outstanding_ngn: '100000.00',
      overdue: 1,
      total: 5,
      unpaid: 1,
      partially_paid: 0,
      paid: 4,
      overpaid: 0,
      waived: 0,
      released_with_outstanding: 0,
    })
    vi.spyOn(billingApi, 'recentPayments').mockResolvedValue([])
    vi.spyOn(billingApi, 'unbilled').mockResolvedValue([])
    vi.spyOn(reconciliationApi, 'listClaims').mockResolvedValue({
      data: [],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } },
    })
    vi.spyOn(reconciliationApi, 'listUnappliedReceipts').mockResolvedValue({
      data: [],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } },
    })
    vi.spyOn(reconciliationApi, 'listPaymentReversals').mockResolvedValue({
      data: [],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } },
    })

    renderWithRole('accounting_staff')

    expect(await screen.findByText('Reconciled')).toBeInTheDocument()
    expect(screen.getByText('Finance workbench')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Approvals' })).not.toBeInTheDocument()
  })

  it('shows action-needed health badge and Approvals shortcut for finance_manager', async () => {
    vi.spyOn(billingApi, 'stats').mockResolvedValue({
      paid_this_month_ngn: '400000.00',
      outstanding_ngn: '100000.00',
      overdue: 1,
      total: 5,
      unpaid: 1,
      partially_paid: 0,
      paid: 4,
      overpaid: 0,
      waived: 0,
      released_with_outstanding: 0,
    })
    vi.spyOn(billingApi, 'recentPayments').mockResolvedValue([])
    vi.spyOn(billingApi, 'unbilled').mockResolvedValue([])
    vi.spyOn(reconciliationApi, 'listClaims').mockResolvedValue({
      data: [{ id: 'c1' } as never],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } },
    })
    vi.spyOn(reconciliationApi, 'listUnappliedReceipts').mockResolvedValue({
      data: [{ id: 'r1' } as never],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } },
    })
    vi.spyOn(reconciliationApi, 'listPaymentReversals').mockResolvedValue({
      data: [],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } },
    })

    renderWithRole('finance_manager')

    expect(await screen.findByText('2 items need action')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approvals' })).toBeInTheDocument()
  })
})
