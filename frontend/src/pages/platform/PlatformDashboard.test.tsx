/**
 * The platform Overview (platform audit Phase 2a, C-07, C-09): KPIs and the needs-attention queue from one call, each
 * linking to the filtered list behind it; trends; recent activity; quick actions.
 */
import type { JSX } from 'react'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformApi, type PlatformOverview } from '../../api/tenantManagement'
import { withQuery } from '../../test/queryWrapper'
import { PlatformDashboard } from './PlatformDashboard'

vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return { ...original, platformApi: { ...original.platformApi, overview: vi.fn(), auditLog: vi.fn() } }
})

function overview(overrides: Partial<PlatformOverview> = {}): PlatformOverview {
  return {
    generated_at: '2026-11-28T10:00:00Z',
    kpis: {
      active_tenants: 10,
      suspended_tenants: 2,
      offboarded_tenants: 1,
      at_risk_tenants: 3,
      open_leads: 4,
      open_approvals: 1,
      staff_seats: 142,
      containers_30d: 80,
      api_calls_30d: 9000,
      failed_jobs: 1,
    },
    attention: [
      { rule: 'at_risk', label: 'Tenants at risk', count: 3, link: '/platform/tenants?health=at_risk' },
      { rule: 'limit_pressure', label: 'Tenants at 90% or more of a plan limit', count: 0, link: '/platform/tenants?factor=limit_pressure' },
      {
        rule: 'failed_jobs',
        label: 'Scheduled jobs whose last run failed',
        count: 1,
        link: null,
        items: [{ job: 'data_cleanup', started_at: '2026-11-28T02:00:00Z' }],
      },
    ],
    trends: [
      { date: '2026-11-27', api_calls: 100, containers_created: 2, messages_failed: 0, active_tenants: 8 },
      { date: '2026-11-28', api_calls: 150, containers_created: 3, messages_failed: 1, active_tenants: 9 },
    ],
    ...overrides,
  }
}

function Where(): JSX.Element {
  const location = useLocation()
  return <div data-testid="where">{`${location.pathname}${location.search}`}</div>
}

function renderPage() {
  return render(
    withQuery(
      <MemoryRouter initialEntries={['/platform/dashboard']}>
        <Routes>
          <Route path="/platform/dashboard" element={<PlatformDashboard />} />
          <Route path="*" element={<Where />} />
        </Routes>
      </MemoryRouter>,
    ),
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(platformApi.overview).mockResolvedValue(overview())
  vi.mocked(platformApi.auditLog).mockResolvedValue({
    data: [
      {
        id: 'e1',
        action: 'TENANT_SUSPENDED',
        actor_id: 'a',
        actor_name: 'Ada Nwachukwu',
        target_tenant_id: 't',
        target_tenant_name: 'Acme Logistics',
        details: null,
        ip_address: null,
        created_at: new Date().toISOString(),
      },
    ],
    meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
  })
})

describe('Platform Overview', () => {
  it('shows the KPI strip from one overview call', async () => {
    renderPage()
    expect(await screen.findByText('142 staff seats')).toBeInTheDocument()
    expect(screen.getByText('health under 50')).toBeInTheDocument()
    expect(platformApi.overview).toHaveBeenCalledTimes(1)
  })

  it('lists only the checks that need a look, each linking to its filtered list', async () => {
    renderPage()
    expect(await screen.findByText('2 of 3 checks need a look')).toBeInTheDocument()
    expect(screen.queryByText('Tenants at 90% or more of a plan limit')).toBeNull()
    expect(screen.getByText(/data cleanup/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Review' }))
    expect(screen.getByTestId('where')).toHaveTextContent('/platform/tenants?health=at_risk')
  })

  it('says so when every check is clear', async () => {
    vi.mocked(platformApi.overview).mockResolvedValue(
      overview({ attention: [{ rule: 'at_risk', label: 'Tenants at risk', count: 0, link: '/platform/tenants?health=at_risk' }] }),
    )
    renderPage()
    expect(await screen.findByText('Nothing needs a platform admin right now.')).toBeInTheDocument()
  })

  it('a KPI opens the list behind it', async () => {
    renderPage()
    await userEvent.click(await screen.findByText('health under 50'))
    expect(screen.getByTestId('where')).toHaveTextContent('/platform/tenants?health=at_risk')
  })

  it('draws the 90-day trends with their totals', async () => {
    renderPage()
    expect(await screen.findByText('API calls')).toBeInTheDocument()
    expect(screen.getByText('Total 250')).toBeInTheDocument()
    expect(screen.getByText('Average 9')).toBeInTheDocument()
  })

  it('names the actor in recent activity and links to the full audit log', async () => {
    renderPage()
    expect(await screen.findByText(/Ada Nwachukwu/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('link', { name: /View full audit log/ }))
    expect(screen.getByTestId('where')).toHaveTextContent('/platform/audit-log')
  })
})
