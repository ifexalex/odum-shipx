/**
 * Data requests across tenants (platform audit Phase 5b, C-33): customer data exports and erasures (GDPR Art. 20 and
 * 17), tenant data exports and tenant deletions, from the records that already exist. Subjects by id only.
 */
import { apiRequest } from './client'

export type DataRequestKind = 'customer_export' | 'customer_erasure' | 'tenant_export' | 'tenant_deletion'
export type DataRequestStatus = 'completed' | 'scheduled' | 'pending' | 'running' | 'failed' | 'cancelled'

export interface DataRequest {
  kind: DataRequestKind
  tenant_id: string | null
  tenant_name: string | null
  /** A customer id, or a tenant id; never a name or email. */
  subject_id: string | null
  requested_at: string | null
  completed_at: string | null
  /** When a scheduled deletion happens. */
  due_at: string | null
  status: DataRequestStatus
  actor_ref: string | null
  actor_role: string | null
}

export interface DataRequestParams {
  kind?: DataRequestKind
  tenant_id?: string
  date_from?: string
  date_to?: string
}

export interface DataRequestList {
  requests: DataRequest[]
  counts: Record<DataRequestKind, number>
  limit: number
}

export const platformDataRequestsApi = {
  list: (params: DataRequestParams = {}) =>
    apiRequest<DataRequestList>({
      method: 'GET',
      path: '/v1/platform/data-requests',
      query: params as Record<string, string | number | undefined>,
    }),
}
