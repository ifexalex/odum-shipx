/**
 * The platform tenant page (Tenant 360, platform audit Phase 2b): the offboarding data export card (audit BE-10), the
 * tabs that read through hooks, the header built from the summary, and structured suspension.
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../api/client'
import { platformApi, type OffboardingExport, type Tenant, type TenantSummary, type TenantSuspension } from '../../api/tenantManagement'
import { useSession } from '../../auth/useSession'
import { withQuery } from '../../test/queryWrapper'
import { PlatformTenantDetail } from './PlatformTenantDetail'

vi.mock('../../auth/useSession')
// The caller's platform role (Phase 1): an owner unless a test says otherwise.
const canPlatform = vi.hoisted(() => ({ value: true }))
// Whether this deployment offers support sessions (impersonation audit Phase 3, IMD-6: Azure only).
const supportAvailable = vi.hoisted(() => ({ value: true }))
vi.mock('../../hooks/usePlatformSecurity', () => ({
  useCanPlatform: () => canPlatform.value,
  usePlatformMe: () => ({ data: { id: 'me', role: 'owner', support_sessions_available: supportAvailable.value } }),
}))
vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    platformApi: {
      ...original.platformApi,
      getTenant: vi.fn(),
      tenantUsers: vi.fn(),
      tenantConfig: vi.fn(),
      auditLog: vi.fn(),
      offboardingExport: vi.fn(),
      queueOffboardingExport: vi.fn(),
      offboardingExportLink: vi.fn(),
      updateTenant: vi.fn(),
      reactivateTenant: vi.fn(),
      offboardTenant: vi.fn(),
      tenantSummary: vi.fn(),
      metricSeries: vi.fn(),
      tenantSuspensions: vi.fn(),
      suspendTenant: vi.fn(),
      cancelScheduledSuspension: vi.fn(),
      tenantNotes: vi.fn(),
      tenantContacts: vi.fn(),
      impersonationSessions: vi.fn(),
    },
  }
})

const TENANT: Tenant = {
  id: 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
  company_name: 'Acme Logistics',
  slug: 'acme',
  primary_contact_email: 'ops@acme.test',
  primary_contact_phone: null,
  subscription_tier: 'business',
  status: 'offboarded',
  created_at: '2026-01-14T00:00:00Z',
  offboarded_at: '2026-11-01T09:00:00Z',
  reactivated_at: null,
}

function exportInfo(overrides: Partial<OffboardingExport>): OffboardingExport {
  return {
    tenant_status: 'offboarded',
    status: 'completed',
    export_id: 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',
    requested_at: '2026-11-01T09:00:00Z',
    completed_at: '2026-11-01T10:00:00Z',
    size_bytes: 2_621_440,
    sha256: 'c'.repeat(64),
    row_count: 18_250,
    attempts: 1,
    max_attempts: 3,
    retrying: false,
    can_queue: false,
    deletion_scheduled_at: '2026-01-30T09:00:00Z',
    ...overrides,
  }
}

function suspension(overrides: Partial<TenantSuspension> = {}): TenantSuspension {
  return {
    id: 's1',
    tenant_id: TENANT.id,
    category: 'non_payment',
    category_label: 'Non-payment',
    reason: 'Invoice 12 unpaid',
    status: 'scheduled',
    effective_at: '2026-12-06T09:00:00Z',
    notify_tenant: true,
    requested_by_name: 'Tunde Bakare',
    requested_at: '2026-11-29T09:00:00Z',
    started_at: null,
    ended_at: null,
    ended_by_name: null,
    end_reason: null,
    ...overrides,
  }
}

function summaryFor(tenant: Tenant, overrides: Partial<TenantSummary> = {}): TenantSummary {
  return {
    tenant: { ...tenant, deletion_scheduled_at: null, export_status: null },
    health: {
      score: 60,
      band: 'watch',
      factors: [{ key: 'inactivity', label: 'Inactive', impact: -40, detail: 'No activity in the last 30 days.' }],
      computed_at: '2026-11-29T08:00:00Z',
    },
    usage: { staff_seats: 4, seat_limit: 10, containers_this_month: 2, storage_bytes: 0, last_activity_at: null },
    primary_contact: { id: 'c1', name: 'Ada Obi', role: 'owner', email: 'ada@acme.test', phone: null, source: 'contact' },
    suspension: null,
    open_issues: [],
    timeline: [{ id: 'e1', action: 'TENANT_CREATED', at: '2026-01-14T00:00:00Z', actor_name: 'Tunde Bakare', category: null, effective_at: null }],
    counts: { notes: 0, contacts: 1, impersonation_sessions: 0, open_approvals: 0 },
    ...overrides,
  }
}

function renderPage(tenant: Tenant = TENANT, summary: TenantSummary = summaryFor(tenant)) {
  vi.mocked(platformApi.getTenant).mockResolvedValue(tenant)
  vi.mocked(platformApi.tenantSummary).mockResolvedValue(summary)
  return render(
    withQuery(
      <MemoryRouter initialEntries={[`/platform/tenants/${tenant.id}`]}>
        <Routes>
          <Route path="/platform/tenants/:id" element={<PlatformTenantDetail />} />
        </Routes>
      </MemoryRouter>,
    ),
  )
}

const assign = vi.fn()

beforeEach(() => {
  vi.clearAllMocks()
  canPlatform.value = true
  supportAvailable.value = true
  vi.mocked(useSession).mockReturnValue({ startImpersonation: vi.fn() } as unknown as ReturnType<typeof useSession>)
  vi.stubGlobal('location', { ...window.location, assign })
  vi.mocked(platformApi.metricSeries).mockResolvedValue({ metric: 'api_calls', tenant_id: TENANT.id, points: [] })
  vi.mocked(platformApi.tenantSuspensions).mockResolvedValue([])
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('PlatformTenantDetail data export (BE-10)', () => {
  it('shows a ready archive with its size, records, checksum and deletion date', async () => {
    vi.mocked(platformApi.offboardingExport).mockResolvedValue(exportInfo({}))
    renderPage()
    expect(await screen.findByText('Ready')).toBeInTheDocument()
    expect(screen.getByText('2.5 MB')).toBeInTheDocument()
    expect(screen.getByText('18,250')).toBeInTheDocument()
    expect(screen.getByText('c'.repeat(64))).toBeInTheDocument()
    expect(screen.getByText('Data deleted on')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Queue export' })).toBeNull()
  })

  it('downloads through a fresh link, not a stored one', async () => {
    vi.mocked(platformApi.offboardingExport).mockResolvedValue(exportInfo({}))
    vi.mocked(platformApi.offboardingExportLink).mockResolvedValue({
      download_url: 'https://storage.test/signed?sig=1',
      expires_at: '2026-11-17T12:05:00Z',
      filename: 'shipx-export-acme-20261101.zip',
      size_bytes: 2_621_440,
      sha256: 'c'.repeat(64),
    })
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Download archive' }))
    expect(platformApi.offboardingExportLink).toHaveBeenCalledWith(TENANT.id)
    expect(assign).toHaveBeenCalledWith('https://storage.test/signed?sig=1')
  })

  it('says why a download could not start', async () => {
    vi.mocked(platformApi.offboardingExport).mockResolvedValue(exportInfo({}))
    vi.mocked(platformApi.offboardingExportLink).mockRejectedValue(
      new ApiError({ type: 'about:blank', title: 'x', status: 422, detail: 'The export is not ready yet.', error_code: 'BUSINESS_RULE_VIOLATION' }, null),
    )
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Download archive' }))
    expect(await screen.findByText('The export is not ready yet.')).toBeInTheDocument()
    expect(assign).not.toHaveBeenCalled()
  })

  it('says a queued export runs within the hour and offers no download', async () => {
    vi.mocked(platformApi.offboardingExport).mockResolvedValue(
      exportInfo({ status: 'pending', completed_at: null, size_bytes: null, sha256: null, row_count: null, attempts: 0 }),
    )
    renderPage()
    expect(await screen.findByText('Queued')).toBeInTheDocument()
    expect(screen.getByText(/runs within the hour/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Download archive' })).toBeNull()
  })

  it('says a failed attempt is being retried', async () => {
    vi.mocked(platformApi.offboardingExport).mockResolvedValue(
      exportInfo({ status: 'failed', retrying: true, attempts: 1, completed_at: null, size_bytes: null, sha256: null, row_count: null }),
    )
    renderPage()
    expect(await screen.findByText('Attempt 1 of 3 failed. It is tried again within the hour.')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Queue export' })).toBeNull()
  })

  it('lets an admin queue an export that gave up, or one that was never queued', async () => {
    vi.mocked(platformApi.offboardingExport).mockResolvedValue(
      exportInfo({ status: 'none', export_id: null, completed_at: null, size_bytes: null, sha256: null, row_count: null, can_queue: true }),
    )
    vi.mocked(platformApi.queueOffboardingExport).mockResolvedValue(exportInfo({ status: 'pending' }))
    renderPage()
    expect(await screen.findByText('Not queued')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Queue export' }))
    expect(platformApi.queueOffboardingExport).toHaveBeenCalledWith(TENANT.id)
  })

  it('shows no export card for a tenant that has not been offboarded', async () => {
    renderPage({ ...TENANT, status: 'active', offboarded_at: null })
    expect(await screen.findByText('Tenant details')).toBeInTheDocument()
    expect(screen.queryByText('Data export')).toBeNull()
    expect(platformApi.offboardingExport).not.toHaveBeenCalled()
  })
})

describe('PlatformTenantDetail tabs read through hooks (FE-05)', () => {
  it('loads the Users, Configuration and Audit tabs', async () => {
    vi.mocked(platformApi.offboardingExport).mockResolvedValue(exportInfo({}))
    vi.mocked(platformApi.tenantUsers).mockResolvedValue([
      { id: 'u1', email: 'ada@acme.test', full_name: 'Ada Obi', role: 'tenant_admin', status: 'active', locale: 'en' },
    ] as Awaited<ReturnType<typeof platformApi.tenantUsers>>)
    vi.mocked(platformApi.tenantConfig).mockResolvedValue({ branding: { primary_color: '#123456' } })
    vi.mocked(platformApi.auditLog).mockResolvedValue({
      data: [{ id: 'a1', action: 'TENANT_EXPORT_LINK_ISSUED', created_at: '2026-11-17T12:00:00Z', ip_address: '203.0.113.9' }],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as Awaited<ReturnType<typeof platformApi.auditLog>>)
    renderPage()

    await userEvent.click(await screen.findByRole('tab', { name: 'Users & access' }))
    expect(await screen.findByText('Ada Obi')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('tab', { name: 'Configuration' }))
    expect(await screen.findByText('#123456')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('tab', { name: 'Audit log' }))
    expect(await screen.findByText('TENANT EXPORT LINK ISSUED')).toBeInTheDocument()
    expect(platformApi.auditLog).toHaveBeenCalledWith({ tenant_id: TENANT.id, limit: 50 })
  })
})

describe('PlatformTenantDetail edit and reactivate (PA-09)', () => {
  it('changes a tenant\'s plan, sending only what changed', async () => {
    const active = { ...TENANT, status: 'active' as const, offboarded_at: null }
    vi.mocked(platformApi.updateTenant).mockResolvedValue({ ...active, subscription_tier: 'enterprise' })
    renderPage(active)
    await userEvent.click(await screen.findByRole('button', { name: 'More tenant actions' }))
    await userEvent.click(await screen.findByText('Edit tenant'))
    await userEvent.selectOptions(screen.getByLabelText('Plan'), 'enterprise')
    expect(screen.getByText(/limits apply at once/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Save changes' }))
    expect(platformApi.updateTenant).toHaveBeenCalledWith(TENANT.id, { subscription_tier: 'enterprise' })
  })

  it('reactivates an offboarded tenant and lists what to tell them', async () => {
    vi.mocked(platformApi.offboardingExport).mockResolvedValue(exportInfo({}))
    vi.mocked(platformApi.reactivateTenant).mockResolvedValue({
      tenant: { ...TENANT, status: 'active', reactivated_at: '2026-11-28T10:00:00Z' },
      notices: ['CONSENT_REVERIFICATION_REQUIRED: Tenant admin must re-verify consent from all users under the new agreement.'],
    })
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Reactivate tenant' }))
    const confirm = await screen.findAllByRole('button', { name: 'Reactivate tenant' })
    await userEvent.click(confirm.at(-1)!)
    expect(platformApi.reactivateTenant).toHaveBeenCalledWith(TENANT.id)
    expect(await screen.findByText('Tenant admin must re-verify consent from all users under the new agreement.')).toBeInTheDocument()
  })
})

describe('PlatformTenantDetail offboarding through two-person approval (Phase 1)', () => {
  const active = { ...TENANT, status: 'active' as const, offboarded_at: null }

  it('asks for the slug, sends it with the reason, and says the request awaits approval', async () => {
    vi.mocked(platformApi.offboardTenant).mockResolvedValue({
      outcome: 'pending_approval',
      approval: { id: 'ap-1' } as never,
    })
    renderPage(active)
    await userEvent.click(await screen.findByRole('button', { name: 'More tenant actions' }))
    await userEvent.click(await screen.findByText('Offboard tenant'))
    await userEvent.type(screen.getByLabelText(/Reason/), 'Contract ended')
    const submit = screen.getByRole('button', { name: 'Offboard permanently' })
    expect(submit).toBeDisabled()
    await userEvent.type(screen.getByLabelText(/Type acme to confirm/), 'acme')
    await userEvent.click(submit)
    expect(platformApi.offboardTenant).toHaveBeenCalledWith(TENANT.id, 'Contract ended', 'acme')
    expect(await screen.findByText(/Another platform admin must approve it within 24 hours/)).toBeInTheDocument()
  })

  it('offers no lifecycle actions to a role that cannot use them', async () => {
    canPlatform.value = false
    renderPage(active)
    expect(await screen.findByText('Acme Logistics')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'More tenant actions' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Impersonate' })).toBeNull()
  })
})

describe('Impersonate on Tenant 360 (impersonation audit Phase 3, IMD-6)', () => {
  const active = { ...TENANT, status: 'active' as const, offboarded_at: null }

  it('offers a support session where the deployment supports one', async () => {
    renderPage(active)
    expect(await screen.findByRole('button', { name: 'Impersonate' })).toBeInTheDocument()
  })

  it('hides it where the deployment does not (AWS)', async () => {
    supportAvailable.value = false
    renderPage(active)
    expect(await screen.findByText('Acme Logistics')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Impersonate' })).toBeNull()
  })
})

describe('Tenant 360 header and structured suspension (Phase 2b)', () => {
  const active = { ...TENANT, status: 'active' as const, offboarded_at: null }

  it('shows the health score, the primary contact and the factors behind the score', async () => {
    renderPage(active)
    expect(await screen.findByText('Health 60')).toBeInTheDocument()
    expect(screen.getByText('acme · Ada Obi')).toBeInTheDocument()
    expect(screen.getByRole('list', { name: 'What lowered the score' })).toHaveTextContent('No activity in the last 30 days.')
    expect(screen.getByText(/Tenant created/)).toBeInTheDocument()
  })

  it('warns about a scheduled suspension and cancels it', async () => {
    vi.mocked(platformApi.cancelScheduledSuspension).mockResolvedValue(suspension({ status: 'cancelled' }))
    renderPage(active, summaryFor(active, { suspension: suspension() }))
    expect(await screen.findByText(/Suspension scheduled for/)).toBeInTheDocument()
    expect(screen.getByText(/Non-payment, requested by Tunde Bakare/)).toBeInTheDocument()
    // A second suspension cannot be started while one is scheduled.
    await userEvent.click(screen.getByRole('button', { name: 'More tenant actions' }))
    expect(screen.queryByText('Suspend tenant')).toBeNull()
    await userEvent.keyboard('{Escape}')
    await userEvent.click(screen.getByRole('button', { name: 'Cancel the suspension' }))
    expect(platformApi.cancelScheduledSuspension).toHaveBeenCalledWith(TENANT.id)
  })

  it('suspends with a category from the overflow menu', async () => {
    vi.mocked(platformApi.suspendTenant).mockResolvedValue({
      tenant: { ...active, status: 'suspended' },
      suspension: suspension({ status: 'active', category: 'abuse', category_label: 'Abuse or misuse' }),
    })
    renderPage(active)
    await userEvent.click(await screen.findByRole('button', { name: 'More tenant actions' }))
    await userEvent.click(await screen.findByText('Suspend tenant'))
    await userEvent.selectOptions(screen.getByLabelText('Reason category'), 'abuse')
    await userEvent.type(screen.getByRole('textbox', { name: /^Reason/ }), 'Bulk spam to customers')
    await userEvent.click(screen.getByRole('button', { name: 'Suspend now' }))
    expect(platformApi.suspendTenant).toHaveBeenCalledWith(TENANT.id, {
      category: 'abuse',
      reason: 'Bulk spam to customers',
      notify_tenant: true,
    })
    expect(await screen.findByRole('button', { name: 'Lift suspension' })).toBeInTheDocument()
  })

  it('still shows the page when the summary cannot load', async () => {
    vi.mocked(platformApi.tenantSummary).mockRejectedValue(new ApiError({ type: 'about:blank', title: 'x', status: 503, detail: 'Try again shortly.', error_code: 'SERVICE_UNAVAILABLE' }, null))
    vi.mocked(platformApi.getTenant).mockResolvedValue(active)
    render(
      withQuery(
        <MemoryRouter initialEntries={[`/platform/tenants/${TENANT.id}`]}>
          <Routes>
            <Route path="/platform/tenants/:id" element={<PlatformTenantDetail />} />
          </Routes>
        </MemoryRouter>,
      ),
    )
    expect(await screen.findByText("Couldn't load the overview")).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Support' })).toBeInTheDocument()
  })
})
