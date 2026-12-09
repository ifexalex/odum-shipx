/**
 * The customer's invoice list (audit OPS-03: money-moving pages are tested first).
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { billingApi, type Billing, type CustomerBillingSummary } from '../../api/billing'
import { refundsApi, type Refund } from '../../api/refunds'
import { withQuery } from '../../test/queryWrapper'
import { MyBilling } from './MyBilling'

vi.mock('../../api/billing', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/billing')>()
  return { ...original, billingApi: { ...original.billingApi, list: vi.fn(), summary: vi.fn() } }
})

vi.mock('../../api/refunds', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/refunds')>()
  return { ...original, refundsApi: { ...original.refundsApi, list: vi.fn() } }
})

const NO_MORE = { pagination: { next_cursor: null, has_more: false, total_count: 0 } }

function invoice(overrides: Partial<Billing>): Billing {
  return {
    id: 'b1',
    container_id: 'c1',
    container_number: 'ACME001',
    total_due_ngn: '174375.00',
    total_paid_ngn: '74375.00',
    outstanding_ngn: '100000.00',
    amount_due_ngn: '100000.00',
    payment_status: 'partially_paid',
    ...overrides,
  } as Billing
}

function renderPage() {
  return render(
    withQuery(
      <MemoryRouter initialEntries={['/my-billing']}>
        <Routes>
          <Route path="/my-billing" element={<MyBilling />} />
          <Route path="/my-billing/:id" element={<div>Invoice detail</div>} />
        </Routes>
      </MemoryRouter>,
    ),
  )
}

const SUMMARY: CustomerBillingSummary = {
  invoice_count: 2,
  open_invoice_count: 1,
  total_billed_ngn: '174375.00',
  total_paid_ngn: '74375.00',
  amount_due_ngn: '100000.00',
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(billingApi.summary).mockResolvedValue(SUMMARY)
  vi.mocked(refundsApi.list).mockResolvedValue({ data: [], meta: NO_MORE })
})

describe('MyBilling', () => {
  it('shows each invoice with what is due, paid and still owed', async () => {
    vi.mocked(billingApi.list).mockResolvedValue({
      data: [invoice({}), invoice({ id: 'b2', container_number: 'ACME002', total_due_ngn: '0.00', total_paid_ngn: '0.00', outstanding_ngn: '0.00', amount_due_ngn: '0.00', payment_status: 'paid' })],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 2 } },
    } as Awaited<ReturnType<typeof billingApi.list>>)
    renderPage()
    expect(await screen.findByText('ACME001')).toBeInTheDocument()
    expect(screen.getByText('Partly paid')).toBeInTheDocument()
    expect(screen.getByText('₦100,000 outstanding')).toBeInTheDocument()
    // An invoice fully covered by credit (BE-07) is paid, with nothing outstanding to show.
    expect(screen.getByText('Paid')).toBeInTheDocument()
    expect(screen.getAllByText(/outstanding$/)).toHaveLength(1)
  })

  it('opens an invoice', async () => {
    vi.mocked(billingApi.list).mockResolvedValue({
      data: [invoice({})],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as Awaited<ReturnType<typeof billingApi.list>>)
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: /ACME001/ }))
    expect(screen.getByText('Invoice detail')).toBeInTheDocument()
  })

  it('says so when there are no invoices', async () => {
    vi.mocked(billingApi.list).mockResolvedValue({
      data: [],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 0 } },
    } as Awaited<ReturnType<typeof billingApi.list>>)
    renderPage()
    expect(await screen.findByText("You're all caught up!")).toBeInTheDocument()
  })

  it('asks the server for the list without a customer filter: the server scopes it to the caller', async () => {
    vi.mocked(billingApi.list).mockResolvedValue({ data: [], meta: { pagination: { has_more: false, next_cursor: null, total_count: 0 } } } as Awaited<ReturnType<typeof billingApi.list>>)
    renderPage()
    await screen.findByText("You're all caught up!")
    expect(billingApi.list).toHaveBeenCalledWith({ cursor: undefined })
  })

  it('takes its totals from the server summary, not from the invoices on the page (CU-03)', async () => {
    // One invoice on the page; the summary covers all 60 of the customer's invoices.
    vi.mocked(billingApi.list).mockResolvedValue({
      data: [invoice({})],
      meta: { pagination: { has_more: true, next_cursor: 'c2', total_count: 60 } },
    } as Awaited<ReturnType<typeof billingApi.list>>)
    vi.mocked(billingApi.summary).mockResolvedValue({
      invoice_count: 58,
      open_invoice_count: 7,
      total_billed_ngn: '9000000.00',
      total_paid_ngn: '6500000.00',
      amount_due_ngn: '2500000.00',
    })
    renderPage()
    expect(await screen.findByText('₦2.50M')).toBeInTheDocument()
    expect(screen.getByText('7 awaiting payment')).toBeInTheDocument()
    expect(screen.getByText('58 invoices')).toBeInTheDocument()
    expect(billingApi.summary).toHaveBeenCalledWith(undefined)
  })

  it('shows a cancelled or carried-over invoice with nothing owed on it (CU-03)', async () => {
    vi.mocked(billingApi.list).mockResolvedValue({
      data: [
        // Both keep their raw balance; the server says nothing is due on either.
        invoice({ id: 'b3', container_number: 'ACME003', outstanding_ngn: '90000.00', amount_due_ngn: '0', payment_status: 'cancelled' }),
        invoice({
          id: 'b4',
          container_number: 'ACME004',
          outstanding_ngn: '5000.00',
          amount_due_ngn: '0',
          payment_status: 'released_with_outstanding',
          carried_over_to: { billing_id: 'b9', invoice_number: 'INV-0009' },
        }),
      ],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 2 } },
    } as Awaited<ReturnType<typeof billingApi.list>>)
    renderPage()
    expect(await screen.findByText('ACME003')).toBeInTheDocument()
    expect(screen.getByText('Cancelled: nothing to pay')).toBeInTheDocument()
    expect(screen.getByText('INV-0009')).toBeInTheDocument()
    expect(screen.queryByText(/outstanding$/)).not.toBeInTheDocument()
  })

  it('queries the server with open_only / settled_only when switching filter chips (works past 50 invoices)', async () => {
    vi.mocked(billingApi.list).mockResolvedValue({
      data: [invoice({})],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as Awaited<ReturnType<typeof billingApi.list>>)
    renderPage()
    await screen.findByText('ACME001')

    await userEvent.click(screen.getByRole('button', { name: /^Unpaid/ }))
    expect(billingApi.list).toHaveBeenCalledWith({ open_only: true, cursor: undefined })

    await userEvent.click(screen.getByRole('button', { name: /^Settled/ }))
    expect(billingApi.list).toHaveBeenCalledWith({ settled_only: true, cursor: undefined })
  })

  it("lists every refund opened for the customer, a claim's compensation too, and sends them to one that waits (CU-09)", async () => {
    vi.mocked(billingApi.list).mockResolvedValue({ data: [invoice({})], meta: { pagination: { next_cursor: null, has_more: false, total_count: 1 } } })
    const compensation = {
      id: 'r2', status: 'pending_review', refund_type: 'damage_or_loss', amount_requested_ngn: '30000.00',
      amount_approved_ngn: null, customer_choice: 'immediate_refund', customer_choice_at: null, awaiting_customer: true,
      customer_id: 'c1', billing_id: null, damage_claim_id: 'dc1', reason: null, rejection_reason: null,
      approval_level: null, debt_check_passed: null, debt_check_notes: null, created_at: '2026-12-02T10:00:00Z',
    } satisfies Refund
    const paid: Refund = { ...compensation, id: 'r1', refund_type: 'overpayment', status: 'processed', awaiting_customer: false,
      amount_approved_ngn: '1500.00', billing_id: 'b1', damage_claim_id: null }
    vi.mocked(refundsApi.list).mockResolvedValue({ data: [paid, compensation], meta: NO_MORE })
    renderPage()

    expect(await screen.findByText('A refund is waiting for your answer')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Choose how to get it back' })).toHaveAttribute('href', '/my-refunds/r2')
    const cards = screen.getAllByRole('link', { name: /^Open / })
    // The one waiting for an answer comes first.
    expect(cards.map((c) => c.getAttribute('href'))).toEqual(['/my-refunds/r2', '/my-refunds/r1'])
    expect(screen.getByText('Answer needed')).toBeInTheDocument()
    expect(refundsApi.list).toHaveBeenCalledWith({ limit: 50 })
  })
})
