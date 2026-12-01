/**
 * The maintenance strip at the top of the tenant apps (platform audit Phase 3b, C-21).
 *
 * While a read-only window is in force: "ShipX is read-only until …", with the window's message; changes are refused
 * meanwhile (503 `MAINTENANCE_READ_ONLY`, shown beside the action). Within a day of a scheduled window: when it is and
 * what it does. A full stop is the blocked screen instead (TenantBlockedScreen). Reads the public status route.
 */
import type { JSX } from 'react'
import type { MaintenancePeriod } from '../api/maintenance'
import { Banner } from '../design/components'
import { useMaintenanceStatus } from '../hooks/useMaintenance'
import { formatDateTime } from '../lib/format'

function effect(period: MaintenancePeriod): string {
  return period.mode === 'full'
    ? 'ShipX will be unavailable while it runs.'
    : 'You will be able to view everything, but not create or change anything.'
}

export function MaintenanceBanner(): JSX.Element | null {
  const { data } = useMaintenanceStatus()
  const current = data?.current
  if (current && current.mode === 'read_only') {
    return (
      <div style={{ marginBottom: 'var(--space-3)' }}>
        <Banner variant="warning" title={current.ends_at ? `ShipX is read-only until ${formatDateTime(current.ends_at)}` : 'ShipX is read-only'}>
          {current.message ?? 'Maintenance is under way. You can view everything; changes must wait until it ends.'}
        </Banner>
      </div>
    )
  }
  const upcoming = data?.upcoming
  if (!current && upcoming?.starts_at && data?.upcomingSoon) {
    return (
      <div style={{ marginBottom: 'var(--space-3)' }}>
        <Banner variant="info" title={`Maintenance from ${formatDateTime(upcoming.starts_at)} to ${formatDateTime(upcoming.ends_at ?? upcoming.starts_at)}`}>
          {effect(upcoming)} {upcoming.message}
        </Banner>
      </div>
    )
  }
  return null
}
