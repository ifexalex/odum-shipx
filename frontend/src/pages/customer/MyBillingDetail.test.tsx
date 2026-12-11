/**
 * B12 — customer pay-online: the Pay button initializes a Paystack checkout
 * and redirects to the hosted authorization_url; failures surface inline and
 * never navigate away.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../api/client'
import { billingApi, paymentClaimApi } from '../../api/billing'
import { refundsApi, type Refund } from '../../api/refunds'
import { configApi } from '../../api/tenantManagement'
import { MyBillingDetail } from './MyBillingDetail'

vi.mock('../../api/billing', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/billing')>()
  return {
    ...original,
    billingApi: { ...original.billingApi, get: vi.fn(), initializePayment: vi.fn(), getDvaQuote: vi.fn(), export: vi.fn(), invoicePdf: vi.fn() },
    disputeApi: { ...original.disputeApi, file: vi.fn() },
    paymentClaimApi: { ...original.paymentClaimApi, listForBilling: vi.fn(), submit: vi.fn() },
  }
})

// The page reads bank-transfer details and its own payment claims through
// TanStack Query (master plan 7.150). Both are stubbed so no real request is
// attempted and the panel starts closed.
vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return { ...original, configApi: { ...original.configApi, getConfig: vi.fn() } }
})

// The invoice's refunds (CU-09). None by default; a test that needs one says so.
vi.mock('../../api/refunds', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/refunds')>()
  return {
    ...original,
    refundsApi: {
      ...original.refundsApi,
      list: vi.fn(async () => ({ data: [], meta: { pagination: { next_cursor: null, has_more: false } } })),
    },
  }
})

const BILLING = {
  id: 'b1', invoice_number: 'BL-1', customer_id: 'c1', customer_name: null,
  container_id: 'cont1', container_number: 'MSCU1234567',
  total_cbm: '0.56', cbm_rate_usd: '45', dollar_rate: '1550',
  subtotal_usd: '25.2', subtotal_ngn: '39060', misc_fees: [], misc_fees_ngn: 0,
  adjustments_ngn: '0', carryover_ngn: 0, storage_fees_ngn: 0,
  total_due_ngn: '100008', total_paid_ngn: '49352', outstanding_ngn: '50656', amount_due_ngn: '50656',
  payment_status: 'partially_paid', released_with_outstanding: false,
  billed_at: null, payments: [], carryovers: [], _active_disputes: [],
}

function renderPage(billing: Record<string, unknown> = BILLING) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[{ pathname: '/my-billing/b1', state: { billing } }]}>
        <Routes>
          <Route path="/my-billing/:id" element={<MyBillingDetail />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return { queryClient }
}

describe('MyBillingDetail — pay online (B12)', () => {
  const assignSpy = vi.fn()

  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(paymentClaimApi.listForBilling).mockResolvedValue([])
    vi.mocked(configApi.getConfig).mockResolvedValue({
      paystack_config: { enabled: true, mode: 'byo_paystack' },
    } as never)
    // window.location.assign is not writable directly in jsdom
    Object.defineProperty(window, 'location', {
      value: { ...window.location, assign: assignSpy, origin: 'https://acme.shipx.co' },
      writable: true,
    })
  })

  const session = {
    authorization_url: 'https://checkout.paystack.com/abc123',
    reference: 'b1.deadbeef00',
    access_code: 'abc',
    amount_ngn: '52554.30',
    breakdown: {
      invoice_ngn: '50656.00',
      verification_fee_ngn: '1013.12',
      card_fee_ngn: '885.18',
      total_ngn: '52554.30',
    },
  }

  it('initializes a checkout, shows the fees on top, and redirects only when the customer continues', async () => {
    vi.mocked(billingApi.initializePayment).mockResolvedValue(session)
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: /pay ₦50,656 online/i }))

    await waitFor(() => {
      expect(billingApi.initializePayment).toHaveBeenCalledWith(
        'b1',
        'https://acme.shipx.co/my-billing/b1/payment-success',
      )
    })
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Payment verification fee')).toBeInTheDocument()
    expect(within(dialog).getByText('Card fee (Paystack)')).toBeInTheDocument()
    expect(within(dialog).getByTestId('card-total')).toHaveTextContent('₦52,554.3')
    expect(assignSpy).not.toHaveBeenCalled()

    await userEvent.click(within(dialog).getByRole('button', { name: /continue to paystack/i }))
    expect(assignSpy).toHaveBeenCalledWith('https://checkout.paystack.com/abc123')
  })

  it('leaves the customer on the invoice when they cancel the card payment', async () => {
    vi.mocked(billingApi.initializePayment).mockResolvedValue({
      ...session,
      breakdown: { ...session.breakdown, verification_fee_ngn: '0.00' },
    })
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: /pay ₦50,656 online/i }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).queryByText('Payment verification fee')).toBeNull() // no ODUM split, no fee line
    await userEvent.click(within(dialog).getByRole('button', { name: /cancel/i }))

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(assignSpy).not.toHaveBeenCalled()
  })

  it('surfaces initialize failures inline without navigating', async () => {
    vi.mocked(billingApi.initializePayment).mockRejectedValue(
      new ApiError(
        {
          type: 'about:blank', title: 'Business Rule Violation', status: 422,
          detail: 'Add an email address to your profile to pay online — the payment gateway requires one.',
          error_code: 'BUSINESS_RULE_VIOLATION',
        },
        null,
      ),
    )
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: /pay ₦50,656 online/i }))

    expect(await screen.findByText(/add an email address to your profile/i)).toBeInTheDocument()
    expect(assignSpy).not.toHaveBeenCalled()
  })
})

describe('MyBillingDetail — tiered Paystack DVA vs checkout visibility (Option B)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(paymentClaimApi.listForBilling).mockResolvedValue([])
  })

  it('shows Instant DVA with co-branded trust caption & copy buttons, and Pay online, on odum_managed', async () => {
    vi.mocked(configApi.getConfig).mockResolvedValue({
      branding_config: { display_name: 'Acme Freight Ltd' },
      paystack_config: { enabled: true, mode: 'odum_managed' },
    } as never)
    vi.mocked(billingApi.getDvaQuote).mockResolvedValue({
      provider_mode: 'odum_managed',
      account_number: '9988776655',
      account_name: 'SHIPX / ACME FREIGHT CHIDI',
      bank_name: 'Wema Bank',
      billing_ids: ['b1'],
      invoice_subtotal_ngn: '50656.00',
      verification_fee_ngn: '1013.12',
      total_to_transfer_ngn: '51669.12',
    })
    renderPage()

    const dvaBtn = await screen.findByRole('button', { name: /get instant transfer account/i })
    // Cards go through ShipX's Paystack account for an ODUM-managed tenant (card_checkout.py, migration 098).
    expect(screen.getByRole('button', { name: /pay ₦50,656 online/i })).toBeInTheDocument()

    await userEvent.click(dvaBtn)

    expect(await screen.findByText('9988776655')).toBeInTheDocument()
    expect(screen.getByText(/SHIPX \/ ACME FREIGHT CHIDI/)).toBeInTheDocument()
    expect(screen.getByText(/Verified ShipX instant-release account for/i)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /copy account/i })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /copy total/i })).toBeInTheDocument()
    // Owner decision JD-1: a later transfer with no quote still lands, on the oldest invoices.
    expect(screen.getByText(/pays your oldest unpaid invoices first/i)).toBeInTheDocument()
  })

  it('hides both DVA and Pay online when Paystack is disabled', async () => {
    vi.mocked(configApi.getConfig).mockResolvedValue({
      paystack_config: { enabled: false },
    } as never)
    renderPage()

    // Normal bank transfer is retired (owner's decision 2026-12-06): the customer is told to contact the company.
    expect(await screen.findByText("Payment isn't available yet")).toBeInTheDocument()
    expect(screen.queryByText('Manual bank transfer')).toBeNull()
    expect(screen.queryByRole('button', { name: /get instant transfer account/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /pay ₦50,656 online/i })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Pay ₦50,656' })).toBeNull()
  })
})

// Ground-truth fix (2026-07-19) — the customer billing page had no way to
// actually download an invoice; GET /v1/billing/{id}/export was staff-only
// and this button didn't exist at all.
describe('MyBillingDetail — download invoice', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(paymentClaimApi.listForBilling).mockResolvedValue([])
    vi.mocked(configApi.getConfig).mockResolvedValue({} as never)
  })

  it('opens the branded invoice PDF, not the data export (FD-39)', async () => {
    vi.mocked(billingApi.invoicePdf).mockResolvedValue(undefined)
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: /download invoice/i }))

    await waitFor(() => expect(billingApi.invoicePdf).toHaveBeenCalledWith('b1'))
    expect(billingApi.export).not.toHaveBeenCalled()
  })

  it('says why when the invoice cannot be prepared (FD-44)', async () => {
    vi.mocked(billingApi.invoicePdf).mockRejectedValue(
      new ApiError(
        { type: 'about:blank', title: 'Not Found', status: 404, detail: 'Invoice not found.', error_code: 'RESOURCE_NOT_FOUND' },
        null,
      ),
    )
    renderPage()

    await userEvent.click(await screen.findByRole('button', { name: /download invoice/i }))

    expect(await screen.findByText("Couldn't prepare your invoice")).toBeInTheDocument()
    expect(screen.getByText(/couldn't find that/i)).toBeInTheDocument()
  })
})

// Journey audit CU-08: once a carryover moves the debt to another invoice, this one keeps its balance (a generated
// column) but can no longer take a payment. Offering Pay let the gateway take money the backend then refused.
describe('MyBillingDetail — carried-over invoice', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(paymentClaimApi.listForBilling).mockResolvedValue([])
    vi.mocked(configApi.getConfig).mockResolvedValue({ paystack_config: { enabled: true, mode: 'odum_managed' } } as never)
  })

  it('offers no way to pay and points to the invoice that now holds the debt', async () => {
    renderPage({
      ...BILLING,
      payment_status: 'released_with_outstanding',
      // The balance stays on the invoice; the server says nothing is due on it (CU-03).
      amount_due_ngn: '0',
      carried_over_to: { billing_id: 'b2', invoice_number: 'BL-2' },
    })

    expect(await screen.findByText('This balance was moved')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'invoice BL-2' })).toHaveAttribute('href', '/my-billing/b2')
    expect(screen.queryByRole('button', { name: /pay ₦50,656/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /get instant transfer account/i })).toBeNull()
  })

  it('shows a cancelled invoice as cancelled, with nothing due and no way to pay (CU-03)', async () => {
    renderPage({ ...BILLING, payment_status: 'cancelled', amount_due_ngn: '0' })

    expect(await screen.findByText('This invoice was cancelled')).toBeInTheDocument()
    expect(screen.queryByText('₦50,656')).toBeNull()
    expect(screen.queryByRole('button', { name: /pay ₦/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /get instant transfer account/i })).toBeNull()
  })
})

describe('MyBillingDetail next step (FD-22)', () => {
  it('leads with paying what is owed, and offers no refund when none waits for the customer (CU-05)', async () => {
    vi.mocked(configApi.getConfig).mockResolvedValue({ paystack_config: { enabled: true, mode: 'odum_managed' } } as never)
    renderPage()
    const header = (await screen.findByRole('heading', { level: 1 })).closest('[data-page-start]') as HTMLElement
    expect(await within(header).findByRole('button', { name: 'Pay ₦50,656' })).toBeInTheDocument()
    expect(within(header).queryByRole('button', { name: /refund/i })).toBeNull()
    expect(within(header).queryByRole('button', { name: 'More invoice actions' })).toBeNull()
    expect(screen.queryByRole('heading', { name: 'Refunds' })).toBeNull()
  })

  it("sends the customer to a refund waiting for their answer, and lists the invoice's refunds (JD-3, CU-09)", async () => {
    vi.mocked(configApi.getConfig).mockResolvedValue({ paystack_config: { enabled: true, mode: 'odum_managed' } } as never)
    const refund = (overrides: Partial<Refund>): Refund => ({
      id: 'r1', status: 'pending_review', refund_type: 'overpayment', amount_requested_ngn: '5000.00',
      amount_approved_ngn: null, customer_choice: 'immediate_refund', customer_choice_at: null, awaiting_customer: true,
      customer_id: 'c1', billing_id: 'b1', damage_claim_id: null, reason: null, rejection_reason: null,
      approval_level: null, debt_check_passed: null, debt_check_notes: null, created_at: '2026-12-01T10:00:00Z',
      ...overrides,
    })
    vi.mocked(refundsApi.list).mockResolvedValue({
      data: [
        refund({ id: 'r0', status: 'processed', awaiting_customer: false, amount_approved_ngn: '2000.00' }),
        refund({}),
      ],
      meta: { pagination: { next_cursor: null, has_more: false } },
    } as never)
    renderPage({ ...BILLING, payment_status: 'overpaid', outstanding_ngn: '-5000', amount_due_ngn: '0' })

    expect(await screen.findByText('A refund is waiting for your answer')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Choose how to get it back' })).toHaveAttribute('href', '/my-refunds/r1')
    // The team-arranges-it notice gives way to the refund itself.
    expect(screen.queryByText('Overpayment')).toBeNull()
    expect(screen.getByRole('heading', { name: 'Refunds' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /of ₦2,000/ })).toHaveAttribute('href', '/my-refunds/r0')
    expect(refundsApi.list).toHaveBeenCalledWith(expect.objectContaining({ billing_id: 'b1' }))

    const header = screen.getByRole('heading', { level: 1 }).closest('[data-page-start]') as HTMLElement
    await userEvent.click(within(header).getByRole('button', { name: 'More invoice actions' }))
    expect(screen.getByRole('menuitem', { name: 'Choose how to get your refund' })).toBeInTheDocument()
  })

  it('pays by instant bank transfer first: the lead button gets the transfer account, not card checkout', async () => {
    vi.mocked(configApi.getConfig).mockResolvedValue({ paystack_config: { enabled: true, mode: 'odum_managed' } } as never)
    vi.mocked(billingApi.getDvaQuote).mockResolvedValue({
      account_number: '9900112233',
      bank_name: 'Wema Bank',
      account_name: 'SHIPX / ACME ADA',
      invoice_subtotal_ngn: '50656.00',
      verification_fee_ngn: '1013.12',
      total_to_transfer_ngn: '51669.12',
    } as never)
    Element.prototype.scrollIntoView = vi.fn()
    renderPage()
    const header = (await screen.findByRole('heading', { level: 1 })).closest('[data-page-start]') as HTMLElement
    await userEvent.click(await within(header).findByRole('button', { name: 'Pay ₦50,656' }))
    expect(await screen.findByText('9900112233')).toBeInTheDocument()
    expect(billingApi.initializePayment).not.toHaveBeenCalled()
  })
})

describe('MyBillingDetail — CBM disputes (journey audit CU-16, JD-8)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(paymentClaimApi.listForBilling).mockResolvedValue([])
    vi.mocked(configApi.getConfig).mockResolvedValue({ paystack_config: { enabled: true, mode: 'byo_paystack' } } as never)
  })

  const PAID = {
    ...BILLING,
    payment_status: 'paid',
    total_paid_ngn: '100008',
    outstanding_ngn: '0',
    amount_due_ngn: '0',
    can_dispute_cbm: true,
    cbm_dispute_closes_on: '2026-12-24',
  }

  it('a paid invoice inside the window can still be disputed, and the dialog says how the difference comes back', async () => {
    vi.mocked(billingApi.get).mockResolvedValue(PAID as never)
    renderPage(PAID)

    await userEvent.click(await screen.findByRole('button', { name: 'Dispute CBM' }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText(/comes back to you as a refund or account credit/i)).toBeInTheDocument()
    expect(within(dialog).getByText(/disputes on this invoice close after 24 dec 2026/i)).toBeInTheDocument()
  })

  it('offers no dispute when the server says it is closed', async () => {
    const closed = { ...PAID, can_dispute_cbm: false }
    vi.mocked(billingApi.get).mockResolvedValue(closed as never)
    renderPage(closed)

    await screen.findByRole('heading', { level: 1 })
    expect(screen.queryByRole('button', { name: 'Dispute CBM' })).toBeNull()
  })

  it('shows what a correction changed and links the refund', async () => {
    const corrected = {
      ...PAID,
      payment_status: 'overpaid',
      can_dispute_cbm: false,
      has_resolved_dispute: true,
      dispute_outcome: {
        dispute_id: 'd1',
        status: 'resolved_adjusted',
        original_cbm: '0.56',
        corrected_cbm: '0.5',
        total_before_ngn: '100008',
        total_after_ngn: '90000',
        decided_at: '2026-12-12T10:00:00Z',
        refund: { id: 'r9', amount_ngn: '10008', status: 'pending_review' },
      },
    }
    vi.mocked(billingApi.get).mockResolvedValue(corrected as never)
    renderPage(corrected)

    expect(await screen.findByRole('heading', { name: 'Your CBM was corrected' })).toBeInTheDocument()
    expect(screen.getByText('0.500')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'See the refund' })).toHaveAttribute('href', '/my-refunds/r9')
  })
})
