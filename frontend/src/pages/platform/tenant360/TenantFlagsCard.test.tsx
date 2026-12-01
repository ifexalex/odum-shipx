/** Tenant 360 feature flags (platform audit Phase 4c, C-16): each flag's value here and its source; set or clear it. */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformControlsApi, type TenantFlag } from '../../../api/platformControls'
import { withQuery } from '../../../test/queryWrapper'
import { TenantFlagsCard } from './TenantFlagsCard'

vi.mock('../../../hooks/usePlatformSecurity', () => ({ useCanPlatform: () => true }))
vi.mock('../../../api/platformControls', () => ({
  platformControlsApi: { tenantFlags: vi.fn(), setTenantFlag: vi.fn(), clearTenantFlag: vi.fn() },
}))

const FLAGS: TenantFlag[] = [
  { key: 'bulk_release', description: 'Release many notes at once.', enabled: true, source: 'plan', tenant_value: null, reason: null, set_at: null, set_by_name: null },
  { key: 'new_billing', description: 'The new billing screen.', enabled: false, source: 'tenant', tenant_value: false, reason: 'Asked to wait', set_at: '2026-12-01T00:00:00Z', set_by_name: 'Ada' },
]

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(platformControlsApi.tenantFlags).mockResolvedValue(FLAGS)
})

describe('TenantFlagsCard', () => {
  it('shows where each value comes from', async () => {
    render(withQuery(<TenantFlagsCard tenantId="t1" />))
    expect(await screen.findByText('bulk_release')).toBeInTheDocument()
    expect(screen.getByText('From its plan')).toBeInTheDocument()
    expect(screen.getByText('Set for this tenant')).toBeInTheDocument()
    expect(screen.getByText(/Asked to wait/)).toBeInTheDocument()
  })

  it('turns a flag off for this tenant with a reason', async () => {
    vi.mocked(platformControlsApi.setTenantFlag).mockResolvedValue(FLAGS)
    render(withQuery(<TenantFlagsCard tenantId="t1" />))
    await screen.findByText('bulk_release')
    await userEvent.click(screen.getByRole('button', { name: 'Turn off' }))
    const dialog = screen.getByRole('dialog')
    await userEvent.type(within(dialog).getByLabelText('Reason'), 'Pilot tenant')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Turn off' }))
    expect(platformControlsApi.setTenantFlag).toHaveBeenCalledWith('t1', 'bulk_release', { enabled: false, reason: 'Pilot tenant' })
  })

  it('lets a tenant follow its plan again', async () => {
    vi.mocked(platformControlsApi.clearTenantFlag).mockResolvedValue(FLAGS)
    render(withQuery(<TenantFlagsCard tenantId="t1" />))
    await userEvent.click(await screen.findByRole('button', { name: 'Use plan setting' }))
    expect(platformControlsApi.clearTenantFlag).toHaveBeenCalledWith('t1', 'new_billing')
  })
})
