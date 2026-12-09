import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { refundsApi, type ApproveRefundInput, type CustomerRefundChoiceInput, type RefundListParams } from '../api/refunds'
import { refundKeys } from '../api/keys'
import { useCursorPagination } from './useCursorPagination'

export function useRefundList(params: RefundListParams = {}) {
  return useCursorPagination(
    refundKeys.list(params as Record<string, unknown>),
    (cursor) => refundsApi.list({ ...params, cursor }),
  )
}

export function useRefund(id: string) {
  return useQuery({
    queryKey: refundKeys.detail(id),
    queryFn: () => refundsApi.get(id),
    enabled: !!id,
  })
}

export function useApproveRefund(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (body: ApproveRefundInput) => refundsApi.approve(id, body),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: refundKeys.detail(id) })
      void qc.invalidateQueries({ queryKey: refundKeys.all })
    },
  })
}

/** The customer's refunds, newest first (CU-09): all of them, or one invoice's. The server scopes them to the caller. */
export function useMyRefunds(billingId?: string) {
  const params = billingId ? { billing_id: billingId, limit: 50 } : { limit: 50 }
  return useQuery({
    queryKey: refundKeys.list({ mine: true, ...params }),
    queryFn: () => refundsApi.list(params),
  })
}

/** The customer answers a refund opened for them (JD-3). Updates cache immediately and refreshes all refund reads. */
export function useChooseRefund(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (body: CustomerRefundChoiceInput) => refundsApi.choose(id, body),
    onSuccess: (updated) => {
      qc.setQueryData(refundKeys.detail(id), updated)
      void qc.invalidateQueries({ queryKey: refundKeys.all })
    },
  })
}
