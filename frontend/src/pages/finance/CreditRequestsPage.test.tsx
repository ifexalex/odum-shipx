import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { releaseNotesApi } from '../../api/releaseNotes'
import { SessionContext, type SessionContextValue } from '../../auth/SessionContext'
import { CreditRequestsPage } from './CreditRequestsPage'

function wrap(ui: React.ReactElement, role: 'accounting_staff' | 'finance_manager', userId = 'u-1') {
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

describe('CreditRequestsPage', () => {
  it('disables Approve on over-limit credit request for finance_manager (admin only)', async () => {
    vi.spyOn(releaseNotesApi, 'listCreditRequests').mockResolvedValue([
      {
        id: 'cr-1',
        billing_id: 'bill-1',
        invoice_number: 'ACME-INV-10',
        customer_id: 'cust-1',
        customer_name: 'Ngozi Adeyemi',
        amount_ngn: '500000.00',
        exceeds_credit_limit: true,
        reason: 'Urgent delivery',
        status: 'pending',
        requested_by: 'other-staff',
        created_at: '2026-12-12T09:00:00Z',
      } as never,
    ])

    wrap(<CreditRequestsPage />, 'finance_manager', 'fm-1')

    expect(await screen.findByText('Exceeds limit (admin only)')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Approve' })).toBeDisabled()
  })
})
