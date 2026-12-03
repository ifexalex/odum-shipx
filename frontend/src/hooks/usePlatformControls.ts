/** Overrides register and feature flag queries (platform audit Phase 4c). */
import { useQuery } from '@tanstack/react-query'
import { platformControlKeys, tenantFeatureKeys } from '../api/keys'
import { platformControlsApi, tenantFeaturesApi } from '../api/platformControls'

export function useOverrideRegister(expiringDays: number | null) {
  return useQuery({
    queryKey: platformControlKeys.register(expiringDays),
    queryFn: () => platformControlsApi.register(expiringDays ?? undefined),
    staleTime: 30_000,
  })
}

export function useTenantOverrides(tenantId: string) {
  return useQuery({
    queryKey: platformControlKeys.tenantOverrides(tenantId),
    queryFn: () => platformControlsApi.tenantOverrides(tenantId),
    staleTime: 30_000,
    enabled: Boolean(tenantId),
  })
}

export function useFeatureFlags() {
  return useQuery({ queryKey: platformControlKeys.flags(), queryFn: () => platformControlsApi.flags(), staleTime: 30_000 })
}

export function useTenantFlags(tenantId: string) {
  return useQuery({
    queryKey: platformControlKeys.tenantFlags(tenantId),
    queryFn: () => platformControlsApi.tenantFlags(tenantId),
    staleTime: 30_000,
    enabled: Boolean(tenantId),
  })
}

/**
 * Whether a feature flag is on for the signed-in user's tenant. Off while loading and when the flags cannot be read,
 * the same as the server's answer when it cannot read them: a flag gates a feature being released.
 */
export function useFeatureFlag(key: string): boolean {
  const query = useQuery({
    queryKey: tenantFeatureKeys.all,
    queryFn: () => tenantFeaturesApi.mine(),
    staleTime: 60_000,
    retry: false,
  })
  return query.data?.enabled.includes(key) ?? false
}
