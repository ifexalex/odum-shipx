/**
 * The customer's refund (journey audit CU-05 / CU-09, owner decision JD-3; audit OPS-03: money-moving pages are tested
 * first).
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../api/client'
import { refundsApi, type Refund } from '../../api/refunds'
import { withQuery } from '../../test/queryWrapper'
import { MyRefund } from './MyRefund'

vi.mock('../../api/refunds', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/refunds')>()
  return { ...original, refundsApi: { ...original.refundsApi, get: vi.fn(), choose: vi.fn() } }
})

function refund(overrides: Partial<Refund> = {}): Refund {
  return {
    id: 'r1',
    status: 'pending_review',
    refund_type: 'overpayment',
    amount_requested_ngn: '25000.00',
    amount_approved_ngn: null,
    customer_choice: 'immediate_refund',
    customer_choice_at: null,
    awaiting_customer: true,
    customer_id: 'c1',
    billing_id: 'b1',
    damage_claim_id: null,
    invoice_number: 'ACM-INV-0001',
    reason: null,
    rejection_reason: null,
    approval_level: null,
    debt_check_passed: null,
    debt_check_notes: null,
    created_at: '2026-12-01T10:00:00Z',
    ...overrides,
  }
}

function renderPage() {
  return render(
    withQuery(
      <MemoryRouter initialEntries={['/my-refunds/r1']}>
        <Routes>
          <Route path="/my-refunds/:id" element={<MyRefund />} />
        </Routes>
      </MemoryRouter>,
    ),
  )
}

beforeEach(() => vi.clearAllMocks())

async function fillBank(number = '0123456789'): Promise<void> {
  await userEvent.type(screen.getByRole('textbox', { name: /^Bank/ }), 'Zenith Bank')
  await userEvent.type(screen.getByLabelText(/Account number/), number)
  await userEvent.type(screen.getByLabelText(/Account name/), 'Ngozi Okonkwo')
}

describe('MyRefund', () => {
  it('asks the customer how to receive a refund that waits for them, and takes credit with no bank details', async () => {
    vi.mocked(refundsApi.get).mockResolvedValue(refund())
    vi.mocked(refundsApi.choose).mockResolvedValue(refund({ awaiting_customer: false, customer_choice: 'credit_next_shipment' }))
    renderPage()
    expect(await screen.findByText(/Choose how to get it back/)).toBeInTheDocument()
    expect(screen.queryByLabelText(/Account number/)).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Send my answer' }))
    expect(refundsApi.choose).toHaveBeenCalledWith('r1', { customer_choice: 'credit_next_shipment' })
  })

  it('sends the bank details for a transfer', async () => {
    vi.mocked(refundsApi.get).mockResolvedValue(refund())
    vi.mocked(refundsApi.choose).mockResolvedValue(refund({ awaiting_customer: false }))
    renderPage()
    await userEvent.click(await screen.findByLabelText(/Transfer to my bank account/))
    await fillBank()
    await userEvent.click(screen.getByRole('button', { name: 'Send my answer' }))
    expect(refundsApi.choose).toHaveBeenCalledWith('r1', {
      customer_choice: 'immediate_refund',
      bank_name: 'Zenith Bank',
      account_number: '0123456789',
      account_name: 'Ngozi Okonkwo',
    })
  })

  it('will not send a transfer without a 10-digit account number', async () => {
    vi.mocked(refundsApi.get).mockResolvedValue(refund())
    renderPage()
    await userEvent.click(await screen.findByLabelText(/Transfer to my bank account/))
    await fillBank('01234')
    await userEvent.click(screen.getByRole('button', { name: 'Send my answer' }))
    expect(refundsApi.choose).not.toHaveBeenCalled()
    expect(screen.getAllByText('Enter your 10-digit account number.').length).toBeGreaterThan(0)
  })

  it('shows the server refusal, e.g. when the refund was answered elsewhere', async () => {
    vi.mocked(refundsApi.get).mockResolvedValue(refund())
    const refusal = { type: 'x', title: 'Conflict', status: 409, detail: 'This refund has already been answered.' }
    vi.mocked(refundsApi.choose).mockRejectedValue(new ApiError({ ...refusal, error_code: 'ILLEGAL_TRANSITION' }, null))
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Send my answer' }))
    expect(await screen.findByText('This refund has already been answered.')).toBeInTheDocument()
  })

  it('shows a paid refund with its masked account and the transfer reference, and no form', async () => {
    vi.mocked(refundsApi.get).mockResolvedValue(
      refund({
        status: 'processed',
        awaiting_customer: false,
        customer_choice_at: '2026-12-02T10:00:00Z',
        amount_approved_ngn: '25000.00',
        payout_reference: 'TRF-778',
        processed_at: '2026-12-04T10:00:00Z',
        bank_details: { bank_name: 'Zenith Bank', account_number: '******6789', account_name: 'Ngozi Okonkwo' },
      }),
    )
    renderPage()
    expect(await screen.findByText('TRF-778')).toBeInTheDocument()
    expect(screen.getByText('Transfer to Zenith Bank ******6789')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Send my answer' })).not.toBeInTheDocument()
  })

  it('shows why a refund was not approved', async () => {
    vi.mocked(refundsApi.get).mockResolvedValue(
      refund({ status: 'rejected', awaiting_customer: false, rejection_reason: 'Already credited on ACM-INV-0002' }),
    )
    renderPage()
    expect(await screen.findByText('Already credited on ACM-INV-0002')).toBeInTheDocument()
  })

  it('links a claim compensation to its claim', async () => {
    vi.mocked(refundsApi.get).mockResolvedValue(
      refund({
        refund_type: 'damage_or_loss',
        billing_id: null,
        invoice_number: null,
        damage_claim_id: 'dc1',
        claim_reference: 'CLM-0042',
      }),
    )
    renderPage()
    expect((await screen.findByText('CLM-0042')).closest('a')).toHaveAttribute('href', '/my-claims/dc1')
  })

  it('shows missing/seized item reference and credit usage on applied_as_credit refunds', async () => {
    vi.mocked(refundsApi.get).mockResolvedValue(
      refund({
        status: 'applied_as_credit',
        awaiting_customer: false,
        customer_choice: 'credit_next_shipment',
        refund_type: 'missing_item',
        billing_id: null,
        invoice_number: null,
        missing_item_id: 'mi1',
        missing_item_reference: 'CTN-009',
        amount_approved_ngn: '25000.00',
        credit_applied_ngn: '10000.00',
      }),
    )
    renderPage()
    expect(await screen.findByText('CTN-009')).toBeInTheDocument()
    expect(screen.getByText('₦10,000 of ₦25,000')).toBeInTheDocument()
  })
})
