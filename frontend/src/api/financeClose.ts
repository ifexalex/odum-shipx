/**
 * Accounting Period Close, Credit/Debit Notes, Nigeria VAT/WHT & ERP Export API (Finance Phase 5).
 */
import { apiDownloadFile, apiRequest } from './client'

export type AccountingPeriodStatus = 'open' | 'closed'
export type CreditDebitNoteType = 'credit_note' | 'debit_note'
export type ErpExportFormat = 'quickbooks' | 'xero' | 'sage' | 'tally' | 'csv'

export interface AccountingPeriod {
  id: string
  period: string
  period_year: number
  period_month: number
  status: AccountingPeriodStatus
  closed_by: string | null
  closed_by_name: string | null
  closed_at: string | null
  close_notes: string | null
  reopened_by: string | null
  reopened_by_name: string | null
  reopened_at: string | null
  reopen_reason: string | null
}

export interface PeriodListResponse {
  items: AccountingPeriod[]
  current_period: string
}

export interface CreditDebitNote {
  id: string
  note_number: string
  note_type: CreditDebitNoteType
  billing_id: string
  customer_id: string
  invoice_number: string | null
  customer_name: string | null
  amount_ngn: string
  reason: string
  source_entity_type: string | null
  issued_by: string
  issued_by_name: string | null
  issued_at: string
}

export interface CreateCreditDebitNoteInput {
  note_type: CreditDebitNoteType
  billing_id: string
  amount_ngn: string
  reason: string
}

export interface NigeriaTaxSummary {
  period: string
  period_start: string
  period_end: string
  period_status: AccountingPeriodStatus
  invoice_count: number
  gross_service_revenue_ngn: string
  credit_notes_ngn: string
  debit_notes_ngn: string
  pass_through_customs_duty_ngn: string
  taxable_revenue_base_ngn: string
  vat_rate_pct: string
  output_vat_ngn: string
  operating_costs_ngn: string
  vendor_costs_total_ngn: string
  wht_payable_ngn: string
  wht_by_category: Record<string, string>
}

export const financeCloseApi = {
  listPeriods: (year?: number): Promise<PeriodListResponse> =>
    apiRequest<PeriodListResponse>({
      method: 'GET',
      path: '/v1/finance/periods',
      query: year ? { year: String(year) } : undefined,
    }),

  closePeriod: (period: string, notes?: string): Promise<AccountingPeriod> =>
    apiRequest<AccountingPeriod>({
      method: 'POST',
      path: `/v1/finance/periods/${encodeURIComponent(period)}/close`,
      body: { notes: notes || null },
    }),

  reopenPeriod: (period: string, reason: string): Promise<AccountingPeriod> =>
    apiRequest<AccountingPeriod>({
      method: 'POST',
      path: `/v1/finance/periods/${encodeURIComponent(period)}/reopen`,
      body: { reason },
    }),

  listNotes: (params?: { period?: string; note_type?: CreditDebitNoteType }): Promise<{ items: CreditDebitNote[] }> =>
    apiRequest<{ items: CreditDebitNote[] }>({
      method: 'GET',
      path: '/v1/finance/notes',
      query: params,
    }),

  issueNote: (input: CreateCreditDebitNoteInput): Promise<CreditDebitNote> =>
    apiRequest<CreditDebitNote>({
      method: 'POST',
      path: '/v1/finance/notes',
      body: input,
    }),

  downloadNotePdf: (noteId: string, noteNumber: string): Promise<void> =>
    apiDownloadFile(`/v1/finance/notes/${encodeURIComponent(noteId)}/pdf`, 'pdf', `${noteNumber}.pdf`),

  getTaxSummary: (period: string): Promise<NigeriaTaxSummary> =>
    apiRequest<NigeriaTaxSummary>({
      method: 'GET',
      path: '/v1/finance/tax-summary',
      query: { period },
    }),

  exportErpPack: (period: string, format: ErpExportFormat): Promise<void> =>
    apiDownloadFile('/v1/finance/erp-export', 'csv', `erp_${format}_${period}.csv`, { period, format }),
}
