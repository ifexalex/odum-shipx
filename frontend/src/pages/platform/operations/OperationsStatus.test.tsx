/**
 * Operations → Status (platform audit Phase 3a, C-18): the worst check leads, each check shows its value.
 */
import type { JSX } from 'react'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformOpsApi, type OpsStatus } from '../../../api/platformOps'
import { withQuery } from '../../../test/queryWrapper'
import { OperationsStatus } from './OperationsStatus'

vi.mock('../../../api/platformOps', () => ({
  platformOpsApi: { status: vi.fn(), providers: vi.fn(), jobs: vi.fn(), jobRuns: vi.fn(), runJob: vi.fn(), delivery: vi.fn() },
}))

function renderPage(page: JSX.Element) {
  return render(withQuery(<MemoryRouter>{page}</MemoryRouter>))
}

const STATUS: OpsStatus = {
  generated_at: '2026-11-29T12:00:00Z',
  window_minutes: 15,
  overall: 'critical',
  cloud: { provider: 'aws', configured: true, available: true },
  groups: [
    {
      key: 'shipx',
      label: 'ShipX checks',
      checks: [
        { key: 'db_round_trip', label: 'Database round trip', value: 4.2, unit: 'ms', status: 'ok', detail: null },
        { key: 'jobs', label: 'Scheduled jobs', value: 1, unit: 'count', status: 'critical', detail: 'SLA check (failed)' },
      ],
    },
    {
      key: 'api',
      label: 'API',
      checks: [{ key: 'api_error_rate', label: 'Server errors', value: 2, unit: '%', status: 'warning', detail: null }],
    },
  ],
  providers: [{ channel: 'sms', provider: "Africa's Talking", configured: true, warning: 'The sandbox username accepts messages and delivers none.' }],
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('OperationsStatus', () => {
  it('leads with the worst state and shows each check', async () => {
    vi.mocked(platformOpsApi.status).mockResolvedValue(STATUS)
    renderPage(<OperationsStatus />)
    expect(await screen.findByText('Something is wrong')).toBeInTheDocument()
    expect(screen.getByText('4 ms')).toBeInTheDocument()
    expect(screen.getByText('2%')).toBeInTheDocument()
    expect(screen.getByText('SLA check (failed)')).toBeInTheDocument()
    expect(screen.getByText(/delivers none/)).toBeInTheDocument()
  })

  it('says when this environment reads no cloud metrics', async () => {
    vi.mocked(platformOpsApi.status).mockResolvedValue({ ...STATUS, overall: 'ok', cloud: { provider: 'aws', configured: false, available: false } })
    renderPage(<OperationsStatus />)
    expect(await screen.findByText('No cloud metrics here')).toBeInTheDocument()
  })
})
