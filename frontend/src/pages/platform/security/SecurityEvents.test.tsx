/** Security events (platform audit Phase 5a, C-32): counts per kind, the list, and filters by kind and address. */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformSecurityEventsApi, type SecurityEvent } from '../../../api/platformSecurityEvents'
import { withQuery } from '../../../test/queryWrapper'
import { SecurityEvents } from './SecurityEvents'

vi.mock('../../../api/platformSecurityEvents', () => ({ platformSecurityEventsApi: { list: vi.fn(), summary: vi.fn() } }))

const EVENTS: SecurityEvent[] = [
  {
    id: 'e1', occurred_at: '2026-12-01T10:00:00Z', kind: 'rate_limited', tenant_id: null, tenant_name: null, actor_ref: null,
    actor_name: null, ip_address: '203.0.113.7', request_id: 'r1', detail: { policy: 'login_ip', key: 'abc123def456' },
  },
  {
    id: 'e2', occurred_at: '2026-12-01T09:00:00Z', kind: 'cross_tenant_refused', tenant_id: 't1', tenant_name: 'Acme Freight',
    actor_ref: 'sub-0001-aaaa', actor_name: null, ip_address: null, request_id: 'r2',
    detail: { target_tenant_id: '22222222-2222-2222-2222-222222222222' },
  },
]

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(platformSecurityEventsApi.list).mockResolvedValue({
    data: EVENTS,
    meta: { pagination: { has_more: false, next_cursor: null, total_count: 2 } },
  } as never)
  vi.mocked(platformSecurityEventsApi.summary).mockResolvedValue({
    as_of: '2026-12-01T12:00:00Z',
    kinds: [
      { kind: 'rate_limited', last_24h: 4, last_7d: 9 },
      { kind: 'cross_tenant_refused', last_24h: 1, last_7d: 1 },
    ],
    top_rate_limited_addresses: [{ ip_address: '203.0.113.7', events: 4 }],
  })
})

function renderPage() {
  return render(withQuery(<MemoryRouter><SecurityEvents /></MemoryRouter>))
}

describe('SecurityEvents', () => {
  it('lists events with what each one was about', async () => {
    renderPage()
    expect(await screen.findByText('Limit login_ip · key abc123def456')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Acme Freight' })).toHaveAttribute('href', '/platform/tenants/t1')
    expect(screen.getByText('Cross-tenant request refused')).toBeInTheDocument()
    expect(screen.getByText(/Failed sign-ins happen at Cognito or Entra/)).toBeInTheDocument()
  })

  it('filters by kind from its count, and by address', async () => {
    renderPage()
    await screen.findByText('Limit login_ip · key abc123def456')
    await userEvent.click(await screen.findByRole('button', { name: /rate limited/i }))
    await waitFor(() => expect(platformSecurityEventsApi.list).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'rate_limited' })))
    await userEvent.click(screen.getByRole('button', { name: /203\.0\.113\.7 4/ }))
    await waitFor(() =>
      expect(platformSecurityEventsApi.list).toHaveBeenLastCalledWith(expect.objectContaining({ kind: 'rate_limited', ip: '203.0.113.7' })),
    )
    expect(screen.getByText(/Showing events from/)).toBeInTheDocument()
  })
})
