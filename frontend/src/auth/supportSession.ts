/**
 * The support session this tab has open, kept across a page reload (impersonation audit IM-13, Phase 2).
 *
 * Tokens live only in memory, so a reload drops a support session's token and the provider restores the platform
 * admin. The server session used to stay open until it expired, with no end recorded. The tab now notes the session
 * here when it starts and forgets it when it ends; whatever is still noted when the console loads was left open by a
 * reload, and is ended with `reason=abandoned`. sessionStorage is per tab, so a session open in another tab is never
 * touched.
 */
import { platformApi } from '../api/tenantManagement'

const KEY = 'shipx.supportSession'

interface OpenSession {
  sessionId: string
  tenantId: string
}

function storage(): Storage | null {
  try {
    return typeof window === 'undefined' ? null : window.sessionStorage
  } catch {
    return null // storage disabled: the session then simply expires on its own, as before
  }
}

export function rememberOpenSupportSession(sessionId: string | null, tenantId: string): void {
  if (!sessionId) return
  storage()?.setItem(KEY, JSON.stringify({ sessionId, tenantId } satisfies OpenSession))
}

export function forgetOpenSupportSession(): void {
  storage()?.removeItem(KEY)
}

function takeOpenSupportSession(): OpenSession | null {
  const store = storage()
  const raw = store?.getItem(KEY)
  if (!raw) return null
  store?.removeItem(KEY)
  try {
    const parsed = JSON.parse(raw) as Partial<OpenSession>
    return parsed.sessionId && parsed.tenantId ? { sessionId: parsed.sessionId, tenantId: parsed.tenantId } : null
  } catch {
    return null
  }
}

/**
 * End the support session a reload left open in this tab, if any. Call once the platform admin's own session is
 * active again. Best effort: a session already ended or expired answers 404, which is fine.
 */
export function endAbandonedSupportSession(): void {
  const open = takeOpenSupportSession()
  if (open) void platformApi.endImpersonation(open.sessionId, 'abandoned').catch(() => {})
}
