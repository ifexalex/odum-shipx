/** Plans, subscriptions and revenue queries (platform audit Phase 4a). */
import { useQuery } from '@tanstack/react-query'
import { platformRevenueKeys } from '../api/keys'
import { platformRevenueApi } from '../api/platformRevenue'

export function useRevenueSummary() {
  return useQuery({ queryKey: platformRevenueKeys.summary(), queryFn: () => platformRevenueApi.revenue(), staleTime: 60_000 })
}

export function usePlanCatalog() {
  return useQuery({ queryKey: platformRevenueKeys.catalog(), queryFn: () => platformRevenueApi.catalog(), staleTime: 60_000 })
}

export function useTenantSubscription(tenantId: string) {
  return useQuery({
    queryKey: platformRevenueKeys.subscription(tenantId),
    queryFn: () => platformRevenueApi.tenantSubscription(tenantId),
    staleTime: 30_000,
    enabled: Boolean(tenantId),
  })
}
