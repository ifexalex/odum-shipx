import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { configApi } from '../../api/tenantManagement'
import { DataExportConfig } from './DataExportConfig'

vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    configApi: {
      ...original.configApi,
      getDataExport: vi.fn(),
      requestDataExport: vi.fn(),
      createDataExportLink: vi.fn(),
    },
  }
})

beforeEach(() => {
  vi.clearAllMocks()
})

describe('DataExportConfig', () => {
  it('shows status and queues a full tenant export', async () => {
    vi.mocked(configApi.getDataExport).mockResolvedValue({
      status: 'none',
      export_id: null,
      requested_at: null,
      completed_at: null,
      size_bytes: null,
      sha256: null,
      row_count: null,
      can_request: true,
      next_allowed_at: null,
      link_expires_seconds: 300,
    })
    vi.mocked(configApi.requestDataExport).mockResolvedValue({
      status: 'pending',
      export_id: 'exp-1',
      requested_at: '2026-11-28T10:00:00Z',
      completed_at: null,
      size_bytes: null,
      sha256: null,
      row_count: null,
      can_request: false,
      next_allowed_at: '2026-11-29T10:00:00Z',
      link_expires_seconds: 300,
    })

    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <DataExportConfig />
      </QueryClientProvider>,
    )

    const btn = await screen.findByRole('button', { name: /Request full export/i })
    await userEvent.click(btn)

    await waitFor(() => {
      expect(configApi.requestDataExport).toHaveBeenCalledTimes(1)
    })
  })
})
