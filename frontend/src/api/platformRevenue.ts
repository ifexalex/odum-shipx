/**
 * Plans, subscriptions, invoices and revenue (platform audit Phase 4a, C-12, C-13). Amounts are integer minor units
 * (cents, kobo) with their ISO currency; list prices are USD (decision D10).
 */
import { apiRequest } from './client'
import type { ProtectedOutcome } from './platformSecurity'
import type { SubscriptionTier } from './tenantManagement'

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
}

export interface TenantSubscription {
  tenant_id: string
  status: 'active' | 'cancelled'
  started_at: string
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
    apiRequest<SubscriptionInvoice>({ method: 'POST', path: `/v1/platform/tenants/${tenantId}/invoices/${invoiceId}/paid`, body }),
  voidInvoice: (tenantId: string, invoiceId: string) =>
    apiRequest<SubscriptionInvoice>({ method: 'POST', path: `/v1/platform/tenants/${tenantId}/invoices/${invoiceId}/void` }),
}
