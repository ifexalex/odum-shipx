/**
 * Where the console returns after a session ends: that tenant's Tenant 360 (IM-13).
 *
 * Ending a session turns the tenant page on screen into one the platform admin may not open, so `RoleGuard` redirects
 * in the same render in which `shell/SupportSessionExit` navigates. Found by the e2e on 2026-12-08: with lazy routes the
 * guard's redirect to the role home landed last. The provider notes the return path as the session ends and the guard
 * redirects there, so both navigations agree. The note lapses after a few seconds, so it never steers a later redirect.
 */
const EXIT_NOTE_MS = 5_000
let exitNote: { path: string; until: number } | null = null

export function noteSupportSessionExit(tenantId: string): void {
  exitNote = { path: `/platform/tenants/${tenantId}`, until: Date.now() + EXIT_NOTE_MS }
}

/** The Tenant 360 path of a session that ended in the last few seconds, else null. */
export function supportSessionExitPath(): string | null {
  if (!exitNote || Date.now() > exitNote.until) return null
  return exitNote.path
}

