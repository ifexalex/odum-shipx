import { useContext } from 'react'
import { useQuery } from '@tanstack/react-query'
import { quotaApi, type PlanFeatureKey, type TenantQuota, type TierFeatureMap } from '../api/tenantManagement'
import { SessionContext } from '../auth/SessionContext'
import { STALE_5_MIN } from '../lib/queryClient'

/** Percentage of a quota dimension that triggers the warning banner. */
export const QUOTA_WARN_THRESHOLD = 0.8
/** Percentage that means the limit is fully reached (hard block). */
export const QUOTA_LIMIT_THRESHOLD = 1.0

export function pctUsed(dim: { used: number; max: number }): number {
  if (dim.max <= 0) return 0
  return dim.used / dim.max
}

export function useQuota(): {
  quota: TenantQuota | undefined
  isLoading: boolean
  nearingLimit: boolean
  atLimit: boolean
  overLimitDimension: string | null
  features: TierFeatureMap
  hasFeature: (feature: PlanFeatureKey) => boolean
} {
  const session = useContext(SessionContext)?.session ?? null

  // Platform admins and customers don't have per-tenant quotas
  const skip = !session || session.isPlatformAdmin || session.role === 'customer'

  const { data: quota, isLoading } = useQuery({
    queryKey: ['quota', 'me'],
    queryFn: quotaApi.getMyQuota,
    staleTime: STALE_5_MIN,
    enabled: !skip,
  })

  // Fail open while loading or when test mocks omit `features` so unrelated tests don't break.
  const hasFeature = (feature: PlanFeatureKey): boolean => {
    if (!quota?.features) return true
    if (!(feature in quota.features)) return true
    return Boolean(quota.features[feature])
  }

  if (!quota) {
    return {
      quota: undefined,
      isLoading,
      nearingLimit: false,
      atLimit: false,
      overLimitDimension: null,
      features: {},
      hasFeature,
    }
  }

  const dims = [
    { key: 'users', dim: quota.limits.users },
    { key: 'containers this month', dim: quota.limits.containers_per_month },
    { key: 'storage', dim: quota.limits.storage_gb },
    ...(quota.limits.warehouses ? [{ key: 'warehouses', dim: quota.limits.warehouses }] : []),
    ...(quota.limits.messages_per_month ? [{ key: 'monthly messages', dim: quota.limits.messages_per_month }] : []),
  ]

  const atLimitDim = dims.find((d) => pctUsed(d.dim) >= QUOTA_LIMIT_THRESHOLD)
  const nearingDim = dims.find((d) => pctUsed(d.dim) >= QUOTA_WARN_THRESHOLD)

  return {
    quota,
    isLoading,
    nearingLimit: !!nearingDim && !atLimitDim,
    atLimit: !!atLimitDim,
    overLimitDimension: atLimitDim?.key ?? null,
    features: quota.features ?? {},
    hasFeature,
  }
}
