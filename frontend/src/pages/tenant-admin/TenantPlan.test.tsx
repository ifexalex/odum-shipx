import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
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
    },
  ],
  pending_upgrade_request: null,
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

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <TenantPlan />
      </QueryClientProvider>,
    )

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
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <TenantPlan />
      </QueryClientProvider>,
    )
    expect(await screen.findByText(/^Your trial ends on /)).toBeInTheDocument()
    expect(screen.getByText('Trial ends')).toBeInTheDocument()
    expect(screen.queryByText('Next renewal')).toBeNull()
  })
})
