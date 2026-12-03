import { useMemo, useState, type JSX } from 'react'
import { useNavigate } from 'react-router-dom'
import { formatCbm } from '../../api/decimal'
import { orderedPackageMix, type Manifest, type VerificationStatus } from '../../api/manifest'
import { isManifestOverdue as isOverdue } from '../../api/manifestRules'
import { useManifestList, useManifestStats } from '../../hooks/useManifests'
import { Badge, Banner, Chip, ListFooter, Mono, SearchField, StatCard, StatusBadge, Table, EmptyState } from '../../design/components'
import styles from './ManifestList.module.css'
import { formatKg } from '../../lib/format'
import { useStatusParam } from '../../lib/useStatusParam'
import { statusLabel } from '../../design/status'
import { FilterBar } from '../../shell/FilterBar'
import { ListPage, StatRow } from '../../shell/ListPage'
import { PageHeader } from '../../shell/PageHeader'

// Per-status counts come from GET /v1/manifests/stats (P2-4) — a single
// aggregate query, so no page-tallying. Chips still set the real
// verification_status query param and refetch.
const STATUS_FILTERS: VerificationStatus[] = ['pending', 'verified', 'discrepancies_found', 'resolved']

// Package breakdown per container — "120 ctn · 8 bale · 30 bag" — so staff see
// what kinds of goods are inside, not just a single (misleading) carton count.
function PackageMix({ manifest }: { manifest: Manifest }): JSX.Element {
  const parts = orderedPackageMix(manifest.package_mix)
  if (parts.length === 0) {
    return <Mono>{manifest.total_cartons || '—'}</Mono>
  }
  return (
    <span className={styles.mix}>
      {parts.map((p, i) => (
        <span key={p.unit} className={styles.mixPart}>
          {i > 0 && <span className={styles.mixDot}>·</span>}
          <Mono>{p.qty}</Mono>
          <span className={styles.mixUnit}>{p.abbr}</span>
        </span>
      ))}
    </span>
  )
}

function fmtWeight(kg: string | null | undefined): string {
  const n = Number(kg)
  if (!kg || Number.isNaN(n) || n === 0) return '—'
  return `${formatKg(n)} kg`
}

// The values `?status=` may hold (useStatusParam); anything else reads as no filter.
const VERIFICATION_STATUSES: readonly VerificationStatus[] = ['pending', 'verified', 'discrepancies_found', 'resolved']

export function ManifestList(): JSX.Element {
  const navigate = useNavigate()
  const [statusFilter, setStatusFilter] = useStatusParam<VerificationStatus>(VERIFICATION_STATUSES)
  const [search, setSearch] = useState('')
  const { items: manifests, isLoading: loading, error, hasMore, loadMore, isFetchingMore, totalCount } = useManifestList(
    statusFilter ? { verification_status: statusFilter } : {},
  )

  const filteredManifests = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return manifests
    return manifests.filter((mf) =>
      [mf.container_number, mf.container_id]
        .filter(Boolean)
        .some((v) => v!.toLowerCase().includes(q)),
    )
  }, [manifests, search])

  const overdueCount = useMemo(() => manifests.filter(isOverdue).length, [manifests])

  // §6.2 stats row (P2-4) — real per-status counts; hidden until loaded, and on failure.
  const { data: stats = null } = useManifestStats()

  return (
    <>
      <ListPage
        header={
          <PageHeader
            title="Manifests"
            meta={'Verify container cargo against packing lists before sealing and upon arrival.'}
          />
        }
        notices={
          <>
            {error && (
              <Banner variant="error" title="Couldn't load manifests">
                {error.message}
              </Banner>
            )}
            {overdueCount > 0 && (
              <Banner
                variant="warning"
                icon="alert"
                title={`${overdueCount} manifest${overdueCount === 1 ? '' : 's'} overdue for verification`}
              >
                {overdueCount === 1 ? 'This container has' : 'These containers have'} arrived in
                Nigeria but {overdueCount === 1 ? 'its manifest is' : 'their manifests are'} still
                unverified — verify to unblock billing and release.
              </Banner>
            )}
          </>
        }
        stats={
          stats && (
            <StatRow>
              <StatCard
                label="Awaiting verification"
                value={stats.pending}
                icon="clock"
                sublabel={
                  stats.overdue > 0
                    ? `${stats.overdue} overdue — container arrived`
                    : 'none overdue'
                }
                selected={statusFilter === 'pending'}
                onSelect={() => setStatusFilter(statusFilter === 'pending' ? null : 'pending')}
              />
              <StatCard
                label="With discrepancies"
                value={stats.discrepancies_found}
                icon="warn"
                selected={statusFilter === 'discrepancies_found'}
                onSelect={() =>
                  setStatusFilter(
                    statusFilter === 'discrepancies_found' ? null : 'discrepancies_found',
                  )
                }
              />
              <StatCard
                label="Verified"
                value={stats.verified}
                icon="check"
                selected={statusFilter === 'verified'}
                onSelect={() => setStatusFilter(statusFilter === 'verified' ? null : 'verified')}
              />
              <StatCard
                label="Resolved"
                value={stats.resolved}
                icon="flag"
                selected={statusFilter === 'resolved'}
                onSelect={() => setStatusFilter(statusFilter === 'resolved' ? null : 'resolved')}
              />
            </StatRow>
          )
        }
        filters={
          <FilterBar
            label="Filter manifests"
            status={
              <>
                <Chip active={statusFilter === null} onClick={() => setStatusFilter(null)}>
                  All
                </Chip>
                {STATUS_FILTERS.map((status) => (
                  <Chip
                    key={status}
                    active={statusFilter === status}
                    onClick={() => setStatusFilter(status)}
                  >
                    {statusLabel('manifest', status)}
                  </Chip>
                ))}
              </>
            }
            search={
              <SearchField
                label="Search manifests"
                placeholder="Container number…"
                value={search}
                onChange={setSearch}
              />
            }
          />
        }
        footer={
          <ListFooter
            shown={filteredManifests.length}
            total={search.trim() ? filteredManifests.length : totalCount}
            hasMore={!search.trim() && hasMore}
            loading={isFetchingMore}
            onLoadMore={loadMore}
            noun="manifests"
            nounOne="manifest"
          />
        }
      >
        <Table
          columns={[
            { title: 'Container', type: 'reference' },
            { title: 'Customers', type: 'number' },
            { title: 'Packages', type: 'number' },
            { title: 'Volume (CBM)', type: 'number' },
            { title: 'Weight (kg)', type: 'number' },
            { title: 'Status', type: 'status' },
          ]}
          rows={filteredManifests.map((mf) => {
            const overdue = isOverdue(mf)
            return {
              suspended: overdue,
              onOpen: () => navigate(`/manifests/${mf.id}`),
              cells: [
                <Mono key="container">{mf.container_number ?? mf.container_id}</Mono>,
                <Mono key="customers">{mf.total_customers}</Mono>,
                <PackageMix key="packages" manifest={mf} />,
                <Mono key="cbm">{formatCbm(mf.total_cbm)}</Mono>,
                <span
                  key="weight"
                  style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}
                >
                  {fmtWeight(mf.total_weight_kg)}
                </span>,
                <span
                  key="status"
                  style={{
                    display: 'inline-flex',
                    alignItems: 'center',
                    gap: 'var(--space-2)',
                    flexWrap: 'wrap',
                  }}
                >
                  <StatusBadge kind="manifest" status={mf.verification_status} />
                  {overdue && (
                    <Badge variant="error" size="sm">
                      Overdue
                    </Badge>
                  )}
                </span>,
              ],
            }
          })}
          loading={loading}
          emptyState={
            !loading && filteredManifests.length === 0 ? (
              <EmptyState compact title={search.trim() ? 'No manifests match this search' : 'No manifests yet'} />
            ) : undefined
          }
        />
      </ListPage>
    </>
  )
}
