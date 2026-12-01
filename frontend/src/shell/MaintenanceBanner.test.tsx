/**
 * The maintenance strip and the notices from ShipX (platform audit Phase 3b, C-21, C-22).
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { maintenanceApi } from '../api/maintenance'
import { withQuery } from '../test/queryWrapper'
import { MaintenanceBanner } from './MaintenanceBanner'
import { PlatformNoticesBanner } from './PlatformNoticesBanner'

vi.mock('../api/maintenance', () => ({ maintenanceApi: { status: vi.fn(), notices: vi.fn(), markNoticeRead: vi.fn() } }))

const inHours = (h: number): string => new Date(Date.now() + h * 3_600_000).toISOString()

beforeEach(() => vi.clearAllMocks())

describe('MaintenanceBanner', () => {
  it('says ShipX is read-only, with the message, while a read-only window runs', async () => {
    vi.mocked(maintenanceApi.status).mockResolvedValue({
      current: { mode: 'read_only', message: 'Database upgrade.', starts_at: inHours(-1), ends_at: inHours(1) },
      upcoming: null,
    })
    render(withQuery(<MaintenanceBanner />))
    expect(await screen.findByText(/ShipX is read-only until/)).toBeInTheDocument()
    expect(screen.getByText('Database upgrade.')).toBeInTheDocument()
  })

  it('announces a window starting within a day, and not one further off', async () => {
    vi.mocked(maintenanceApi.status).mockResolvedValue({
      current: null,
      upcoming: { mode: 'full', message: 'Migration.', starts_at: inHours(3), ends_at: inHours(4) },
    })
    const { unmount } = render(withQuery(<MaintenanceBanner />))
    expect(await screen.findByText(/ShipX will be unavailable while it runs\. Migration\./)).toBeInTheDocument()
    unmount()
    vi.mocked(maintenanceApi.status).mockResolvedValue({
      current: null,
      upcoming: { mode: 'full', message: 'Later.', starts_at: inHours(72), ends_at: inHours(73) },
    })
    render(withQuery(<MaintenanceBanner />))
    await vi.waitFor(() => expect(maintenanceApi.status).toHaveBeenCalledTimes(2))
    expect(screen.queryByText(/Later\./)).not.toBeInTheDocument()
  })
})

describe('PlatformNoticesBanner', () => {
  it('shows unread notices and records the read when dismissed', async () => {
    vi.mocked(maintenanceApi.notices).mockResolvedValue([
      { id: 'n1', title: 'New billing page', body: 'Have a look.', severity: 'info', starts_at: inHours(-1), expires_at: null, read: false },
      { id: 'n2', title: 'Old news', body: 'Seen.', severity: 'info', starts_at: inHours(-2), expires_at: null, read: true },
    ])
    vi.mocked(maintenanceApi.markNoticeRead).mockResolvedValue({ id: 'n1', read: true })
    render(withQuery(<PlatformNoticesBanner enabled />))
    expect(await screen.findByText('From ShipX: New billing page')).toBeInTheDocument()
    expect(screen.queryByText('From ShipX: Old news')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /dismiss/i }))
    expect(maintenanceApi.markNoticeRead).toHaveBeenCalledWith('n1')
    expect(screen.queryByText('From ShipX: New billing page')).not.toBeInTheDocument()
  })

  it('reads nothing for anyone but a tenant admin', () => {
    render(withQuery(<PlatformNoticesBanner enabled={false} />))
    expect(maintenanceApi.notices).not.toHaveBeenCalled()
  })
})
