/** Tenant 360 limit overrides (platform audit Phase 4c, C-15): add with a reason and end date, remove with a reason. */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformControlsApi, type LimitOverride } from '../../../api/platformControls'
import { withQuery } from '../../../test/queryWrapper'
import { LimitOverridesCard } from './LimitOverridesCard'

const can = vi.hoisted(() => ({ value: true }))
vi.mock('../../../hooks/usePlatformSecurity', () => ({ useCanPlatform: () => can.value }))
vi.mock('../../../api/platformControls', () => ({
  platformControlsApi: { tenantOverrides: vi.fn(), addOverride: vi.fn(), removeOverride: vi.fn() },
}))

const OVERRIDE: LimitOverride = {
  id: 'o1', tenant_id: 't1', company_name: 'Acme', slug: 'acme', dimension: 'users', dimension_label: 'Staff seats', value: 20,
  reason: 'Peak season', expires_at: '2026-12-31T23:59:00Z', status: 'active', created_at: '2026-12-01T10:00:00Z',
  created_by_name: 'Ada', ended_at: null, ended_by_name: null, end_reason: null,
}

beforeEach(() => {
  vi.clearAllMocks()
  can.value = true
  vi.mocked(platformControlsApi.tenantOverrides).mockResolvedValue({
    tenant_id: 't1',
    overrides: [OVERRIDE, { ...OVERRIDE, id: 'o0', value: 15, status: 'lapsed', reason: 'Trial of more seats' }],
    effective_limits: { users: 20, containers_per_month: 5, storage_gb: 5 },
  })
})

function renderCard() {
  return render(withQuery(<LimitOverridesCard tenantId="t1" offboarded={false} />))
}

describe('LimitOverridesCard', () => {
  it('lists overrides in force and their history', async () => {
    renderCard()
    expect(await screen.findByText('Peak season')).toBeInTheDocument()
    expect(screen.getByText('In force')).toBeInTheDocument()
    expect(screen.getByText('Lapsed')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Remove' })).toHaveLength(1) // only the one in force
  })

  it('adds an override with a reason and an end date', async () => {
    vi.mocked(platformControlsApi.addOverride).mockResolvedValue({ tenant_id: 't1', overrides: [], effective_limits: { users: 30, containers_per_month: 5, storage_gb: 5 } })
    renderCard()
    await userEvent.click(await screen.findByRole('button', { name: 'Add override' }))
    const dialog = screen.getByRole('dialog')
    const save = within(dialog).getByRole('button', { name: 'Set override' })
    await userEvent.type(within(dialog).getByLabelText(/New limit/), '2.5')
    await userEvent.type(within(dialog).getByLabelText('Reason'), 'Peak season')
    expect(save).toBeDisabled() // seats are whole numbers
    await userEvent.clear(within(dialog).getByLabelText(/New limit/))
    await userEvent.type(within(dialog).getByLabelText(/New limit/), '30')
    await userEvent.click(save)
    expect(platformControlsApi.addOverride).toHaveBeenCalledWith(
      't1',
      expect.objectContaining({ dimension: 'users', value: 30, reason: 'Peak season', expires_at: expect.stringMatching(/T23:59:00Z$/) }),
    )
  })

  it('removes one only with a reason', async () => {
    vi.mocked(platformControlsApi.removeOverride).mockResolvedValue({ tenant_id: 't1', overrides: [], effective_limits: { users: 10, containers_per_month: 5, storage_gb: 5 } })
    renderCard()
    await userEvent.click(await screen.findByRole('button', { name: 'Remove' }))
    const dialog = screen.getByRole('dialog')
    const confirm = within(dialog).getByRole('button', { name: 'Remove override' })
    expect(confirm).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText('Reason'), 'Season over')
    await userEvent.click(confirm)
    expect(platformControlsApi.removeOverride).toHaveBeenCalledWith('t1', 'o1', 'Season over')
  })

  it('offers nothing to change without the plans permission', async () => {
    can.value = false
    renderCard()
    await screen.findByText('Peak season')
    expect(screen.queryByRole('button', { name: 'Add override' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Remove' })).toBeNull()
  })
})
