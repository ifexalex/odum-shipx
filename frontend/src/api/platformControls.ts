/**
 * The overrides register and feature flags (platform audit Phase 4c, C-15, C-16).
 *
 * An override changes one plan limit for one tenant, with a reason, until a date; it lapses by itself. A feature flag
 * has a global default, per-plan values and per-tenant values; the most specific wins. Every path is written out in
 * full so the route-parity test can match it against API Gateway.
 */
import { apiRequest } from './client'
import type { PlanLimits, SubscriptionTier } from './tenantManagement'

export type LimitDimension = 'users' | 'containers_per_month' | 'storage_gb' | 'warehouses' | 'messages_per_month'
export type OverrideStatus = 'active' | 'lapsed' | 'removed' | 'replaced'

export interface LimitOverride {
  id: string
  tenant_id: string
  company_name: string
  slug: string
  dimension: LimitDimension
  dimension_label: string
  value: number
  reason: string
  expires_at: string
  status: OverrideStatus
  created_at: string
  created_by_name: string | null
  ended_at: string | null
  ended_by_name: string | null
  end_reason: string | null
}

export interface TenantOverrides {
  tenant_id: string
  overrides: LimitOverride[]
  effective_limits: PlanLimits
}

export interface OverrideRegister {
  overrides: LimitOverride[]
  expiring_soon: number
  expiring_days: number
}

export interface AddOverrideInput {
  dimension: LimitDimension
  value: number
  reason: string
  expires_at: string
}

export type PlanValues = Partial<Record<SubscriptionTier, boolean>>

export interface FeatureFlag {
  key: string
  description: string
  default_enabled: boolean
  plan_values: PlanValues
  tenants_on: number
  tenants_off: number
  created_at: string
  created_by_name: string | null
  updated_at: string
  updated_by_name: string | null
}

export type FlagSource = 'tenant' | 'plan' | 'default'

export interface TenantFlag {
  key: string
  description: string
  enabled: boolean
  source: FlagSource
  tenant_value: boolean | null
  reason: string | null
  set_at: string | null
  set_by_name: string | null
}

export const platformControlsApi = {
  register: (expiringDays?: number) =>
    apiRequest<OverrideRegister>({
      method: 'GET',
      path: '/v1/platform/overrides',
      ...(expiringDays ? { query: { expiring_days: expiringDays } } : {}),
    }),
  tenantOverrides: (tenantId: string) =>
    apiRequest<TenantOverrides>({ method: 'GET', path: `/v1/platform/tenants/${tenantId}/overrides` }),
  addOverride: (tenantId: string, body: AddOverrideInput) =>
    apiRequest<TenantOverrides>({ method: 'POST', path: `/v1/platform/tenants/${tenantId}/overrides`, body }),
  removeOverride: (tenantId: string, overrideId: string, reason: string) =>
    apiRequest<TenantOverrides>({
      method: 'POST',
      path: `/v1/platform/tenants/${tenantId}/overrides/${overrideId}/remove`,
      body: { reason },
    }),

  flags: () => apiRequest<FeatureFlag[]>({ method: 'GET', path: '/v1/platform/feature-flags' }),
  flag: (key: string) => apiRequest<FeatureFlag>({ method: 'GET', path: `/v1/platform/feature-flags/${key}` }),
  createFlag: (body: { key: string; description: string; default_enabled: boolean; plan_values: PlanValues }) =>
    apiRequest<FeatureFlag>({ method: 'POST', path: '/v1/platform/feature-flags', body }),
  updateFlag: (key: string, body: { description?: string; default_enabled?: boolean; plan_values?: PlanValues }) =>
    apiRequest<FeatureFlag>({ method: 'PATCH', path: `/v1/platform/feature-flags/${key}`, body }),
  deleteFlag: (key: string) => apiRequest<void>({ method: 'DELETE', path: `/v1/platform/feature-flags/${key}` }),
  tenantFlags: (tenantId: string) =>
    apiRequest<TenantFlag[]>({ method: 'GET', path: `/v1/platform/tenants/${tenantId}/features` }),
  setTenantFlag: (tenantId: string, key: string, body: { enabled: boolean; reason: string }) =>
    apiRequest<TenantFlag[]>({ method: 'PUT', path: `/v1/platform/tenants/${tenantId}/features/${key}`, body }),
  clearTenantFlag: (tenantId: string, key: string) =>
    apiRequest<TenantFlag[]>({ method: 'DELETE', path: `/v1/platform/tenants/${tenantId}/features/${key}` }),
}

/** The flags on for the signed-in user's tenant (any tenant role). */
export const tenantFeaturesApi = {
  mine: () => apiRequest<{ enabled: string[] }>({ method: 'GET', path: '/v1/tenants/me/features' }),
}
