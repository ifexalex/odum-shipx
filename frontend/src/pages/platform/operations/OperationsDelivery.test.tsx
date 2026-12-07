/**
 * Operations → Delivery (platform audit Phase 3a, C-19): counts by channel, tenant, provider and reason.
 */
import type { JSX } from 'react'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformOpsApi } from '../../../api/platformOps'
import { withQuery } from '../../../test/queryWrapper'
import { OperationsDelivery } from './OperationsDelivery'

vi.mock('../../../api/platformOps', () => ({
  platformOpsApi: { status: vi.fn(), providers: vi.fn(), jobs: vi.fn(), jobRuns: vi.fn(), runJob: vi.fn(), delivery: vi.fn() },
}))

function renderPage(page: JSX.Element) {
  return render(withQuery(<MemoryRouter>{page}</MemoryRouter>))
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('OperationsDelivery', () => {
  it('shows each channel, the tenants and the reasons, and switches the period', async () => {
    vi.mocked(platformOpsApi.delivery).mockResolvedValue({
      days: 7,
      since: '2026-11-23',
      computed_at: '2026-11-29T11:00:00Z',
      channels: [{ channel: 'sms', sent: 90, failed: 10, suppressed: 0, queued: 0, failure_rate: 10, unit_cost_usd: null, estimated_cost_usd: null }],
      providers: [{ channel: 'sms', provider: null, sent: 0, failed: 10, suppressed: 0, queued: 0 }],
      tenants: [{ tenant_id: 't1', company_name: 'Acme Logistics', slug: 'acme', sent: 90, failed: 10, suppressed: 0, failure_rate: 10 }],
      reasons: [{ channel: 'sms', reason: 'Meta 131026: [number] undeliverable', count: 10 }],
      daily: [{ date: '2026-11-29', sent: 5, failed: 1 }],
    })
    renderPage(<OperationsDelivery />)
    expect(await screen.findByText(/10 failed \(10%\)/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Acme Logistics' })).toHaveAttribute('href', '/platform/tenants/t1')
    expect(screen.getByText('Meta 131026: [number] undeliverable')).toBeInTheDocument()
    expect(screen.getByText('Not reached')).toBeInTheDocument()
    expect(screen.getByText(/to estimate spend/)).toBeInTheDocument()
    await userEvent.click(screen.getByText('30 days'))
    expect(platformOpsApi.delivery).toHaveBeenLastCalledWith(30)
  })
})
