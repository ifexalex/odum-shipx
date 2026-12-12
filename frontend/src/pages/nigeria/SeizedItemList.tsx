import { useMemo, useState, type JSX } from 'react'
import { ApiError } from '../../api/client'
import { seizedItemsApi, type SeizedItem, type SeizedItemStatus, type UpdateSeizedItemInput } from '../../api/claims'
import { canCompensateSeizedItem, canUpdateItem, canUpdateSeizedItem, seizedItemStatusesFor } from '../../api/claimsRules'
import { useSeizedItemList } from '../../hooks/useItems'
import { useSession } from '../../auth/useSession'
import type { UserRole } from '../../auth/types'
import { Banner, Button, Chip, Field, Kvp, ListFooter, Modal, Mono, SearchField, StatusBadge, Table, Select, EmptyState, ErrorState } from '../../design/components'
import styles from './ItemList.module.css'
import { formatDate } from '../../lib/format'
import { statusLabel } from '../../design/status'
import { toast } from '../../design/toast'
import { FilterBar } from '../../shell/FilterBar'
import { ListPage } from '../../shell/ListPage'
import { PageHeader } from '../../shell/PageHeader'
import { RecordSeizedItemModal } from './RecordSeizedItemModal'

const STATUS_FILTERS: SeizedItemStatus[] = [
  'seized', 'recovery_in_progress', 'recovered', 'permanently_lost',
]

// ---------------------------------------------------------------------------
// UpdateStatusModal
// ---------------------------------------------------------------------------

interface UpdateModalProps {
  item: SeizedItem
  role: UserRole
  onCancel: () => void
  onSuccess: (updated: SeizedItem) => void
}

function UpdateModal({ item, role, onCancel, onSuccess }: UpdateModalProps): JSX.Element {
  const statuses = seizedItemStatusesFor(role)
  const [status, setStatus] = useState<SeizedItemStatus>(statuses.includes(item.status) ? item.status : statuses[0]!)
  const [notes, setNotes] = useState('')
  const [compensation, setCompensation] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // Compensation is owed when the goods are permanently lost, and only Finance/Admin may issue it (G3).
  const offersCompensation = status === 'permanently_lost' && canCompensateSeizedItem(role)
  const compensationAmount = compensation.trim() === '' ? null : Number(compensation)
  const compensationInvalid =
    offersCompensation && compensationAmount !== null && !(Number.isFinite(compensationAmount) && compensationAmount > 0)

  async function handleSubmit(): Promise<void> {
    setSubmitting(true)
    setError(null)
    try {
      const body: UpdateSeizedItemInput = { recovery_status: status }
      if (notes.trim()) body.notes = notes
      if (offersCompensation && compensationAmount !== null) body.refund_amount_ngn = compensation.trim()
      const updated = await seizedItemsApi.update(item.id, body)
      toast.success('Seized item updated')
      onSuccess(updated)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not update seized item.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open
      onClose={onCancel}
      title="Update seized item"
      size="sm"
      footer={
        <>
          <Button variant="ghost" onClick={onCancel} disabled={submitting}>Cancel</Button>
          <Button variant="primary" loading={submitting} disabled={compensationInvalid} onClick={() => void handleSubmit()}>Save update</Button>
        </>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && <Banner variant="error" title="Action failed">{error}</Banner>}
        <div className={styles.itemContext}>
          {item.customer_name && <Kvp label="Customer" value={item.customer_name} />}
          {item.container_number && <Kvp label="Container" value={<Mono>{item.container_number}</Mono>} />}
          <Kvp label="Carton tags" value={<Mono>{item.carton_tags.join(', ') || '—'}</Mono>} />
          <Kvp label="Reason" value={item.reason || '—'} divider={false} />
        </div>
        <div className={styles.selectField}>
          <Select label="Recovery status" value={status} onChange={(e) => setStatus(e.target.value as SeizedItemStatus)}>
            {statuses.map((s) => <option key={s} value={s}>{statusLabel('seizedItem', s)}</option>)}
          </Select>
        </div>
        {!canCompensateSeizedItem(role) && (
          <p className={styles.panelNote}>
            Record customs recovery status. Financial compensation for permanently lost items is issued by Finance or an admin.
          </p>
        )}
        {offersCompensation && (
          <Field label="Compensation (₦)" name="refund_amount_ngn" type="number" optional placeholder="e.g. 25000"
            value={compensation} onChange={(e) => setCompensation(e.target.value)}
            error={compensationInvalid ? 'Enter an amount greater than 0.' : undefined}
            helper="Opens a refund request for the customer, pending review. Leave blank to record the loss without compensation." />
        )}
        <Field label="Notes" name="notes" multiline placeholder="Recovery notes, agency contact, reference…"
          value={notes} onChange={(e) => setNotes(e.target.value)} />
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export function SeizedItemList(): JSX.Element {
  const { session } = useSession()
  const role = session?.role ?? 'nigeria_office_staff'

  const [statusFilter, setStatusFilter] = useState<SeizedItemStatus | null>(null)
  const [search, setSearch] = useState('')
  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState<SeizedItem | null>(null)
  const { items, isLoading: loading, error, hasMore, loadMore, isFetchingMore, refetch, totalCount } = useSeizedItemList(
    statusFilter ? { status: statusFilter } : {},
  )

  const filteredItems = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return items
    return items.filter((item) =>
      [item.customer_name, item.container_number, item.reason, ...item.carton_tags]
        .filter(Boolean)
        .some((v) => v!.toLowerCase().includes(q)),
    )
  }, [items, search])

  function handleUpdated(): void {
    setEditing(null)
    refetch()
  }

  const r = role as Parameters<typeof canUpdateItem>[0]

  return (
    <>
      <ListPage
        header={
          <PageHeader
            title="Seized items"
            meta={'Cargo detained by customs or security authorities.'}
            primary={
              canUpdateItem(r) && (
                <Button variant="primary" icon="plus" onClick={() => setCreating(true)}>
                  Record seized item
                </Button>
              )
            }
          />
        }
        notices={
          <>
            {error && (
              <ErrorState
                compact
                title="Couldn't load seized items"
                error={error}
                onRetry={() => void refetch()}
              />
            )}
          </>
        }
        filters={
          <FilterBar
            label="Filter seized items"
            status={
              <>
                <Chip active={statusFilter === null} onClick={() => setStatusFilter(null)}>
                  All
                </Chip>
                {STATUS_FILTERS.map((s) => (
                  <Chip key={s} active={statusFilter === s} onClick={() => setStatusFilter(s)}>
                    {statusLabel('seizedItem', s)}
                  </Chip>
                ))}
              </>
            }
            search={
              <SearchField
                label="Search seized items"
                placeholder="Customer, container, tag, reason…"
                value={search}
                onChange={setSearch}
              />
            }
          />
        }
        footer={
          <ListFooter
            shown={filteredItems.length}
            total={search.trim() ? filteredItems.length : totalCount}
            hasMore={!search.trim() && hasMore}
            loading={isFetchingMore}
            onLoadMore={loadMore}
            noun="seized items"
            nounOne="seized item"
          />
        }
      >
        <Table
          columns={[
            { title: 'Customer' },
            { title: 'Container', type: 'reference' },
            { title: 'Reason / notes' },
            { title: 'Carton tags', type: 'reference' },
            { title: 'Status', type: 'status' },
            { title: 'Reported', type: 'date' },
            { title: '', type: 'action', width: '80px' },
          ]}
          rows={filteredItems.map((item) => ({
            cells: [
              <span key="customer">{item.customer_name ?? '—'}</span>,
              <Mono key="container">{item.container_number ?? '—'}</Mono>,
              <span key="reason">{item.reason || '—'}</span>,
              <Mono key="tags">{item.carton_tags.join(', ') || '—'}</Mono>,
              <StatusBadge key="status" kind="seizedItem" status={item.status} />,
              <span key="date">{formatDate(item.created_at)}</span>,
              canUpdateSeizedItem(r, item.status) ? (
                <Button key="edit" variant="ghost" size="sm" onClick={() => setEditing(item)}>
                  Update
                </Button>
              ) : (
                <span key="noop" />
              ),
            ],
          }))}
          loading={loading}
          emptyState={
            !loading && filteredItems.length === 0 ? (
              <EmptyState compact title="No seized items on record" />
            ) : undefined
          }
        />
      </ListPage>
      {creating && (
        <RecordSeizedItemModal
          onCancel={() => setCreating(false)}
          onSuccess={() => {
            setCreating(false)
            refetch()
          }}
        />
      )}
      {editing && (
        <UpdateModal item={editing} role={r} onCancel={() => setEditing(null)} onSuccess={handleUpdated} />
      )}
    </>
  )
}
