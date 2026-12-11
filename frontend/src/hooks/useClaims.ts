import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { claimsApi, type ClaimListParams, type FileDamageClaimInput } from '../api/claims'
import { claimKeys } from '../api/keys'
import { STALE_5_MIN } from '../lib/queryClient'
import { useCursorPagination } from './useCursorPagination'

export function useClaimList(params: ClaimListParams = {}) {
  return useCursorPagination(
    claimKeys.list(params as Record<string, unknown>),
    (cursor) => claimsApi.list({ ...params, cursor }),
  )
}

/** The tenant's damage claim window in days (`GET /v1/claims/policy`). Rarely changes, so read once per session. */
export function useClaimPolicy() {
  return useQuery({
    queryKey: claimKeys.policy(),
    queryFn: () => claimsApi.policy(),
    staleTime: STALE_5_MIN,
  })
}

export function useClaim(id: string) {
  return useQuery({
    queryKey: claimKeys.detail(id),
    queryFn: () => claimsApi.get(id),
    enabled: !!id,
  })
}

export function useFileClaim() {
  const qc = useQueryClient()
  return useMutation({
    meta: { successToast: 'Claim filed' },
    mutationFn: ({ body, idempotencyKey }: { body: FileDamageClaimInput; idempotencyKey: string }) =>
      claimsApi.file(body, idempotencyKey),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: claimKeys.all })
    },
  })
}
