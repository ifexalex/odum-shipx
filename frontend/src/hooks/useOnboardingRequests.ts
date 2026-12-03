import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { onboardingRequestKeys } from '../api/keys'
import {
  platformApi,
  type OnboardingRequestDetail,
  type OnboardingRequestStatus,
  type UpdateOnboardingInput,
} from '../api/tenantManagement'
import { STALE_5_MIN } from '../lib/queryClient'

/** Shipping-company onboarding leads for the platform review queue. */
export function useOnboardingRequests(status?: OnboardingRequestStatus) {
  return useQuery({
    queryKey: onboardingRequestKeys.list(status),
    queryFn: () => platformApi.listOnboardingRequests(status),
    staleTime: STALE_5_MIN,
  })
}

// Statuses that still need an admin's attention — these drive the sidebar badge.
const PENDING_STATUSES: OnboardingRequestStatus[] = ['new', 'contacted', 'approved']

/**
 * Count of leads still awaiting action, for the platform sidebar badge.
 *
 * `enabled` gates the fetch to platform admins — for every other role the query
 * never runs and the count is 0, so the hook is safe to call unconditionally.
 */
export function useOnboardingPendingCount(enabled: boolean): number {
  const { data } = useQuery({
    queryKey: onboardingRequestKeys.list(),
    queryFn: () => platformApi.listOnboardingRequests(),
    staleTime: STALE_5_MIN,
    enabled,
  })
  if (!data) return 0
  return data.filter((r) => PENDING_STATUSES.includes(r.status)).length
}

interface UpdateOnboardingVars extends UpdateOnboardingInput {
  id: string
}

/** Change a lead's status, owner or next step; invalidates every cached lead list. */
export function useUpdateOnboardingRequest() {
  const queryClient = useQueryClient()
  return useMutation<OnboardingRequestDetail, Error, UpdateOnboardingVars>({
    mutationFn: ({ id, ...body }) => platformApi.updateOnboardingRequest(id, body),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: onboardingRequestKeys.all })
    },
  })
}

/** One lead with its notes and stage history (platform audit Phase 5b). */
export function useOnboardingRequest(id: string | null) {
  return useQuery({
    queryKey: onboardingRequestKeys.detail(id ?? ''),
    queryFn: () => platformApi.getOnboardingRequest(id ?? ''),
    enabled: Boolean(id),
    staleTime: 30_000,
  })
}

/** The pipeline's numbers (platform audit Phase 5b, C-27). */
export function useOnboardingPipeline() {
  return useQuery({
    queryKey: onboardingRequestKeys.pipeline(),
    queryFn: () => platformApi.onboardingPipeline(),
    staleTime: 60_000,
  })
}
