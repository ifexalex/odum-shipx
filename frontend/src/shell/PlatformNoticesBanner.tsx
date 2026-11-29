/**
 * Notices from ShipX to a tenant's admins (platform audit Phase 3b, C-22): shown at the top of the staff app for
 * tenant admins until they dismiss them. Dismissing records the read (`POST /v1/tenant/platform-notices/{id}/read`),
 * which the platform counts. At most three at a time, the newest first.
 */
import { useState, type JSX } from 'react'
import { maintenanceApi, type PlatformNotice } from '../api/maintenance'
import { Banner, type BannerVariant } from '../design/components'
import { usePlatformNotices } from '../hooks/useMaintenance'

const SHOWN = 3

function variantOf(notice: PlatformNotice): BannerVariant {
  if (notice.severity === 'critical') return 'error'
  return notice.severity === 'warning' ? 'warning' : 'info'
}

export function PlatformNoticesBanner({ enabled }: { enabled: boolean }): JSX.Element | null {
  const { data } = usePlatformNotices(enabled)
  const [dismissed, setDismissed] = useState<string[]>([])
  const unread = (data ?? []).filter((n) => !n.read && !dismissed.includes(n.id)).slice(0, SHOWN)
  if (!enabled || unread.length === 0) return null

  function dismiss(id: string): void {
    setDismissed((prev) => [...prev, id])
    // Hidden at once; a failed write (e.g. during read-only maintenance) only means it shows again next visit.
    maintenanceApi.markNoticeRead(id).catch(() => undefined)
  }

  return (
    <div style={{ display: 'grid', gap: 'var(--space-2)', marginBottom: 'var(--space-3)' }} aria-label="Notices from ShipX">
      {unread.map((notice) => (
        <Banner key={notice.id} variant={variantOf(notice)} title={`From ShipX: ${notice.title}`} dismissible onDismiss={() => dismiss(notice.id)}>
          <span style={{ whiteSpace: 'pre-line' }}>{notice.body}</span>
        </Banner>
      ))}
    </div>
  )
}
