/** Plans → Limit overrides (platform audit Phase 4c, C-15): the register across tenants. */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { platformControlsApi, type LimitOverride } from '../../../api/platformControls'
import { withQuery } from '../../../test/queryWrapper'
import { PlatformOverrides } from './PlatformOverrides'

vi.mock('../../../api/platformControls', () => ({ platformControlsApi: { register: vi.fn() } }))

const ROW: LimitOverride = {
  id: 'o1', tenant_id: 't1', company_name: 'Acme Freight', slug: 'acme', dimension: 'storage_gb', dimension_label: 'Storage (GB)',
  value: 50, reason: 'Archive migration', expires_at: '2026-12-10T23:59:00Z', status: 'active', created_at: '2026-11-01T00:00:00Z',
  created_by_name: 'Ada', ended_at: null, ended_by_name: null, end_reason: null,
}

describe('PlatformOverrides', () => {
  it('lists overrides in force and narrows to those ending soon', async () => {
    vi.mocked(platformControlsApi.register).mockImplementation(async (days?: number) => ({
      overrides: days ? [] : [ROW],
      expiring_soon: 1,
      expiring_days: 14,
    }))
    render(withQuery(<MemoryRouter><PlatformOverrides /></MemoryRouter>))
    expect(await screen.findByRole('link', { name: 'Acme Freight' })).toHaveAttribute('href', '/platform/tenants/t1?tab=usage')
    expect(screen.getByText('50 GB')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Ending in 14 days/ }))
    expect(platformControlsApi.register).toHaveBeenLastCalledWith(14)
    expect(await screen.findByText('Nothing ends in the next 14 days')).toBeInTheDocument()
  })
})
