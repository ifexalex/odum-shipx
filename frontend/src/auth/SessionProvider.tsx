import { useEffect, useRef, useState, type JSX, type ReactNode } from 'react'
import { platformApi } from '../api/tenantManagement'
import {
  beginInteractiveLogin,
  completeInteractiveLogin,
  signIn as cognitoSignIn,
  signOut as cognitoSignOut,
  submitMfaCode,
  verifyMfaSetup,
  type CognitoPoolKind,
  type CognitoTokens,
} from './authClient'
import { sessionFromIdToken } from './jwt'
import { establishServerSession, revokeServerSession, silentRefresh } from './sessionApi'
import { SessionContext, type SessionStatus } from './SessionContext'
import { SessionTimeoutModal } from './SessionTimeoutModal'
import {
  endAbandonedSupportSession,
  forgetOpenSupportSession,
  rememberOpenSupportSession,
  supportSessionView,
} from './supportSession'
import { noteSupportSessionExit } from './supportSessionExit'
import { useRegisterSessionActions } from './sessionBridge'
import { clearActiveTokens, getActiveIdToken, setActiveTokens, setSupportSession } from './tokenStore'
import type { Session, SupportSessionStart, UserRole } from './types'
import { useIdleTimeout } from './useIdleTimeout'

// Inactivity timeout: warn after this long idle, then hard-logout after the
// warning countdown. Overridable per environment; defaults 30 min + 60 s.
function _positiveEnv(raw: unknown, fallback: number): number {
  const n = Number(raw)
  return Number.isFinite(n) && n > 0 ? n : fallback
}
const IDLE_MS = _positiveEnv(import.meta.env.VITE_IDLE_TIMEOUT_MINUTES, 30) * 60_000
const WARNING_MS = _positiveEnv(import.meta.env.VITE_IDLE_WARNING_SECONDS, 60) * 1_000

export interface SessionProviderProps {
  children: ReactNode
  /** Fires on every session transition (login/logout/impersonation start/exit) — wire to queryClient.clear() in Task 09. */
  onSessionChange?: (session: Session | null) => void
  /** Fires when an impersonation session hits its 30-minute hard expiry. */
  onImpersonationExpire?: () => void
}

// Refresh ahead of the actual expiry so a request never races a just-expired
// token — 80% of the token's remaining lifetime from the moment it was issued.
const REFRESH_SAFETY_MARGIN = 0.8

export function SessionProvider({
  children,
  onSessionChange,
  onImpersonationExpire,
}: SessionProviderProps): JSX.Element {
  const [session, setSession] = useState<Session | null>(null)
  // Starts 'loading', not 'unauthenticated' — the mount effect below always
  // attempts a silent restore before anything renders a login screen; see
  // RoleGuard/RootRedirect, which both treat 'loading' as "wait," not "bounce."
  const [status, setStatus] = useState<SessionStatus>('loading')
  // Epoch-ms hard-logout deadline while the inactivity warning is showing; null hides it.
  const [idleDeadline, setIdleDeadline] = useState<number | null>(null)
  const refreshTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  // The support session's hard end (its only expiry owner, IM-13).
  const supportTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  // During a support session: the session, and the platform admin's own session under it, restored on exit. Refs, not
  // state, so the expiry timer's and the API client's calls see the current values (impersonation audit Phase 3: the
  // admin's token stays active and keeps refreshing throughout).
  const supportRef = useRef<SupportSessionStart | null>(null)
  const adminRef = useRef<Session | null>(null)
  // Single-flight deduplication so concurrent 401 recoveries share one /v1/auth/refresh call.
  const inFlightRefreshRef = useRef<Promise<void> | null>(null)
  // Track the last identity tuple so routine token refreshes do not wipe React Query cache.
  const lastIdentityRef = useRef<string | null>(null)
  const authChannelRef = useRef<BroadcastChannel | null>(null)

  function clearTimers(): void {
    if (refreshTimer.current) clearTimeout(refreshTimer.current)
    refreshTimer.current = null
    clearSupportTimer()
  }

  function clearSupportTimer(): void {
    if (supportTimer.current) clearTimeout(supportTimer.current)
    supportTimer.current = null
  }

  /** Forget the support session in this tab (not on the server). Returns the admin's session it was laid over. */
  function dropSupportSession(): Session | null {
    clearSupportTimer()
    forgetOpenSupportSession()
    setSupportSession(null)
    const admin = adminRef.current
    supportRef.current = null
    adminRef.current = null
    return admin
  }

  function applySession(next: Session | null): void {
    setSession(next)
    const nextIdentity = next ? `${next.userId}|${next.tenantId}|${next.readOnly ? 'ro' : 'rw'}` : null
    if (nextIdentity !== lastIdentityRef.current) {
      lastIdentityRef.current = nextIdentity
      onSessionChange?.(next)
    }
  }

  // `function` declarations (not `useCallback` consts) so scheduleRefresh and
  // refreshNow can reference each other regardless of textual order — both
  // are hoisted within this component body.
  function scheduleRefresh(next: Session): void {
    if (refreshTimer.current) clearTimeout(refreshTimer.current)
    const delay = (next.expiresAt - Date.now()) * REFRESH_SAFETY_MARGIN
    if (delay <= 0) return
    refreshTimer.current = setTimeout(() => {
      // refreshNow() throws on failure so recoverFrom401's explicit `await`
      // can catch it — but nothing awaits this background/scheduled firing,
      // so an uncaught rejection here would surface as an unhandled promise
      // rejection instead. The failure is already fully handled inside
      // refreshNow() (status/session cleared) before it throws.
      refreshNow().catch(() => undefined)
    }, delay)
  }

  // Exchanges the httpOnly refresh-token cookie (services/auth/handler.py)
  // for a fresh ID token — never a raw Cognito refresh token passed through
  // JS. Used both for the proactive 80%-of-lifetime refresh and for the
  // mount-time silent restore below (same cookie, same call).
  //
  // A token the app cannot turn into a session (an account no ShipX company knows) is dropped and its cookie
  // revoked, so the visitor lands on the sign-in page. Found live 2026-12-07: the throw escaped the mount-time
  // restore, the status stayed 'loading' and every page, the sign-in page included, spun until site data was cleared.
  async function restoreFromCookie(): Promise<boolean> {
    const tokens = await silentRefresh()
    if (!tokens) return false
    let next: Session
    try {
      next = sessionFromIdToken(tokens.idToken, {
        tenantId: tokens.tenantId,
        role: tokens.role,
        roles: tokens.roles,
      })
    } catch (err) {
      console.warn('Discarding a session the app cannot use:', err instanceof Error ? err.message : err)
      clearActiveTokens()
      void revokeServerSession()
      return false
    }
    setActiveTokens({ idToken: tokens.idToken, tokenType: 'cognito' })
    // A refresh during a support session renews the admin's sign-in under it and keeps showing the tenant.
    const support = supportRef.current
    if (support) {
      adminRef.current = next
      applySession(supportSessionView(next, support))
    } else {
      applySession(next)
    }
    scheduleRefresh(next)
    return true
  }

  async function refreshNow(): Promise<void> {
    if (inFlightRefreshRef.current) {
      return inFlightRefreshRef.current
    }
    const pending = (async () => {
      const restored = await restoreFromCookie()
      if (!restored) {
        clearActiveTokens()
        applySession(null)
        setStatus('unauthenticated')
        // Throws (rather than resolving) so the Task 05 API client's 401-recovery
        // path (recoverFrom401) hits its catch block and logs out immediately,
        // instead of retrying the original request with no Authorization header
        // just to get a second, redundant 401.
        throw new Error('Session could not be refreshed')
      }
      setStatus('authenticated')
    })().finally(() => {
      inFlightRefreshRef.current = null
    })
    inFlightRefreshRef.current = pending
    return pending
  }

  // Cross-tab logout sync: signing out in one tab immediately clears sibling tabs.
  useEffect(() => {
    if (typeof BroadcastChannel === 'undefined') return
    const channel = new BroadcastChannel('shipx-auth')
    authChannelRef.current = channel
    channel.onmessage = (event: MessageEvent) => {
      if (event.data === 'logout') {
        clearTimers()
        dropSupportSession()
        clearActiveTokens()
        applySession(null)
        setStatus('unauthenticated')
      }
    }
    return () => {
      channel.close()
      authChannelRef.current = null
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Silent restore on mount — this is what makes a page reload keep the user
  // signed in. The in-memory ID token is gone after any reload (by design,
  // never persisted — see 11_security_and_compliance.md), but the httpOnly
  // refresh-token cookie set by login() below survives it, so the very first
  // thing this provider does is try to trade that cookie for a fresh token
  // before any route ever gets a chance to redirect to /login.
  useEffect(() => {
    let cancelled = false
    void (async () => {
      const restored = await restoreFromCookie()
      if (cancelled) return
      setStatus(restored ? 'authenticated' : 'unauthenticated')
      // A reload drops a support session's in-memory token; end the server session it left open (IM-13).
      if (restored) endAbandonedSupportSession()
    })()
    return () => {
      cancelled = true
    }
    // Mount-only — restoreFromCookie/setStatus are stable within this component instance.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  async function login(email: string, password: string, options: { pool?: CognitoPoolKind } = {}): Promise<Session> {
    setStatus('loading')
    try {
      return finishCognitoLogin(await cognitoSignIn(email, password, options))
    } catch (err) {
      setStatus('unauthenticated')
      throw err
    }
  }

  // The second step of a platform admin's sign-in (platform audit Phase 1b): the authenticator code, or the first
  // code from a newly added authenticator app.
  async function completeMfa(step: 'code' | 'setup', code: string): Promise<Session> {
    setStatus('loading')
    try {
      return finishCognitoLogin(await (step === 'code' ? submitMfaCode(code) : verifyMfaSetup(code)))
    } catch (err) {
      setStatus('unauthenticated')
      throw err
    }
  }

  function finishCognitoLogin(tokens: CognitoTokens): Session {
    // A platform-pool token carries no tenant or group claims: the pool itself is the platform-admin grant
    // (shared/platform_identity.py), and the backend directory decides the rest.
    const platform = tokens.pool === 'platform'
    const next = sessionFromIdToken(tokens.idToken, {
      tenantId: platform ? 'PLATFORM' : tokens.tenantId,
      role: platform ? 'platform_admin' : tokens.role,
      roles: platform ? ['platform_admin'] : tokens.roles,
    })
    setActiveTokens({ idToken: tokens.idToken, tokenType: 'cognito' })
    applySession(next)
    setStatus('authenticated')
    scheduleRefresh(next)
    // Persist the refresh token server-side as an httpOnly cookie so a
    // reload can silently restore the session (see restoreFromCookie
    // above). Best-effort: the current tab already has a working session
    // regardless of whether this succeeds — a failure here only means the
    // user won't survive their next reload, not that login itself failed.
    void establishServerSession(tokens.refreshToken, tokens.pool ?? 'tenant').catch((err: unknown) => {
      console.warn('Failed to persist session for reload — will not survive a page refresh', err)
    })
    return next
  }

  // Interactive (Entra) login — a redirect, not an in-app credential exchange.
  // beginLogin navigates away to Entra; completeLogin runs on the /auth/callback
  // route when the browser returns. The httpOnly refresh cookie is set by the
  // backend callback itself, so (unlike Cognito's login) there's no
  // establishServerSession step here — the token already round-tripped the server.
  async function beginLogin(): Promise<void> {
    setStatus('loading')
    try {
      await beginInteractiveLogin()
    } catch (err) {
      setStatus('unauthenticated')
      throw err
    }
  }

  async function completeLogin(code: string, state: string): Promise<Session> {
    setStatus('loading')
    try {
      const tokens = await completeInteractiveLogin(code, state)
      const next = sessionFromIdToken(tokens.idToken, {
        tenantId: tokens.tenantId,
        role: tokens.role,
        roles: tokens.roles,
      })
      setActiveTokens({ idToken: tokens.idToken, tokenType: 'cognito' })
      applySession(next)
      setStatus('authenticated')
      scheduleRefresh(next)
      return next
    } catch (err) {
      // The backend's callback may already have set the session cookie for an account the app cannot use; revoke
      // it, or the next page load would restore that same session.
      void revokeServerSession()
      setStatus('unauthenticated')
      throw err
    }
  }

  function logout(): void {
    const activeSessionId = supportRef.current?.sessionId
    const activeIdToken = getActiveIdToken()
    clearTimers()
    dropSupportSession()
    // End the support session on the server while the admin's token is still set (the request takes its headers
    // before the first await), so IMPERSONATION_END is audited rather than the session left to expire.
    if (activeSessionId) void platformApi.endImpersonation(activeSessionId).catch(() => {})
    cognitoSignOut()
    clearActiveTokens()
    applySession(null)
    setStatus('unauthenticated')
    try {
      authChannelRef.current?.postMessage('logout')
    } catch {
      // BroadcastChannel may be closed during teardown.
    }
    void revokeServerSession(activeIdToken)
  }

  function startImpersonation(start: SupportSessionStart): void {
    const admin = adminRef.current ?? session
    if (!admin) throw new Error('Cannot start a support session without an active session')
    // No token swap (impersonation audit Phase 3, IMD-4 (b)): the admin's own sign-in stays active and keeps refreshing;
    // tenant requests name the session in X-Support-Session.
    adminRef.current = admin
    supportRef.current = start
    setSupportSession(start.sessionId)
    rememberOpenSupportSession(start.sessionId, start.tenantId)
    const view = supportSessionView(admin, start)
    applySession(view)

    // The only expiry timer (IM-13): the banner shows the countdown but never exits on its own.
    clearSupportTimer()
    const delay = view.expiresAt - Date.now()
    if (delay > 0) {
      supportTimer.current = setTimeout(() => {
        exitImpersonation()
        onImpersonationExpire?.()
      }, delay)
    }
  }

  function exitImpersonation(): void {
    const endingSessionId = supportRef.current?.sessionId
    if (supportRef.current) noteSupportSessionExit(supportRef.current.tenantId)
    const admin = dropSupportSession()
    if (!admin) return
    applySession(admin)
    if (endingSessionId) void platformApi.endImpersonation(endingSessionId).catch(() => {})
    if (admin.expiresAt <= Date.now()) void refreshNow().catch(() => {})
  }

  // Client-side-only active-role toggle — never touches the token or fires a
  // request. Authorization stays governed by the full `session.roles` set
  // server-side regardless of which role is "active" here.
  function setActiveRole(role: UserRole): void {
    setSession((prev) => (prev && prev.roles.includes(role) ? { ...prev, role } : prev))
  }

  useRegisterSessionActions({ refreshNow, logout, exitImpersonation })

  // Inactivity timeout. Armed only outside a support session — that already
  // hard-expires on its own timer (startImpersonation), so it must not also be
  // idle-logged-out mid-task.
  const idleEnabled = status === 'authenticated' && !session?.readOnly
  const idle = useIdleTimeout({
    idleMs: IDLE_MS,
    warningMs: WARNING_MS,
    enabled: idleEnabled,
    onWarn: (deadline) => setIdleDeadline(deadline),
    onTimeout: () => {
      setIdleDeadline(null)
      logout()
    },
  })

  function staySignedIn(): void {
    setIdleDeadline(null)
    idle.reset()
    // Prove the session is still good and reschedule the proactive refresh.
    void refreshNow().catch(() => undefined)
  }

  function signOutNow(): void {
    setIdleDeadline(null)
    logout()
  }

  return (
    <SessionContext.Provider
      value={{
        session,
        status,
        login,
        completeMfa,
        beginLogin,
        completeLogin,
        logout,
        startImpersonation,
        exitImpersonation,
        refreshNow,
        setActiveRole,
      }}
    >
      {children}
      {idleDeadline !== null && (
        <SessionTimeoutModal deadline={idleDeadline} onContinue={staySignedIn} onSignOut={signOutNow} />
      )}
    </SessionContext.Provider>
  )
}
