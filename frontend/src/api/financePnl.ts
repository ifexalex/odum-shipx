/**
 * Container Costing (Vendor AP) & Container P&L API client (Finance Phase 4).
 */
import { apiDownloadFile, apiRequest, type ExportFormat } from './client'

export type ContainerCostCategory =
  | 'ocean_freight'
  | 'china_handling'
  | 'customs_duty'
  | 'clearing_agent'
  | 'port_charges'
  | 'haulage'
  | 'demurrage'
  | 'other'

export type ContainerCostCurrency = 'USD' | 'NGN' | 'RMB'
export type ContainerCostStatus = 'draft' | 'approved' | 'paid' | 'cancelled'

export interface ContainerCost {
  id: string
  tenant_id: string
  container_id: string
  category: ContainerCostCategory
  vendor_name: string
  description: string
  currency: ContainerCostCurrency
  amount_original: string
  fx_rate_to_ngn: string
  amount_ngn: string
  is_pass_through_duty: boolean
  wht_rate_pct: string
  receipt_file_key?: string | null
  status: ContainerCostStatus
  incurred_date: string
  created_by: string
  created_by_name?: string | null
  approved_by?: string | null
  approved_by_name?: string | null
  approved_at?: string | null
  paid_by?: string | null
  paid_by_name?: string | null
  paid_at?: string | null
  payment_reference?: string | null
  created_at: string
  updated_at: string
}

export interface CreateContainerCostInput {
  category: ContainerCostCategory
  vendor_name: string
  description: string
  currency: ContainerCostCurrency
  amount_original: string
  fx_rate_to_ngn: string
  is_pass_through_duty?: boolean
  wht_rate_pct?: string
  incurred_date?: string
  receipt_file_key?: string
}

export interface ContainerPnl {
  container_id: string
  container_number: string
  container_status: string
  invoice_count: number
  total_billed_ngn: string
  total_collected_ngn: string
  total_outstanding_ngn: string
  refunds_deducted_ngn: string
  net_revenue_ngn: string
  total_costs_ngn: string
  approved_or_paid_costs_ngn: string
  draft_costs_ngn: string
  pass_through_duty_ngn: string
  operating_costs_ngn: string
  gross_margin_ngn: string
  gross_margin_pct: string
  cash_margin_ngn: string
  costs_by_category: Record<string, string>
  costs: ContainerCost[]
}

export interface PortfolioPnlContainerRow {
  container_id: string
  container_number: string
  container_status: string
  created_at: string
  total_billed_ngn: string
  total_collected_ngn: string
  refunds_deducted_ngn: string
  net_revenue_ngn: string
  total_costs_ngn: string
  pass_through_duty_ngn: string
  gross_margin_ngn: string
  gross_margin_pct: string
}

export interface PortfolioPnlResponse {
  summary: {
    container_count: number
    total_billed_ngn: string
    total_collected_ngn: string
    refunds_deducted_ngn: string
    net_revenue_ngn: string
    total_costs_ngn: string
    pass_through_duty_ngn: string
    gross_margin_ngn: string
    gross_margin_pct: string
  }
  containers: PortfolioPnlContainerRow[]
}

export const COST_CATEGORY_LABELS: Record<ContainerCostCategory, string> = {
  ocean_freight: 'Ocean freight',
  china_handling: 'China handling',
  customs_duty: 'Customs duty',
  clearing_agent: 'Clearing agent',
  port_charges: 'Port charges',
  haulage: 'Haulage & trucking',
  demurrage: 'Demurrage',
  other: 'Other expense',
}

export const financePnlApi = {
  getContainerPnl: (containerId: string) =>
    apiRequest<ContainerPnl>({ method: 'GET', path: `/v1/containers/${containerId}/pnl` }),

  listContainerCosts: (containerId: string) =>
    apiRequest<ContainerCost[]>({ method: 'GET', path: `/v1/containers/${containerId}/costs` }),

  createContainerCost: (containerId: string, body: CreateContainerCostInput) =>
    apiRequest<ContainerCost>({ method: 'POST', path: `/v1/containers/${containerId}/costs`, body }),

  deleteContainerCost: (containerId: string, costId: string) =>
    apiRequest<undefined>({ method: 'DELETE', path: `/v1/containers/${containerId}/costs/${costId}` }),

  approveContainerCost: (containerId: string, costId: string) =>
    apiRequest<ContainerCost>({ method: 'POST', path: `/v1/containers/${containerId}/costs/${costId}/approve` }),

  payContainerCost: (containerId: string, costId: string, paymentReference: string) =>
    apiRequest<ContainerCost>({
      method: 'POST',
      path: `/v1/containers/${containerId}/costs/${costId}/pay`,
      body: { payment_reference: paymentReference },
    }),

  getPortfolioPnl: (params: { created_after?: string; created_before?: string } = {}) =>
    apiRequest<PortfolioPnlResponse>({
      method: 'GET',
      path: '/v1/finance/pnl',
      query: params,
    }),

  exportPortfolioPnl: (
    params: { created_after?: string; created_before?: string },
    format: Exclude<ExportFormat, 'pdf'>,
  ) => apiDownloadFile('/v1/finance/pnl/export', format, `container-pnl.${format}`, params),
}
