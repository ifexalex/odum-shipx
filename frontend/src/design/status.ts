/**
 * The status registry (FD-08): every status of every record type, with the words staff see, the words a customer
 * sees, and the badge colour. Pages never define their own status map: they render `<StatusBadge kind status />`,
 * or call `statusLabel` where they need the words alone (a filter chip, a select option).
 *
 * Colours follow one rule, so the same kind of state looks the same everywhere:
 *   neutral  — not started, or finished with nothing to do (draft, closed, cancelled, picked up)
 *   info     — moving along; nobody needs to act (sealed, in transit, under inspection)
 *   warning  — waiting on someone (unpaid in part, pending approval, at customs)
 *   success  — done, in the customer's or the tenant's favour (paid, approved, delivered)
 *   error    — refused, failed or lost (rejected, expired, seized)
 *   primary  — a container on Nigerian soil and through customs (cleared, at warehouse): the brand's own stage
 *
 * `customer` is set where a customer should read different words from staff; otherwise both read `label`.
 * `statusRegistry.test.ts` checks every API status union is covered and that no page keeps its own map.
 */
import type { CarryoverStatus, CBMDisputeStatus, PaymentClaimStatus, PaymentStatus } from '../api/billing'
import type { DamageClaimStatus, MissingItemStatus, SeizedItemStatus } from '../api/claims'
import type { VerificationStatus } from '../api/manifest'
import type { NotifStatus } from '../api/notifications'
import type { CustomerStage, PackingListStatus } from '../api/packingList'
import type { FlagSource, OverrideStatus } from '../api/platformControls'
import type { DataRequestKind, DataRequestStatus } from '../api/platformDataRequests'
import type { SecurityEventKind } from '../api/platformSecurityEvents'
import type { InvoiceState, SubscriptionStatus } from '../api/platformRevenue'
import type { AnnouncementState, CheckStatus, JobRunSummary, JobState, MaintenanceWindowState } from '../api/platformOps'
import type { RefundStatus } from '../api/refunds'
import type { ReleaseNoteStatus } from '../api/releaseNotes'
import type { ApprovalStatus, PlatformAdminStatus } from '../api/platformSecurity'
import type {
  OffboardingExportStatus,
  OnboardingRequestStatus,
  TenantHealthBand,
  TenantStatus,
  TenantSuspension,
  WebhookDeliveryStatus,
} from '../api/tenantManagement'
import type { ContainerStatus } from '../api/tracking'
import type { BadgeVariant } from './components/Badge'
import { roleColors } from './theme'

export interface StatusEntry {
  /** What staff read. Sentence case. */
  label: string
  /** What a customer reads, where it differs. */
  customer?: string
  variant: BadgeVariant
}

export type Audience = 'staff' | 'customer'

const container = {
  loading: { label: 'Loading', customer: 'Being packed', variant: 'neutral' },
  sealed: { label: 'Sealed', customer: 'Packed', variant: 'info' },
  in_transit: { label: 'In transit', variant: 'info' },
  arrived: { label: 'Arrived in Nigeria', variant: 'warning' },
  customs_clearance: { label: 'Customs clearance', customer: 'In customs', variant: 'warning' },
  cleared: { label: 'Cleared', customer: 'Cleared customs', variant: 'primary' },
  at_warehouse: { label: 'At warehouse', variant: 'primary' },
  fully_released: { label: 'Fully released', customer: 'Completed', variant: 'success' },
  cancelled: { label: 'Cancelled', variant: 'neutral' },
} as const satisfies Record<ContainerStatus, StatusEntry>

const invoice = {
  unpaid: { label: 'Unpaid', variant: 'error' },
  partially_paid: { label: 'Partly paid', variant: 'warning' },
  paid: { label: 'Paid', variant: 'success' },
  overpaid: { label: 'Overpaid', variant: 'info' },
  waived: { label: 'Waived', variant: 'neutral' },
  released_with_outstanding: { label: 'Released, balance owed', variant: 'warning' },
  cancelled: { label: 'Cancelled', variant: 'neutral' },
} as const satisfies Record<PaymentStatus, StatusEntry>

const packingList = {
  draft: { label: 'Draft', variant: 'neutral' },
  // Customers see a list waiting for approval as "Being checked"; drafts and rejected lists never reach them (JD-6).
  pending_approval: { label: 'Pending approval', customer: 'Being checked', variant: 'warning' },
  approved: { label: 'Approved', variant: 'success' },
  rejected: { label: 'Rejected', variant: 'error' },
} as const satisfies Record<PackingListStatus, StatusEntry>

// A customer's own stage on My shipments (CU-11). Shown in place of the container's status once the container is at the
// warehouse, where the container alone cannot say whether this customer can collect.
const customerStage = {
  in_transit: { label: 'In transit', variant: 'info' },
  awaiting_payment: { label: 'Awaiting payment', variant: 'warning' },
  ready_for_pickup: { label: 'Ready for pickup', variant: 'success' },
  complete: { label: 'Collected', variant: 'success' },
} as const satisfies Record<CustomerStage, StatusEntry>

const claim = {
  filed: { label: 'Filed', variant: 'warning' },
  under_inspection: { label: 'Under inspection', variant: 'info' },
  inspection_complete: { label: 'Inspection complete', variant: 'info' },
  pending_resolution: { label: 'Pending resolution', variant: 'warning' },
  resolved: { label: 'Resolved', variant: 'success' },
  closed: { label: 'Closed', variant: 'neutral' },
} as const satisfies Record<DamageClaimStatus, StatusEntry>

const dispute = {
  submitted: { label: 'Submitted', variant: 'warning' },
  acknowledged: { label: 'Acknowledged', variant: 'info' },
  investigating: { label: 'Investigating', variant: 'info' },
  escalated_china: { label: 'Escalated to China', variant: 'warning' },
  resolved_adjusted: { label: 'Resolved: adjusted', variant: 'success' },
  resolved_no_change: { label: 'Resolved: no change', variant: 'success' },
  closed: { label: 'Closed', variant: 'neutral' },
} as const satisfies Record<CBMDisputeStatus, StatusEntry>

const manifest = {
  pending: { label: 'Pending', variant: 'warning' },
  verified: { label: 'Verified', variant: 'success' },
  discrepancies_found: { label: 'Discrepancies found', variant: 'error' },
  resolved: { label: 'Resolved', variant: 'success' },
} as const satisfies Record<VerificationStatus, StatusEntry>

const missingItem = {
  reported: { label: 'Reported', variant: 'warning' },
  investigating: { label: 'Investigating', variant: 'info' },
  found_and_shipping: { label: 'Found, shipping', variant: 'info' },
  confirmed_lost: { label: 'Confirmed lost', variant: 'error' },
  resolved: { label: 'Resolved', variant: 'success' },
} as const satisfies Record<MissingItemStatus, StatusEntry>

const seizedItem = {
  seized: { label: 'Seized', variant: 'error' },
  recovery_in_progress: { label: 'Recovery in progress', variant: 'warning' },
  recovered: { label: 'Recovered', variant: 'success' },
  permanently_lost: { label: 'Permanently lost', variant: 'neutral' },
} as const satisfies Record<SeizedItemStatus, StatusEntry>

const refund = {
  pending_review: { label: 'Pending review', customer: 'Being reviewed', variant: 'warning' },
  accounts_reviewed: { label: 'Accounts reviewed', customer: 'Being reviewed', variant: 'warning' },
  pending_approval: { label: 'Pending approval', customer: 'Being reviewed', variant: 'warning' },
  approved: { label: 'Approved', customer: 'Approved', variant: 'info' },
  rejected: { label: 'Rejected', customer: 'Not approved', variant: 'error' },
  processed: { label: 'Paid out', customer: 'Paid', variant: 'success' },
  applied_as_credit: { label: 'Applied as credit', customer: 'Credit on your account', variant: 'success' },
} as const satisfies Record<RefundStatus, StatusEntry>

const releaseNote = {
  active: { label: 'Active', customer: 'Ready to collect', variant: 'success' },
  picked_up: { label: 'Picked up', variant: 'neutral' },
  expired: { label: 'Expired', variant: 'error' },
  cancelled: { label: 'Cancelled', variant: 'neutral' },
} as const satisfies Record<ReleaseNoteStatus, StatusEntry>

const carryover = {
  outstanding: { label: 'Outstanding', variant: 'warning' },
  applied: { label: 'Applied', variant: 'info' },
  exempted: { label: 'Exempted', variant: 'neutral' },
  expired: { label: 'Expired', variant: 'neutral' },
} as const satisfies Record<CarryoverStatus, StatusEntry>

const paymentClaim = {
  pending: { label: 'Pending review', customer: 'Being checked', variant: 'warning' },
  confirmed: { label: 'Confirmed', variant: 'success' },
  rejected: { label: 'Rejected', customer: 'Not accepted', variant: 'error' },
} as const satisfies Record<PaymentClaimStatus, StatusEntry>

const notification = {
  pending: { label: 'Pending', variant: 'warning' },
  queued: { label: 'Queued', variant: 'neutral' },
  sent: { label: 'Sent', variant: 'info' },
  delivered: { label: 'Delivered', variant: 'success' },
  failed: { label: 'Failed', variant: 'error' },
} as const satisfies Record<NotifStatus, StatusEntry>

const unappliedReceipt = {
  open: { label: 'Unallocated', variant: 'warning' },
  allocated: { label: 'Allocated', variant: 'success' },
  refunded: { label: 'Refund opened', variant: 'info' },
  dismissed: { label: 'Dismissed', variant: 'neutral' },
  resolved: { label: 'Resolved', variant: 'success' },
} as const satisfies Record<'open' | 'allocated' | 'refunded' | 'dismissed' | 'resolved', StatusEntry>

const paymentReversal = {
  pending_approval: { label: 'Pending approval', variant: 'warning' },
  approved: { label: 'Reversed', variant: 'error' },
  rejected: { label: 'Rejected', variant: 'neutral' },
} as const satisfies Record<'pending_approval' | 'approved' | 'rejected', StatusEntry>

const containerCost = {
  draft: { label: 'Draft', variant: 'warning' },
  approved: { label: 'Approved', variant: 'info' },
  paid: { label: 'Paid', variant: 'success' },
  cancelled: { label: 'Cancelled', variant: 'neutral' },
} as const satisfies Record<'draft' | 'approved' | 'paid' | 'cancelled', StatusEntry>

const accountingPeriod = {
  open: { label: 'Open', variant: 'success' },
  closed: { label: 'Closed', variant: 'neutral' },
} as const satisfies Record<'open' | 'closed', StatusEntry>

const creditDebitNote = {
  credit_note: { label: 'Credit note', variant: 'info' },
  debit_note: { label: 'Debit note', variant: 'warning' },
} as const satisfies Record<'credit_note' | 'debit_note', StatusEntry>

const tenant = {
  active: { label: 'Active', variant: 'success' },
  suspended: { label: 'Suspended', variant: 'error' },
  offboarded: { label: 'Offboarded', variant: 'neutral' },
} as const satisfies Record<TenantStatus, StatusEntry>

const onboardingRequest = {
  new: { label: 'New', variant: 'info' },
  contacted: { label: 'Contacted', variant: 'warning' },
  approved: { label: 'Approved', variant: 'success' },
  rejected: { label: 'Rejected', variant: 'error' },
  provisioned: { label: 'Provisioned', variant: 'success' },
} as const satisfies Record<OnboardingRequestStatus, StatusEntry>

const offboardingExport = {
  none: { label: 'Not queued', variant: 'warning' },
  pending: { label: 'Queued', variant: 'info' },
  running: { label: 'Being written', variant: 'info' },
  completed: { label: 'Ready', variant: 'success' },
  failed: { label: 'Failed', variant: 'error' },
  cancelled: { label: 'Cancelled', variant: 'neutral' },
} as const satisfies Record<OffboardingExportStatus, StatusEntry>

const staffUser = {
  active: { label: 'Active', variant: 'success' },
  inactive: { label: 'Inactive', variant: 'neutral' },
} as const satisfies Record<'active' | 'inactive', StatusEntry>

const announcement = {
  pending: { label: 'Pending approval', variant: 'warning' },
  approved: { label: 'Approved', variant: 'success' },
  rejected: { label: 'Rejected', variant: 'error' },
} as const satisfies Record<'pending' | 'approved' | 'rejected', StatusEntry>

// Two-person approvals of dangerous platform actions (platform audit Phase 1).
const platformApproval = {
  pending: { label: 'Awaiting approval', variant: 'warning' },
  scheduled: { label: 'Scheduled', variant: 'warning' },
  approved: { label: 'Running', variant: 'info' },
  executed: { label: 'Done', variant: 'success' },
  failed: { label: 'Failed', variant: 'error' },
  rejected: { label: 'Rejected', variant: 'error' },
  cancelled: { label: 'Cancelled', variant: 'neutral' },
  expired: { label: 'Expired', variant: 'neutral' },
} as const satisfies Record<ApprovalStatus, StatusEntry>

// A tenant's health band (shared/tenant_health.py, platform audit Phase 2a).
const tenantHealth = {
  healthy: { label: 'Healthy', variant: 'success' },
  watch: { label: 'Watch', variant: 'warning' },
  at_risk: { label: 'At risk', variant: 'error' },
} as const satisfies Record<TenantHealthBand, StatusEntry>

// A tenant suspension (tenant_suspension, platform audit Phase 2b).
const tenantSuspension = {
  scheduled: { label: 'Scheduled', variant: 'warning' },
  active: { label: 'In force', variant: 'error' },
  ended: { label: 'Ended', variant: 'neutral' },
  cancelled: { label: 'Cancelled', variant: 'neutral' },
} as const satisfies Record<TenantSuspension['status'], StatusEntry>

const platformAdmin = {
  invited: { label: 'Invited', variant: 'warning' },
  active: { label: 'Active', variant: 'success' },
  disabled: { label: 'Disabled', variant: 'neutral' },
} as const satisfies Record<PlatformAdminStatus, StatusEntry>

const webhookDelivery = {
  delivered: { label: 'Delivered', variant: 'success' },
  retrying: { label: 'Retrying', variant: 'warning' },
  failed: { label: 'Failed', variant: 'error' },
  exhausted: { label: 'Exhausted', variant: 'error' },
} as const satisfies Record<WebhookDeliveryStatus, StatusEntry>

const mfaStatus = {
  enrolled: { label: 'MFA on', variant: 'success' },
  not_enrolled: { label: 'No MFA', variant: 'warning' },
} as const satisfies Record<'enrolled' | 'not_enrolled', StatusEntry>

// Operations (platform audit Phase 3a): a status check, a scheduled job's state, and one run of it.
const opsCheck = {
  ok: { label: 'OK', variant: 'success' },
  warning: { label: 'Warning', variant: 'warning' },
  critical: { label: 'Critical', variant: 'error' },
  unknown: { label: 'No data', variant: 'neutral' },
} as const satisfies Record<CheckStatus, StatusEntry>

const jobState = {
  ok: { label: 'OK', variant: 'success' },
  failed: { label: 'Last run failed', variant: 'error' },
  late: { label: 'Late', variant: 'warning' },
  running: { label: 'Running', variant: 'info' },
  never_run: { label: 'Never run', variant: 'neutral' },
} as const satisfies Record<JobState, StatusEntry>

const jobRun = {
  queued: { label: 'Queued', variant: 'info' },
  running: { label: 'Running', variant: 'info' },
  succeeded: { label: 'Succeeded', variant: 'success' },
  failed: { label: 'Failed', variant: 'error' },
} as const satisfies Record<JobRunSummary['status'], StatusEntry>

// Maintenance windows and announcements (platform audit Phase 3b).
const maintenanceWindow = {
  upcoming: { label: 'Upcoming', variant: 'info' },
  in_progress: { label: 'In progress', variant: 'warning' },
  finished: { label: 'Finished', variant: 'neutral' },
  cancelled: { label: 'Cancelled', variant: 'neutral' },
} as const satisfies Record<MaintenanceWindowState, StatusEntry>

const platformAnnouncement = {
  scheduled: { label: 'Scheduled', variant: 'info' },
  live: { label: 'Live', variant: 'success' },
  expired: { label: 'Expired', variant: 'neutral' },
  withdrawn: { label: 'Withdrawn', variant: 'neutral' },
} as const satisfies Record<AnnouncementState, StatusEntry>

// The platform's invoices to tenants, and a plan version (platform audit Phase 4a).
const subscriptionInvoice = {
  issued: { label: 'Issued', variant: 'info' },
  overdue: { label: 'Overdue', variant: 'error' },
  paid: { label: 'Paid', variant: 'success' },
  void: { label: 'Void', variant: 'neutral' },
} as const satisfies Record<InvoiceState, StatusEntry>

/** A data request's kind and state (Phase 5b, C-33). */
const dataRequestKind = {
  customer_export: { label: 'Customer data export', variant: 'info' },
  customer_erasure: { label: 'Customer erasure', variant: 'warning' },
  tenant_export: { label: 'Tenant data export', variant: 'info' },
  tenant_deletion: { label: 'Tenant deletion', variant: 'error' },
} as const satisfies Record<DataRequestKind, StatusEntry>

const dataRequest = {
  completed: { label: 'Done', variant: 'success' },
  scheduled: { label: 'Scheduled', variant: 'warning' },
  pending: { label: 'Waiting', variant: 'neutral' },
  running: { label: 'Running', variant: 'info' },
  failed: { label: 'Failed', variant: 'error' },
  cancelled: { label: 'Cancelled', variant: 'neutral' },
} as const satisfies Record<DataRequestStatus, StatusEntry>

/** A security event's kind (Phase 5a, C-32). */
const securityEvent = {
  rate_limited: { label: 'Rate limited', variant: 'warning' },
  step_up_failed: { label: 'Re-authentication failed', variant: 'error' },
  cross_tenant_refused: { label: 'Cross-tenant request refused', variant: 'error' },
  permission_refused: { label: 'Permission refused', variant: 'warning' },
  impersonation_started: { label: 'Support session started', variant: 'info' },
  ended_session_token: { label: 'Ended session token used', variant: 'error' },
} as const satisfies Record<SecurityEventKind, StatusEntry>

/** A limit override in the register (Phase 4c). */
const limitOverride = {
  active: { label: 'In force', variant: 'success' },
  lapsed: { label: 'Lapsed', variant: 'neutral' },
  removed: { label: 'Removed', variant: 'neutral' },
  replaced: { label: 'Replaced', variant: 'neutral' },
} as const satisfies Record<OverrideStatus, StatusEntry>

/** Where a tenant's feature flag value comes from (Phase 4c). */
const flagSource = {
  tenant: { label: 'Set for this tenant', variant: 'info' },
  plan: { label: 'From its plan', variant: 'neutral' },
  default: { label: 'Default', variant: 'neutral' },
} as const satisfies Record<FlagSource, StatusEntry>

/** A tenant's subscription (Phase 4b): a trial, paid, a trial that ended unconverted, or cancelled. */
const subscription = {
  trialing: { label: 'Trial', variant: 'info' },
  active: { label: 'Paid', variant: 'success' },
  expired: { label: 'Trial ended', variant: 'warning' },
  cancelled: { label: 'Cancelled', variant: 'neutral' },
} as const satisfies Record<SubscriptionStatus, StatusEntry>

const planVersion = {
  active: { label: 'Current', variant: 'success' },
  retired: { label: 'Retired', variant: 'neutral' },
} as const satisfies Record<'active' | 'retired', StatusEntry>

export const STATUS_REGISTRY = {
  container,
  invoice,
  packingList,
  customerStage,
  claim,
  dispute,
  manifest,
  missingItem,
  seizedItem,
  refund,
  releaseNote,
  carryover,
  paymentClaim,
  unappliedReceipt,
  paymentReversal,
  containerCost,
  accountingPeriod,
  creditDebitNote,
  notification,
  tenant,
  onboardingRequest,
  offboardingExport,
  announcement,
  staffUser,
  platformApproval,
  platformAdmin,
  webhookDelivery,
  mfaStatus,
  tenantHealth,
  tenantSuspension,
  opsCheck,
  jobState,
  jobRun,
  maintenanceWindow,
  platformAnnouncement,
  subscriptionInvoice,
  planVersion,
  subscription,
  limitOverride,
  flagSource,
  securityEvent,
  dataRequestKind,
  dataRequest,
} as const

export type StatusKind = keyof typeof STATUS_REGISTRY
export type StatusOf<K extends StatusKind> = keyof (typeof STATUS_REGISTRY)[K] & string

/** A status no entry knows: shown in words, never as a raw code. */
function humanise(status: string): string {
  const words = status.replace(/_/g, ' ').trim()
  return words ? words[0]!.toUpperCase() + words.slice(1) : '—'
}

function entryFor(kind: StatusKind, status: string): StatusEntry | undefined {
  return (STATUS_REGISTRY[kind] as Record<string, StatusEntry>)[status]
}

/** The words for a status, for staff or for a customer. */
export function statusLabel<K extends StatusKind>(kind: K, status: StatusOf<K> | string, audience: Audience = 'staff'): string {
  const entry = entryFor(kind, status)
  if (!entry) return humanise(status)
  return audience === 'customer' ? (entry.customer ?? entry.label) : entry.label
}

/** The badge colour for a status. An unknown one is neutral. */
export function statusVariant<K extends StatusKind>(kind: K, status: StatusOf<K> | string): BadgeVariant {
  return entryFor(kind, status)?.variant ?? 'neutral'
}

/** Every status of a kind, in registry order: for filter chips and selects. */
export function statusesOf<K extends StatusKind>(kind: K): StatusOf<K>[] {
  return Object.keys(STATUS_REGISTRY[kind]) as StatusOf<K>[]
}

const VARIANT_COLOR: Record<BadgeVariant, string> = {
  success: 'var(--color-success)',
  warning: 'var(--color-warning)',
  error: 'var(--color-error)',
  info: 'var(--color-info)',
  primary: 'var(--color-primary)',
  accent: 'var(--color-accent)',
  purple: 'var(--color-role-platform)',
  neutral: 'var(--color-ink-4)',
}

/** A status's colour as a CSS value, for an accent bar or a chart series that stands for that status. */
export function statusColor<K extends StatusKind>(kind: K, status: StatusOf<K> | string): string {
  return VARIANT_COLOR[statusVariant(kind, status)]
}

const VARIANT_STRONG: Record<BadgeVariant, string> = {
  success: 'var(--color-success-strong)',
  warning: 'var(--color-warning-strong)',
  error: 'var(--color-error-strong)',
  info: 'var(--color-info-strong)',
  primary: 'var(--color-primary-strong)',
  accent: 'var(--color-accent)',
  purple: 'var(--color-role-platform)',
  neutral: 'var(--color-ink-3)',
}

/**
 * Colours for a chart whose series are statuses (FD-52): each the colour of that status's badge, so a slice means
 * what its badge means. Where two statuses in one chart share a badge colour ("Partly paid" and "Released, balance
 * owed" are both amber) the later one takes the darker shade of it, so the two stay apart.
 */
export function statusSeriesColors<K extends StatusKind>(kind: K, statuses: readonly (StatusOf<K> | string)[]): string[] {
  const used = new Set<BadgeVariant>()
  return statuses.map((status) => {
    const variant = statusVariant(kind, status)
    const color = used.has(variant) ? VARIANT_STRONG[variant] : VARIANT_COLOR[variant]
    used.add(variant)
    return color
  })
}

/** The one colour of a chart series that is not a status (customers ranked by revenue): neutral, so it means nothing. */
export const NEUTRAL_SERIES_COLOR = 'var(--color-ink-3)'

export type TenantRole =
  | 'tenant_admin'
  | 'china_office_staff'
  | 'nigeria_office_staff'
  | 'accounting_staff'
  | 'finance_manager'
  | 'warehouse_attendant'
  | 'customer'

/** Roles are not states: their own words, and their own colour as a dot on a neutral badge (`RoleBadge`). */
const ROLES: Record<TenantRole, { label: string; color: string }> = {
  tenant_admin: { label: 'Admin', color: roleColors.admin },
  china_office_staff: { label: 'China office', color: roleColors.china },
  nigeria_office_staff: { label: 'Nigeria office', color: roleColors.nigeria },
  accounting_staff: { label: 'Accounting', color: roleColors.accounting },
  finance_manager: { label: 'Finance manager', color: roleColors.finance },
  warehouse_attendant: { label: 'Warehouse', color: roleColors.warehouse },
  customer: { label: 'Customer', color: roleColors.customer },
}

/** A role in words: "Admin", "China office". */
export function roleLabel(role: TenantRole | string): string {
  return ROLES[role as TenantRole]?.label ?? humanise(role)
}

/** A role's colour, for the dot on its badge. */
export function roleColor(role: TenantRole | string): string {
  return ROLES[role as TenantRole]?.color ?? 'var(--color-ink-4)'
}

