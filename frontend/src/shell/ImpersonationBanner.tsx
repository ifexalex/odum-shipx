import { useEffect, useState, type JSX } from 'react'
import { useSession } from '../auth/useSession'
import { Icon } from '../design/components'
import styles from './ImpersonationBanner.module.css'

function formatCountdown(ms: number): string {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000))
  const mm = String(Math.floor(totalSeconds / 60)).padStart(2, '0')
  const ss = String(totalSeconds % 60).padStart(2, '0')
  return `${mm}:${ss}`
}

/**
 * The support-session banner: whose data, started by whom, and the time left (impersonation audit IM-13). Since Phase 3
 * the session reads as a support identity, never one of the tenant's users (IMD-5 (b)).
 *
 * It only shows the countdown. The session provider owns the expiry (one timer): when the banner also exited on its
 * own clock, the second exit found no saved admin session and signed the admin out. Where the admin lands after exit
 * is `SupportSessionExit`'s job.
 */
export function ImpersonationBanner(): JSX.Element | null {
  const { session, exitImpersonation } = useSession()
  const [now, setNow] = useState<number>(() => Date.now())
  const readOnly = session?.readOnly ?? false

  useEffect(() => {
    if (!readOnly) return
    const interval = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(interval)
  }, [readOnly])

  if (!session?.readOnly) return null

  const displayName = session.tenantName ?? 'this tenant'
  const countdownMs = Math.max(0, session.expiresAt - now)

  return (
    <div className={styles.banner} role="alert" aria-live="polite">
      <span className={styles.pill}>
        <Icon name="eye" size={13} color="#fff" />
        Impersonating
      </span>
      <span className={styles.message}>
        Viewing <strong>{displayName}</strong> as support (Tenant Admin view) · <strong>read-only</strong>. All editing is
        disabled.
        {session.startedByName ? (
          <>
            {' '}
            <span className={styles.startedBy}>Started by {session.startedByName}</span>
          </>
        ) : null}
      </span>
      <span className={styles.countdown}>
        <Icon name="clock" size={13} color="#fff" />
        Ends in {formatCountdown(countdownMs)}
      </span>
      <button type="button" className={styles.exitBtn} onClick={exitImpersonation}>
        <Icon name="logout" size={14} color="var(--color-accent-deep)" />
        Exit impersonation
      </button>
    </div>
  )
}
