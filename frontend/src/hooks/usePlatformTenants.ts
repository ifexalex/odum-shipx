import { useQuery } from '@tanstack/react-query'
import { platformApi } from '../api/tenantManagement'
import { platformAuditKeys, platformDashboardKeys, platformOverviewKeys, platformTenantKeys } from '../api/keys'
import { STALE_30S, STALE_5_MIN } from '../lib/queryClient'

/**
 * Every tenant, with the API's cursor followed to the end (audit PA-02: it used to stop silently at 50). For the
 * dashboard's health table and the audit log's tenant filter; the Tenants page pages on the server instead.
 */
export function usePlatformTenantList() {
  return useQuery({
    queryKey: platformTenantKeys.list(),
    queryFn: () => platformApi.listAllTenants(),
    staleTime: STALE_5_MIN,
  })
}

/** Cross-tenant totals for the platform dashboard. Refreshed by any tenant write (api/cacheInvalidation.ts). */
export function usePlatformDashboardStats() {
  return useQuery({
    queryKey: platformDashboardKeys.summary(),
    queryFn: () => platformApi.dashboard(),
    staleTime: STALE_5_MIN,
  })
}

/** The newest platform audit events, for the dashboard's activity feed. Non-fatal: the dashboard renders without it. */
export function useRecentPlatformActivity(limit: number) {
  return useQuery({
    queryKey: platformAuditKeys.recent(limit),
    queryFn: () => platformApi.auditLog({ limit }),
  })
}

/** A tenant's staff users (platform tenant page, Users tab). */
export function usePlatformTenantUsers(tenantId: string) {
  return useQuery({
    queryKey: platformTenantKeys.users(tenantId),
    queryFn: () => platformApi.tenantUsers(tenantId),
    enabled: !!tenantId,
    staleTime: STALE_30S,
  })
}

/** A tenant's configuration, secrets masked by the server (platform tenant page, Configuration tab). */
export function usePlatformTenantConfig(tenantId: string) {
  return useQuery({
    queryKey: platformTenantKeys.config(tenantId),
    queryFn: () => platformApi.tenantConfig(tenantId),
    enabled: !!tenantId,
    staleTime: STALE_30S,
  })
}

/** The last 50 platform audit entries about one tenant (platform tenant page, Audit tab). */
export function usePlatformTenantAudit(tenantId: string) {
  return useQuery({
    queryKey: platformAuditKeys.forTenant(tenantId),
    queryFn: () => platformApi.auditLog({ tenant_id: tenantId, limit: 50 }),
    enabled: !!tenantId,
    staleTime: STALE_30S,
  })
}

/** How often to look again while the hourly job has an export queued or running. */
export const EXPORT_POLL_MS = 60_000

/** The offboarded tenant's data export (audit BE-10). Polls while one is queued or being written. */
export function useOffboardingExport(tenantId: string, enabled: boolean) {
  return useQuery({
    queryKey: platformTenantKeys.offboardingExport(tenantId),
    queryFn: () => platformApi.offboardingExport(tenantId),
    enabled: enabled && !!tenantId,
    staleTime: STALE_30S,
    refetchInterval: (query) => {
      const status = query.state.data?.status
      return status === 'pending' || status === 'running' || query.state.data?.retrying ? EXPORT_POLL_MS : false
    },
  })
}

/** The Overview's KPIs, attention queue and trends in one call (platform audit Phase 2a). */
export function usePlatformOverview() {
  return useQuery({
    queryKey: platformOverviewKeys.all,
    queryFn: () => platformApi.overview(),
    staleTime: STALE_30S,
  })
}


// ─── Tenant 360 (platform audit Phase 2b) ────────────────────────────────────

/** The Tenant 360 header and Overview tab: health, usage, primary contact, suspension, issues and timeline. */
export function usePlatformTenantSummary(tenantId: string) {
  return useQuery({
    queryKey: platformTenantKeys.summary(tenantId),
    queryFn: () => platformApi.tenantSummary(tenantId),
    enabled: !!tenantId,
    staleTime: STALE_30S,
  })
}

/** One of the tenant's daily metrics over the last `days` days (Overview tab's usage chart). */
export function usePlatformTenantMetric(tenantId: string, metric: string, days: number) {
  return useQuery({
    queryKey: platformTenantKeys.metric(tenantId, metric, days),
    queryFn: () => platformApi.metricSeries(metric, days, tenantId),
    enabled: !!tenantId,
    staleTime: STALE_5_MIN,
  })
}

/** Internal notes on the tenant, pinned first (Support tab). */
export function usePlatformTenantNotes(tenantId: string) {
  return useQuery({
    queryKey: platformTenantKeys.notes(tenantId),
    queryFn: () => platformApi.tenantNotes(tenantId),
    enabled: !!tenantId,
    staleTime: STALE_30S,
  })
}

/** The people platform staff deal with at the tenant, primary first (Support tab). */
export function usePlatformTenantContacts(tenantId: string) {
  return useQuery({
    queryKey: platformTenantKeys.contacts(tenantId),
    queryFn: () => platformApi.tenantContacts(tenantId),
    enabled: !!tenantId,
    staleTime: STALE_30S,
  })
}

/** What one support session opened, oldest first; fetched only when asked for (impersonation audit IM-09). */
export function usePlatformSupportSessionAccess(sessionId: string | null) {
  return useQuery({
    queryKey: platformTenantKeys.supportSessionAccess(sessionId ?? ''),
    queryFn: () => platformApi.supportSessionAccess(sessionId ?? ''),
    enabled: !!sessionId,
    staleTime: STALE_30S,
  })
}

/** The tenant's support (impersonation) sessions, newest first (Support tab). */
export function usePlatformImpersonationSessions(tenantId: string) {
  return useQuery({
    queryKey: platformTenantKeys.impersonationSessions(tenantId),
    queryFn: () => platformApi.impersonationSessions(tenantId),
    enabled: !!tenantId,
    staleTime: STALE_30S,
  })
}

/** The tenant's suspension history, newest first (Overview tab). */
export function usePlatformTenantSuspensions(tenantId: string) {
  return useQuery({
    queryKey: platformTenantKeys.suspensions(tenantId),
    queryFn: () => platformApi.tenantSuspensions(tenantId),
    enabled: !!tenantId,
    staleTime: STALE_30S,
  })
}
