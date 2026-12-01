/**
 * Tenant 360 Subscription tab (platform audit Phase 4a, C-13; Phase 4b, C-04, C-14): the plan, recording and settling
 * invoices, trials (convert, extend) and the chase of overdue invoices.
 */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformRevenueApi, type SubscriptionInvoice } from '../../../api/platformRevenue'
import { withQuery } from '../../../test/queryWrapper'
import { SubscriptionTab } from './SubscriptionTab'

vi.mock('../../../hooks/usePlatformSecurity', () => ({ useCanPlatform: () => true }))
vi.mock('../../../api/platformRevenue', () => ({
  platformRevenueApi: {
    tenantSubscription: vi.fn(),
    recordInvoice: vi.fn(),
    markInvoicePaid: vi.fn(),
    voidInvoice: vi.fn(),
    convertTrial: vi.fn(),
    extendTrial: vi.fn(),
    proposeSuspension: vi.fn(),
  },
}))

const INVOICE: SubscriptionInvoice = {
  id: 'i1', tenant_id: 't1', number: 'SX-2026-00001', period_start: '2026-11-01', period_end: '2026-11-30', amount_minor: 29900,
  currency: 'USD', status: 'issued', state: 'overdue', issued_at: '2026-11-01', due_at: '2026-11-15', paid_at: null,
  payment_reference: null, notes: null, dunning_stage: 2, dunning_last_at: '2026-11-22T10:50:00Z', dunning_approval_id: null,
  days_overdue: 16,
}

const PAID_SUB = {
  tenant_id: 't1', status: 'active' as const, started_at: '2026-03-15T00:00:00Z', cancelled_at: null, cancel_reason: null, plan_version_id: 'v1',
  tier: 'business' as const, version: 1, current_version: 2, on_current_version: false, plan_name: 'Business', price_minor: 29900, currency: 'USD',
  billing_cycle: 'monthly' as const, renews_on: '2026-12-15', monthly_amount_minor: 29900, trial_ends_at: null, trial_reminders_sent: 0,
  converted_at: null,
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(platformRevenueApi.tenantSubscription).mockResolvedValue({
    subscription: PAID_SUB,
    invoices: [INVOICE],
  })
})

function renderTab() {
  return render(withQuery(<SubscriptionTab tenant={{ id: 't1', status: 'active', slug: 'acme', company_name: 'Acme Freight' }} />))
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
    vi.mocked(platformRevenueApi.markInvoicePaid).mockResolvedValue({
      ...INVOICE,
      status: 'paid',
      state: 'paid',
      dunning: { overdue_left: 0, proposal_withdrawn: true, suspension_cancelled: false, suspended_for_non_payment: false },
    })
    renderTab()
    await userEvent.click(await screen.findByRole('button', { name: 'Mark paid' }))
    const dialog = screen.getByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/Payment reference/), 'TRF-9')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Mark paid' }))
    expect(platformRevenueApi.markInvoicePaid).toHaveBeenCalledWith('t1', 'i1', expect.objectContaining({ payment_reference: 'TRF-9' }))
  })

  it('shows how far the chase of an overdue invoice has gone', async () => {
    renderTab()
    expect(await screen.findByText(/^Reminder 2, .* \(16 days late\)$/)).toBeInTheDocument()
  })

  it('proposes a non-payment suspension after the slug is typed', async () => {
    vi.mocked(platformRevenueApi.proposeSuspension).mockResolvedValue({
      outcome: 'pending_approval',
      approval: { id: 'a1' } as never,
    })
    renderTab()
    await userEvent.click(await screen.findByRole('button', { name: 'Propose suspension' }))
    const dialog = screen.getByRole('dialog')
    const confirm = within(dialog).getByRole('button', { name: 'Propose suspension' })
    expect(confirm).toBeDisabled()
    await userEvent.type(within(dialog).getByRole('textbox'), 'acme')
    await userEvent.click(confirm)
    expect(platformRevenueApi.proposeSuspension).toHaveBeenCalledWith('t1', { confirm: 'acme' })
  })

  it('offers no proposal once one is open', async () => {
    vi.mocked(platformRevenueApi.tenantSubscription).mockResolvedValue({
      subscription: PAID_SUB,
      invoices: [{ ...INVOICE, dunning_stage: 4 }],
    })
    renderTab()
    expect(await screen.findByText(/Suspension proposed/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Propose suspension' })).not.toBeInTheDocument()
  })

  it('converts an expired trial', async () => {
    vi.mocked(platformRevenueApi.tenantSubscription).mockResolvedValue({
      subscription: { ...PAID_SUB, status: 'expired', renews_on: null, trial_ends_at: '2026-11-28T12:00:00Z', trial_reminders_sent: 2 },
      invoices: [],
    })
    vi.mocked(platformRevenueApi.convertTrial).mockResolvedValue(PAID_SUB)
    renderTab()
    expect(await screen.findByRole('button', { name: 'Restart trial' })).toBeInTheDocument()
    expect(screen.getAllByText('Trial ended').length).toBeGreaterThan(0)
    await userEvent.click(screen.getByRole('button', { name: 'Convert to paid' }))
    const dialog = screen.getByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/Note/), 'Signed annual')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Convert to paid' }))
    expect(platformRevenueApi.convertTrial).toHaveBeenCalledWith('t1', { note: 'Signed annual' })
  })

  it('extends a running trial with a reason', async () => {
    vi.mocked(platformRevenueApi.tenantSubscription).mockResolvedValue({
      subscription: { ...PAID_SUB, status: 'trialing', renews_on: null, trial_ends_at: '2026-12-05T12:00:00Z', trial_reminders_sent: 1 },
      invoices: [],
    })
    vi.mocked(platformRevenueApi.extendTrial).mockResolvedValue(PAID_SUB)
    renderTab()
    expect(await screen.findByText(/1 of 2 reminders sent/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Extend trial' }))
    const dialog = screen.getByRole('dialog')
    const save = within(dialog).getByRole('button', { name: 'Save end date' })
    expect(save).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText('Reason'), 'Pilot running long')
    await userEvent.click(save)
    expect(platformRevenueApi.extendTrial).toHaveBeenCalledWith(
      't1',
      expect.objectContaining({ reason: 'Pilot running long', trial_ends_at: expect.stringMatching(/T23:59:00Z$/) }),
    )
  })
})
