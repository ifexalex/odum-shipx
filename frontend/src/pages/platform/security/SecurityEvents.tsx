/**
 * Security → Security events (platform audit Phase 5a, C-32, PA-12).
 *
 * What the backend refused, and the support sessions it started, in one list: rate-limit refusals, failed
 * re-authentications before a dangerous action, refused cross-tenant requests, platform permission refusals,
 * support sessions started, and support tokens used after their session ended. Counts for the last 24 hours and 7 days
 * sit on top (each one filters the list); the addresses rate limits refused most in 24 hours can be clicked to show
 * only theirs. Kept 180 days.
 *
 * Failed sign-ins are not here: sign-in happens between the browser and Cognito or Entra, so the backend never sees a
 * failed one (runbook, open decision).
 */
import { useState, type JSX } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { ApiError } from '../../../api/client'
import { platformSecurityEventKeys } from '../../../api/keys'
import { platformSecurityEventsApi, type SecurityEvent, type SecurityEventKind, type SecurityEventParams } from '../../../api/platformSecurityEvents'
import { Banner, Button, Chip, DateRangeFilter, EmptyState, LinesSkeleton, ListFooter, Mono, StatCard, StatusBadge, Table } from '../../../design/components'
import { useCursorPagination } from '../../../hooks/useCursorPagination'
import { useDateRangeFilter } from '../../../hooks/useDateRangeFilter'
import { formatCount, formatDateTime } from '../../../lib/format'
import { STALE_30S } from '../../../lib/queryClient'
import { FilterBar } from '../../../shell/FilterBar'
import { ListPage, StatRow } from '../../../shell/ListPage'
import { PageHeader } from '../../../shell/PageHeader'

/** One line on what the event's detail says: the policy, the permission, the tenant asked for, the session. */
function detailText(event: SecurityEvent): string {
  const d = event.detail
  switch (event.kind) {
    case 'rate_limited':
      return `Limit ${String(d.policy ?? '')}${d.key ? ` · key ${String(d.key)}` : ''}`
    case 'permission_refused':
      return `Needed ${String(d.permission ?? '')} as ${String(d.platform_role ?? 'no role')}`
    case 'cross_tenant_refused':
      return `Asked for tenant ${String(d.target_tenant_id ?? '').slice(0, 8)}…`
    case 'step_up_failed':
      return d.scope === 'tenant' ? 'Tenant admin' : 'Platform admin'
    default:
      return d.session_id ? `Session ${String(d.session_id).slice(0, 8)}…` : ''
  }
}

function actorText(event: SecurityEvent): string {
  if (event.actor_name) return event.actor_name
  return event.actor_ref ? `${event.actor_ref.slice(0, 8)}…` : '—'
}

export function SecurityEvents(): JSX.Element {
  const [kind, setKind] = useState<SecurityEventKind | null>(null)
  const [ip, setIp] = useState<string | null>(null)
  const range = useDateRangeFilter()
  const summary = useQuery({
    queryKey: platformSecurityEventKeys.summary(),
    queryFn: () => platformSecurityEventsApi.summary(),
    staleTime: STALE_30S,
    refetchInterval: 60_000,
  })
  const params: SecurityEventParams = {
    ...(kind ? { kind } : {}),
    ...(ip ? { ip } : {}),
    ...(range.createdAfter ? { date_from: range.createdAfter } : {}),
    ...(range.createdBefore ? { date_to: range.createdBefore } : {}),
  }
  const { items, hasMore, totalCount, loadMore, isLoading, isFetchingMore, error } = useCursorPagination(
    platformSecurityEventKeys.list(params as Record<string, unknown>),
    (cursor) => platformSecurityEventsApi.list({ ...params, limit: 50, ...(cursor ? { cursor } : {}) }),
    { staleTime: STALE_30S },
  )
  const loadError = error ? (error instanceof ApiError ? error.message : 'Could not load security events.') : null
  const kinds = summary.data?.kinds ?? []
  const addresses = summary.data?.top_rate_limited_addresses ?? []

  return (
    <ListPage
      header={
        <PageHeader
          title="Security events"
          meta="Refusals and support sessions the backend saw, kept 180 days. Failed sign-ins happen at Cognito or Entra and are not listed."
        />
      }
      notices={
        <>
          {loadError && <Banner variant="error">{loadError}</Banner>}
          {ip && (
            <Banner variant="info">
              Showing events from <Mono>{ip}</Mono> only.{' '}
              <Button variant="ghost" size="sm" onClick={() => setIp(null)}>
                Show all
              </Button>
            </Banner>
          )}
        </>
      }
      stats={
        kinds.length > 0 ? (
          <StatRow>
            {kinds.map((k) => (
              <StatCard
                key={k.kind}
                label={k.kind.replace(/_/g, ' ')}
                value={formatCount(k.last_24h)}
                sublabel={`${formatCount(k.last_7d)} in 7 days`}
                selected={kind === k.kind}
                onSelect={() => setKind(kind === k.kind ? null : k.kind)}
              />
            ))}
          </StatRow>
        ) : undefined
      }
      filters={
        <FilterBar
          label="Filter security events"
          activeCount={(kind ? 1 : 0) + (ip ? 1 : 0) + (range.isActive ? 1 : 0)}
          onClear={() => {
            setKind(null)
            setIp(null)
            range.clear()
          }}
          status={
            addresses.length > 0 ? (
              <>
                <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>Most rate-limited, 24 hours:</span>
                {addresses.map((a) => (
                  <Chip key={a.ip_address} active={ip === a.ip_address} onClick={() => setIp(ip === a.ip_address ? null : a.ip_address)}>
                    {a.ip_address} <span style={{ opacity: 0.6 }}>{a.events}</span>
                  </Chip>
                ))}
              </>
            ) : undefined
          }
          dateRange={<DateRangeFilter label="When" range={range} />}
        />
      }
      footer={
        <ListFooter
          shown={items.length}
          total={totalCount}
          hasMore={hasMore}
          loading={isFetchingMore}
          onLoadMore={loadMore}
          noun="security events"
          nounOne="security event"
        />
      }
    >
      <Table
        columns={[
          { title: 'When', type: 'date' },
          { title: 'Event' },
          { title: 'Tenant' },
          { title: 'Who', type: 'reference' },
          { title: 'Address', type: 'reference' },
          { title: 'Detail' },
        ]}
        rows={items.map((e) => ({
          cells: [
            <Mono key="t">{formatDateTime(e.occurred_at, { year: false })}</Mono>,
            <StatusBadge key="k" kind="securityEvent" status={e.kind} />,
            e.tenant_id ? (
              <Link key="tn" to={`/platform/tenants/${e.tenant_id}`}>
                {e.tenant_name ?? `${e.tenant_id.slice(0, 8)}…`}
              </Link>
            ) : (
              'Platform'
            ),
            <Mono key="a" color="var(--color-ink-3)">
              <span title={e.actor_ref ?? undefined}>{actorText(e)}</span>
            </Mono>,
            e.ip_address ? (
              <Button key="ip" variant="ghost" size="sm" onClick={() => setIp(e.ip_address)}>
                {e.ip_address}
              </Button>
            ) : (
              '—'
            ),
            <span key="d" style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }} title={e.request_id ?? undefined}>
              {detailText(e)}
            </span>,
          ],
        }))}
        emptyState={
          isLoading ? <LinesSkeleton label="Loading security events" /> : <EmptyState compact title="No security events match" icon="shield" />
        }
      />
    </ListPage>
  )
}
