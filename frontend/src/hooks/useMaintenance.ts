/** Maintenance in force or coming, and ShipX's notices to a tenant's admins (platform audit Phase 3b). */
import { useQuery } from '@tanstack/react-query'
import { maintenanceKeys } from '../api/keys'
import { maintenanceApi } from '../api/maintenance'

/** A scheduled window this close is announced in the apps. */
const SOON_MS = 24 * 60 * 60 * 1000

/**
 * Re-read every minute (every 30 seconds while the app is blocked), so a window's start shows promptly and its end
 * releases a blocked app without a sign-out. The route is public and cached on the server for 5 seconds.
 */
export function useMaintenanceStatus(options: { blocked?: boolean } = {}) {
  return useQuery({
    queryKey: maintenanceKeys.status(),
    queryFn: async () => {
      const status = await maintenanceApi.status()
      const startsAt = status.upcoming?.starts_at
      // Worked out when read (and re-read every minute), not during render.
      return { ...status, upcomingSoon: Boolean(startsAt && new Date(startsAt).getTime() - Date.now() < SOON_MS) }
    },
    staleTime: 15_000,
    refetchInterval: options.blocked ? 30_000 : 60_000,
    retry: false,
  })
}

/** Tenant admins only: pass `enabled: false` for anyone else. */
export function usePlatformNotices(enabled: boolean) {
  return useQuery({ queryKey: maintenanceKeys.notices(), queryFn: () => maintenanceApi.notices(), staleTime: 5 * 60_000, enabled })
}
