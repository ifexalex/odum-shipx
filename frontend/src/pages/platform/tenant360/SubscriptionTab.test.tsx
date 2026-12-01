/** Tenant 360 Subscription tab (platform audit Phase 4a, C-13): the plan, and recording and settling invoices. */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformRevenueApi, type SubscriptionInvoice } from '../../../api/platformRevenue'
import { withQuery } from '../../../test/queryWrapper'
import { SubscriptionTab } from './SubscriptionTab'

vi.mock('../../../hooks/usePlatformSecurity', () => ({ useCanPlatform: () => true }))
vi.mock('../../../api/platformRevenue', () => ({
  platformRevenueApi: { tenantSubscription: vi.fn(), recordInvoice: vi.fn(), markInvoicePaid: vi.fn(), voidInvoice: vi.fn() },
}))

const INVOICE: SubscriptionInvoice = {
  id: 'i1', tenant_id: 't1', number: 'SX-2026-00001', period_start: '2026-11-01', period_end: '2026-11-30', amount_minor: 29900,
  currency: 'USD', status: 'issued', state: 'overdue', issued_at: '2026-11-01', due_at: '2026-11-15', paid_at: null,
  payment_reference: null, notes: null,
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(platformRevenueApi.tenantSubscription).mockResolvedValue({
    subscription: {
      tenant_id: 't1', status: 'active', started_at: '2026-03-15T00:00:00Z', cancelled_at: null, cancel_reason: null, plan_version_id: 'v1',
      tier: 'business', version: 1, current_version: 2, on_current_version: false, plan_name: 'Business', price_minor: 29900, currency: 'USD',
      billing_cycle: 'monthly', renews_on: '2026-12-15', monthly_amount_minor: 29900,
    },
    invoices: [INVOICE],
  })
})

function renderTab() {
  return render(withQuery(<SubscriptionTab tenant={{ id: 't1', status: 'active' }} />))
}

describe('SubscriptionTab', () => {
  it('shows the version the tenant is on and its invoices', async () => {
    renderTab()
    expect(await screen.findByText('Business, version 1 (current is 2)')).toBeInTheDocument()
    expect(screen.getByText('SX-2026-00001')).toBeInTheDocument()
    expect(screen.getByText('Overdue')).toBeInTheDocument()
  })

  it('records an invoice in the currency billed', async () => {
    vi.mocked(platformRevenueApi.recordInvoice).mockResolvedValue({ ...INVOICE, number: 'SX-2026-00002' })
    renderTab()
    await userEvent.click(await screen.findByRole('button', { name: 'Record invoice' }))
    const dialog = screen.getByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Period from'), '2026-12-01')
    await userEvent.type(within(dialog).getByLabelText('Period to'), '2026-12-31')
    await userEvent.selectOptions(within(dialog).getByLabelText('Currency billed'), 'NGN')
    const amount = within(dialog).getByLabelText('Amount')
    await userEvent.clear(amount)
    await userEvent.type(amount, '150000')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Record invoice' }))
    expect(platformRevenueApi.recordInvoice).toHaveBeenCalledWith(
      't1',
      expect.objectContaining({ period_start: '2026-12-01', period_end: '2026-12-31', amount_minor: 15000000, currency: 'NGN' }),
    )
  })

  it('marks an invoice paid with a reference', async () => {
    vi.mocked(platformRevenueApi.markInvoicePaid).mockResolvedValue({ ...INVOICE, status: 'paid', state: 'paid' })
    renderTab()
    await userEvent.click(await screen.findByRole('button', { name: 'Mark paid' }))
    const dialog = screen.getByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/Payment reference/), 'TRF-9')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Mark paid' }))
    expect(platformRevenueApi.markInvoicePaid).toHaveBeenCalledWith('t1', 'i1', expect.objectContaining({ payment_reference: 'TRF-9' }))
  })
})
