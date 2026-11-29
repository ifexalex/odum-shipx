/**
 * Tenant 360 Overview tab (platform audit Phase 2b, C-10): health factors, usage, issues, suspensions and lifecycle.
 */
import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformApi, type TenantSummary } from '../../../api/tenantManagement'
import { withQuery } from '../../../test/queryWrapper'
import { OverviewTab } from './OverviewTab'

vi.mock('../../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../../api/tenantManagement')>()
  return { ...original, platformApi: { ...original.platformApi, metricSeries: vi.fn(), tenantSuspensions: vi.fn() } }
})

const TENANT_ID = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'

function summary(overrides: Partial<TenantSummary> = {}): TenantSummary {
  return {
    tenant: {
      id: TENANT_ID,
      company_name: 'Acme Logistics',
      slug: 'acme',
      status: 'active',
      subscription_tier: 'business',
      primary_contact_email: 'ops@acme.test',
      primary_contact_phone: null,
      created_at: '2026-01-14T00:00:00Z',
      offboarded_at: null,
      reactivated_at: null,
      deletion_scheduled_at: null,
      export_status: null,
    },
    health: {
      score: 70,
      band: 'watch',
      factors: [
        { key: 'usage_drop', label: 'Usage falling', impact: -20, detail: 'API calls down 60% on the previous 14 days.' },
        { key: 'limit_pressure', label: 'Near a plan limit', impact: -10, detail: 'Staff seats at 90% of the plan.' },
      ],
      computed_at: '2026-11-29T08:00:00Z',
    },
    usage: { staff_seats: 9, seat_limit: 10, containers_this_month: 4, storage_bytes: 0, last_activity_at: '2026-11-28T15:00:00Z' },
    primary_contact: { id: null, name: null, role: null, email: 'ops@acme.test', phone: null, source: 'tenant' },
    suspension: null,
    open_issues: [],
    timeline: [
      { id: 'e2', action: 'TENANT_SUSPENSION_SCHEDULED', at: '2026-11-20T10:00:00Z', actor_name: 'Tunde Bakare', category: 'non_payment', effective_at: '2026-11-27T09:00:00Z' },
      { id: 'e1', action: 'TENANT_CREATED', at: '2026-01-14T00:00:00Z', actor_name: null, category: null, effective_at: null },
    ],
    counts: { notes: 0, contacts: 0, impersonation_sessions: 0, open_approvals: 0 },
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(platformApi.metricSeries).mockImplementation(async (metric) => ({
    metric,
    tenant_id: TENANT_ID,
    points: [
      { date: '2026-11-28', value: metric === 'api_calls' ? 120 : 1 },
      { date: '2026-11-29', value: metric === 'api_calls' ? 80 : 2 },
    ],
  }))
  vi.mocked(platformApi.tenantSuspensions).mockResolvedValue([])
})

describe('OverviewTab', () => {
  it('lists every factor that lowered the health score', () => {
    render(withQuery(<OverviewTab summary={summary()} />))
    const factors = screen.getByRole('list', { name: 'What lowered the score' })
    expect(factors).toHaveTextContent('Usage falling')
    expect(factors).toHaveTextContent('Staff seats at 90% of the plan.')
    expect(screen.getByText('70')).toBeInTheDocument()
  })

  it('says when a tenant has not been scored yet', () => {
    render(withQuery(<OverviewTab summary={summary({ health: null })} />))
    expect(screen.getByText(/Not scored yet/)).toBeInTheDocument()
  })

  it('charts 90 days of this tenant\'s usage', async () => {
    render(withQuery(<OverviewTab summary={summary()} />))
    expect(await screen.findByText('Total 200')).toBeInTheDocument()
    expect(platformApi.metricSeries).toHaveBeenCalledWith('api_calls', 90, TENANT_ID)
    expect(platformApi.metricSeries).toHaveBeenCalledWith('containers_created', 90, TENANT_ID)
    expect(screen.getByText('9 of 10')).toBeInTheDocument()
  })

  it('shows open issues, or that there are none', () => {
    const { unmount } = render(withQuery(<OverviewTab summary={summary()} />))
    expect(screen.getByText('No open issues.')).toBeInTheDocument()
    unmount()
    render(
      withQuery(
        <OverviewTab
          summary={summary({
            open_issues: [{ kind: 'suspended', severity: 'error', label: 'Suspended: Non-payment', at: '2026-11-27T09:00:00Z' }],
          })}
        />,
      ),
    )
    expect(screen.getByText('Act now')).toBeInTheDocument()
    expect(screen.getByText(/Suspended: Non-payment/)).toBeInTheDocument()
  })

  it('tells the lifecycle in words, with who did it', () => {
    render(withQuery(<OverviewTab summary={summary()} />))
    expect(screen.getByText(/Suspension scheduled · Non-payment · for/)).toBeInTheDocument()
    expect(screen.getByText(/Tunde Bakare/)).toBeInTheDocument()
    expect(screen.getByText('Tenant created')).toBeInTheDocument()
  })

  it('lists past suspensions with their internal reason', async () => {
    vi.mocked(platformApi.tenantSuspensions).mockResolvedValue([
      {
        id: 's1',
        tenant_id: TENANT_ID,
        category: 'abuse',
        category_label: 'Abuse or misuse',
        reason: 'Bulk spam to customers',
        status: 'ended',
        effective_at: '2026-10-01T09:00:00Z',
        notify_tenant: true,
        requested_by_name: 'Tunde Bakare',
        requested_at: '2026-10-01T09:00:00Z',
        started_at: '2026-10-01T09:00:00Z',
        ended_at: '2026-10-03T09:00:00Z',
        ended_by_name: 'Ada',
        end_reason: 'lifted',
      },
    ])
    render(withQuery(<OverviewTab summary={summary()} />))
    expect(await screen.findByText('Bulk spam to customers')).toBeInTheDocument()
    expect(screen.getByText('Ended')).toBeInTheDocument()
  })

  it('falls back to the address on the tenant record for the primary contact', () => {
    render(withQuery(<OverviewTab summary={summary()} />))
    expect(screen.getByText('ops@acme.test')).toBeInTheDocument()
  })
})
