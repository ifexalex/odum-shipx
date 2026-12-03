/**
 * Platform onboarding queue — lists shipping-company leads, filters by status,
 * and Provision hands a lead to CreateTenantPage (pre-fill via router state).
 * Platform audit Phase 5b (C-27): the pipeline's numbers, owner and age per lead, and owner, next step and notes.
 */
import type { JSX } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformApi, type OnboardingRequest } from '../../api/tenantManagement'
import { OnboardingRequests } from './OnboardingRequests'

vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    platformApi: {
      ...original.platformApi,
      listOnboardingRequests: vi.fn(),
      updateOnboardingRequest: vi.fn(),
      getOnboardingRequest: vi.fn(),
      onboardingPipeline: vi.fn(),
      addOnboardingNote: vi.fn(),
    },
  }
})
vi.mock('../../hooks/usePlatformSecurity', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../hooks/usePlatformSecurity')>()
  return { ...original, usePlatformAdmins: () => ({ data: [{ id: 'pu-ada', name: 'Ada Nwachukwu', status: 'active' }] }) }
})

function lead(overrides: Partial<OnboardingRequest>): OnboardingRequest {
  return {
    id: 'req-0001',
    company_name: 'Acme Freight',
    contact_name: 'Ada Obi',
    contact_email: 'ada@acme.com',
    contact_phone: null,
    origin_country: 'China',
    destination_country: 'Nigeria',
    monthly_volume: null,
    notes: null,
    status: 'new',
    rejection_reason: null,
    tenant_id: null,
    created_at: '2026-10-10T00:00:00Z',
    ...overrides,
  }
}

const LEADS = [
  lead({ id: 'req-new', company_name: 'Acme Freight', status: 'new', hours_in_stage: 72, owner_name: null }),
  lead({ id: 'req-done', company_name: 'Eze Logistics', status: 'provisioned' }),
]

const PIPELINE = {
  window_days: 90,
  stages: [
    { status: 'new' as const, open: 1, unowned: 1, median_days_in_stage: 3, median_days_spent: null },
    { status: 'contacted' as const, open: 0, unowned: 0, median_days_in_stage: null, median_days_spent: 2 },
    { status: 'approved' as const, open: 0, unowned: 0, median_days_in_stage: null, median_days_spent: null },
  ],
  received: 4,
  provisioned: 3,
  rejected: 1,
  conversion_rate: 75,
  median_days_to_provision: 12,
}

// Surfaces the router state CreateTenantPage would receive on Provision.
function CreateTenantProbe(): JSX.Element {
  const state = useLocation().state as { lead?: OnboardingRequest } | null
  return <div>Create tenant for {state?.lead?.company_name ?? 'nobody'}</div>
}

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={['/platform/onboarding-requests']}>
        <Routes>
          <Route path="/platform/onboarding-requests" element={<OnboardingRequests />} />
          <Route path="/platform/tenants/new" element={<CreateTenantProbe />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('OnboardingRequests', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(platformApi.listOnboardingRequests).mockResolvedValue(LEADS)
    vi.mocked(platformApi.onboardingPipeline).mockResolvedValue(PIPELINE)
    vi.mocked(platformApi.getOnboardingRequest).mockResolvedValue({ ...LEADS[0]!, team_notes: [], stages: [] })
  })

  it('lists leads and offers actions only on open ones', async () => {
    renderPage()
    expect(await screen.findByText('Acme Freight')).toBeInTheDocument()
    expect(screen.getByText('Eze Logistics')).toBeInTheDocument()

    const newRow = screen.getByText('Acme Freight').closest('tr')!
    expect(within(newRow).getByRole('button', { name: /provision/i })).toBeInTheDocument()
    expect(within(newRow).getByRole('button', { name: /mark contacted/i })).toBeInTheDocument()

    // A provisioned lead is terminal — no row actions.
    const doneRow = screen.getByText('Eze Logistics').closest('tr')!
    expect(within(doneRow).queryByRole('button', { name: /provision/i })).toBeNull()
  })

  it('Provision carries the lead to CreateTenantPage via router state', async () => {
    renderPage()
    const newRow = (await screen.findByText('Acme Freight')).closest('tr')!
    await userEvent.click(within(newRow).getByRole('button', { name: /provision/i }))
    expect(await screen.findByText('Create tenant for Acme Freight')).toBeInTheDocument()
  })

  it('rejects a lead with a reason', async () => {
    vi.mocked(platformApi.updateOnboardingRequest).mockResolvedValue({ ...lead({ status: 'rejected' }), team_notes: [], stages: [] })
    renderPage()
    const newRow = (await screen.findByText('Acme Freight')).closest('tr')!
    await userEvent.click(within(newRow).getByRole('button', { name: /reject/i }))

    await userEvent.type(screen.getByLabelText('Reason', { exact: false, selector: 'input' }), 'Out of corridor')
    await userEvent.click(screen.getByRole('button', { name: /reject request/i }))

    expect(platformApi.updateOnboardingRequest).toHaveBeenCalledWith('req-new', { status: 'rejected', rejection_reason: 'Out of corridor' })
  })

  it('shows the pipeline, each lead\u2019s age, and conversion (Phase 5b)', async () => {
    renderPage()
    expect(await screen.findByText('75%')).toBeInTheDocument()
    expect(screen.getByText(/3 provisioned · 1 rejected · 4 received · median 12 d to provision/)).toBeInTheDocument()
    expect(screen.getByText(/1 without an owner/)).toBeInTheDocument()
    const row = screen.getByText('Acme Freight').closest('tr')!
    expect(within(row).getByText('3 d')).toBeInTheDocument()
    expect(within(row).getByText('No owner')).toBeInTheDocument()
  })

  it('sets an owner and adds a note from the lead (Phase 5b)', async () => {
    vi.mocked(platformApi.getOnboardingRequest).mockResolvedValue({
      ...LEADS[0]!,
      team_notes: [{ id: 'n1', body: 'Called once', created_at: '2026-11-30T10:00:00Z', author_name: 'Ada Nwachukwu' }],
      stages: [{ status: 'new', entered_at: '2026-11-28T10:00:00Z', left_at: null }],
    })
    vi.mocked(platformApi.updateOnboardingRequest).mockResolvedValue({ ...LEADS[0]!, team_notes: [], stages: [] })
    vi.mocked(platformApi.addOnboardingNote).mockResolvedValue({ request_id: 'req-new', team_notes: [] })
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Inspect Acme Freight' }))
    expect(await screen.findByText('Called once')).toBeInTheDocument()
    await userEvent.selectOptions(screen.getByLabelText('Owner'), 'pu-ada')
    expect(platformApi.updateOnboardingRequest).toHaveBeenCalledWith('req-new', { owner_id: 'pu-ada' })
    await userEvent.type(screen.getByLabelText(/Add a note/), 'Sent pricing')
    await userEvent.click(screen.getByRole('button', { name: 'Add note' }))
    expect(platformApi.addOnboardingNote).toHaveBeenCalledWith('req-new', 'Sent pricing')
  })
})
