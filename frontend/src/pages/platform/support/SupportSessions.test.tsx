/** Support → Support sessions (platform audit Phase 3c, C-23): live sessions across tenants, ending any of them. */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformApi, type PlatformSupportSession } from '../../../api/tenantManagement'
import { withQuery } from '../../../test/queryWrapper'
import { SupportSessions } from './SupportSessions'

vi.mock('../../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../../api/tenantManagement')>()
  return { ...original, platformApi: { ...original.platformApi, supportSessions: vi.fn(), endImpersonation: vi.fn() } }
})

function session(overrides: Partial<PlatformSupportSession> = {}): PlatformSupportSession {
  return {
    id: 's1',
    target_tenant_id: 't1',
    tenant_name: 'Acme Logistics',
    tenant_slug: 'acme',
    admin_name: 'Tunde Bakare',
    started_at: '2026-11-29T08:00:00Z',
    expires_at: '2026-11-29T08:30:00Z',
    ended_at: null,
    end_reason: null,
    read_only: true,
    reason: 'Invoice missing',
    ticket_ref: 'ZD-41',
    ended_by_name: null,
    active: true,
    ...overrides,
  }
}

beforeEach(() => vi.clearAllMocks())

describe('SupportSessions', () => {
  it('lists live sessions with their reason, and the recent ones with how they ended', async () => {
    vi.mocked(platformApi.supportSessions).mockImplementation(async (active) =>
      active ? [session()] : [session(), session({ id: 's2', active: false, ended_at: '2026-11-29T07:10:00Z', ended_by_name: 'Ada Obi' })],
    )
    render(withQuery(<MemoryRouter><SupportSessions /></MemoryRouter>))
    expect(await screen.findAllByText('Invoice missing')).not.toHaveLength(0)
    expect(screen.getAllByText('Ticket ZD-41').length).toBeGreaterThan(0)
    expect(await screen.findByText('Ended by Ada Obi')).toBeInTheDocument()
    expect(screen.getAllByRole('link', { name: 'Acme Logistics' })[0]).toHaveAttribute('href', '/platform/tenants/t1')
  })

  it('ends a live session after confirming', async () => {
    vi.mocked(platformApi.supportSessions).mockImplementation(async (active) => (active ? [session()] : []))
    vi.mocked(platformApi.endImpersonation).mockResolvedValue({ session_id: 's1' })
    render(withQuery(<MemoryRouter><SupportSessions /></MemoryRouter>))
    await userEvent.click(await screen.findByRole('button', { name: 'End session' }))
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'End session' }))
    expect(platformApi.endImpersonation).toHaveBeenCalledWith('s1')
  })
})
