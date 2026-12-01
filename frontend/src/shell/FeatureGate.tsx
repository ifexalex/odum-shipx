/**
 * Tier-based feature gate for Tenant Admin screens.
 *
 * Renders `children` when the tenant's subscription tier includes `feature`,
 * or a clean upgrade card pointing to `/admin/plan` when locked. Uses only
 * design-system primitives and CSS custom properties.
 */
import { useContext, type JSX, type ReactNode } from 'react'
import { UNSAFE_NavigationContext } from 'react-router-dom'
import type { PlanFeatureKey } from '../api/tenantManagement'
import { Badge, Button, Card, Icon } from '../design/components'
import { useQuota } from '../hooks/useQuota'

export interface FeatureGateProps {
  feature: PlanFeatureKey
  requiredTier: 'business' | 'enterprise'
  title: string
  description: string
  benefits?: string[]
  children: ReactNode
}

export function FeatureGate({
  feature,
  requiredTier,
  title,
  description,
  benefits,
  children,
}: FeatureGateProps): JSX.Element {
  const { hasFeature } = useQuota()
  const navCtx = useContext(UNSAFE_NavigationContext)

  if (hasFeature(feature)) {
    return <>{children}</>
  }

  const tierLabel = requiredTier === 'enterprise' ? 'Enterprise' : 'Business'

  function handleUpgradeClick(): void {
    if (navCtx?.navigator) {
      navCtx.navigator.push('/admin/plan')
    } else {
      window.location.assign('/admin/plan')
    }
  }

  return (
    <Card padding="large">
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)', maxWidth: 620 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}>
          <Icon name="lock" size={18} color="var(--color-primary)" />
          <strong style={{ fontSize: 'var(--text-md)', color: 'var(--color-ink)' }}>{title}</strong>
          <Badge variant={requiredTier === 'enterprise' ? 'primary' : 'info'} size="sm">
            {tierLabel} plan
          </Badge>
        </div>
        <p style={{ margin: 0, fontSize: 'var(--text-sm)', color: 'var(--color-ink-2)' }}>
          {description}
        </p>
        {benefits && benefits.length > 0 && (
          <ul
            style={{
              margin: 0,
              paddingLeft: 'var(--space-5)',
              fontSize: 'var(--text-xs)',
              color: 'var(--color-ink-3)',
              display: 'flex',
              flexDirection: 'column',
              gap: 'var(--space-1)',
            }}
          >
            {benefits.map((b) => (
              <li key={b}>{b}</li>
            ))}
          </ul>
        )}
        <div style={{ paddingTop: 'var(--space-1)' }}>
          <Button variant="primary" size="sm" icon="star" onClick={handleUpgradeClick}>
            View plans &amp; upgrade to {tierLabel}
          </Button>
        </div>
      </div>
    </Card>
  )
}
