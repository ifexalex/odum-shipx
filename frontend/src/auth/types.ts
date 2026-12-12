// Backend ground truth: shared/tenant_context.py UserRole — string values, exact match required.
export type UserRole =
  | 'platform_admin'
  | 'tenant_admin'
  | 'china_office_staff'
  | 'nigeria_office_staff'
  | 'accounting_staff'
  | 'finance_manager'
  | 'warehouse_attendant'
  | 'customer'

export const PLATFORM_TENANT_ID = 'PLATFORM'

/** The kind of bearer token in use. Only the identity provider's since support sessions stopped having their own
 *  token (impersonation audit Phase 3, IMD-4 (b), 2026-12-08). */
export type TokenType = 'cognito'

// Frontend mirror of the backend's TenantContext (shared/tenant_context.py).
// Parsed once from the decoded JWT on login/refresh — never re-derived from
// the URL, subdomain, or local storage flags (see 04_auth_and_session.md).
export interface Session {
  tenantId: string
  /** Human-readable tenant company name — populated on impersonation start; absent/null for own sessions. */
  tenantName?: string | null
  userId: string
  /** Display name from the Cognito `name` claim. Null when absent (e.g. legacy tokens). */
  name: string | null
  /** Email from the Cognito `email` claim (Username). Absent on impersonation tokens. */
  email?: string | null
  /** Currently active/display role — drives nav/home/breadcrumb. Defaults to the
   *  user's primary role; user-switchable (client-side only) when `roles.length > 1`. */
  role: UserRole
  /** Every role assigned to this user (multi-role staff support). Always includes `role`. */
  roles: UserRole[]
  isPlatformAdmin: boolean
  /** The platform admin's user id during a support session (an id, never shown), else null. */
  impersonatedBy: string | null
  /** During a support session, the starting admin's name from the start response (IM-13). */
  startedByName?: string | null
  /** The support session's id during one, sent as `X-Support-Session` on tenant requests; else null. */
  sessionId: string | null
  readOnly: boolean
  /** From the JWT `exp` claim, in epoch milliseconds — drives auto-logout / countdown. */
  expiresAt: number
  tokenType: TokenType
}

/**
 * A support session the platform admin just started (POST /v1/platform/tenants/{id}/impersonate). Since impersonation
 * audit Phase 3 (IMD-4 (b), IMD-5 (b)) there is no session token: the admin keeps their own sign-in, every tenant
 * request names the session in `X-Support-Session`, and the tenant is read as a support identity, never one of its
 * users.
 */
export interface SupportSessionStart {
  sessionId: string
  tenantId: string
  /** ISO timestamp: the session's hard 30-minute end. */
  expiresAt: string
  tenantName?: string | null
  /** The platform admin who started the session. */
  startedByName?: string | null
}
