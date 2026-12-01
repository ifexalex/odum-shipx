/**
 * Security events (platform audit Phase 5a, C-32): refusals and support sessions the backend records
 * (`shared/security_events.py`). Failed sign-ins are not among them: sign-in happens between the browser and Cognito
 * or Entra, so the backend never sees a failed one.
 */
import { apiRequest, apiRequestList } from './client'

export type SecurityEventKind =
  | 'rate_limited'
  | 'step_up_failed'
  | 'cross_tenant_refused'
  | 'permission_refused'
  | 'impersonation_started'
  | 'ended_session_token'

export interface SecurityEvent {
  id: string
  occurred_at: string
  kind: SecurityEventKind
  tenant_id: string | null
  tenant_name: string | null
  /** A Cognito subject or user id; never a name or email. */
  actor_ref: string | null
  /** The platform admin's name when the actor is one. */
  actor_name: string | null
  ip_address: string | null
  request_id: string | null
  /** Ids, policy names and short hashes only. */
  detail: Record<string, unknown>
}

export interface SecurityEventParams {
  kind?: SecurityEventKind
  tenant_id?: string
  date_from?: string
  date_to?: string
  ip?: string
}

export interface SecuritySummary {
  as_of: string
  kinds: Array<{ kind: SecurityEventKind; last_24h: number; last_7d: number }>
  top_rate_limited_addresses: Array<{ ip_address: string; events: number }>
}

export const platformSecurityEventsApi = {
  list: (params: SecurityEventParams & { cursor?: string; limit?: number } = {}) =>
    apiRequestList<SecurityEvent>({
      method: 'GET',
      path: '/v1/platform/security-events',
      query: params as Record<string, string | number | undefined>,
    }),
  summary: () => apiRequest<SecuritySummary>({ method: 'GET', path: '/v1/platform/security-events/summary' }),
}
