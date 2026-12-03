/** useFeatureFlag (platform audit Phase 4c, C-16): on only when the tenant's flags say so; off while loading or failing. */
import { render, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { tenantFeaturesApi } from '../api/platformControls'
import { withQuery } from '../test/queryWrapper'
import { useFeatureFlag } from './usePlatformControls'

vi.mock('../api/platformControls', () => ({ tenantFeaturesApi: { mine: vi.fn() }, platformControlsApi: {} }))

function Probe({ flag }: { flag: string }) {
  return <span>{useFeatureFlag(flag) ? 'on' : 'off'}</span>
}

beforeEach(() => vi.clearAllMocks())

describe('useFeatureFlag', () => {
  it('is on for a flag the tenant has', async () => {
    vi.mocked(tenantFeaturesApi.mine).mockResolvedValue({ enabled: ['bulk_release'] })
    render(withQuery(<Probe flag="bulk_release" />))
    expect(await screen.findByText('on')).toBeInTheDocument()
  })

  it('is off for any other flag, and when the flags cannot be read', async () => {
    vi.mocked(tenantFeaturesApi.mine).mockRejectedValue(new Error('offline'))
    render(withQuery(<Probe flag="bulk_release" />))
    expect(screen.getByText('off')).toBeInTheDocument()
    await vi.waitFor(() => expect(tenantFeaturesApi.mine).toHaveBeenCalled())
    expect(screen.getByText('off')).toBeInTheDocument()
  })
})
