/**
 * 2.2 — Tenant List (audit gap B2, prototype platform-screens.jsx TenantList; platform audit PA-02, Phase 2a).
 *
 * Saved views (All, Active, At risk, Trial, Past due, Suspended, Offboarding), search, sort and a CSV export, all on the
 * server. The filters live in the URL, so the Overview's KPI and attention links (`?health=at_risk`,
 * `?factor=limit_pressure`, `?view=offboarding`, `?view=past_due`, `?view=trial`) open this list already filtered.
 * Columns: tenant, status, plan (with the trial's end or the overdue invoices under it, Phase 4b), health (score and
 * band, the factors that lowered it on hover), staff seats x/limit, containers this month, storage, last active. The
 * Offboarding view lists offboarded tenants by deletion date with the state of their data export instead.
 *
 * Deliberately absent: MRR and renewal columns (the Revenue page has them per plan); bulk actions.
 */
import { useEffect, useState, type JSX } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { platformTenantKeys } from '../../api/keys'
import {
  platformApi,
  type Tenant,
  type TenantHealthFactor,
  type TenantListParams,
  type TenantListSort,
} from '../../api/tenantManagement'
import { useCursorPagination } from '../../hooks/useCursorPagination'
import { usePlatformDashboardStats } from '../../hooks/usePlatformTenants'
import { STALE_30S } from '../../lib/queryClient'
import { Badge, Banner, Button, Chip, ListFooter, Mono, Select, StatusBadge, Table, SearchField, EmptyState } from '../../design/components'
import { formatCount, formatDate, todayIso } from '../../lib/format'
import { FilterBar } from '../../shell/FilterBar'
import { ListPage } from '../../shell/ListPage'
import { PageHeader } from '../../shell/PageHeader'
import { initialsFor } from '../../lib/initials'
import { toast } from '../../design/toast'

const TIER_COLOR: Record<string, string> = {
  starter: 'var(--color-ink-3)',
  business: 'var(--color-primary)',
  enterprise: 'var(--color-accent)',
}

// Stable per-tenant avatar hue from the id, prototype-style variety.
const AVATAR_COLORS = [
  'var(--color-accent)',
  'var(--color-primary-text)',
  'var(--color-info)',
  'var(--color-warning)',
  'var(--color-role-platform)',
  'var(--color-role-china)',
]

function avatarColor(id: string): string {
  let hash = 0
  for (const ch of id) hash = (hash * 31 + ch.charCodeAt(0)) % 997
  return AVATAR_COLORS[hash % AVATAR_COLORS.length]!
}

/** A saved view: a name, and the server filters and sort it stands for. */
interface SavedView {
  key: 'all' | 'active' | 'at_risk' | 'trial' | 'past_due' | 'suspended' | 'offboarding'
  label: string
  params: Partial<TenantListParams>
}

const VIEWS: SavedView[] = [
  { key: 'all', label: 'All', params: {} },
  { key: 'active', label: 'Active', params: { status: 'active' } },
  { key: 'at_risk', label: 'At risk', params: { health: 'at_risk' } },
  { key: 'trial', label: 'Trial', params: { billing: 'trial' } },
  { key: 'past_due', label: 'Past due', params: { billing: 'past_due' } },
  { key: 'suspended', label: 'Suspended', params: { status: 'suspended' } },
  { key: 'offboarding', label: 'Offboarding', params: { status: 'offboarded', sort: 'deletion_scheduled_at', direction: 'asc' } },
]

const SORTS: { value: TenantListSort; label: string; direction: 'asc' | 'desc' }[] = [
  { value: 'created_at', label: 'Newest', direction: 'desc' },
  { value: 'company_name', label: 'Name A–Z', direction: 'asc' },
  { value: 'health_score', label: 'Lowest health first', direction: 'asc' },
  { value: 'last_activity_at', label: 'Least recently active', direction: 'asc' },
  { value: 'deletion_scheduled_at', label: 'Deletion date', direction: 'asc' },
]

const FACTOR_LABELS: Record<TenantHealthFactor['key'], string> = {
  inactivity: 'inactive',
  usage_drop: 'usage falling',
  delivery_failures: 'messages failing',
  limit_pressure: 'near a plan limit',
}

/** The view the URL describes: an explicit `?view=`, else the one whose filters match. */
function viewFromParams(params: URLSearchParams): SavedView['key'] {
  const named = params.get('view')
  if (named && VIEWS.some((v) => v.key === named)) return named as SavedView['key']
  if (params.get('health') === 'at_risk') return 'at_risk'
  if (params.get('status') === 'suspended') return 'suspended'
  if (params.get('status') === 'active') return 'active'
  if (params.get('status') === 'offboarded') return 'offboarding'
  return 'all'
}

function formatStorage(bytes: number | undefined): string {
  if (!bytes) return '—'
  const gb = bytes / 1024 ** 3
  return gb >= 1 ? `${gb.toFixed(1)} GB` : `${(bytes / 1024 ** 2).toFixed(0)} MB`
}

function TenantCell({ tenant }: { tenant: Tenant }): JSX.Element {
  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-3)', minWidth: 0 }}>
      <div
        style={{
          width: 28,
          height: 28,
          borderRadius: 'var(--radius-md)',
          flexShrink: 0,
          background: `color-mix(in srgb, ${avatarColor(tenant.id)} 15%, transparent)`,
          color: avatarColor(tenant.id),
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          fontWeight: 700,
          fontSize: 'var(--text-xs)',
          fontFamily: 'var(--font-display)',
        }}
      >
        {initialsFor(tenant.company_name)}
      </div>
      <div style={{ minWidth: 0 }}>
        <div style={{ fontWeight: 600, fontSize: 'var(--text-sm)', lineHeight: 'var(--leading-tight)' }}>{tenant.company_name}</div>
        <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-4)', lineHeight: 'var(--leading-tight)', display: 'flex', gap: 'var(--space-2)', alignItems: 'center', flexWrap: 'wrap' }}>
          <span>{tenant.slug}</span>
          <span>·</span>
          <Mono color="var(--color-ink-4)">
            <span title={tenant.id}>{tenant.id.slice(0, 8)}…</span>
          </Mono>
        </div>
      </div>
    </div>
  )
}

function HealthCell({ tenant }: { tenant: Tenant }): JSX.Element {
  if (tenant.health_score == null || !tenant.health_band) {
    return <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-4)' }}>Not scored yet</span>
  }
  const factors = tenant.health_factors ?? []
  const why = factors.length ? factors.map((f) => `${f.label} (${f.impact}): ${f.detail}`).join('\n') : 'Nothing lowered the score.'
  return (
    <span title={why} style={{ display: 'inline-flex', alignItems: 'center', gap: 'var(--space-2)', whiteSpace: 'nowrap' }}>
      <Mono>{tenant.health_score}</Mono>
      <StatusBadge kind="tenantHealth" status={tenant.health_band} />
    </span>
  )
}

export function PlatformTenantList(): JSX.Element {
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const view = viewFromParams(searchParams)
  const factor = (searchParams.get('factor') as TenantHealthFactor['key'] | null) ?? undefined
  const viewDef = VIEWS.find((v) => v.key === view)!
  const sort = (searchParams.get('sort') as TenantListSort | null) ?? viewDef.params.sort ?? 'created_at'
  const [query, setQuery] = useState(searchParams.get('q') ?? '')
  const [debouncedQuery, setDebouncedQuery] = useState(query.trim())
  const [exporting, setExporting] = useState(false)

  // Debounce the search term; the list refetches from the server when it changes.
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedQuery(query.trim()), 300)
    return () => clearTimeout(timer)
  }, [query])

  const sortDirection = SORTS.find((s) => s.value === sort)?.direction ?? 'desc'
  const params: TenantListParams = {
    ...viewDef.params,
    ...(factor ? { factor } : {}),
    ...(debouncedQuery ? { q: debouncedQuery } : {}),
    sort,
    direction: sortDirection,
  }
  const {
    items: visible,
    isLoading: loading,
    error,
    hasMore,
    loadMore,
    isFetchingMore,
    totalCount,
  } = useCursorPagination(
    platformTenantKeys.page(params as Record<string, unknown>),
    (cursor) => platformApi.listTenants({ ...params, limit: 50, ...(cursor ? { cursor } : {}) }),
    { staleTime: STALE_30S },
  )

  // Chip counts for the status views come from the platform totals, so they stay right whatever page is on screen.
  const { data: stats } = usePlatformDashboardStats()
  const counts: Partial<Record<SavedView['key'], number>> = stats
    ? {
        all: stats.tenants.active_tenants + stats.tenants.suspended_tenants + stats.tenants.offboarded_tenants,
        active: stats.tenants.active_tenants,
        suspended: stats.tenants.suspended_tenants,
        offboarding: stats.tenants.offboarded_tenants,
      }
    : {}

  function selectView(key: SavedView['key']): void {
    // A new view drops the Overview's factor filter and the sort, keeping the search.
    const next = new URLSearchParams()
    if (key !== 'all') next.set('view', key)
    if (query.trim()) next.set('q', query.trim())
    setSearchParams(next, { replace: true })
  }

  function selectSort(value: string): void {
    const next = new URLSearchParams(searchParams)
    next.set('sort', value)
    setSearchParams(next, { replace: true })
  }

  async function exportCsv(): Promise<void> {
    setExporting(true)
    try {
      const filters: Omit<TenantListParams, 'cursor' | 'limit'> = { ...params }
      delete filters.sort
      delete filters.direction
      const csv = await platformApi.exportTenantsCsv(filters)
      const url = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }))
      const a = document.createElement('a')
      a.href = url
      a.download = `shipx-tenants-${todayIso()}.csv`
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
      toast.success('Tenant list exported', 'Up to 5,000 rows, for the filters on screen.')
    } catch (err) {
      toast.error('Export failed', err instanceof ApiError ? err.message : 'Try again.')
    } finally {
      setExporting(false)
    }
  }

  const offboarding = view === 'offboarding'
  const columns = offboarding
    ? [
        { title: 'Tenant' },
        { title: 'Plan' },
        { title: 'Offboarded', type: 'date' as const },
        { title: 'Data deleted', type: 'date' as const },
        { title: 'Data export' },
      ]
    : [
        { title: 'Tenant' },
        { title: 'Status', type: 'status' as const },
        { title: 'Plan' },
        { title: 'Health' },
        { title: 'Staff seats', type: 'number' as const },
        { title: 'Containers this month', type: 'number' as const },
        { title: 'Storage', type: 'number' as const },
        { title: 'Last active', type: 'date' as const },
      ]

  return (
    <ListPage
      header={
        <PageHeader
          title="Tenants"
          meta={'Every tenant: its plan, health and usage.'}
          primary={
            <Button variant="primary" icon="plus" onClick={() => navigate('/platform/tenants/new')}>
              Onboard tenant
            </Button>
          }
          actions={
            <Button variant="secondary" icon="download" loading={exporting} mutates={false} onClick={() => void exportCsv()}>
              Export CSV
            </Button>
          }
        />
      }
      notices={
        <>
          {error && <Banner variant="error">{error.message}</Banner>}
          {factor && (
            <Banner variant="info">
              Showing tenants whose health is lowered by: {FACTOR_LABELS[factor]}.{' '}
              <Button variant="ghost" size="sm" onClick={() => selectView(view)}>
                Show all
              </Button>
            </Banner>
          )}
        </>
      }
      filters={
        <FilterBar
          label="Filter tenants"
          status={
            <>
              {VIEWS.map((v) => (
                <Chip key={v.key} active={view === v.key} onClick={() => selectView(v.key)}>
                  {v.label} {counts[v.key] != null && <span style={{ opacity: 0.6 }}>{counts[v.key]}</span>}
                </Chip>
              ))}
            </>
          }
          search={
            <SearchField
              label="Search tenants"
              placeholder="Search by name, email, slug, or ID…"
              value={query}
              onChange={setQuery}
            />
          }
          more={
            <Select
              label="Sort"
              value={sort}
              onChange={(e) => selectSort(e.target.value)}
              options={SORTS.map((s) => ({ value: s.value, label: s.label }))}
            />
          }
        />
      }
      footer={
        <ListFooter
          shown={visible.length}
          total={totalCount}
          hasMore={hasMore}
          loading={isFetchingMore}
          onLoadMore={loadMore}
          noun="tenants"
          nounOne="tenant"
        />
      }
    >
      <Table
        columns={columns}
        rows={visible.map((t) => {
          const overQuota = t.user_count != null && t.users_limit != null && t.user_count > t.users_limit
          const tier = (
            <span
              key="tier"
              style={{
                fontSize: 'var(--text-xs)',
                fontWeight: 700,
                color: TIER_COLOR[t.subscription_tier] ?? 'var(--color-ink-2)',
                textTransform: 'capitalize',
                whiteSpace: 'nowrap',
              }}
            >
              {t.subscription_tier}
            </span>
          )
          const billingNote =
            t.subscription_status === 'trialing' && t.trial_ends_at
              ? `Trial ends ${formatDate(t.trial_ends_at)}`
              : t.overdue_invoices
                ? `${t.overdue_invoices} overdue ${t.overdue_invoices === 1 ? 'invoice' : 'invoices'}`
                : null
          const plan = (
            <span key="plan" style={{ display: 'inline-flex', flexDirection: 'column' }}>
              {tier}
              {billingNote && (
                <span
                  style={{
                    fontSize: 'var(--text-xs)',
                    whiteSpace: 'nowrap',
                    color: t.overdue_invoices ? 'var(--color-error)' : 'var(--color-ink-3)',
                  }}
                >
                  {billingNote}
                </span>
              )}
            </span>
          )
          const small = (key: string, text: string): JSX.Element => (
            <span key={key} style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)', whiteSpace: 'nowrap' }}>
              {text}
            </span>
          )
          return {
            onOpen: () => navigate(`/platform/tenants/${t.id}`, { state: { tenant: t } }),
            cells: offboarding
              ? [
                  <TenantCell key="tenant" tenant={t} />,
                  tier,
                  small('offboarded', formatDate(t.offboarded_at)),
                  small('deletion', formatDate(t.deletion_scheduled_at)),
                  t.export_status ? (
                    <StatusBadge key="export" kind="offboardingExport" status={t.export_status} />
                  ) : (
                    <StatusBadge key="export" kind="offboardingExport" status="none" />
                  ),
                ]
              : [
                  <TenantCell key="tenant" tenant={t} />,
                  <StatusBadge key="status" kind="tenant" status={t.status} />,
                  plan,
                  <HealthCell key="health" tenant={t} />,
                  <span key="users" style={{ display: 'inline-flex', alignItems: 'center', gap: 'var(--space-2)', whiteSpace: 'nowrap' }}>
                    <Mono color={overQuota ? 'var(--color-warning)' : undefined}>
                      {t.user_count != null
                        ? `${t.user_count}${t.users_limit != null ? ` / ${t.users_limit >= 999999 ? '∞' : t.users_limit}` : ''}`
                        : '—'}
                    </Mono>
                    {overQuota && (
                      <Badge variant="warning" size="sm" dot={false}>
                        Over quota
                      </Badge>
                    )}
                  </span>,
                  <Mono key="containers">{formatCount(t.containers_this_month ?? 0)}</Mono>,
                  <Mono key="storage">{formatStorage(t.storage_bytes)}</Mono>,
                  small('active', t.last_activity_at ? formatDate(t.last_activity_at) : 'Never'),
                ],
          }
        })}
        loading={loading}
        emptyState={
          !loading && visible.length === 0 ? (
            <EmptyState
              compact
              title={view !== 'all' || debouncedQuery || factor ? 'No tenants match the current view' : 'No tenants onboarded yet'}
            />
          ) : undefined
        }
      />
    </ListPage>
  )
}
