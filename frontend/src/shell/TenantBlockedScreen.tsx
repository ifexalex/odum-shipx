/**
 * 16.12 — Tenant Offboarded / Suspended full-page state (audit gap A4,
 * prototype gapfix-screens-a.jsx OffboardedScreen).
 *
 * Rendered by StaffLayout/CustomerLayout in place of ALL routed content when
 * the API reports the tenant itself is gone (see auth/tenantGate.ts) — the
 * backend fails every request identically in this state (shared/auth.py,
 * fail-closed), so per-page error banners would just repeat on every screen.
 */
import { useEffect, type JSX } from 'react'
import { useSession } from '../auth/useSession'
import { clearTenantBlocked, useTenantBlocked, type TenantBlockedKind } from '../auth/tenantGate'
import { Button, Icon, KolaMark } from '../design/components'
import { useMaintenanceStatus } from '../hooks/useMaintenance'
import { formatDateTime } from '../lib/format'
import styles from './TenantBlockedScreen.module.css'

const COPY: Record<TenantBlockedKind, { title: string; body: string; hint: string; code: string }> = {
  offboarded: {
    title: 'This account has been closed',
    body: 'Your company is no longer active on ShipX. Its data has been retained per the data-retention policy in case it needs to be exported.',
    hint: 'If you believe this is an error, contact ShipX support.',
    code: 'HTTP 410 · TENANT_OFFBOARDED',
  },
  maintenance: {
    title: 'ShipX is down for maintenance',
    body: 'ShipX is being updated, so the app is paused for everyone for a short while. Your data is safe.',
    hint: 'Try again in a few minutes.',
    code: 'HTTP 503 · MAINTENANCE_MODE',
  },
  suspended: {
    title: 'This account is suspended',
    body: "Your company's ShipX subscription is currently suspended, so access is paused for everyone on the account.",
    hint: 'Your administrator can contact ShipX support to restore access.',
    code: 'HTTP 403 · TENANT_SUSPENDED',
  },
}

/**
 * While the app is stopped for maintenance, re-read the public status every 30 seconds: when the window ends (or the
 * switch is turned off) the screen clears by itself, without a sign-out (platform audit Phase 3b). Shows the window's
 * message and end when there is one.
 */
function MaintenanceRecovery(): JSX.Element | null {
  const { data } = useMaintenanceStatus({ blocked: true })
  const current = data?.current
  useEffect(() => {
    if (data && (!current || current.mode !== 'full')) clearTenantBlocked()
  }, [data, current])
  if (!current) return null
  return (
    <p className={styles.hint}>
      {current.message}
      {current.ends_at ? ` Expected back by ${formatDateTime(current.ends_at)}.` : ''}
    </p>
  )
}

export function TenantBlockedScreen({ kind }: { kind: TenantBlockedKind }): JSX.Element {
  const { session, logout, exitImpersonation } = useSession()
  const copy = COPY[kind]
  const isImpersonating = Boolean(session?.readOnly)

  return (
    <div className={styles.page}>
      <div className={styles.panel}>
        <div className={styles.mark}>
          <KolaMark size={40} color="var(--color-primary-bright)" />
        </div>
        <div className={styles.iconCircle}>
          <Icon
            name={kind === 'maintenance' ? 'clock' : 'suspend'}
            size={28}
            color={kind === 'maintenance' ? 'var(--color-warning)' : 'var(--color-error-strong)'}
          />
        </div>
        <h1 className={styles.title}>{copy.title}</h1>
        <p className={styles.body}>{copy.body}</p>
        <p className={styles.hint}>{copy.hint}</p>
        {kind === 'maintenance' && <MaintenanceRecovery />}
        <div className={styles.actions}>
          {isImpersonating ? (
            <Button variant="primary" size="lg" icon="logout" onClick={exitImpersonation}>
              Exit impersonation
            </Button>
          ) : (
            <>
              <a href="mailto:support@shipx.co" className={styles.supportLink}>
                <Icon name="mail" size={16} />
                Contact support
              </a>
              {(kind === 'suspended' || kind === 'maintenance') && (
                <Button
                  variant="secondary"
                  size="lg"
                  onClick={() => {
                    clearTenantBlocked()
                    window.location.reload()
                  }}
                >
                  Try again
                </Button>
              )}
              <Button variant="ghost" size="lg" icon="logout" onClick={logout} className={styles.signOut}>
                Sign out
              </Button>
            </>
          )}
        </div>
        <div className={styles.code}>{copy.code}</div>
      </div>
    </div>
  )
}

/**
 * Wraps a layout's routed content: renders the full-page blocked state when
 * the gate is tripped, the children otherwise. Bare platform admins are never
 * locked out of the platform console.
 */
export function TenantBlockedGate({ children }: { children: React.ReactNode }): JSX.Element {
  const { session } = useSession()
  const blocked = useTenantBlocked()
  if (blocked && !(session?.isPlatformAdmin && !session?.readOnly)) {
    return <TenantBlockedScreen kind={blocked} />
  }
  return <>{children}</>
}
