/** Plans → Feature flags (platform audit Phase 4c, C-16): create, edit per plan, delete with the key typed. */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformControlsApi, type FeatureFlag } from '../../../api/platformControls'
import { withQuery } from '../../../test/queryWrapper'
import { PlatformFeatureFlags } from './PlatformFeatureFlags'

vi.mock('../../../hooks/usePlatformSecurity', () => ({ useCanPlatform: () => true }))
vi.mock('../../../api/platformControls', () => ({
  platformControlsApi: { flags: vi.fn(), createFlag: vi.fn(), updateFlag: vi.fn(), deleteFlag: vi.fn() },
}))

const FLAG: FeatureFlag = {
  key: 'bulk_release', description: 'Release many notes at once.', default_enabled: false, plan_values: { enterprise: true },
  tenants_on: 2, tenants_off: 1, created_at: '2026-11-01T00:00:00Z', created_by_name: 'Ada', updated_at: '2026-12-01T00:00:00Z',
  updated_by_name: 'Ada',
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(platformControlsApi.flags).mockResolvedValue([FLAG])
})

describe('PlatformFeatureFlags', () => {
  it('lists flags with their default, plans and tenant settings', async () => {
    render(withQuery(<PlatformFeatureFlags />))
    expect(await screen.findByText('bulk_release')).toBeInTheDocument()
    expect(screen.getByText('Enterprise on')).toBeInTheDocument()
    expect(screen.getByText('2 on · 1 off')).toBeInTheDocument()
  })

  it('creates a flag on for one plan', async () => {
    vi.mocked(platformControlsApi.createFlag).mockResolvedValue(FLAG)
    render(withQuery(<PlatformFeatureFlags />))
    await userEvent.click(await screen.findByRole('button', { name: 'New flag' }))
    const dialog = screen.getByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Key'), 'Bad Key')
    expect(within(dialog).getByText(/starting with a letter/)).toBeInTheDocument()
    await userEvent.clear(within(dialog).getByLabelText('Key'))
    await userEvent.type(within(dialog).getByLabelText('Key'), 'new_billing')
    await userEvent.type(within(dialog).getByLabelText('What it turns on'), 'The new billing screen.')
    await userEvent.selectOptions(within(dialog).getByLabelText('Business'), 'on')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Create flag' }))
    expect(platformControlsApi.createFlag).toHaveBeenCalledWith({
      key: 'new_billing',
      description: 'The new billing screen.',
      default_enabled: false,
      plan_values: { business: true },
    })
  })

  it('edits the plan values, keeping the others', async () => {
    vi.mocked(platformControlsApi.updateFlag).mockResolvedValue(FLAG)
    render(withQuery(<PlatformFeatureFlags />))
    await userEvent.click(await screen.findByRole('button', { name: 'Edit' }))
    const dialog = screen.getByRole('dialog')
    await userEvent.selectOptions(within(dialog).getByLabelText('Default for every tenant'), 'on')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save flag' }))
    expect(platformControlsApi.updateFlag).toHaveBeenCalledWith('bulk_release', {
      description: 'Release many notes at once.',
      default_enabled: true,
      plan_values: { enterprise: true },
    })
  })

  it('deletes only after the key is typed', async () => {
    vi.mocked(platformControlsApi.deleteFlag).mockResolvedValue(undefined)
    render(withQuery(<PlatformFeatureFlags />))
    await userEvent.click(await screen.findByRole('button', { name: 'Delete' }))
    const dialog = screen.getByRole('dialog')
    const confirm = within(dialog).getByRole('button', { name: 'Delete flag' })
    expect(confirm).toBeDisabled()
    await userEvent.type(within(dialog).getByRole('textbox'), 'bulk_release')
    await userEvent.click(confirm)
    expect(platformControlsApi.deleteFlag).toHaveBeenCalledWith('bulk_release')
  })
})
