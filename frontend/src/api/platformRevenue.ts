/**
 * Plans, subscriptions, invoices and revenue (platform audit Phase 4a, C-12, C-13), trials and dunning (Phase 4b, C-04,
 * C-14). Amounts are integer minor units (cents, kobo) with their ISO currency; list prices are USD (decision D10).
 */
import { apiRequest } from './client'
import type { ProtectedOutcome } from './platformSecurity'
import type { SubscriptionTier, TenantStatus } from './tenantManagement'

export type BillingCycle = 'monthly' | 'annual'
export type MoneyByCurrency = Record<string, number>

export interface PlanLimitsShape {
  users?: number
  containers_per_month?: number
  storage_gb?: number
}

export interface PlanVersion {
  id: string
  tier: SubscriptionTier
  version: number
  name: string
  description: string
  price_minor: number
  /** The naira list price in kobo, same cycle, shown beside the USD price; null when none is set (migration 096). */
  price_ngn_minor: number | null
  /** Migration 102: naira for a quarter / a year paid ahead (monthly versions); null when not offered. */
  price_ngn_quarterly_minor?: number | null
  price_ngn_annual_minor?: number | null
  currency: string
  billing_cycle: BillingCycle
  limits: PlanLimitsShape
  features: string[]
  status: 'active' | 'retired'
  created_at: string
  retired_at: string | null
  created_by_name: string | null
  subscribers: number
}

export interface PlanCatalog {
  tiers: Array<{ tier: SubscriptionTier; active: PlanVersion | null; versions: PlanVersion[] }>
}

export interface PlanVersionInput {
  name?: string
  description?: string
  price_minor?: number
  price_ngn_minor?: number
  price_ngn_quarterly_minor?: number
  price_ngn_annual_minor?: number
  currency?: string
  billing_cycle?: BillingCycle
  limits?: PlanLimitsShape
  features?: string[]
  confirm?: string
}

export type InvoiceState = 'issued' | 'overdue' | 'paid' | 'void'

export interface SubscriptionInvoice {
  id: string
  tenant_id: string
  number: string
  period_start: string
  period_end: string
  amount_minor: number
  currency: string
  status: 'issued' | 'paid' | 'void'
  state: InvoiceState
  issued_at: string
  due_at: string
  paid_at: string | null
  payment_reference: string | null
  notes: string | null
  company_name?: string
  /** 0 none; 1–3 the reminders sent at 1, 7 and 14 days overdue; 4 a suspension proposed (Phase 4b). */
  dunning_stage: number
  dunning_last_at: string | null
  dunning_approval_id: string | null
  days_overdue: number
}

/** What paying or voiding an invoice did to the chase (Phase 4b); null when that step failed. */
export interface DunningSettlement {
  overdue_left: number
  proposal_withdrawn: boolean
  suspension_cancelled: boolean
  /** A non-payment suspension is in force: a person lifts it. */
  suspended_for_non_payment: boolean
}

export interface PastDueInvoice extends SubscriptionInvoice {
  company_name: string
  slug: string
  tenant_status: TenantStatus
  proposal_status: string | null
}

export type SubscriptionStatus = 'trialing' | 'active' | 'expired' | 'cancelled'

export interface TrialRow {
  tenant_id: string
  company_name: string
  slug: string
  tenant_status: TenantStatus
  tier: SubscriptionTier
  plan_name: string
  status: 'trialing' | 'expired'
  trial_ends_at: string
  reminders_sent: number
}

export interface TenantSubscription {
  tenant_id: string
  status: SubscriptionStatus
  started_at: string
  trial_ends_at: string | null
  trial_reminders_sent: number
  converted_at: string | null
  cancelled_at: string | null
  cancel_reason: string | null
  plan_version_id: string
  tier: SubscriptionTier
  version: number
  current_version: number | null
  on_current_version: boolean
  plan_name: string
  price_minor: number
  currency: string
  billing_cycle: BillingCycle
  renews_on: string | null
  monthly_amount_minor: number
}

export interface RecordInvoiceInput {
  period_start: string
  period_end: string
  amount_minor: number
  currency: string
  issued_at?: string
  due_at: string
  notes?: string
}

export interface RevenueSummary {
  as_of: string
  mrr_minor: MoneyByCurrency
  arr_minor: MoneyByCurrency
  active_subscriptions: number
  by_plan: Array<{
    tier: SubscriptionTier
    name: string
    version: number
    price_minor: number
    currency: string
    billing_cycle: BillingCycle
    subscriptions: number
    mrr_minor: number
  }>
  churn: { days: number; cancelled: number; rate: number | null; mrr_minor: MoneyByCurrency }
  open_invoices: Array<{ currency: string; invoices: number; amount_minor: number; overdue: number; overdue_minor: number }>
  recent_invoices: SubscriptionInvoice[]
  past_due: PastDueInvoice[]
  trialing: number
  trials: TrialRow[]
}

export const platformRevenueApi = {
  revenue: () => apiRequest<RevenueSummary>({ method: 'GET', path: '/v1/platform/revenue' }),
  catalog: () => apiRequest<PlanCatalog>({ method: 'GET', path: '/v1/platform/plan-versions' }),
  /** A price, currency or cycle change waits for a second admin (D4); anything else is made now. Needs step-up. */
  createVersion: (tier: SubscriptionTier, body: PlanVersionInput) =>
    apiRequest<ProtectedOutcome<PlanVersion> | { outcome: 'executed'; result: PlanVersion }>({
      method: 'POST',
      path: `/v1/platform/plan-versions/${tier}`,
      body,
    }),
  moveSubscribers: (tier: SubscriptionTier) =>
    apiRequest<{ tier: string; version: number; moved: number }>({ method: 'POST', path: `/v1/platform/plans/${tier}/move-subscribers` }),
  tenantSubscription: (tenantId: string) =>
    apiRequest<{ subscription: TenantSubscription | null; invoices: SubscriptionInvoice[] }>({
      method: 'GET',
      path: `/v1/platform/tenants/${tenantId}/subscription`,
    }),
  recordInvoice: (tenantId: string, body: RecordInvoiceInput) =>
    apiRequest<SubscriptionInvoice>({ method: 'POST', path: `/v1/platform/tenants/${tenantId}/invoices`, body }),
  markInvoicePaid: (tenantId: string, invoiceId: string, body: { paid_at?: string; payment_reference?: string }) =>
    apiRequest<SubscriptionInvoice & { dunning: DunningSettlement | null }>({
      method: 'POST',
      path: `/v1/platform/tenants/${tenantId}/invoices/${invoiceId}/paid`,
      body,
    }),
  voidInvoice: (tenantId: string, invoiceId: string) =>
    apiRequest<SubscriptionInvoice & { dunning: DunningSettlement | null }>({
      method: 'POST',
      path: `/v1/platform/tenants/${tenantId}/invoices/${invoiceId}/void`,
    }),
  /** A running or expired trial becomes paid from today; lifts a trial-ended suspension (Phase 4b). */
  convertTrial: (tenantId: string, body: { note?: string } = {}) =>
    apiRequest<TenantSubscription>({ method: 'POST', path: `/v1/platform/tenants/${tenantId}/subscription/convert`, body }),
  /** A new end for a trial; an expired one runs again and its suspension is lifted (Phase 4b). */
  extendTrial: (tenantId: string, body: { trial_ends_at: string; reason: string }) =>
    apiRequest<TenantSubscription>({ method: 'POST', path: `/v1/platform/tenants/${tenantId}/subscription/extend-trial`, body }),
  /** Ask to suspend for non-payment; a second admin approves (D4). Needs step-up. */
  proposeSuspension: (tenantId: string, body: { reason?: string; confirm?: string }) =>
    apiRequest<ProtectedOutcome<unknown>>({
      method: 'POST',
      path: `/v1/platform/tenants/${tenantId}/dunning/propose-suspension`,
      body,
    }),
}
