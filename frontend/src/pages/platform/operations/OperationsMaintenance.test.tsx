/**
 * Operations → Maintenance (platform audit Phase 3b, C-21): windows listed by state, scheduling needs the typed word and
 * goes for approval, cancel and end-now.
 */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformCommsApi, type MaintenanceWindow } from '../../../api/platformOps'
import { withQuery } from '../../../test/queryWrapper'
import { OperationsMaintenance } from './OperationsMaintenance'

const access = vi.hoisted(() => ({ settings: true }))
vi.mock('../../../hooks/usePlatformSecurity', () => ({ useCanPlatform: () => access.settings }))
vi.mock('../../../api/platformOps', () => ({
  platformCommsApi: { windows: vi.fn(), scheduleWindow: vi.fn(), cancelWindow: vi.fn(), endWindow: vi.fn() },
}))

function win(overrides: Partial<MaintenanceWindow> = {}): MaintenanceWindow {
  return {
    id: 'w1',
    starts_at: '2026-12-01T01:00:00Z',
    ends_at: '2026-12-01T03:00:00Z',
    mode: 'read_only',
    message: 'Database upgrade',
    status: 'scheduled',
    state: 'upcoming',
    notice_hours: 24,
    notice_sent_at: null,
    created_at: '2026-11-29T10:00:00Z',
    ended_early_at: null,
    cancelled_at: null,
    created_by_name: 'Ada Obi',
    ended_by_name: null,
    ...overrides,
  }
}

function renderPage() {
  return render(withQuery(<MemoryRouter><OperationsMaintenance /></MemoryRouter>))
}

beforeEach(() => {
  vi.clearAllMocks()
  access.settings = true
})

describe('OperationsMaintenance', () => {
  it('lists live and past windows with the actions each allows', async () => {
    vi.mocked(platformCommsApi.windows).mockResolvedValue({
      windows: [win(), win({ id: 'w2', state: 'in_progress', mode: 'full', message: 'Migration' })],
      past: [win({ id: 'w3', state: 'cancelled', status: 'cancelled', message: 'Old one' })],
    })
    renderPage()
    expect(await screen.findByText('Database upgrade')).toBeInTheDocument()
    expect(screen.getByText('Full stop')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'End now' })).toBeInTheDocument()
    expect(screen.getByText('Old one')).toBeInTheDocument()
  })

  it('ends a window in progress after confirming', async () => {
    vi.mocked(platformCommsApi.windows).mockResolvedValue({ windows: [win({ state: 'in_progress' })], past: [] })
    vi.mocked(platformCommsApi.endWindow).mockResolvedValue(win({ state: 'finished' }))
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'End now' }))
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'End now' }))
    expect(platformCommsApi.endWindow).toHaveBeenCalledWith('w1')
  })

  it('schedules a read-only window by default, once maintenance is typed', async () => {
    vi.mocked(platformCommsApi.windows).mockResolvedValue({ windows: [], past: [] })
    vi.mocked(platformCommsApi.scheduleWindow).mockResolvedValue({ outcome: 'pending_approval', approval: {} as never })
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Schedule maintenance' }))
    const dialog = screen.getByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Starts'), '2026-12-01T01:00')
    await userEvent.type(within(dialog).getByLabelText('Ends'), '2026-12-01T03:00')
    await userEvent.type(within(dialog).getByLabelText('Message for users'), 'Database upgrade')
    const request = within(dialog).getByRole('button', { name: 'Request window' })
    expect(request).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText('Type maintenance to confirm'), 'maintenance')
    await userEvent.click(request)
    const body = vi.mocked(platformCommsApi.scheduleWindow).mock.calls[0]![0]
    expect(body).toMatchObject({ mode: 'read_only', message: 'Database upgrade', notice_hours: 24, confirm: 'maintenance' })
    expect(body.starts_at).toMatch(/Z$/)
  })

  it('offers nothing to change without the settings permission', async () => {
    access.settings = false
    vi.mocked(platformCommsApi.windows).mockResolvedValue({ windows: [win()], past: [] })
    renderPage()
    await screen.findByText('Database upgrade')
    expect(screen.queryByRole('button', { name: 'Schedule maintenance' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Cancel' })).not.toBeInTheDocument()
  })
})
