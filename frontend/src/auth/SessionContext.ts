import { createContext, useContext } from 'react'
import type { ImpersonationDetails, Session, UserRole } from './types'

export type SessionStatus = 'loading' | 'authenticated' | 'unauthenticated'

export interface SessionContextValue {
  session: Session | null
  status: SessionStatus
  /** Resolves with the new Session so callers can redirect by role without racing a re-render. */
  login: (email: string, password: string, options?: { pool?: 'tenant' | 'platform' }) => Promise<Session>
  /**
   * Cognito, platform admins' pool (platform audit Phase 1b): finish a sign-in that stopped at the authenticator code
   * (`code`) or at authenticator setup (`setup`). Optional: the local shim and Entra have no such step.
   */
  completeMfa?: (step: 'code' | 'setup', code: string) => Promise<Session>
  /**
   * Entra interactive login: redirects the browser to Entra (never resolves —
   * the page unloads). Optional because only the Entra provider + the
   * /auth/callback route use it; Cognito/local UIs and tests can omit it.
   */
  beginLogin?: () => Promise<void>
  /** Entra interactive login: completes on the /auth/callback route from the returned code + state. */
  completeLogin?: (code: string, state: string) => Promise<Session>
  logout: () => void
  /**
   * Swaps the active session to an impersonation token returned by POST /v1/platform/tenants/{id}/impersonate, with
   * the names that call returned for the banner.
   */
  startImpersonation: (idToken: string, details?: ImpersonationDetails) => void
  /** Restores the platform admin's own session. Safe to call even if not impersonating. */
  exitImpersonation: () => void
  /** Forces an immediate silent refresh — used by the Task 05 API client on a 401. */
  refreshNow: () => Promise<void>
  /**
   * Switches the active/display role for a multi-role user — client-side
   * only, no network call, no new token. `role` must be a member of
   * `session.roles`; a no-op otherwise. Authorization is unaffected either
   * way — it's always governed by the full `session.roles` set server-side.
   */
  setActiveRole: (role: UserRole) => void
}

export const SessionContext = createContext<SessionContextValue | null>(null)

export function useSession(): SessionContextValue {
  const ctx = useContext(SessionContext)
  if (!ctx) throw new Error('useSession must be used within a SessionProvider')
  return ctx
}
