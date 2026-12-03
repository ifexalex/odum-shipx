/**
 * Security → Data requests (platform audit Phase 5b, C-33, PA-18).
 *
 * Every data request across tenants in one list, from the records that already exist: customer data exports
 * (GDPR Art. 20) and erasures (Art. 17) from each tenant's audit log, tenant data exports at offboarding, and tenant
 * deletions (scheduled 90 days after offboarding, then done). A count per kind sits on top and filters the list; a date
 * range narrows it. Subjects appear by id only. The newest 500 are shown.
 */
import { useState, type JSX } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { ApiError } from '../../../api/client'
import { platformDataRequestKeys } from '../../../api/keys'
import { platformDataRequestsApi, type DataRequest, type DataRequestKind, type DataRequestParams } from '../../../api/platformDataRequests'
import { Banner, DateRangeFilter, EmptyState, LinesSkeleton, Mono, StatCard, StatusBadge, Table } from '../../../design/components'
import { statusLabel } from '../../../design/status'
import { useDateRangeFilter } from '../../../hooks/useDateRangeFilter'
import { formatCount, formatDate, formatDateTime } from '../../../lib/format'
import { STALE_30S } from '../../../lib/queryClient'
import { FilterBar } from '../../../shell/FilterBar'
import { ListPage, StatRow } from '../../../shell/ListPage'
import { PageHeader } from '../../../shell/PageHeader'

const KINDS: DataRequestKind[] = ['customer_export', 'customer_erasure', 'tenant_export', 'tenant_deletion']

function whenText(r: DataRequest): string {
  if (r.status === 'scheduled' && r.due_at) return `Due ${formatDate(r.due_at)}`
  if (r.completed_at) return `Done ${formatDateTime(r.completed_at, { year: false })}`
  return '—'
}

function subjectText(r: DataRequest): string {
  if (!r.subject_id) return '—'
  return r.kind.startsWith('customer') ? `Customer ${r.subject_id.slice(0, 8)}…` : `Tenant ${r.subject_id.slice(0, 8)}…`
}

export function DataRequests(): JSX.Element {
  const [kind, setKind] = useState<DataRequestKind | null>(null)
  const range = useDateRangeFilter()
  const params: DataRequestParams = {
    ...(kind ? { kind } : {}),
    ...(range.createdAfter ? { date_from: range.createdAfter } : {}),
    ...(range.createdBefore ? { date_to: range.createdBefore } : {}),
  }
  const query = useQuery({
    queryKey: platformDataRequestKeys.list(params as Record<string, unknown>),
    queryFn: () => platformDataRequestsApi.list(params),
    staleTime: STALE_30S,
  })
  const error = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load data requests.') : null
  const rows = query.data?.requests ?? []
  const counts = query.data?.counts

  return (
    <ListPage
      header={
        <PageHeader
          title="Data requests"
          meta="Customer exports and erasures, tenant data exports and deletions, across every tenant. Subjects by id only."
        />
      }
      notices={
        <>
          {error && <Banner variant="error">{error}</Banner>}
          {query.data && rows.length >= query.data.limit && (
            <Banner variant="info">Showing the newest {formatCount(query.data.limit)}. Narrow the dates to see older ones.</Banner>
          )}
        </>
      }
      stats={
        counts ? (
          <StatRow>
            {KINDS.map((k) => (
              <StatCard
                key={k}
                label={statusLabel('dataRequestKind', k)}
                value={formatCount(counts[k])}
                selected={kind === k}
                onSelect={() => setKind(kind === k ? null : k)}
              />
            ))}
          </StatRow>
        ) : undefined
      }
      filters={
        <FilterBar
          label="Filter data requests"
          activeCount={(kind ? 1 : 0) + (range.isActive ? 1 : 0)}
          onClear={() => {
            setKind(null)
            range.clear()
          }}
          dateRange={<DateRangeFilter label="Requested" range={range} />}
        />
      }
    >
      <Table
        columns={[
          { title: 'Requested', type: 'date' },
          { title: 'Request' },
          { title: 'Tenant' },
          { title: 'Subject', type: 'reference' },
          { title: 'Asked by' },
          { title: 'State' },
          { title: 'When' },
        ]}
        rows={rows.map((r) => ({
          cells: [
            <Mono key="t">{r.requested_at ? formatDateTime(r.requested_at, { year: false }) : '—'}</Mono>,
            <StatusBadge key="k" kind="dataRequestKind" status={r.kind} />,
            r.tenant_id ? (
              <Link key="tn" to={`/platform/tenants/${r.tenant_id}`}>
                {r.tenant_name ?? `${r.tenant_id.slice(0, 8)}…`}
              </Link>
            ) : (
              'Deleted tenant'
            ),
            <Mono key="s" color="var(--color-ink-3)">
              <span title={r.subject_id ?? undefined}>{subjectText(r)}</span>
            </Mono>,
            r.actor_role ? r.actor_role.replace(/_/g, ' ') : '—',
            <StatusBadge key="st" kind="dataRequest" status={r.status} />,
            whenText(r),
          ],
        }))}
        emptyState={
          query.isLoading ? <LinesSkeleton label="Loading data requests" /> : <EmptyState compact title="No data requests match" icon="file" />
        }
      />
    </ListPage>
  )
}
