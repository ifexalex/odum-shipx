/**
 * The tenant list's saved views, health column, Offboarding view and CSV export (platform audit Phase 2a). Filters live
 * in the URL so the Overview's links open the list already filtered.
 */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformApi, type Tenant } from '../../api/tenantManagement'
import { PlatformTenantList } from './PlatformTenantList'

vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    platformApi: { ...original.platformApi, listTenants: vi.fn(), dashboard: vi.fn(), exportTenantsCsv: vi.fn() },
  }
})

function tenant(overrides: Partial<Tenant>): Tenant {
  return {
    id: 'aaaaaaaa-1111-1111-1111-111111111111',
    company_name: 'Acme Logistics',
    slug: 'acme',
    primary_contact_email: 'ops@acme.test',
    primary_contact_phone: null,
    subscription_tier: 'business',
    status: 'active',
    created_at: '2026-01-14T00:00:00Z',
    offboarded_at: null,
    reactivated_at: null,
    user_count: 4,
    users_limit: 50,
    health_score: 40,
    health_band: 'at_risk',
    health_factors: [{ key: 'inactivity', label: 'Inactive', impact: -40, detail: 'No activity for 41 days.' }],
    last_activity_at: '2026-10-18T09:00:00Z',
    containers_this_month: 7,
    storage_bytes: 3 * 1024 ** 3,
    ...overrides,
  }
}

function renderAt(entry: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <Routes>
          <Route path="/platform/tenants" element={<PlatformTenantList />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const lastParams = () => vi.mocked(platformApi.listTenants).mock.calls.at(-1)![0]!

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(platformApi.listTenants).mockResolvedValue({
    data: [tenant({})],
    meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
  } as never)
  vi.mocked(platformApi.dashboard).mockResolvedValue({
    tenants: { active_tenants: 1, suspended_tenants: 0, offboarded_tenants: 2, starter_tenants: 0, business_tenants: 1, enterprise_tenants: 0 },
    total_users: 4,
    total_containers: 7,
  })
})

describe('Tenant list views (Phase 2a)', () => {
  it('shows health with the factors that lowered it, and recent usage', async () => {
    renderAt('/platform/tenants')
    expect(await screen.findByText('40')).toBeInTheDocument()
    const health = screen.getByTitle(/Inactive \(-40\): No activity for 41 days\./)
    expect(within(health).getByText('At risk')).toBeInTheDocument()
    expect(screen.getByText('3.0 GB')).toBeInTheDocument()
  })

  it('opens filtered from an Overview link', async () => {
    renderAt('/platform/tenants?health=at_risk')
    await waitFor(() => expect(lastParams()).toMatchObject({ health: 'at_risk' }))
    renderAt('/platform/tenants?factor=limit_pressure')
    await waitFor(() => expect(lastParams()).toMatchObject({ factor: 'limit_pressure' }))
    expect(await screen.findByText(/near a plan limit/)).toBeInTheDocument()
  })

  it('the Offboarding view lists by deletion date with the export state', async () => {
    vi.mocked(platformApi.listTenants).mockResolvedValue({
      data: [tenant({ status: 'offboarded', offboarded_at: '2026-11-01T00:00:00Z', deletion_scheduled_at: '2027-01-30T00:00:00Z', export_status: 'completed' })],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as never)
    renderAt('/platform/tenants')
    await userEvent.click(await screen.findByRole('button', { name: /Offboarding/ }))
    await waitFor(() =>
      expect(lastParams()).toMatchObject({ status: 'offboarded', sort: 'deletion_scheduled_at', direction: 'asc' }),
    )
    expect(await screen.findByText('Data deleted')).toBeInTheDocument()
    expect(screen.getByText('Ready')).toBeInTheDocument()
  })

  it('sorts on the server', async () => {
    renderAt('/platform/tenants')
    await screen.findByText('40')
    await userEvent.click(screen.getByRole('button', { name: /More filters/ }))
    await userEvent.selectOptions(await screen.findByLabelText('Sort'), 'health_score')
    await waitFor(() => expect(lastParams()).toMatchObject({ sort: 'health_score', direction: 'asc' }))
  })

  it('exports the filters on screen as CSV', async () => {
    vi.mocked(platformApi.exportTenantsCsv).mockResolvedValue('Company\nAcme\n')
    const createObjectURL = vi.fn(() => 'blob:x')
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() }))
    renderAt('/platform/tenants?health=at_risk')
    await screen.findByText('40')
    await userEvent.click(screen.getByRole('button', { name: 'Export CSV' }))
    expect(platformApi.exportTenantsCsv).toHaveBeenCalledWith({ health: 'at_risk' })
    expect(createObjectURL).toHaveBeenCalled()
    vi.unstubAllGlobals()
  })
})
