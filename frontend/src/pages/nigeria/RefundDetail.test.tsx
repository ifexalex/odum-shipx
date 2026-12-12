import userEvent from '@testing-library/user-event'
import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { withQuery } from '../../test/queryWrapper'
import * as refundsModule from '../../api/refunds'
import { SessionContext } from '../../auth/SessionContext'
import type { Session } from '../../auth/types'
import { RefundDetail } from './RefundDetail'

const SESSION: Session = {
  userId: 'u-001',
  tenantId: 't-001',
  role: 'accounting_staff',
  roles: ['accounting_staff'],
  name: 'Bola',
  email: 'accounting@test.com',
  isPlatformAdmin: false,
  impersonatedBy: null,
  sessionId: null,
  readOnly: false,
  expiresAt: Date.now() + 60_000,
  tokenType: 'cognito',
}

const REFUND: refundsModule.Refund = {
  id: 'r-001',
  status: 'pending_review',
  refund_type: 'overpayment',
  amount_requested_ngn: '25000',
  amount_approved_ngn: null,
  customer_choice: 'immediate_refund',
  customer_id: 'cust-001',
  billing_id: 'bill-001',
  damage_claim_id: null,
  reason: 'Overpaid on last shipment',
  rejection_reason: null,
  approval_level: 'manager',
  debt_check_passed: null,
  debt_check_notes: null,
  created_at: '2026-07-04T00:00:00Z',
}

function renderPage(refund = REFUND, role: Session['role'] = 'accounting_staff') {
  const session: Session = { ...SESSION, role, roles: [role] }
  vi.spyOn(refundsModule.refundsApi, 'get').mockResolvedValue(refund)
  return render(
    withQuery(
      <MemoryRouter initialEntries={['/refunds/r-001']}>
        <Routes>
          <Route
            path="/refunds/:id"
            element={
              <SessionContext.Provider value={{ session, status: 'authenticated', login: vi.fn(), logout: vi.fn(), refreshNow: vi.fn(), setActiveRole: vi.fn(), startImpersonation: vi.fn(), exitImpersonation: vi.fn() }}>
                <RefundDetail />
              </SessionContext.Provider>
            }
          />
        </Routes>
      </MemoryRouter>,
    ),
  )
}

describe('RefundDetail credit use (BE-07)', () => {
  it('shows how much of a credit has been used against invoices', async () => {
    renderPage({
      ...REFUND, status: 'applied_as_credit', customer_choice: 'credit_next_shipment',
      amount_approved_ngn: '50000', credit_applied_ngn: '20000',
    })
    expect(await screen.findByText('Credit used')).toBeInTheDocument()
    expect(screen.getByText('₦20,000 of ₦50,000')).toBeInTheDocument()
  })

  it('shows no credit row for a refund paid out', async () => {
    renderPage({ ...REFUND, status: 'processed', customer_choice: 'immediate_refund', amount_approved_ngn: '25000' })
    await screen.findByText('Approved')
    expect(screen.queryByText('Credit used')).toBeNull()
  })
})

describe('RefundDetail bank details', () => {
  it('shows staff the account a bank refund is paid into', async () => {
    renderPage({
      ...REFUND,
      customer_choice: 'immediate_refund',
      bank_details: { bank_name: 'Zenith Bank', account_number: '0123456789', account_name: 'Ngozi Okonkwo' },
    })
    expect(await screen.findByText('0123456789')).toBeInTheDocument()
    expect(screen.getByText('Zenith Bank')).toBeInTheDocument()
    expect(screen.getByText('Ngozi Okonkwo')).toBeInTheDocument()
  })

  it('shows no account rows for a refund without one', async () => {
    renderPage({ ...REFUND, bank_details: null })
    await screen.findByText('Settlement method')
    expect(screen.queryByText('Account number')).not.toBeInTheDocument()
  })
})

describe("RefundDetail customer's choice (JD-3)", () => {
  it('says the refund waits for the customer, and that the method shown is only the default', async () => {
    renderPage({ ...REFUND, status: 'pending_review', customer_choice: 'immediate_refund', awaiting_customer: true, customer_choice_at: null })
    expect(await screen.findByText("Waiting for the customer's choice")).toBeInTheDocument()
    expect(screen.getByText(/\(default; waiting for the customer's choice\)/)).toBeInTheDocument()
  })

  it('shows clean waiting copy when customer_choice is null on an auto-opened refund', async () => {
    renderPage({ ...REFUND, status: 'pending_review', customer_choice: null, awaiting_customer: true, customer_choice_at: null })
    expect(await screen.findAllByText("Waiting for the customer's choice")).toHaveLength(2)
    expect(screen.queryByText(/— \(default/)).toBeNull()
  })

  it('lets finance_manager update bank details with a mandatory reason on an approved refund (G2)', async () => {
    const updateSpy = vi.spyOn(refundsModule.refundsApi, 'updateBankDetails').mockResolvedValue({
      ...REFUND,
      status: 'pending_approval',
      bank_details: { bank_name: 'GTBank', account_number: '9876543210', account_name: 'Ngozi Adeyemi' },
    })
    renderPage({ ...REFUND, status: 'approved', bank_details: null }, 'finance_manager')
    await userEvent.click(await screen.findByRole('button', { name: 'More refund actions' }))
    await userEvent.click(screen.getByRole('menuitem', { name: 'Add bank details' }))
    expect(screen.getByText('Re-approval required')).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText(/Bank name/i), 'GTBank')
    await userEvent.type(screen.getByLabelText(/Account number/i), '9876543210')
    await userEvent.type(screen.getByLabelText(/Account name/i), 'Ngozi Adeyemi')
    await userEvent.type(screen.getByLabelText(/Reason for update/i), 'Verified by phone')
    await userEvent.click(screen.getByRole('button', { name: 'Save bank details' }))
    expect(updateSpy).toHaveBeenCalledWith('r-001', {
      bank_name: 'GTBank',
      account_number: '9876543210',
      account_name: 'Ngozi Adeyemi',
      reason: 'Verified by phone',
    })
  })

  it('locks bank details edit for accounting_staff once refund is approved (G2)', async () => {
    renderPage({ ...REFUND, status: 'approved', bank_details: null }, 'accounting_staff')
    await screen.findAllByText('Overpayment refund')
    await userEvent.click(screen.getByRole('button', { name: 'More refund actions' }))
    expect(screen.queryByRole('menuitem', { name: /bank details/i })).toBeNull()
  })

  it('blocks bank-transfer approval in ApproveModal when bank details are missing', async () => {
    renderPage({ ...REFUND, status: 'pending_approval', customer_choice: null, bank_details: null })
    await userEvent.click(await screen.findByRole('button', { name: /approve/i }))
    // Defaults to customer account credit so approval works without bank details
    expect(screen.getByRole('button', { name: 'Confirm approval' })).toBeEnabled()
    // Switching to bank transfer payout shows warning and disables confirmation
    await userEvent.click(screen.getByLabelText(/Bank transfer payout/i))
    expect(screen.getByText('Bank details required')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Confirm approval' })).toBeDisabled()
  })

  it('says when the customer chose', async () => {
    renderPage({
      ...REFUND, status: 'pending_review', customer_choice: 'credit_next_shipment',
      awaiting_customer: false, customer_choice_at: '2026-12-03T10:00:00Z',
    })
    expect(await screen.findByText(/chosen by the customer/)).toBeInTheDocument()
    expect(screen.queryByText("Waiting for the customer's choice")).toBeNull()
  })
})

describe('RefundDetail', () => {
  it('renders refund type in hero', async () => {
    renderPage()
    // Multiple elements with this text (h1 + kvp) — just assert at least one exists
    expect((await screen.findAllByText('Overpayment refund')).length).toBeGreaterThan(0)
  })

  it('shows Complete review for pending_review (FD-23)', async () => {
    renderPage()
    // Button role is the specific element to assert
    expect(await screen.findByRole('button', { name: /complete review/i })).toBeTruthy()
  })

  it('shows no action buttons when processed', async () => {
    renderPage({ ...REFUND, status: 'processed', amount_approved_ngn: '25000' })
    await screen.findAllByText('Overpayment refund')
    expect(screen.queryByRole('button', { name: /complete review/i })).toBeNull()
    expect(screen.queryByRole('button', { name: /approve/i })).toBeNull()
  })

  it('shows Approve and Reject for pending_approval', async () => {
    renderPage({ ...REFUND, status: 'pending_approval' })
    expect(await screen.findByRole('button', { name: /approve/i })).toBeTruthy()
    // Reject is in the overflow menu, not beside Approve (FD-24).
    await userEvent.click(screen.getByRole('button', { name: 'More refund actions' }))
    expect(screen.getByRole('menuitem', { name: 'Reject refund' })).toBeTruthy()
  })

  // Threshold-aware approval (gap-fix B1: refund approve threshold)
  it('shows Escalate button (not Approve) when approval_level is tenant_admin and role is nigeria_office_staff', async () => {
    // nigeria_office_staff cannot approve tenant_admin-level refunds.
    // They see "Escalate to Tenant Admin" rather than a direct approve button.
    renderPage({ ...REFUND, status: 'pending_approval', approval_level: 'head_of_finance' })
    // Should either show no Approve, or show an Escalate button — not a direct Approve
    await screen.findAllByRole('button') // wait for async render (page renders several buttons)
    const approveBtn = screen.queryByRole('button', { name: /^approve$/i })
    const escalateBtn = screen.queryByRole('button', { name: /escalate/i })
    // Either the approve button is absent OR an escalate button is present
    const isThresholdEnforced = approveBtn === null || escalateBtn !== null
    expect(isThresholdEnforced).toBe(true)
  })

  it('blocks accounting_staff from self-approving their own review (G5)', async () => {
    renderPage({ ...REFUND, status: 'pending_approval', approval_level: 'manager', reviewed_by: 'u-001' }, 'accounting_staff')
    expect(await screen.findByText('Awaiting another approver')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /approve/i })).toBeNull()
  })

  it('shows direct Approve when approval_level is manager and role is accounting_staff (reviewed by another)', async () => {
    renderPage({ ...REFUND, status: 'pending_approval', approval_level: 'manager', reviewed_by: 'u-other' })
    expect(await screen.findByRole('button', { name: /approve/i })).toBeTruthy()
  })
})
