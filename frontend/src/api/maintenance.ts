/**
 * What the tenant apps read about the platform (platform audit Phase 3b, C-21, C-22): maintenance in force or coming,
 * and notices from ShipX to a tenant's admins.
 */
import { apiRequest } from './client'

export interface MaintenancePeriod {
  mode: 'full' | 'read_only'
  /** Null for the emergency switch, which has no message or end. */
  message: string | null
  starts_at: string | null
  ends_at: string | null
}

export interface MaintenanceStatus {
  current: MaintenancePeriod | null
  /** The next scheduled window within a week. */
  upcoming: MaintenancePeriod | null
}

export interface PlatformNotice {
  id: string
  title: string
  body: string
  severity: 'info' | 'warning' | 'critical'
  starts_at: string
  expires_at: string | null
  read: boolean
}

export const maintenanceApi = {
  /** Public: works signed out, and while the app is blocked. */
  status: () => apiRequest<MaintenanceStatus>({ method: 'GET', path: '/v1/status/maintenance' }),
  /** Tenant admins only. */
  notices: () => apiRequest<PlatformNotice[]>({ method: 'GET', path: '/v1/tenant/platform-notices' }),
  markNoticeRead: (id: string) =>
    apiRequest<{ id: string; read: boolean }>({ method: 'POST', path: `/v1/tenant/platform-notices/${id}/read` }),
}
