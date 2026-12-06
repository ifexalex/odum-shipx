import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { quotaApi, type TenantPlanSummary } from '../../api/tenantManagement'
import { TenantPlan } from './TenantPlan'

vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    quotaApi: {
      ...original.quotaApi,
      getMyPlan: vi.fn(),
      requestPlanUpgrade: vi.fn(),
      buyMessageCredits: vi.fn(),
      buyAddon: vi.fn(),
      cancelAddon: vi.fn(),
      setBillingCycle: vi.fn(),
      payInvoice: vi.fn(),
      verifyInvoicePayment: vi.fn(),
    },
  }
})

const PLAN: TenantPlanSummary = {
  tenant_id: 't1',
  company_name: 'Acme Freight',
  subscription_tier: 'starter',
  plan_name: 'Starter',
  plan_version: 1,
  price_minor: 9900,
  currency: 'USD',
  monthly_price_usd: 99,
  monthly_price_ngn: null,
  billing_cycle: 'monthly',
  renewal_date: '2026-12-15',
  subscription_status: 'active',
  trial_ends_at: null,
  limits: {
    users: { used: 4, max: 10 },
    containers_per_month: { used: 2, max: 5 },
    storage_gb: { used: 1.2, max: 5 },
  },
  period: '2026-11',
  api_calls: 1200,
  notifications: { sms_sent: 10, whatsapp_sent: 20, emails_sent: 30 },
  available_plans: [
    {
      tier: 'starter',
      name: 'Starter',
      version: 1,
      price_minor: 9900,
      currency: 'USD',
      billing_cycle: 'monthly',
      monthly_price_usd: 99,
      monthly_price_ngn: null,
      description: 'Starter plan',
      features: [],
      limits: { users: 10, containers_per_month: 5, storage_gb: 5 },
      is_current: true,
    },
    {
      tier: 'business',
      name: 'Business',
      version: 1,
      price_minor: 29900,
      currency: 'USD',
      billing_cycle: 'monthly',
      monthly_price_usd: 299,
      monthly_price_ngn: null,
      description: 'Business plan',
      features: [],
      limits: { users: 50, containers_per_month: 25, storage_gb: 25 },
      is_current: false,
    },
  ],
  invoices: [
    {
      id: 'SX-2026-00001',
      period: '01 Nov 2026 to 30 Nov 2026',
      amount_minor: 9900,
      currency: 'USD',
      amount_usd: 99,
      amount_ngn: null,
      status: 'overdue',
      issued_at: '2026-11-01',
      due_at: '2026-11-15',
      paid_at: null,
      invoice_id: 'a1b2c3d4-0000-4000-8000-000000000001',
      payable_online: false,
      source: 'manual',
      line_items: [],
    },
  ],
  pending_upgrade_request: null,
  message_credits: null,
  addons: null,
  billing: null,
}

function renderPlan(path = '/admin/plan'): void {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <MemoryRouter initialEntries={[path]}>
      <QueryClientProvider client={qc}>
        <TenantPlan />
      </QueryClientProvider>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('TenantPlan', () => {
  it('renders current plan, usage, and submits an upgrade request', async () => {
    vi.mocked(quotaApi.getMyPlan).mockResolvedValue(PLAN)
    vi.mocked(quotaApi.requestPlanUpgrade).mockResolvedValue({
      current_tier: 'starter',
      requested_tier: 'business',
      notes: 'Growing fast',
      status: 'requested',
      requested_by: 'u1',
      requested_by_name: 'Ada Admin',
      requested_at: '2026-11-28T00:00:00Z',
    })

    renderPlan()

    expect(await screen.findByText('4 / 10')).toBeInTheDocument()
    // The platform's recorded invoices, with their state (platform audit Phase 4a).
    expect(screen.getByText('SX-2026-00001')).toBeInTheDocument()
    expect(screen.getByText('Overdue')).toBeInTheDocument()
    expect(screen.getByText('An invoice is overdue')).toBeInTheDocument() // Phase 4b
    await userEvent.click(screen.getByRole('button', { name: /Request Business/i }))
    await userEvent.type(screen.getByLabelText(/Notes for the ShipX team/i), 'Growing fast')
    await userEvent.click(screen.getByRole('button', { name: /Send upgrade request/i }))

    await waitFor(() => {
      expect(quotaApi.requestPlanUpgrade).toHaveBeenCalledWith({
        requested_tier: 'business',
        notes: 'Growing fast',
      })
    })
  })

  it('says when a trial ends instead of a renewal date (platform audit Phase 4b)', async () => {
    vi.mocked(quotaApi.getMyPlan).mockResolvedValue({
      ...PLAN,
      subscription_status: 'trialing',
      trial_ends_at: '2026-12-20T12:00:00Z',
      renewal_date: null,
      invoices: [],
    })
    renderPlan()
    expect(await screen.findByText(/^Your trial ends on /)).toBeInTheDocument()
    expect(screen.getByText('Trial ends')).toBeInTheDocument()
    expect(screen.queryByText('Next renewal')).toBeNull()
  })

  describe('paying a ShipX invoice (migration 099)', () => {
    const NAIRA_INVOICE = {
      ...(PLAN.invoices[0] as (typeof PLAN.invoices)[number]),
      id: 'SX-2026-00042',
      amount_minor: 7_500_000,
      currency: 'NGN',
      amount_usd: null,
      amount_ngn: 75000,
      status: 'issued' as const,
      invoice_id: 'a1b2c3d4-0000-4000-8000-000000000042',
      payable_online: true,
      source: 'auto' as const,
    }

    it('offers Pay on an open naira invoice and redirects to Paystack, coming back to this page', async () => {
      const assign = vi.fn()
      Object.defineProperty(window, 'location', {
        value: { ...window.location, assign, origin: 'https://acme.shipx.co' },
        writable: true,
      })
      vi.mocked(quotaApi.getMyPlan).mockResolvedValue({ ...PLAN, invoices: [NAIRA_INVOICE] })
      vi.mocked(quotaApi.payInvoice).mockResolvedValue({
        authorization_url: 'https://checkout.paystack.com/sub1',
        reference: 'SUB-x.1',
        invoice_number: 'SX-2026-00042',
      })
      renderPlan()

      await userEvent.click(await screen.findByRole('button', { name: /^Pay /i }))
      await waitFor(() =>
        expect(quotaApi.payInvoice).toHaveBeenCalledWith(
          NAIRA_INVOICE.invoice_id,
          `https://acme.shipx.co/admin/plan?invoice=${NAIRA_INVOICE.invoice_id}`,
        ),
      )
      expect(assign).toHaveBeenCalledWith('https://checkout.paystack.com/sub1')
    })

    it('offers no Pay on a paid or non-naira invoice', async () => {
      vi.mocked(quotaApi.getMyPlan).mockResolvedValue(PLAN) // overdue USD, recorded by an admin
      renderPlan()
      await screen.findByText('SX-2026-00001')
      expect(screen.queryByRole('button', { name: /^Pay /i })).toBeNull()
    })

    it('confirms the payment once when Paystack sends the admin back', async () => {
      vi.mocked(quotaApi.getMyPlan).mockResolvedValue({ ...PLAN, invoices: [] })
      vi.mocked(quotaApi.verifyInvoicePayment).mockResolvedValue({ gateway_status: 'success', status: 'paid' })
      renderPlan(`/admin/plan?invoice=${NAIRA_INVOICE.invoice_id}&reference=SUB-${NAIRA_INVOICE.invoice_id}.0123456789`)

      await waitFor(() =>
        expect(quotaApi.verifyInvoicePayment).toHaveBeenCalledWith(
          NAIRA_INVOICE.invoice_id,
          `SUB-${NAIRA_INVOICE.invoice_id}.0123456789`,
        ),
      )
      expect(quotaApi.verifyInvoicePayment).toHaveBeenCalledTimes(1)
    })
  })

  describe('message credits (migration 100)', () => {
    const CREDITS = {
      balance: 320,
      pack_size: 1000,
      pack_price_minor: 2_500_000,
      overage_rate_minor: 2500,
      pending_overage_minor: 500_000,
      currency: 'NGN' as const,
    }

    it('shows the balance, the rate and overage waiting for the next invoice', async () => {
      vi.mocked(quotaApi.getMyPlan).mockResolvedValue({ ...PLAN, message_credits: CREDITS })
      renderPlan()
      expect(await screen.findByTestId('credit-balance')).toHaveTextContent('320')
      expect(screen.getByTestId('pending-overage')).toHaveTextContent('5,000')
      expect(screen.getByText(/never held back/i)).toBeInTheDocument()
    })

    it('buys a pack as an invoice and goes straight to paying it', async () => {
      const assign = vi.fn()
      Object.defineProperty(window, 'location', {
        value: { ...window.location, assign, origin: 'https://acme.shipx.co' },
        writable: true,
      })
      vi.mocked(quotaApi.getMyPlan).mockResolvedValue({ ...PLAN, message_credits: CREDITS })
      vi.mocked(quotaApi.buyMessageCredits).mockResolvedValue({
        invoice_id: 'pack-invoice-1',
        number: 'SX-2026-00100',
        amount_minor: 2_500_000,
        currency: 'NGN',
        credits: 1000,
      })
      vi.mocked(quotaApi.payInvoice).mockResolvedValue({
        authorization_url: 'https://checkout.paystack.com/pack',
        reference: 'SUB-x.1',
        invoice_number: 'SX-2026-00100',
      })
      renderPlan()

      await userEvent.click(await screen.findByRole('button', { name: /^Buy 1,000 for/i }))
      await waitFor(() => expect(quotaApi.buyMessageCredits).toHaveBeenCalledWith(1))
      await waitFor(() => expect(assign).toHaveBeenCalledWith('https://checkout.paystack.com/pack'))
      expect(quotaApi.payInvoice).toHaveBeenCalledWith(
        'pack-invoice-1',
        'https://acme.shipx.co/admin/plan?invoice=pack-invoice-1',
      )
    })
  })

  describe('add-ons (migration 101)', () => {
    const ADDONS = {
      offers: [
        {
          kind: 'extra_containers' as const,
          unit_price_minor: 1_400_000,
          recurring: false,
          dimension: 'containers_per_month' as const,
          max_quantity: 50,
          currency: 'NGN' as const,
        },
        {
          kind: 'extra_seats' as const,
          unit_price_minor: 1_000_000,
          recurring: true,
          dimension: 'users' as const,
          max_quantity: 5,
          currency: 'NGN' as const,
        },
      ],
      held: [
        {
          id: 'addon-1',
          kind: 'extra_seats' as const,
          quantity: 2,
          unit_price_minor: 1_000_000,
          recurring: true,
          status: 'active' as const,
          starts_on: '2026-12-06',
          ends_on: null,
        },
      ],
    }

    it('buys a seat as an invoice and goes to paying it', async () => {
      const assign = vi.fn()
      Object.defineProperty(window, 'location', {
        value: { ...window.location, assign, origin: 'https://acme.shipx.co' },
        writable: true,
      })
      vi.mocked(quotaApi.getMyPlan).mockResolvedValue({ ...PLAN, addons: ADDONS })
      vi.mocked(quotaApi.buyAddon).mockResolvedValue({
        invoice_id: 'seat-inv',
        number: 'SX-2026-00101',
        addon_id: 'a2',
        amount_minor: 1_000_000,
        currency: 'NGN',
      })
      vi.mocked(quotaApi.payInvoice).mockResolvedValue({
        authorization_url: 'https://checkout.paystack.com/seat',
        reference: 'SUB-x.1',
        invoice_number: 'SX-2026-00101',
      })
      renderPlan()

      await userEvent.click(await screen.findByRole('button', { name: 'Add a seat' }))
      await waitFor(() => expect(quotaApi.buyAddon).toHaveBeenCalledWith('extra_seats', 1))
      await waitFor(() => expect(assign).toHaveBeenCalledWith('https://checkout.paystack.com/seat'))
    })

    it('stops recurring seats at the period end', async () => {
      vi.mocked(quotaApi.getMyPlan).mockResolvedValue({ ...PLAN, addons: ADDONS })
      vi.mocked(quotaApi.cancelAddon).mockResolvedValue({ id: 'addon-1', ends_on: '2027-01-14' })
      renderPlan()

      expect(await screen.findByTestId('held-addon')).toHaveTextContent('2 extra seats')
      await userEvent.click(screen.getByRole('button', { name: 'Stop at period end' }))
      await waitFor(() => expect(quotaApi.cancelAddon).toHaveBeenCalledWith('addon-1'))
    })

    it('shows nothing on a plan with no add-ons to buy and none held', async () => {
      vi.mocked(quotaApi.getMyPlan).mockResolvedValue({ ...PLAN, addons: { offers: [], held: [] } })
      renderPlan()
      await screen.findByText('SX-2026-00001')
      expect(screen.queryByText('Add-ons')).toBeNull()
    })
  })

  describe('paying ahead (migration 102)', () => {
    const BILLING = {
      billing_cycle: 'monthly' as const,
      pending_billing_cycle: null,
      options: [
        { cycle: 'monthly' as const, price_minor: 7_500_000, saving_minor: 0 },
        { cycle: 'quarterly' as const, price_minor: 20_250_000, saving_minor: 2_250_000 },
        { cycle: 'annual' as const, price_minor: 75_000_000, saving_minor: 15_000_000 },
      ],
      currency: 'NGN' as const,
    }

    it('shows the savings and asks to pay yearly from the next period', async () => {
      vi.mocked(quotaApi.getMyPlan).mockResolvedValue({ ...PLAN, billing: BILLING })
      vi.mocked(quotaApi.setBillingCycle).mockResolvedValue({ billing_cycle: 'monthly', pending_billing_cycle: 'annual' })
      renderPlan()

      expect(await screen.findByTestId('cycle-annual')).toHaveTextContent('Save ₦150,000')
      expect(screen.getByTestId('cycle-monthly')).toHaveTextContent('Current')
      await userEvent.click(screen.getByRole('button', { name: 'Switch to yearly' }))
      await waitFor(() => expect(quotaApi.setBillingCycle).toHaveBeenCalledWith('annual'))
    })

    it('says a pending switch starts next period, and offers to keep the current cycle', async () => {
      vi.mocked(quotaApi.getMyPlan).mockResolvedValue({ ...PLAN, billing: { ...BILLING, pending_billing_cycle: 'annual' } })
      renderPlan()
      expect(await screen.findByTestId('cycle-annual')).toHaveTextContent('From next period')
      expect(screen.getByRole('button', { name: 'Keep paying this way' })).toBeInTheDocument()
    })
  })
})

