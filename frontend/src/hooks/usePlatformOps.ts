/** Operations queries: status, jobs and their runs, delivery counts, providers (Phase 3a); maintenance and announcements (3b). */
import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { platformOpsKeys } from '../api/keys'
import { platformCommsApi, platformOpsApi, type DeliveryWindow } from '../api/platformOps'

const MINUTE = 60_000

/** The status page re-reads every minute while open: it is the page an admin watches during an incident. */
export function useOpsStatus() {
  return useQuery({ queryKey: platformOpsKeys.status(), queryFn: () => platformOpsApi.status(), staleTime: 30_000, refetchInterval: MINUTE })
}

export function useOpsProviders() {
  return useQuery({ queryKey: platformOpsKeys.providers(), queryFn: () => platformOpsApi.providers(), staleTime: 5 * MINUTE })
}

export function useOpsJobs() {
  return useQuery({ queryKey: platformOpsKeys.jobs(), queryFn: () => platformOpsApi.jobs(), staleTime: 30_000, refetchInterval: MINUTE })
}

/** One job's runs, 25 at a time; only fetched once the row is expanded. */
export function useOpsJobRuns(job: string, enabled: boolean) {
  return useInfiniteQuery({
    queryKey: platformOpsKeys.runs(job),
    queryFn: ({ pageParam }) => platformOpsApi.jobRuns(job, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last) => last.next_before ?? undefined,
    enabled,
  })
}

/** Delivery counts refresh hourly (the usage job), so a 5-minute stale time loses nothing. */
export function useOpsDelivery(days: DeliveryWindow) {
  return useQuery({ queryKey: platformOpsKeys.delivery(days), queryFn: () => platformOpsApi.delivery(days), staleTime: 5 * MINUTE })
}

/** Maintenance windows, live and recent (platform audit Phase 3b). */
export function usePlatformMaintenanceWindows() {
  return useQuery({ queryKey: platformOpsKeys.windows(), queryFn: () => platformCommsApi.windows(), staleTime: 30_000, refetchInterval: MINUTE })
}

/** Announcements to tenant admins, with reach and read counts. */
export function usePlatformAnnouncements() {
  return useQuery({ queryKey: platformOpsKeys.announcements(), queryFn: () => platformCommsApi.announcements(), staleTime: 30_000 })
}
