/**
 * Customer 360 tabs (Tenant Admin Phase 2, TC-07 & TC-10):
 *   - StatementTab     (running balance ledger + PDF download)
 *   - ReleaseNotesTab  (customer's release notes)
 *   - CustomerRefundsSection (refunds shown alongside claims on Claims & refunds tab)
 *   - MessagesTab      (customer notification log)
 *   - NotesTab         (internal staff/admin notes CRUD)
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type JSX } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { customerKeys, notifLogKeys, refundKeys, releaseNoteKeys } from '../../api/keys'
import { notificationLogApi } from '../../api/notifications'
import { refundsApi } from '../../api/refunds'
import { releaseNotesApi } from '../../api/releaseNotes'
import { customersApi } from '../../api/tenantManagement'
import { useSession } from '../../auth/useSession'
import {
  Action,
  Badge,
  Banner,
  Button,
  Card,
  EmptyState,
  ErrorState,
  Field,
  Mono,
  StatCard,
  StatusBadge,
  Table,
} from '../../design/components'
import { toast } from '../../design/toast'
import { formatDate, formatDateTime, formatNgn } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { SectionHead } from '../../shell/SectionHead'
import styles from './admin.module.css'

export function StatementTab({ customerId }: { customerId: string }): JSX.Element {
  const [downloading, setDownloading] = useState(false)
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: customerKeys.statement(customerId),
    queryFn: () => customersApi.statement(customerId),
    staleTime: STALE_30S,
  })

  async function handleDownloadPdf(): Promise<void> {
    setDownloading(true)
    try {
      await customersApi.statementPdf(customerId)
      toast.success('Statement PDF ready')
    } catch (err) {
      toast.error('Download failed', err instanceof ApiError ? err.message : 'Could not download statement PDF.')
    } finally {
      setDownloading(false)
    }
  }

  if (error) {
    return <ErrorState compact title="Couldn't load statement" error={error} onRetry={() => void refetch()} />
  }

  const summary = data?.summary
  const entries = data?.entries ?? []

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
      {summary && (
        <div className={styles.statsRow}>
          <StatCard label="Total invoiced" value={formatNgn(Number(summary.total_invoiced_ngn))} icon="coin" />
          <StatCard label="Total paid" value={formatNgn(Number(summary.total_paid_ngn))} icon="check" />
          <StatCard label="Credits applied" value={formatNgn(Number(summary.total_credits_ngn))} icon="refresh" />
          <StatCard
            label="Closing balance"
            value={formatNgn(Number(summary.closing_balance_ngn))}
            icon={Number(summary.closing_balance_ngn) > 0 ? 'warn' : 'check'}
            accentColor={Number(summary.closing_balance_ngn) > 0 ? 'var(--color-error)' : undefined}
          />
        </div>
      )}

      <Card padding="none">
        <div className={styles.cardPad}>
          <SectionHead
            title="Account statement"
            sub="Chronological running balance across invoices, payments, credits, and refunds."
            action={
              <Action variant="primary" size="sm" loading={downloading} onClick={() => void handleDownloadPdf()}>
                Download PDF
              </Action>
            }
          />
        </div>
        <Table
          columns={[
            { title: 'Date', type: 'date', width: '120px' },
            { title: 'Reference', type: 'reference', width: '140px' },
            { title: 'Description' },
            { title: 'Debit', type: 'number', width: '130px' },
            { title: 'Credit', type: 'number', width: '130px' },
            { title: 'Running balance', type: 'number', width: '150px' },
          ]}
          rows={entries.map((entry) => ({
            cells: [
              <span key="d" className={styles.smallMuted}>{formatDate(entry.date)}</span>,
              <Mono key="ref">{entry.reference}</Mono>,
              <span key="desc">{entry.description}</span>,
              <span key="deb">{Number(entry.debit_ngn) > 0 ? formatNgn(Number(entry.debit_ngn)) : '—'}</span>,
              <span key="cred">{Number(entry.credit_ngn) > 0 ? formatNgn(Number(entry.credit_ngn)) : '—'}</span>,
              <strong key="bal">{formatNgn(Number(entry.running_balance_ngn))}</strong>,
            ],
          }))}
          loading={isLoading}
          emptyState={
            !isLoading && entries.length === 0 ? (
              <EmptyState compact title="No statement entries yet" />
            ) : undefined
          }
        />
      </Card>
    </div>
  )
}

export function ReleaseNotesTab({ customerId }: { customerId: string }): JSX.Element {
  const navigate = useNavigate()
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: releaseNoteKeys.lookup({ customer_id: customerId }),
    queryFn: () => releaseNotesApi.list({ customer_id: customerId, limit: 100 }),
    staleTime: STALE_30S,
  })

  if (error) {
    return <ErrorState compact title="Couldn't load release notes" error={error} onRetry={() => void refetch()} />
  }
  const rows = data?.data ?? []

  return (
    <Card padding="none">
      <div className={styles.cardPad}>
        <SectionHead title="Release notes" sub={`${rows.length} total`} />
      </div>
      <Table
        columns={[
          { title: 'Reference', type: 'reference' },
          { title: 'Container', type: 'reference' },
          { title: 'Cartons', type: 'number' },
          { title: 'Credit', width: '130px' },
          { title: 'Status', type: 'status' },
          { title: 'Issued', type: 'date' },
        ]}
        rows={rows.map((rn) => ({
          onOpen: () => navigate(`/release-notes/${rn.id}`),
          cells: [
            <Mono key="ref">{rn.reference_number}</Mono>,
            <Mono key="cont">{rn.container_number ?? '—'}</Mono>,
            <Mono key="cnt">{rn.carton_count}</Mono>,
            <span key="cred">
              {rn.is_on_credit ? (
                <Badge variant="warning">On credit{rn.debt_due_date ? ` · ${formatDate(rn.debt_due_date)}` : ''}</Badge>
              ) : (
                <Badge variant="success">Paid</Badge>
              )}
            </span>,
            <StatusBadge key="st" kind="releaseNote" status={rn.status} />,
            <span key="dt" className={styles.smallMuted}>{formatDate(rn.authorized_at)}</span>,
          ],
        }))}
        loading={isLoading}
        emptyState={!isLoading && rows.length === 0 ? <EmptyState compact title="No release notes for this customer" /> : undefined}
      />
    </Card>
  )
}

export function CustomerRefundsSection({ customerId }: { customerId: string }): JSX.Element {
  const navigate = useNavigate()
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: refundKeys.list({ customer_id: customerId }),
    queryFn: () => refundsApi.list({ customer_id: customerId, limit: 50 }),
    staleTime: STALE_30S,
  })

  if (error) {
    return <ErrorState compact title="Couldn't load refunds" error={error} onRetry={() => void refetch()} />
  }
  const rows = data?.data ?? []

  return (
    <Card padding="none" style={{ marginTop: 'var(--space-4)' }}>
      <div className={styles.cardPad}>
        <SectionHead title="Refunds" sub={`${rows.length} total`} />
      </div>
      <Table
        columns={[
          { title: 'Type' },
          { title: 'Requested', type: 'number' },
          { title: 'Status', type: 'status' },
          { title: 'Created', type: 'date' },
        ]}
        rows={rows.map((rf) => ({
          onOpen: () => navigate(`/refunds/${rf.id}`),
          cells: [
            <span key="t">{rf.refund_type.replace(/_/g, ' ')}</span>,
            <strong key="amt">{formatNgn(Number(rf.amount_requested_ngn))}</strong>,
            <StatusBadge key="st" kind="refund" status={rf.status} />,
            <span key="dt" className={styles.smallMuted}>{formatDate(rf.created_at)}</span>,
          ],
        }))}
        loading={isLoading}
        emptyState={!isLoading && rows.length === 0 ? <EmptyState compact title="No refunds for this customer" /> : undefined}
      />
    </Card>
  )
}

export function MessagesTab({ customerId }: { customerId: string }): JSX.Element {
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: notifLogKeys.lookup({ customer_id: customerId }),
    queryFn: () => notificationLogApi.list({ customer_id: customerId, limit: 50 }),
    staleTime: STALE_30S,
  })

  if (error) {
    return <ErrorState compact title="Couldn't load messages" error={error} onRetry={() => void refetch()} />
  }
  const rows = data?.data ?? []

  return (
    <Card padding="none">
      <div className={styles.cardPad}>
        <SectionHead title="Messages sent" sub="SMS, WhatsApp, and email deliveries for this customer." />
      </div>
      <Table
        columns={[
          { title: 'Event' },
          { title: 'Channel', width: '110px' },
          { title: 'Status', width: '120px' },
          { title: 'Sent', type: 'date', width: '160px' },
        ]}
        rows={rows.map((msg) => ({
          cells: [
            <div key="ev">
              <div style={{ fontWeight: 600, fontSize: 'var(--text-sm)' }}>{msg.event_type.replace(/_/g, ' ')}</div>
              {msg.message_body && (
                <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-4)' }}>
                  {msg.message_body.length > 100 ? `${msg.message_body.slice(0, 100)}…` : msg.message_body}
                </div>
              )}
            </div>,
            <Badge key="ch" variant="neutral">{msg.channel.toUpperCase()}</Badge>,
            <Badge
              key="st"
              variant={msg.status === 'delivered' || msg.status === 'sent' ? 'success' : msg.status === 'failed' ? 'error' : 'info'}
            >
              {msg.status}
            </Badge>,
            <span key="dt" className={styles.smallMuted}>{formatDateTime(msg.created_at)}</span>,
          ],
        }))}
        loading={isLoading}
        emptyState={!isLoading && rows.length === 0 ? <EmptyState compact title="No messages sent to this customer yet" /> : undefined}
      />
    </Card>
  )
}

export function NotesTab({ customerId, readOnly }: { customerId: string; readOnly: boolean }): JSX.Element {
  const { session } = useSession()
  const qc = useQueryClient()
  const [body, setBody] = useState('')
  const [saving, setSaving] = useState(false)
  const [deletingId, setDeletingId] = useState<string | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)

  const { data: notes = [], isLoading, error, refetch } = useQuery({
    queryKey: customerKeys.notes(customerId),
    queryFn: () => customersApi.listNotes(customerId),
    staleTime: STALE_30S,
  })

  const isAdmin = session?.role === 'tenant_admin' || (session?.roles ?? []).includes('tenant_admin')

  async function handleAdd(): Promise<void> {
    if (!body.trim()) return
    setSaving(true)
    setSaveError(null)
    try {
      const created = await customersApi.createNote(customerId, body.trim())
      qc.setQueryData(customerKeys.notes(customerId), [created, ...notes])
      setBody('')
      toast.success('Note added')
    } catch (err) {
      setSaveError(err instanceof ApiError ? err.message : 'Could not save note.')
    } finally {
      setSaving(false)
    }
  }

  async function handleDelete(noteId: string): Promise<void> {
    setDeletingId(noteId)
    try {
      await customersApi.deleteNote(customerId, noteId)
      qc.setQueryData(customerKeys.notes(customerId), notes.filter((n) => n.id !== noteId))
      toast.success('Note deleted')
    } catch (err) {
      toast.error('Delete failed', err instanceof ApiError ? err.message : 'Could not delete note.')
    } finally {
      setDeletingId(null)
    }
  }

  if (error) {
    return <ErrorState compact title="Couldn't load notes" error={error} onRetry={() => void refetch()} />
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
      {!readOnly && (
        <Card padding="default">
          <SectionHead title="Add internal note" sub="Visible to tenant staff only — never shown to the customer." />
          {saveError && (
            <div style={{ marginTop: 'var(--space-3)' }}>
              <Banner variant="error">{saveError}</Banner>
            </div>
          )}
          <div style={{ marginTop: 'var(--space-3)' }}>
            <Field
              label="Note"
              name="customer_note"
              multiline
              rows={3}
              placeholder="Record payment promises, phone call notes, or special handling instructions…"
              value={body}
              onChange={(e) => setBody(e.target.value)}
            />
          </div>
          <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 'var(--space-3)' }}>
            <Action
              variant="primary"
              size="sm"
              loading={saving}
              disabled={!body.trim()}
              onClick={() => void handleAdd()}
            >
              Save note
            </Action>
          </div>
        </Card>
      )}

      <Card padding="default">
        <SectionHead title="Internal notes" sub={`${notes.length} recorded`} />
        {isLoading ? (
          <p className={styles.smallMuted}>Loading notes…</p>
        ) : notes.length === 0 ? (
          <EmptyState compact title="No internal notes yet" />
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)', marginTop: 'var(--space-3)' }}>
            {notes.map((n) => {
              const canDelete = !readOnly && (isAdmin || n.author_id === session?.userId)
              return (
                <div
                  key={n.id}
                  style={{
                    padding: 'var(--space-3)',
                    border: '1px solid var(--color-line-soft)',
                    borderRadius: 'var(--radius-md)',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 'var(--space-2)' }}>
                    <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)', fontWeight: 600 }}>
                      {n.author_name ?? 'Staff'} · {formatDateTime(n.created_at)}
                    </span>
                    {canDelete && (
                      <Button
                        variant="ghost"
                        size="sm"
                        loading={deletingId === n.id}
                        onClick={() => void handleDelete(n.id)}
                      >
                        Delete
                      </Button>
                    )}
                  </div>
                  <p style={{ margin: 'var(--space-2) 0 0', fontSize: 'var(--text-sm)', whiteSpace: 'pre-wrap' }}>
                    {n.body}
                  </p>
                </div>
              )
            })}
          </div>
        )}
      </Card>
    </div>
  )
}
