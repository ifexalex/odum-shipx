import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { FeatureGate } from './FeatureGate'
import * as useQuotaMod from '../hooks/useQuota'

describe('FeatureGate', () => {
  it('renders children when the feature is unlocked', () => {
    vi.spyOn(useQuotaMod, 'useQuota').mockReturnValue({
      quota: undefined,
      isLoading: false,
      nearingLimit: false,
      atLimit: false,
      overLimitDimension: null,
      features: { byo_paystack: true },
      hasFeature: () => true,
    })

    render(
      <MemoryRouter>
        <FeatureGate
          feature="byo_paystack"
          requiredTier="enterprise"
          title="BYO-Paystack"
          description="Connect your own key."
        >
          <div>Unlocked content</div>
        </FeatureGate>
      </MemoryRouter>,
    )

    expect(screen.getByText('Unlocked content')).toBeInTheDocument()
  })

  it('renders upgrade card when the feature is locked', () => {
    vi.spyOn(useQuotaMod, 'useQuota').mockReturnValue({
      quota: undefined,
      isLoading: false,
      nearingLimit: false,
      atLimit: false,
      overLimitDimension: null,
      features: { byo_paystack: false },
      hasFeature: () => false,
    })

    render(
      <MemoryRouter>
        <FeatureGate
          feature="byo_paystack"
          requiredTier="enterprise"
          title="Bring Your Own Paystack"
          description="Enterprise only."
          benefits={['Own sk_live key']}
        >
          <div>Unlocked content</div>
        </FeatureGate>
      </MemoryRouter>,
    )

    expect(screen.queryByText('Unlocked content')).toBeNull()
    expect(screen.getByText('Bring Your Own Paystack')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /upgrade to Enterprise/i })).toBeInTheDocument()
  })
})
