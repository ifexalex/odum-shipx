/**
 * Finance Reconciliation & Payment Reversals API client (Phase 2/3).
 *
 * Covers:
 *   - Cross-invoice customer payment claims (`GET /v1/payments/claims`)
 *   - Unapplied DVA receipts (`GET/POST/PATCH /v1/payments/unapplied-receipts*`)
 *   - Audited maker-checker payment reversals (`POST /v1/payments/{id}/reversal-requests`,
 *     `GET/PATCH /v1/payments/reversal-requests*`)
 *   - Daily Cashbook export (`GET /v1/billing/payments/export`)
 */
import { apiDownloadFile, apiRequest, apiRequestList, type ExportFormat } from './client'
import type { PaymentClaim } from './billing'

export type UnappliedReceiptStatus = 'open' | 'allocated' | 'refunded' | 'dismissed' | 'resolved'
export type PaymentReversalStatus = 'pending_approval' | 'approved' | 'rejected'

export interface CrossInvoicePaymentClaim extends PaymentClaim {
  customer_name?: string | null
  customer_phone?: string | null
  invoice_number?: string | null
  billing_total_ngn?: string | null
  billing_balance_ngn?: string | null
  billing_status?: string | null
  reviewed_by_name?: string | null
}

export interface UnappliedDvaReceipt {
  id: string
  tenant_id: string
  customer_id: string
  customer_name?: string | null
  customer_phone?: string | null
  virtual_account_id?: string | null
  virtual_account_number?: string | null
  virtual_bank_name?: string | null
  gateway_transaction_id: string
  payment_reference?: string | null
  amount_ngn: string
  reason: 'no_quote' | 'invoices_settled' | 'invoice_not_payable'
  detail?: string | null
  status: UnappliedReceiptStatus
  allocated_billing_id?: string | null
  allocated_invoice_number?: string | null
  allocated_payment_id?: string | null
  refund_request_id?: string | null
  resolved_at?: string | null
  resolved_by?: string | null
  resolved_by_name?: string | null
  resolution_note?: string | null
  created_at: string
  updated_at: string
}

export interface PaymentReversalRequest {
  id: string
  tenant_id: string
  payment_record_id: string
  billing_id: string
  invoice_number?: string | null
  customer_id?: string | null
  customer_name?: string | null
  payment_method?: string | null
  receipt_number?: string | null
  payment_reference?: string | null
  amount_ngn: string
  reason: string
  status: PaymentReversalStatus
  requested_by: string
  requested_by_name?: string | null
  approved_by?: string | null
  approved_by_name?: string | null
  approved_at?: string | null
  rejection_reason?: string | null
  reversing_payment_id?: string | null
  created_at: string
  updated_at: string
}

export interface AllocateReceiptResult {
  receipt: UnappliedDvaReceipt
  payment: {
    payment_id: string
    billing_id: string
    amount_ngn: string
    new_payment_status: string
    outstanding_ngn: string
  }
}

export interface RefundReceiptResult {
  receipt: UnappliedDvaReceipt
  refund_request: {
    id: string
    status: string
    amount_ngn: string
  }
}

export interface ApproveReversalResult {
  reversal: PaymentReversalRequest
  reversing_payment: {
    id: string
    amount_ngn: string
  }
  billing: {
    id: string
    status: string
    amount_paid_ngn: string
    balance_ngn: string
    prior_status: string
  }
}

export const reconciliationApi = {
  listClaims: (params: { status?: string; customer_id?: string; billing_id?: string; limit?: number; cursor?: string } = {}) =>
    apiRequestList<CrossInvoicePaymentClaim>({
      method: 'GET',
      path: '/v1/payments/claims',
      query: params,
    }),

  listUnappliedReceipts: (params: { status?: string; customer_id?: string; limit?: number; cursor?: string } = {}) =>
    apiRequestList<UnappliedDvaReceipt>({
      method: 'GET',
      path: '/v1/payments/unapplied-receipts',
      query: params,
    }),

  allocateUnappliedReceipt: (receiptId: string, body: { billing_id: string; notes?: string }) =>
    apiRequest<AllocateReceiptResult>({
      method: 'POST',
      path: `/v1/payments/unapplied-receipts/${receiptId}/allocate`,
      body,
    }),

  refundUnappliedReceipt: (receiptId: string, body: { notes?: string } = {}) =>
    apiRequest<RefundReceiptResult>({
      method: 'POST',
      path: `/v1/payments/unapplied-receipts/${receiptId}/refund`,
      body,
    }),

  dismissUnappliedReceipt: (receiptId: string, reason: string) =>
    apiRequest<UnappliedDvaReceipt>({
      method: 'PATCH',
      path: `/v1/payments/unapplied-receipts/${receiptId}/dismiss`,
      body: { reason },
    }),

  requestPaymentReversal: (paymentId: string, reason: string) =>
    apiRequest<PaymentReversalRequest>({
      method: 'POST',
      path: `/v1/payments/${paymentId}/reversal-requests`,
      body: { reason },
    }),

  listPaymentReversals: (
    params: { status?: string; billing_id?: string; payment_record_id?: string; limit?: number; cursor?: string } = {},
  ) =>
    apiRequestList<PaymentReversalRequest>({
      method: 'GET',
      path: '/v1/payments/reversal-requests',
      query: params,
    }),

  approvePaymentReversal: (reversalId: string) =>
    apiRequest<ApproveReversalResult>({
      method: 'PATCH',
      path: `/v1/payments/reversal-requests/${reversalId}/approve`,
    }),

  rejectPaymentReversal: (reversalId: string, rejectionReason: string) =>
    apiRequest<PaymentReversalRequest>({
      method: 'PATCH',
      path: `/v1/payments/reversal-requests/${reversalId}/reject`,
      body: { rejection_reason: rejectionReason },
    }),

  exportCashbook: (
    params: { created_after?: string; created_before?: string; payment_method?: string },
    format: Exclude<ExportFormat, 'pdf'>,
  ) => apiDownloadFile('/v1/billing/payments/export', format, `daily-cashbook.${format}`, params),
}
