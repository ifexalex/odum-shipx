/**
 * Tenant-admin Activity Log — the full audit trail, not just the 8-row
 * `ActivityFeed` dashboard widget.
 *
 * Ground-truth gap found live, reported directly by the user: "we need to
 * ensure that we have log trail for everything, since it has to do with
 * people's goods and money, so that the tenant admin can see every activity
 * going on." The only thing that existed was a small dashboard widget with
 * no filtering and no way to see *what* changed (before/after state) — a
 * tenant admin genuinely could not audit a specific payment, refund, or
 * status change, only see that "something happened." Modelled closely on
 * `platform/PlatformAuditLog.tsx` (which already had this shape for
 * platform-level actions).
 *
 * Follow-up (2026-09-07): the first version's single "Record type" dropdown
 * wasn't real filtering for a money/goods audit trail — no way to narrow by
 * date, by who did it, by what kind of action, or to find every action on
 * one specific record. Added: a Category grouping (so "Money" or "Goods &
 * shipments" narrows the Record-type options for easy filtering, per the
 * report), an Action filter, a search box (actor name or a pasted record
 * id), a date range, and a sort-order toggle — all combine as one query,
 * confirmed against the real backend (`AND`, never a silent `OR` that would
 * widen the result set the admin thinks they're looking at).
 *
 * Second follow-up, same day: "Details" used to append the before/after
 * diff as a block *after the entire table* — clicking it on any row but the
 * last meant scrolling well past the rest of the list to see it, and the
 * diff moved every time a different row was expanded. Now a modal, so it
 * opens in the same place regardless of which row was clicked and never
 * disturbs the table's scroll position.
 */
import { useCallback, useContext, useEffect, useRef, useState, type JSX } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { configApi, type TenantActivityEntry } from '../../api/tenantManagement'
import { sessionHasRole } from '../../auth/permissions'
import { SessionContext } from '../../auth/SessionContext'
import {
  Badge,
  Banner,
  Button,
  Chip,
  DateRangeFilter,
  ListFooter,
  Modal,
  Mono,
  Table,
  type BadgeVariant,
  SearchField,
  Select,
  EmptyState,
  LinesSkeleton,
} from '../../design/components'
import { formatDateTime, plural } from '../../lib/format'
import { useDateRangeFilter } from '../../hooks/useDateRangeFilter'
import { useQuota } from '../../hooks/useQuota'
import { FilterBar } from '../../shell/FilterBar'
import { ListPage } from '../../shell/ListPage'
import { PageHeader } from '../../shell/PageHeader'

// Every entity_type actually written by shared.audit.log_audit(...) across
// the backend, grouped into the categories a tenant admin actually thinks
// in — "show me every money-related thing" is a real, common audit
// question; "show me every audit_log row" is not.
const CATEGORIES: { label: string; entityTypes: string[] }[] = [
  {
    label: 'Money',
    entityTypes: ['billing', 'payment_claim', 'payment_record', 'refund_request', 'misc_charge', 'carryover_ledger', 'charge_type'],
  },
  {
    label: 'Goods & shipments',
    entityTypes: ['container', 'container_document', 'packing_list', 'manifest', 'damage_claim', 'missing_item', 'seized_item', 'pickup_record', 'release_note', 'cbm_dispute'],
  },
  {
    label: 'Customers',
    entityTypes: ['customer', 'customer_invite'],
  },
  {
    // impersonation_session deliberately excluded — reported directly by
    // the user as irrelevant to filter by here: it's a platform-admin
    // action performed *on* this tenant, not something staff do, and isn't
    // a business record like the rest of this category. It's still written
    // to this tenant's audit_log (and still reachable with no category/type
    // filter selected) — just not offered as a Record-type option.
    label: 'Staff & access',
    entityTypes: ['tenant_user'],
  },
  {
    label: 'Settings',
    entityTypes: ['tenant', 'tenant_config', 'warehouse', 'notification_template'],
  },
  {
    label: 'System',
    entityTypes: ['notification_log', 'sla_breach'],
  },
]
const ALL_ENTITY_TYPES = CATEGORIES.flatMap((c) => c.entityTypes)

const ACTIONS: TenantActivityEntry['action'][] = ['CREATE', 'UPDATE', 'STATUS_CHANGE', 'DELETE']

function humanEntity(entityType: string): string {
  return entityType.replace(/_/g, ' ')
}

function actionVariant(action: TenantActivityEntry['action']): BadgeVariant {
  if (action === 'DELETE') return 'error'
  if (action === 'STATUS_CHANGE') return 'warning'
  if (action === 'CREATE') return 'success'
  return 'info'
}

function formatDiffVal(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—'
  if (typeof value === 'boolean') return value ? 'Yes' : 'No'
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

function extractDiffRows(
  before: Record<string, unknown> | null,
  after: Record<string, unknown> | null,
): Array<{ field: string; before: string; after: string }> {
  const b = before ?? {}
  const a = after ?? {}
  const keys = Array.from(new Set([...Object.keys(b), ...Object.keys(a)]))
  const rows: Array<{ field: string; before: string; after: string }> = []
  for (const key of keys) {
    const bv = formatDiffVal(b[key])
    const av = formatDiffVal(a[key])
    if (before && after && bv === av) continue
    rows.push({ field: key.replace(/_/g, ' '), before: bv, after: av })
  }
  return rows
}

export function ActivityLog(): JSX.Element {
  const [searchParams, setSearchParams] = useSearchParams()
  const session = useContext(SessionContext)?.session ?? null
  const isAdmin = !session || sessionHasRole(session, 'tenant_admin')
  const visibleCategories = isAdmin ? CATEGORIES : CATEGORIES.filter((c) => c.label === 'Money')
  const visibleEntityTypes = isAdmin ? ALL_ENTITY_TYPES : (visibleCategories[0]?.entityTypes ?? [])
  const actorIdFilter = searchParams.get('actor_id') ?? ''
  const actorNameFilter = searchParams.get('actor_name') ?? ''
  const [entries, setEntries] = useState<TenantActivityEntry[]>([])
  const [category, setCategory] = useState('')
  const [entityFilter, setEntityFilter] = useState('')
  const [actionFilter, setActionFilter] = useState('')
  const [searchInput, setSearchInput] = useState('')
  const [search, setSearch] = useState('')
  // Presets and an exact from/to range (an audit trail needs "everything on the day of that disputed charge").
  const when = useDateRangeFilter()
  const [sortDirection, setSortDirection] = useState<'asc' | 'desc'>('desc')
  const [cursor, setCursor] = useState<string | null>(null)
  const [hasMore, setHasMore] = useState(false)
  const [totalCount, setTotalCount] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [expandedId, setExpandedId] = useState<string | null>(null)
  // How far back the plan shows (30 days Starter, a year Business; null = all). The records are kept.
  const { quota } = useQuota()
  const auditLogDays = quota?.audit_log_days ?? null

  // Debounce the search box — searching on every keystroke would fire a
  // request per character for what is effectively a live audit query.
  useEffect(() => {
    const t = setTimeout(() => setSearch(searchInput.trim()), 350)
    return () => clearTimeout(t)
  }, [searchInput])

  // Selecting a category narrows Record-type's options; switching category
  // clears a Record-type selection that no longer belongs to it.
  const activeCategory = visibleCategories.find((c) => c.label === category)
  const entityOptions = activeCategory ? activeCategory.entityTypes : visibleEntityTypes
  // Derived, not corrected by an effect: a Record-type selection that no longer
  // belongs to the chosen category is simply not in effect. The old effect
  // cleared it one render late, so the first render after switching category
  // still queried with the stale entity type.
  const effectiveEntityFilter = entityFilter && entityOptions.includes(entityFilter) ? entityFilter : ''

  const { createdAfter, createdBefore } = when

  const load = useCallback(
    async (nextCursor?: string) => {
      setLoading(true)
      setError(null)
      try {
        // Resolved here from `category` rather than closing over the
        // `activeCategory` object: every dependency below is then a primitive,
        // which is what lets the compiler preserve this memoization.
        const cat = CATEGORIES.find((c) => c.label === category)
        const entityTypes = effectiveEntityFilter ? [effectiveEntityFilter] : cat ? cat.entityTypes : undefined
        const result = await configApi.activity({
          actorId: actorIdFilter || undefined,
          entityTypes,
          action: actionFilter || undefined,
          q: search || undefined,
          createdAfter,
          createdBefore,
          sort: sortDirection,
          limit: 50,
          cursor: nextCursor,
        })
        setEntries((prev) => (nextCursor ? [...prev, ...result.data] : result.data))
        setCursor(result.meta.pagination.next_cursor)
        setHasMore(result.meta.pagination.has_more)
        setTotalCount(result.meta.pagination.total_count)
      } catch (err) {
        setError(err instanceof ApiError ? err.message : 'Could not load the activity log.')
      } finally {
        setLoading(false)
      }
    },
    [actorIdFilter, effectiveEntityFilter, category, actionFilter, search, createdAfter, createdBefore, sortDirection],
  )

  const loadRef = useRef(load)
  // Assigned after commit, not during render — see useIdleTimeout.
  useEffect(() => {
    loadRef.current = load
  })
  useEffect(() => {
    void loadRef.current()
  }, [actorIdFilter, effectiveEntityFilter, category, actionFilter, search, createdAfter, createdBefore, sortDirection])

  const expandedEntry = entries.find((e) => e.id === expandedId) ?? null

  function clearFilters(): void {
    setCategory('')
    setEntityFilter('')
    setActionFilter('')
    setSearchInput('')
    setSearch('')
    when.clear()
    if (actorIdFilter || actorNameFilter) {
      setSearchParams({})
    }
  }

  return (
    <>
      <ListPage
        header={
          <PageHeader
            title="Activity log"
            meta={
              'Every recorded change in your account — who did what, and when. Confirmed/rejected payments, refunds, and claims all show exactly what changed, not just that something did.'
            }
          />
        }
        notices={
          <>
            {actorIdFilter && (
              <Banner
                variant="info"
                title={`Filtered to ${actorNameFilter || actorIdFilter}`}
                action={
                  <Button variant="ghost" size="sm" onClick={() => setSearchParams({})}>
                    Show all staff
                  </Button>
                }
              >
                Showing recorded actions by this team member only.
              </Banner>
            )}
            {auditLogDays != null && (
              <Banner variant="info" title={`Your plan shows the last ${plural(auditLogDays, 'day')} of activity`}>
                Older records are kept, not deleted. A bigger plan shows more of them.
              </Banner>
            )}
            {error && (
              <Banner variant="error" title="Couldn't load">
                {error}
              </Banner>
            )}
          </>
        }
        filters={
          <FilterBar
            label="Filter the activity log"
            activeCount={
              [actorIdFilter, category, actionFilter, effectiveEntityFilter, when.isActive].filter(Boolean).length
            }
            onClear={clearFilters}
            status={
              <>
                <Chip active={category === ''} onClick={() => setCategory('')}>
                  {isAdmin ? 'All' : 'All financial'}
                </Chip>
                {visibleCategories.map((c) => (
                  <Chip
                    key={c.label}
                    active={category === c.label}
                    onClick={() => setCategory(category === c.label ? '' : c.label)}
                  >
                    {c.label}
                  </Chip>
                ))}
              </>
            }
            search={
              <>
                <SearchField
                  label="Search the activity log"
                  placeholder="Person's name, or paste a record id…"
                  value={searchInput}
                  onChange={setSearchInput}
                />
              </>
            }
            dateRange={
              <>
                <DateRangeFilter label="When" range={when} />
              </>
            }
            more={
              <>
                <Select
                  label="Record type"
                  id="activity_entity_type"
                  value={effectiveEntityFilter}
                  onChange={(e) => setEntityFilter(e.target.value)}
                >
                  <option value="">
                    {activeCategory ? `All in ${activeCategory.label}` : 'All types'}
                  </option>
                  {entityOptions.map((t) => (
                    <option key={t} value={t} style={{ textTransform: 'capitalize' }}>
                      {humanEntity(t)}
                    </option>
                  ))}
                </Select>
                <Select
                  label="Action"
                  id="activity_action"
                  value={actionFilter}
                  onChange={(e) => setActionFilter(e.target.value)}
                >
                  <option value="">All actions</option>
                  {ACTIONS.map((a) => (
                    <option key={a} value={a} style={{ textTransform: 'capitalize' }}>
                      {a.replace(/_/g, ' ').toLowerCase()}
                    </option>
                  ))}
                </Select>
                <Select
                  label="Sort"
                  id="activity_sort"
                  value={sortDirection}
                  onChange={(e) => setSortDirection(e.target.value as 'asc' | 'desc')}
                >
                  <option value="desc">Newest first</option>
                  <option value="asc">Oldest first</option>
                </Select>
              </>
            }
          />
        }
        footer={
          <ListFooter
            shown={entries.length}
            total={totalCount}
            hasMore={hasMore}
            loading={loading}
            onLoadMore={() => void load(cursor ?? undefined)}
            noun="log entries"
            nounOne="log entry"
          />
        }
      >
        <Table
          columns={[
            { title: 'Timestamp', type: 'date' },
            { title: 'Record' },
            { title: 'Record ID', type: 'reference' },
            { title: 'Action' },
            { title: 'By' },
            { title: '', type: 'action', width: '90px' },
          ]}
          rows={entries.map((e) => ({
            cells: [
              <Mono key="ts">{formatDateTime(e.created_at, { year: false })}</Mono>,
              <span
                key="entity"
                style={{ fontSize: 'var(--text-sm)', textTransform: 'capitalize' }}
              >
                {humanEntity(e.entity_type)}
              </span>,
              <Mono key="ref" color="var(--color-ink-3)">
                {e.entity_id ? e.entity_id.slice(0, 8) : '—'}
              </Mono>,
              <Badge key="action" variant={actionVariant(e.action)}>
                {e.action.replace(/_/g, ' ')}
              </Badge>,
              <span key="actor" style={{ fontSize: 'var(--text-sm)', color: 'var(--color-ink-3)' }}>
                {e.actor_name ?? (e.actor_id ? e.actor_id.slice(0, 8) : 'System')}
              </span>,
              e.before_state || e.after_state ? (
                <Button key="details" variant="ghost" size="sm" onClick={() => setExpandedId(e.id)}>
                  Details
                </Button>
              ) : (
                <span key="details" />
              ),
            ],
          }))}
          emptyState={
            loading ? (
              <LinesSkeleton label="Loading activity" />
            ) : (
              <EmptyState compact title="No activity matches these filters" />
            )
          }
        />
      </ListPage>
      <Modal
        open={!!expandedEntry}
        onClose={() => setExpandedId(null)}
        title={
          expandedEntry
            ? `${humanEntity(expandedEntry.entity_type)} — ${expandedEntry.action.replace(/_/g, ' ')}`
            : undefined
        }
        size="lg"
      >
        {expandedEntry && (() => {
          const diffRows = extractDiffRows(expandedEntry.before_state, expandedEntry.after_state)
          return (
            <>
              <div
                style={{
                  fontSize: 'var(--text-xs)',
                  color: 'var(--color-ink-3)',
                  marginBottom: 'var(--space-4)',
                  display: 'flex',
                  flexWrap: 'wrap',
                  gap: 'var(--space-2)',
                  alignItems: 'center',
                }}
              >
                <span>{formatDateTime(expandedEntry.created_at)}</span>
                <span>· by {expandedEntry.actor_name ?? (expandedEntry.actor_id ? 'A former user' : 'System')}</span>
                {expandedEntry.entity_id && (
                  <span>· ID <Mono color="var(--color-ink-2)">{expandedEntry.entity_id}</Mono></span>
                )}
              </div>

              {diffRows.length > 0 && (
                <div style={{ marginBottom: 'var(--space-4)' }}>
                  <div
                    style={{
                      fontSize: 'var(--text-xs)',
                      fontWeight: 700,
                      color: 'var(--color-ink-4)',
                      textTransform: 'uppercase',
                      letterSpacing: 'var(--tracking-label)',
                      marginBottom: 'var(--space-2)',
                    }}
                  >
                    Changed fields
                  </div>
                  <Table
                    columns={[
                      { title: 'Field' },
                      { title: 'Before' },
                      { title: 'After' },
                    ]}
                    rows={diffRows.map((row) => ({
                      cells: [
                        <span key="f" style={{ fontWeight: 600, textTransform: 'capitalize' }}>{row.field}</span>,
                        <Mono key="b" color="var(--color-ink-3)">{row.before}</Mono>,
                        <Mono key="a" color="var(--color-ink)">{row.after}</Mono>,
                      ],
                    }))}
                  />
                </div>
              )}

              <details>
                <summary
                  style={{
                    cursor: 'pointer',
                    fontSize: 'var(--text-xs)',
                    fontWeight: 600,
                    color: 'var(--color-ink-3)',
                    marginBottom: 'var(--space-3)',
                  }}
                >
                  Raw JSON payload
                </summary>
                <div
                  style={{
                    display: 'grid',
                    gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
                    gap: 'var(--space-4)',
                  }}
                >
                  <div>
                    <div
                      style={{
                        fontSize: 'var(--text-xs)',
                        fontWeight: 700,
                        color: 'var(--color-ink-4)',
                        textTransform: 'uppercase',
                        letterSpacing: 'var(--tracking-label)',
                        marginBottom: 'var(--space-2)',
                      }}
                    >
                      Before
                    </div>
                    <pre
                      style={{
                        margin: 0,
                        fontSize: 'var(--text-xs)',
                        fontFamily: 'var(--font-mono)',
                        whiteSpace: 'pre-wrap',
                        overflowX: 'auto',
                        background: 'var(--color-page)',
                        padding: 'var(--space-3)',
                        borderRadius: 'var(--radius-md)',
                      }}
                    >
                      {JSON.stringify(expandedEntry.before_state ?? {}, null, 2)}
                    </pre>
                  </div>
                  <div>
                    <div
                      style={{
                        fontSize: 'var(--text-xs)',
                        fontWeight: 700,
                        color: 'var(--color-ink-4)',
                        textTransform: 'uppercase',
                        letterSpacing: 'var(--tracking-label)',
                        marginBottom: 'var(--space-2)',
                      }}
                    >
                      After
                    </div>
                    <pre
                      style={{
                        margin: 0,
                        fontSize: 'var(--text-xs)',
                        fontFamily: 'var(--font-mono)',
                        whiteSpace: 'pre-wrap',
                        overflowX: 'auto',
                        background: 'var(--color-page)',
                        padding: 'var(--space-3)',
                        borderRadius: 'var(--radius-md)',
                      }}
                    >
                      {JSON.stringify(expandedEntry.after_state ?? {}, null, 2)}
                    </pre>
                  </div>
                </div>
              </details>
            </>
          )
        })()}
      </Modal>
    </>
  )
}
