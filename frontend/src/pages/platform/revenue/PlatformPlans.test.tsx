/** Plans (platform audit Phase 4a, C-12): versions, a price change for approval, a limit change at once. */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformRevenueApi, type PlanVersion } from '../../../api/platformRevenue'
import { withQuery } from '../../../test/queryWrapper'
import { PlatformPlans } from './PlatformPlans'

vi.mock('../../../hooks/usePlatformSecurity', () => ({ useCanPlatform: () => true }))
vi.mock('../../../api/platformRevenue', () => ({ platformRevenueApi: { catalog: vi.fn(), createVersion: vi.fn(), moveSubscribers: vi.fn() } }))

function version(overrides: Partial<PlanVersion> = {}): PlanVersion {
  return {
    id: 'v2', tier: 'business', version: 2, name: 'Business', description: 'For corridors.', price_minor: 29900, price_ngn_minor: 20_000_000, currency: 'USD',
    billing_cycle: 'monthly', limits: { users: 50, containers_per_month: 25, storage_gb: 25 }, features: ['Scheduled reports'],
    status: 'active', created_at: '2026-11-30T00:00:00Z', retired_at: null, created_by_name: 'Ada', subscribers: 4, ...overrides,
  }
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(platformRevenueApi.catalog).mockResolvedValue({
    tiers: [{ tier: 'business', active: version(), versions: [version(), version({ id: 'v1', version: 1, status: 'retired', price_minor: 24900, price_ngn_minor: null, subscribers: 3 })] }],
  })
})

function renderPage() {
  return render(withQuery(<MemoryRouter><PlatformPlans /></MemoryRouter>))
}

describe('PlatformPlans', () => {
  it('shows each version and offers to move tenants on older ones', async () => {
    renderPage()
    expect(await screen.findByText('Business · version 2')).toBeInTheDocument()
    expect(screen.getByText('$249.00 / mo')).toBeInTheDocument()
    // The naira price beside the dollar one (migration 096); a version with none shows only dollars.
    expect(screen.getByText('$299.00 · ₦200,000 / mo')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Move 3 to current' })).toBeInTheDocument()
  })

  it('sends a price change for approval with the tier typed', async () => {
    vi.mocked(platformRevenueApi.createVersion).mockResolvedValue({ outcome: 'pending_approval', approval: {} as never })
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Edit plan' }))
    const dialog = screen.getByRole('dialog')
    const price = within(dialog).getByLabelText('Price (USD)')
    await userEvent.clear(price)
    await userEvent.type(price, '349')
    const request = within(dialog).getByRole('button', { name: 'Request price change' })
    expect(request).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText('Type business to confirm'), 'business')
    await userEvent.click(request)
    expect(vi.mocked(platformRevenueApi.createVersion).mock.calls[0]).toEqual([
      'business',
      expect.objectContaining({ price_minor: 34900, billing_cycle: 'monthly', confirm: 'business', features: ['Scheduled reports'] }),
    ])
  })

  it('counts a naira price change as a price change', async () => {
    vi.mocked(platformRevenueApi.createVersion).mockResolvedValue({ outcome: 'pending_approval', approval: {} as never })
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Edit plan' }))
    const dialog = screen.getByRole('dialog')
    const naira = within(dialog).getByLabelText('Naira price (NGN)')
    expect(naira).toHaveValue(200000)
    await userEvent.clear(naira)
    await userEvent.type(naira, '250000')
    expect(within(dialog).getByRole('button', { name: 'Request price change' })).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText('Type business to confirm'), 'business')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Request price change' }))
    expect(vi.mocked(platformRevenueApi.createVersion).mock.calls[0]![1]).toEqual(
      expect.objectContaining({ price_minor: 29900, price_ngn_minor: 25_000_000, confirm: 'business' }),
    )
  })

  it('saves a limit change at once, without the confirmation', async () => {
    vi.mocked(platformRevenueApi.createVersion).mockResolvedValue({ outcome: 'executed', result: version({ version: 3 }) })
    renderPage()
    await userEvent.click(await screen.findByRole('button', { name: 'Edit plan' }))
    const dialog = screen.getByRole('dialog')
    const seats = within(dialog).getByLabelText('Staff seats')
    await userEvent.clear(seats)
    await userEvent.type(seats, '60')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save new version' }))
    const body = vi.mocked(platformRevenueApi.createVersion).mock.calls[0]![1]
    expect(body.limits).toEqual({ users: 60, containers_per_month: 25, storage_gb: 25 })
    expect(body).not.toHaveProperty('confirm')
  })
})
