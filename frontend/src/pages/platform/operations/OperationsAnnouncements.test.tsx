/**
 * Operations → Announcements (platform audit Phase 3b, C-22): reach and read counts, targeting by plan or tenant,
 * withdrawal.
 */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformCommsApi, type PlatformAnnouncement } from '../../../api/platformOps'
import { withQuery } from '../../../test/queryWrapper'
import { OperationsAnnouncements } from './OperationsAnnouncements'

const access = vi.hoisted(() => ({ settings: true }))
vi.mock('../../../hooks/usePlatformSecurity', () => ({ useCanPlatform: () => access.settings }))
vi.mock('../../../hooks/usePlatformTenants', () => ({
  usePlatformTenantList: () => ({ data: [{ id: 't1', company_name: 'Acme Logistics' }, { id: 't2', company_name: 'Bolt Cargo' }] }),
}))
vi.mock('../../../api/platformOps', () => ({
  platformCommsApi: { announcements: vi.fn(), createAnnouncement: vi.fn(), withdrawAnnouncement: vi.fn() },
}))

function ann(overrides: Partial<PlatformAnnouncement> = {}): PlatformAnnouncement {
  return {
    id: 'a1',
    title: 'New billing page',
    body: 'Have a look.',
    severity: 'info',
    audience: 'all',
    plans: [],
    tenant_ids: [],
    send_email: true,
    starts_at: '2026-11-29T10:00:00Z',
    expires_at: null,
    status: 'published',
    state: 'live',
    maintenance_window_id: null,
    emailed_at: '2026-11-29T10:15:00Z',
    emailed_count: 7,
    created_at: '2026-11-29T10:00:00Z',
    created_by_name: 'Ada Obi',
    tenants_targeted: 4,
    admins_targeted: 7,
    reads: 3,
    tenants_read: 2,
    ...overrides,
  }
}

function renderPage() {
  return render(withQuery(<MemoryRouter><OperationsAnnouncements /></MemoryRouter>))
}

beforeEach(() => {
  vi.clearAllMocks()
  access.settings = true
})

describe('OperationsAnnouncements', () => {
  it('shows reach, reads and email for each announcement', async () => {
    vi.mocked(platformCommsApi.announcements).mockResolvedValue([ann(), ann({ id: 'a2', title: 'Maintenance', maintenance_window_id: 'w1', state: 'expired' })])
    renderPage()
    expect(await screen.findByText('New billing page')).toBeInTheDocument()
    expect(screen.getAllByText('7 admins · 4 tenants')).toHaveLength(2)
    expect(screen.getAllByText('3 · 2 tenants')).toHaveLength(2)
    expect(screen.getAllByText('7 sent')).toHaveLength(2)
    expect(screen.getByText(/Maintenance notice/)).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Withdraw' })).toHaveLength(1) // only the live one
  })

  it('publishes to chosen tenants with email', async () => {
    vi.mocked(platformCommsApi.announcements).mockResolvedValue([])
    vi.mocked(platformCommsApi.createAnnouncement).mockResolvedValue(ann())
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'New announcement' }))
    const dialog = screen.getByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Title'), 'Hello')
    await userEvent.type(within(dialog).getByLabelText('Message'), 'News for you')
    await userEvent.selectOptions(within(dialog).getByLabelText('Who it goes to'), 'tenants')
    const publish = within(dialog).getByRole('button', { name: 'Publish' })
    expect(publish).toBeDisabled() // no tenant chosen yet
    await userEvent.click(within(dialog).getByRole('button', { name: /Add a tenant/ }))
    await userEvent.click(screen.getByRole('option', { name: 'Bolt Cargo' }))
    await userEvent.click(within(dialog).getByRole('checkbox', { name: 'Also email it' }))
    await userEvent.click(publish)
    expect(platformCommsApi.createAnnouncement).toHaveBeenCalledWith({
      title: 'Hello',
      body: 'News for you',
      severity: 'info',
      audience: 'tenants',
      tenant_ids: ['t2'],
      send_email: true,
    })
  })

  it('targets plans', async () => {
    vi.mocked(platformCommsApi.announcements).mockResolvedValue([])
    vi.mocked(platformCommsApi.createAnnouncement).mockResolvedValue(ann())
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'New announcement' }))
    const dialog = screen.getByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Title'), 'Hello')
    await userEvent.type(within(dialog).getByLabelText('Message'), 'News')
    await userEvent.selectOptions(within(dialog).getByLabelText('Who it goes to'), 'plans')
    await userEvent.click(within(dialog).getByRole('checkbox', { name: 'Plan business' }))
    await userEvent.click(within(dialog).getByRole('button', { name: 'Publish' }))
    expect(vi.mocked(platformCommsApi.createAnnouncement).mock.calls[0]![0]).toMatchObject({ audience: 'plans', plans: ['business'] })
  })

  it('withdraws after confirming', async () => {
    vi.mocked(platformCommsApi.announcements).mockResolvedValue([ann()])
    vi.mocked(platformCommsApi.withdrawAnnouncement).mockResolvedValue(ann({ state: 'withdrawn' }))
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Withdraw' }))
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Withdraw' }))
    expect(platformCommsApi.withdrawAnnouncement).toHaveBeenCalledWith('a1')
  })
})
