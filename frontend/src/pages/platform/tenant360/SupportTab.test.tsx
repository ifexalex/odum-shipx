/**
 * Tenant 360 Support tab (platform audit Phase 2b, C-10): internal notes, contacts and support sessions.
 */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformApi, type TenantContact, type TenantNote } from '../../../api/tenantManagement'
import { withQuery } from '../../../test/queryWrapper'
import { SupportTab } from './SupportTab'

const access = vi.hoisted(() => ({ canSupport: true, me: { id: 'me', role: 'support' } }))
vi.mock('../../../hooks/usePlatformSecurity', () => ({
  useCanPlatform: () => access.canSupport,
  usePlatformMe: () => ({ data: access.me }),
}))
vi.mock('../../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../../api/tenantManagement')>()
  return {
    ...original,
    platformApi: {
      ...original.platformApi,
      tenantNotes: vi.fn(),
      addTenantNote: vi.fn(),
      updateTenantNote: vi.fn(),
      deleteTenantNote: vi.fn(),
      tenantContacts: vi.fn(),
      addTenantContact: vi.fn(),
      updateTenantContact: vi.fn(),
      removeTenantContact: vi.fn(),
      impersonationSessions: vi.fn(),
      supportSessionAccess: vi.fn(),
    },
  }
})

const TENANT_ID = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'

function note(overrides: Partial<TenantNote> = {}): TenantNote {
  return {
    id: 'n1',
    body: 'Prefers WhatsApp to email',
    pinned: false,
    author_id: 'me',
    author_name: 'Ada',
    created_at: '2026-11-28T10:00:00Z',
    updated_at: '2026-11-28T10:00:00Z',
    ...overrides,
  }
}

function contact(overrides: Partial<TenantContact> = {}): TenantContact {
  return {
    id: 'c1',
    name: 'Bola Ade',
    role: 'billing',
    email: 'bola@acme.test',
    phone: null,
    is_primary: true,
    notes: null,
    created_at: '2026-11-28T10:00:00Z',
    updated_at: '2026-11-28T10:00:00Z',
    ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  access.canSupport = true
  access.me = { id: 'me', role: 'support' }
  vi.mocked(platformApi.tenantNotes).mockResolvedValue([note()])
  vi.mocked(platformApi.tenantContacts).mockResolvedValue([contact()])
  vi.mocked(platformApi.impersonationSessions).mockResolvedValue([])
})

describe('SupportTab notes', () => {
  it('adds a pinned note', async () => {
    vi.mocked(platformApi.addTenantNote).mockResolvedValue(note({ id: 'n2', pinned: true }))
    render(withQuery(<SupportTab tenantId={TENANT_ID} />))
    await userEvent.type(screen.getByLabelText('New note'), '  Owner travels in December  ')
    await userEvent.click(screen.getByLabelText('Pin to the top'))
    await userEvent.click(screen.getByRole('button', { name: 'Add note' }))
    expect(platformApi.addTenantNote).toHaveBeenCalledWith(TENANT_ID, { body: 'Owner travels in December', pinned: true })
  })

  it('pins a note and deletes the caller\'s own after confirming', async () => {
    vi.mocked(platformApi.updateTenantNote).mockResolvedValue(note({ pinned: true }))
    vi.mocked(platformApi.deleteTenantNote).mockResolvedValue({ id: 'n1', deleted: true })
    render(withQuery(<SupportTab tenantId={TENANT_ID} />))
    await userEvent.click(await screen.findByRole('button', { name: 'Pin' }))
    expect(platformApi.updateTenantNote).toHaveBeenCalledWith(TENANT_ID, 'n1', { pinned: true })
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Delete note' }))
    expect(platformApi.deleteTenantNote).toHaveBeenCalledWith(TENANT_ID, 'n1')
  })

  it('offers delete only on the caller\'s own notes, unless they are an owner', async () => {
    vi.mocked(platformApi.tenantNotes).mockResolvedValue([note({ author_id: 'someone-else' })])
    const { unmount } = render(withQuery(<SupportTab tenantId={TENANT_ID} />))
    expect(await screen.findByText('Prefers WhatsApp to email')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull()
    unmount()
    access.me = { id: 'me', role: 'owner' }
    render(withQuery(<SupportTab tenantId={TENANT_ID} />))
    expect(await screen.findByRole('button', { name: 'Delete' })).toBeInTheDocument()
  })

  it('is read-only without the support permission', async () => {
    access.canSupport = false
    render(withQuery(<SupportTab tenantId={TENANT_ID} />))
    expect(await screen.findByText('Prefers WhatsApp to email')).toBeInTheDocument()
    expect(screen.queryByLabelText('New note')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Pin' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Add contact' })).toBeNull()
  })
})

describe('SupportTab contacts', () => {
  it('lists the primary contact first, flagged', async () => {
    render(withQuery(<SupportTab tenantId={TENANT_ID} />))
    expect(await screen.findAllByText('Bola Ade')).not.toHaveLength(0)
    expect(screen.getAllByText('Primary').length).toBeGreaterThan(0)
  })

  it('adds a contact reachable by phone only', async () => {
    vi.mocked(platformApi.addTenantContact).mockResolvedValue(contact({ id: 'c2', name: 'Chidi', email: null, phone: '+234 800 000 0000' }))
    render(withQuery(<SupportTab tenantId={TENANT_ID} />))
    await userEvent.click(await screen.findByRole('button', { name: 'Add contact' }))
    const dialog = await screen.findByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText(/^Name/), 'Chidi')
    expect(within(dialog).getByRole('button', { name: 'Add contact' })).toBeDisabled()
    await userEvent.selectOptions(within(dialog).getByLabelText('Role'), 'technical')
    await userEvent.type(within(dialog).getByLabelText(/^Phone/), '+234 800 000 0000')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Add contact' }))
    expect(platformApi.addTenantContact).toHaveBeenCalledWith(TENANT_ID, {
      name: 'Chidi',
      role: 'technical',
      email: '',
      phone: '+234 800 000 0000',
      is_primary: false,
      notes: '',
    })
  })

  it('an edit sends only what changed', async () => {
    vi.mocked(platformApi.updateTenantContact).mockResolvedValue(contact({ role: 'owner' }))
    render(withQuery(<SupportTab tenantId={TENANT_ID} />))
    await userEvent.click((await screen.findAllByRole('button', { name: 'Edit Bola Ade' }))[0]!)
    const dialog = await screen.findByRole('dialog')
    await userEvent.selectOptions(within(dialog).getByLabelText('Role'), 'owner')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save contact' }))
    expect(platformApi.updateTenantContact).toHaveBeenCalledWith(TENANT_ID, 'c1', { role: 'owner' })
  })

  it('removes a contact after confirming', async () => {
    vi.mocked(platformApi.removeTenantContact).mockResolvedValue({ id: 'c1', deleted: true })
    vi.mocked(platformApi.tenantNotes).mockResolvedValue([])
    render(withQuery(<SupportTab tenantId={TENANT_ID} />))
    await userEvent.click((await screen.findAllByRole('button', { name: 'Remove Bola Ade' }))[0]!)
    await userEvent.click(await screen.findByRole('button', { name: 'Remove contact' }))
    expect(platformApi.removeTenantContact).toHaveBeenCalledWith(TENANT_ID, 'c1')
  })
})

describe('SupportTab sessions', () => {
  it('lists support sessions and flags a live one', async () => {
    vi.mocked(platformApi.impersonationSessions).mockResolvedValue([
      {
        id: 's1',
        admin_name: 'Tunde Bakare',
        started_at: '2026-11-29T08:00:00Z',
        expires_at: '2026-11-29T08:30:00Z',
        ended_at: null,
        end_reason: null,
        read_only: true,
        target_role: 'tenant_admin',
        reason: 'Invoice missing',
        ticket_ref: 'ZD-41',
        ended_by_name: null,
        active: true,
      },
    ])
    render(withQuery(<SupportTab tenantId={TENANT_ID} />))
    expect(await screen.findAllByText('Tunde Bakare')).not.toHaveLength(0)
    expect(screen.getAllByText('Live').length).toBeGreaterThan(0)
    expect(screen.getAllByText('Invoice missing').length).toBeGreaterThan(0) // why it was opened (Phase 3c)
    expect(screen.getAllByText('Ticket ZD-41').length).toBeGreaterThan(0)
  })

  // Impersonation audit IM-09: what support looked at, one entry per request, ids hidden.
  it('opening a session lists the pages it opened', async () => {
    vi.mocked(platformApi.impersonationSessions).mockResolvedValue([
      {
        id: 'sess-1',
        admin_name: 'Tunde Bakare',
        started_at: '2026-11-29T08:00:00Z',
        expires_at: '2026-11-29T08:30:00Z',
        ended_at: '2026-11-29T08:10:00Z',
        end_reason: 'manual',
        read_only: true,
        target_role: 'tenant_admin',
        reason: 'Invoice missing',
        ticket_ref: null,
        ended_by_name: 'Tunde Bakare',
        active: false,
      },
    ])
    vi.mocked(platformApi.supportSessionAccess).mockResolvedValue([
      { method: 'GET', route: '/v1/billing/{id}', status: 200, created_at: '2026-11-29T08:01:00Z' },
      { method: 'GET', route: '/v1/billing/export', status: 422, created_at: '2026-11-29T08:02:00Z' },
    ])
    render(withQuery(<SupportTab tenantId={TENANT_ID} />))
    await userEvent.click(await screen.findByRole('button', { name: /pages opened in tunde bakare/i }))
    const dialog = await screen.findByRole('dialog', { name: 'Pages opened in this session' })
    expect(await within(dialog).findByText('GET /v1/billing/{id}')).toBeInTheDocument()
    expect(within(dialog).getByText('GET /v1/billing/export')).toBeInTheDocument()
    expect(within(dialog).getByText('422')).toBeInTheDocument()
    expect(platformApi.supportSessionAccess).toHaveBeenCalledWith('sess-1')
  })
})
