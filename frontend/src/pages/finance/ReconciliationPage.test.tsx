import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { reconciliationApi } from '../../api/reconciliation'
import { SessionContext, type SessionContextValue } from '../../auth/SessionContext'
import { ReconciliationPage } from './ReconciliationPage'

function renderPage(role: 'accounting_staff' | 'finance_manager', userId = 'user-fm') {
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
        <MemoryRouter>
          <ReconciliationPage />
        </MemoryRouter>
      </SessionContext.Provider>
    </QueryClientProvider>,
  )
}

describe('ReconciliationPage', () => {
  it('enforces maker-checker SoD by disabling Approve reversal for self-requested FM item', async () => {
    vi.spyOn(reconciliationApi, 'listClaims').mockResolvedValue({
      data: [],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } },
    })
    vi.spyOn(reconciliationApi, 'listUnappliedReceipts').mockResolvedValue({
      data: [],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } },
    })
    vi.spyOn(reconciliationApi, 'listPaymentReversals').mockResolvedValue({
      data: [
        {
          id: 'rev-1',
          tenant_id: 't-1',
          payment_record_id: 'pay-1',
          billing_id: 'bill-1',
          invoice_number: 'ACME-INV-001',
          customer_name: 'Ngozi Adeyemi',
          amount_ngn: '50000.00',
          reason: 'Duplicate entry posted',
          status: 'pending_approval',
          requested_by: 'user-fm',
          requested_by_name: 'Folake Ogunleye',
          created_at: '2026-12-12T10:00:00Z',
          updated_at: '2026-12-12T10:00:00Z',
        },
      ],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } },
    })

    renderPage('finance_manager', 'user-fm')

    fireEvent.click(screen.getByRole('tab', { name: /Payment reversals/i }))
    const approveBtn = await screen.findByRole('button', { name: 'Approve reversal' })
    expect(approveBtn).toBeDisabled()
  })

  it('hides Dismiss on unapplied receipts for accounting_staff', async () => {
    vi.spyOn(reconciliationApi, 'listClaims').mockResolvedValue({
      data: [],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } },
    })
    vi.spyOn(reconciliationApi, 'listPaymentReversals').mockResolvedValue({
      data: [],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } },
    })
    vi.spyOn(reconciliationApi, 'listUnappliedReceipts').mockResolvedValue({
      data: [
        {
          id: 'rec-1',
          tenant_id: 't-1',
          customer_id: 'cust-1',
          customer_name: 'Ibrahim Musa',
          gateway_transaction_id: 'gw-1',
          payment_reference: 'DVA-001',
          amount_ngn: '30000.00',
          reason: 'no_quote',
          status: 'open',
          created_at: '2026-12-12T09:00:00Z',
          updated_at: '2026-12-12T09:00:00Z',
        },
      ],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } },
    })

    renderPage('accounting_staff', 'user-acct')

    fireEvent.click(screen.getByRole('tab', { name: /Unapplied DVA receipts/i }))
    expect(await screen.findByRole('button', { name: 'Allocate' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Refund' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Dismiss' })).not.toBeInTheDocument()
  })
})
