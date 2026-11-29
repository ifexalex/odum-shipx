/**
 * Operations (platform audit Phase 3a, C-17 to C-20): system status, scheduled jobs, notification delivery and the
 * providers that send. Backend: `services/tenant_management/operations.py` and `gateway_test.py`.
 */
import { apiRequest } from './client'
import type { ProtectedOutcome } from './platformSecurity'

export type CheckStatus = 'ok' | 'warning' | 'critical' | 'unknown'

export interface StatusCheck {
  key: string
  label: string
  /** null when the cloud had no data (or this deployment has no such resource). */
  value: number | null
  unit: '%' | 'ms' | 'count'
  status: CheckStatus
  detail: string | null
}

export interface StatusGroup {
  key: 'shipx' | 'api' | 'database' | 'cache' | 'queues'
  label: string
  checks: StatusCheck[]
}

export interface ProviderStatus {
  channel: 'sms' | 'whatsapp' | 'email'
  provider: string
  configured: boolean
  warning: string | null
}

export interface OpsStatus {
  generated_at: string
  window_minutes: number
  overall: CheckStatus
  /** `configured`: this deployment names resources to read; `available`: the read worked just now. */
  cloud: { provider: string; configured: boolean; available: boolean }
  groups: StatusGroup[]
  providers: ProviderStatus[]
}

export type JobState = 'ok' | 'failed' | 'late' | 'running' | 'never_run'

export interface JobRunSummary {
  id: string
  status: 'queued' | 'running' | 'succeeded' | 'failed'
  trigger: 'schedule' | 'manual'
  started_at: string
  finished_at: string | null
  duration_seconds: number | null
  items_processed: number
  failures: number
  error_summary: string | null
}

export interface OpsJob {
  name: string
  label: string
  description: string
  schedule: string
  /** Whether this deployment can start an extra run from the console (data_cleanup only). */
  rerunnable: boolean
  state: JobState
  last_run: JobRunSummary | null
  last_success_at: string | null
  runs_7d: number
  failed_7d: number
  avg_duration_seconds: number | null
  open_run: { id: string; status: 'queued' | 'running'; started_at: string; requested_by_name: string | null } | null
  pending_approval_id: string | null
}

export interface OpsJobs {
  jobs: OpsJob[]
  trigger_available: boolean
  stats_days: number
}

export interface JobRun extends JobRunSummary {
  result: Record<string, unknown> | null
  request_id: string | null
  requested_by_name: string | null
}

export interface JobRunsPage {
  job: string
  runs: JobRun[]
  next_before: string | null
}

export interface DeliveryCounts {
  sent: number
  failed: number
  suppressed: number
  queued: number
}

export interface DeliveryChannel extends DeliveryCounts {
  channel: 'sms' | 'whatsapp' | 'email'
  failure_rate: number | null
  unit_cost_usd: number | null
  estimated_cost_usd: number | null
}

export interface DeliverySummary {
  days: DeliveryWindow
  since: string
  computed_at: string | null
  channels: DeliveryChannel[]
  /** `provider` is null for messages that failed before reaching one. */
  providers: Array<DeliveryCounts & { channel: string; provider: string | null }>
  tenants: Array<{
    tenant_id: string
    company_name: string
    slug: string
    sent: number
    failed: number
    suppressed: number
    failure_rate: number | null
  }>
  reasons: Array<{ channel: string; reason: string; count: number }>
  daily: Array<{ date: string; sent: number; failed: number }>
}

export type DeliveryWindow = 1 | 7 | 30 | 90

export interface JobRunStarted {
  job: string
  run_id: string
  status: 'queued'
}

export const platformOpsApi = {
  status: () => apiRequest<OpsStatus>({ method: 'GET', path: '/v1/platform/ops/status' }),
  providers: () => apiRequest<ProviderStatus[]>({ method: 'GET', path: '/v1/platform/ops/providers' }),
  jobs: () => apiRequest<OpsJobs>({ method: 'GET', path: '/v1/platform/ops/jobs' }),
  jobRuns: (job: string, before?: string) =>
    apiRequest<JobRunsPage>({
      method: 'GET',
      path: `/v1/platform/ops/jobs/${job}/runs`,
      query: { limit: 25, before },
    }),
  /** An extra run now. A second admin approves (decision D4); a sole admin sends `confirm` (the job name). */
  runJob: (job: string, body: { reason: string; confirm?: string }) =>
    apiRequest<ProtectedOutcome<JobRunStarted>>({ method: 'POST', path: `/v1/platform/ops/jobs/${job}/run`, body }),
  delivery: (days: DeliveryWindow) =>
    apiRequest<DeliverySummary>({ method: 'GET', path: '/v1/platform/ops/notifications', query: { days } }),
}

// ─── Maintenance windows and announcements (platform audit Phase 3b, C-21, C-22) ──

export type MaintenanceMode = 'full' | 'read_only'
export type MaintenanceWindowState = 'upcoming' | 'in_progress' | 'finished' | 'cancelled'

export interface MaintenanceWindow {
  id: string
  starts_at: string
  ends_at: string
  mode: MaintenanceMode
  message: string
  status: 'scheduled' | 'cancelled'
  state: MaintenanceWindowState
  notice_hours: number
  notice_sent_at: string | null
  created_at: string
  ended_early_at: string | null
  cancelled_at: string | null
  created_by_name: string | null
  ended_by_name: string | null
}

export interface ScheduleWindowInput {
  starts_at: string
  ends_at: string
  mode: MaintenanceMode
  message: string
  notice_hours: number
  confirm?: string
}

export type AnnouncementState = 'scheduled' | 'live' | 'expired' | 'withdrawn'
export type AnnouncementSeverity = 'info' | 'warning' | 'critical'
export type AnnouncementAudience = 'all' | 'plans' | 'tenants'

export interface PlatformAnnouncement {
  id: string
  title: string
  body: string
  severity: AnnouncementSeverity
  audience: AnnouncementAudience
  plans: string[]
  tenant_ids: string[]
  send_email: boolean
  starts_at: string
  expires_at: string | null
  status: 'published' | 'withdrawn'
  state: AnnouncementState
  maintenance_window_id: string | null
  emailed_at: string | null
  emailed_count: number | null
  created_at: string
  created_by_name: string | null
  tenants_targeted: number
  admins_targeted: number
  reads: number
  tenants_read: number
}

export interface CreateAnnouncementInput {
  title: string
  body: string
  severity: AnnouncementSeverity
  audience: AnnouncementAudience
  plans?: string[]
  tenant_ids?: string[]
  send_email: boolean
  starts_at?: string
  expires_at?: string
}

export const platformCommsApi = {
  windows: () =>
    apiRequest<{ windows: MaintenanceWindow[]; past: MaintenanceWindow[] }>({ method: 'GET', path: '/v1/platform/maintenance-windows' }),
  /** Needs step-up and a second admin (decision D4); a sole admin sends `confirm: "maintenance"`. */
  scheduleWindow: (body: ScheduleWindowInput) =>
    apiRequest<ProtectedOutcome<MaintenanceWindow>>({ method: 'POST', path: '/v1/platform/maintenance-windows', body }),
  cancelWindow: (id: string) =>
    apiRequest<MaintenanceWindow>({ method: 'POST', path: `/v1/platform/maintenance-windows/${id}/cancel` }),
  endWindow: (id: string) => apiRequest<MaintenanceWindow>({ method: 'POST', path: `/v1/platform/maintenance-windows/${id}/end` }),
  announcements: () => apiRequest<PlatformAnnouncement[]>({ method: 'GET', path: '/v1/platform/announcements' }),
  createAnnouncement: (body: CreateAnnouncementInput) =>
    apiRequest<PlatformAnnouncement>({ method: 'POST', path: '/v1/platform/announcements', body }),
  withdrawAnnouncement: (id: string) =>
    apiRequest<PlatformAnnouncement>({ method: 'POST', path: `/v1/platform/announcements/${id}/withdraw` }),
}
