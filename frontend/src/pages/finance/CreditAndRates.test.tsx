import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { releaseNotesApi } from '../../api/releaseNotes'
import { configApi } from '../../api/tenantManagement'
import { SessionContext, type SessionContextValue } from '../../auth/SessionContext'
import { CreditRequestsPage } from './CreditRequestsPage'
import { FinanceRatesPage } from './FinanceRatesPage'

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

describe('CreditRequestsPage & FinanceRatesPage', () => {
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

  it('renders read-only FX rate, CBM tariff, charge types, and policies without edit controls', async () => {
    vi.spyOn(configApi, 'getDollarRate').mockResolvedValue({
      rate: 1550,
      base_rate: 1530,
      markup_type: 'flat',
      markup_value: 20,
      source: 'bybit_p2p',
      rate_source: 'live',
      fetched_at: '2026-12-12T08:00:00Z',
      currency_pair: 'USD/NGN',
      effective_from: '2026-12-12T08:00:00Z',
    })
    vi.spyOn(configApi, 'getCbmRate').mockResolvedValue({
      currency: 'usd',
      rate_mode: 'flat',
      carton_rate: '55.00',
      bag_rate: '55.00',
      bale_rate: '55.00',
    } as never)
    vi.spyOn(configApi, 'listChargeTypes').mockResolvedValue([
      { id: 'ct-1', name: 'Forklift handling', description: null, amount_ngn: '5000.00', is_active: true },
    ])
    vi.spyOn(configApi, 'getPolicies').mockResolvedValue({
      policies: {
        storage_fee: { enabled: true, grace_period_days: 14, daily_fee_per_carton_ngn: 500 },
        refund_threshold_usd: { staff_limit: 100, requires_manager_above: 100 },
        credit_defaults: { default_credit_limit_ngn: 500000, default_credit_terms_days: 30 },
        dispute_escalation: { enabled: true, auto_escalate_days: 7 },
        reminder_days: { storage_first_reminder: 10 },
        claims: { window_days: 7 },
        release_note: { validity_days: 14 },
        cbm_dispute: { paid_window_days: 14 },
      },
      scheduled: {},
      history: [],
      default_effective_date: '2026-12-13',
    })

    wrap(<FinanceRatesPage />, 'accounting_staff')

    expect(await screen.findByText('Forklift handling')).toBeInTheDocument()
    expect(screen.getByText('14 days')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /save|edit/i })).not.toBeInTheDocument()
  })
})
