import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { configApi } from '../../api/tenantManagement'
import { DeeperReportPanel, ScheduledReportsModal } from './DeeperReportPanel'

vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    configApi: {
      ...original.configApi,
      getDeeperReport: vi.fn(),
      listScheduledReports: vi.fn(),
      createScheduledReport: vi.fn(),
      deleteScheduledReport: vi.fn(),
    },
  }
})

beforeEach(() => {
  vi.clearAllMocks()
})

describe('DeeperReportPanel & ScheduledReportsModal', () => {
  it('renders current vs previous period metrics and breakdown rows', async () => {
    vi.mocked(configApi.getDeeperReport).mockResolvedValue({
      kind: 'storage_fees',
      period: { start: '2026-10-29', end: '2026-11-28' },
      previous_period: { start: '2026-09-29', end: '2026-10-29' },
      metrics: [
        { key: 'accrued_ngn', label: 'Storage fees accrued', current: 45000, previous: 30000, delta: 15000, delta_pct: 50, unit: 'ngn' },
      ],
      rows: [{ customer_id: 'c1', customer_name: 'Ngozi Ltd', days_charged: 9, net_ngn: '45000', waived_ngn: '0' }],
    })

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <DeeperReportPanel kind="storage_fees" />
      </QueryClientProvider>,
    )

    expect(await screen.findByText('Storage fees accrued')).toBeInTheDocument()
    expect(screen.getByText('Ngozi Ltd')).toBeInTheDocument()
  })

  it('creates a weekly scheduled report digest', async () => {
    vi.mocked(configApi.listScheduledReports).mockResolvedValue([])
    vi.mocked(configApi.createScheduledReport).mockResolvedValue({
      id: 'sr-1',
      report_kind: 'summary',
      frequency: 'weekly',
      recipient_user_ids: [],
      enabled: true,
      last_sent_at: null,
      created_by: 'u1',
      created_at: '2026-11-28T00:00:00Z',
    })

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <ScheduledReportsModal onClose={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByText(/No scheduled emails yet/i)
    await userEvent.click(screen.getByRole('button', { name: 'Add' }))

    await waitFor(() => {
      expect(configApi.createScheduledReport).toHaveBeenCalledWith({
        report_kind: 'summary',
        frequency: 'weekly',
        enabled: true,
      })
    })
  })
})
