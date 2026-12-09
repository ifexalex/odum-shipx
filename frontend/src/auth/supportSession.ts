/**
 * Support sessions in the browser (impersonation audit IM-13 Phase 2, Phase 3).
 *
 * Since Phase 3 (IMD-4 (b), IMD-5 (b)) a session has no token: the platform admin keeps their own sign-in, the tenant
 * requests carry the session id in `X-Support-Session` (api/client.ts), and the app shows the tenant through
 * `supportSessionView`, the admin's session with the tenant's id and a read-only Tenant Admin role laid over it.
 *
 * The session is in memory only, so a reload drops it and the provider restores the platform admin. The server session
 * used to stay open until it expired, with no end recorded. The tab now notes the session here when it starts and
 * forgets it when it ends; whatever is still noted when the console loads was left open by a reload, and is ended with
 * `reason=abandoned`. sessionStorage is per tab, so a session open in another tab is never touched.
 */
import { platformApi } from '../api/tenantManagement'
import type { Session, SupportSessionStart } from './types'

/** What the app shows during a support session: the tenant, as a read-only Tenant Admin, for the admin who started it. */
export function supportSessionView(admin: Session, start: SupportSessionStart): Session {
  return {
    ...admin,
    tenantId: start.tenantId,
    tenantName: start.tenantName ?? null,
    role: 'tenant_admin',
    roles: ['tenant_admin'],
    isPlatformAdmin: false,
    impersonatedBy: admin.userId,
    startedByName: start.startedByName ?? null,
    sessionId: start.sessionId,
    readOnly: true,
    expiresAt: Date.parse(start.expiresAt),
  }
}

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
