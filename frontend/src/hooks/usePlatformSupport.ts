/** Platform Support queries (platform audit Phase 3c): support sessions across every tenant. */
import { useQuery } from '@tanstack/react-query'
import { platformSupportKeys } from '../api/keys'
import { platformApi } from '../api/tenantManagement'

/** Live sessions re-read every 30 seconds, so a session someone else starts or ends shows up without a reload. */
export function useSupportSessions(active: boolean) {
  return useQuery({
    queryKey: platformSupportKeys.sessions(active),
    queryFn: () => platformApi.supportSessions(active),
    staleTime: 15_000,
    refetchInterval: active ? 30_000 : false,
  })
}
