/**
 * Operations → Scheduled jobs (platform audit Phase 3a, C-17): states, history, and a run that needs approval.
 */
import type { JSX } from 'react'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformOpsApi, type OpsJob } from '../../../api/platformOps'
import { withQuery } from '../../../test/queryWrapper'
import { OperationsJobs } from './OperationsJobs'

const access = vi.hoisted(() => ({ settings: true }))
vi.mock('../../../hooks/usePlatformSecurity', () => ({ useCanPlatform: () => access.settings }))
vi.mock('../../../api/platformOps', () => ({
  platformOpsApi: { status: vi.fn(), providers: vi.fn(), jobs: vi.fn(), jobRuns: vi.fn(), runJob: vi.fn(), delivery: vi.fn() },
}))

function renderPage(page: JSX.Element) {
  return render(withQuery(<MemoryRouter>{page}</MemoryRouter>))
}

function job(overrides: Partial<OpsJob> = {}): OpsJob {
  return {
    name: 'data_cleanup',
    label: 'Data cleanup',
    description: 'Deletes the data of tenants offboarded more than 90 days ago.',
    schedule: 'Daily at 02:00 UTC',
    rerunnable: true,
    state: 'failed',
    last_run: {
      id: 'r1',
      status: 'failed',
      trigger: 'schedule',
      started_at: '2026-11-29T02:00:00Z',
      finished_at: '2026-11-29T02:00:12Z',
      duration_seconds: 12,
      items_processed: 0,
      failures: 1,
      error_summary: 'RuntimeError',
    },
    last_success_at: '2026-11-28T02:00:00Z',
    runs_7d: 7,
    failed_7d: 1,
    avg_duration_seconds: 11,
    open_run: null,
    pending_approval_id: null,
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  access.settings = true
})

describe('OperationsJobs', () => {
  it('lists each job with its state and offers a run only where it can run', async () => {
    vi.mocked(platformOpsApi.jobs).mockResolvedValue({
      jobs: [job(), job({ name: 'sla_check', label: 'SLA check', rerunnable: false, state: 'late' })],
      trigger_available: true,
      stats_days: 7,
    })
    renderPage(<OperationsJobs />)
    expect(await screen.findByText('Last run failed')).toBeInTheDocument()
    expect(screen.getByText('Late')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Run now' })).toHaveLength(1)
  })

  it('needs a reason and the job name, then sends for approval', async () => {
    vi.mocked(platformOpsApi.jobs).mockResolvedValue({ jobs: [job()], trigger_available: true, stats_days: 7 })
    vi.mocked(platformOpsApi.runJob).mockResolvedValue({ outcome: 'pending_approval', approval: {} as never })
    renderPage(<OperationsJobs />)
    await userEvent.click(await screen.findByRole('button', { name: 'Run now' }))
    const dialog = screen.getByRole('dialog')
    const request = within(dialog).getByRole('button', { name: 'Request run' })
    await userEvent.type(within(dialog).getByLabelText('Reason'), 'Failed at 02:00')
    expect(request).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText('Type data_cleanup to confirm'), 'data_cleanup')
    await userEvent.click(request)
    expect(platformOpsApi.runJob).toHaveBeenCalledWith('data_cleanup', { reason: 'Failed at 02:00', confirm: 'data_cleanup' })
  })

  it('shows a pending request instead of the button, and hides it without the settings permission', async () => {
    vi.mocked(platformOpsApi.jobs).mockResolvedValue({ jobs: [job({ pending_approval_id: 'ap1' })], trigger_available: true, stats_days: 7 })
    const { unmount } = renderPage(<OperationsJobs />)
    expect(await screen.findByText('Awaiting approval')).toBeInTheDocument()
    unmount()
    access.settings = false
    vi.mocked(platformOpsApi.jobs).mockResolvedValue({ jobs: [job()], trigger_available: true, stats_days: 7 })
    renderPage(<OperationsJobs />)
    await screen.findByText('Data cleanup')
    expect(screen.queryByRole('button', { name: 'Run now' })).not.toBeInTheDocument()
  })

  it('opens a job’s run history', async () => {
    vi.mocked(platformOpsApi.jobs).mockResolvedValue({ jobs: [job()], trigger_available: true, stats_days: 7 })
    vi.mocked(platformOpsApi.jobRuns).mockResolvedValue({
      job: 'data_cleanup',
      runs: [{ ...job().last_run!, trigger: 'manual', result: null, request_id: 'x', requested_by_name: 'Ada Obi' }],
      next_before: null,
    })
    renderPage(<OperationsJobs />)
    await userEvent.click(await screen.findByRole('button', { name: 'Run history for Data cleanup' }))
    expect(await within(screen.getByRole('dialog')).findByText('Manual (Ada Obi)')).toBeInTheDocument()
    expect(platformOpsApi.jobRuns).toHaveBeenCalledWith('data_cleanup', undefined)
  })
})
