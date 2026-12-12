/**
 * Credit Release Requests queue (/finance/credit-requests, Phase 3).
 *
 * Dedicated Finance & Admin screen for reviewing requests submitted by ops or accounting
 * to release goods with an unpaid balance, displaying credit exposure vs. customer limit
 * and enforcing SoD (non-admin self-approval block + tenant_admin-only over-limit override).
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useContext, useState, type JSX } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { billingKeys, releaseNoteKeys, tenantApprovalKeys } from '../../api/keys'
import { releaseNotesApi, type CreditReleaseRequest } from '../../api/releaseNotes'
import { sessionHasRole } from '../../auth/permissions'
import { SessionContext } from '../../auth/SessionContext'
import {
  Action,
  Badge,
  Banner,
  Button,
  Chip,
  EmptyState,
  ErrorState,
  Field,
  Modal,
  Mono,
  Table,
} from '../../design/components'
import { toast } from '../../design/toast'
import { formatDate, formatNgn } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { FilterBar } from '../../shell/FilterBar'
import { ListPage } from '../../shell/ListPage'
import { PageHeader } from '../../shell/PageHeader'
import styles from './finance.module.css'

type StatusFilter = 'pending' | 'approved' | 'rejected'

export function CreditRequestsPage(): JSX.Element {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const session = useContext(SessionContext)?.session ?? null
  const isAdmin = !session || sessionHasRole(session, 'tenant_admin')
  const isFinanceApprover = !session || sessionHasRole(session, 'finance_manager', 'tenant_admin')

  const [statusFilter, setStatusFilter] = useState<StatusFilter>('pending')
  const [decisionTarget, setDecisionTarget] = useState<{ item: CreditReleaseRequest; mode: 'approve' | 'reject' } | null>(
    null,
  )
  const [notes, setNotes] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [modalError, setModalError] = useState<string | null>(null)

  const query = useQuery({
    queryKey: [...releaseNoteKeys.all, 'credit-requests', statusFilter],
    queryFn: () => releaseNotesApi.listCreditRequests({ status: statusFilter }),
    staleTime: STALE_30S,
  })

  async function handleDecide(): Promise<void> {
    if (!decisionTarget || submitting) return
    const { item, mode } = decisionTarget
    if (mode === 'reject' && !notes.trim()) return
    setSubmitting(true)
    setModalError(null)
    try {
      if (mode === 'approve') {
        const res = await releaseNotesApi.approveCreditRequest(item.id, notes.trim() || undefined)
        toast.success('Credit release approved', res.release_note.reference_number)
      } else {
        await releaseNotesApi.rejectCreditRequest(item.id, notes.trim())
        toast.success('Credit release rejected')
      }
      setDecisionTarget(null)
      setNotes('')
      void qc.invalidateQueries({ queryKey: releaseNoteKeys.all })
      void qc.invalidateQueries({ queryKey: billingKeys.all })
      void qc.invalidateQueries({ queryKey: tenantApprovalKeys.all })
    } catch (err) {
      setModalError(err instanceof ApiError ? err.message : 'Action failed.')
    } finally {
      setSubmitting(false)
    }
  }

  const items = query.data ?? []

  return (
    <ListPage
      header={
        <PageHeader
          title="Credit release requests"
          meta="Review requests to release cargo with an unpaid balance against customer credit limits."
        />
      }
      notices={
        query.error ? (
          <ErrorState compact title="Couldn't load credit requests" error={query.error} onRetry={() => void query.refetch()} />
        ) : undefined
      }
      filters={
        <FilterBar
          label="Filter credit requests"
          status={
            <>
              {(['pending', 'approved', 'rejected'] as const).map((s) => (
                <Chip key={s} active={statusFilter === s} onClick={() => setStatusFilter(s)}>
                  {s.charAt(0).toUpperCase() + s.slice(1)}
                </Chip>
              ))}
            </>
          }
        />
      }
    >
      <Table
        columns={[
          { title: 'Customer' },
          { title: 'Invoice', type: 'reference' },
          { title: 'Outstanding (₦)', type: 'money' },
          { title: 'Credit limit' },
          { title: 'Reason' },
          { title: 'Requested', type: 'date' },
          { title: 'Actions' },
        ]}
        loading={query.isLoading}
        rows={items.map((r) => {
          const selfBlocked = !isAdmin && Boolean(session?.userId && r.requested_by === session.userId)
          const adminOnly = !isAdmin && Boolean(r.exceeds_credit_limit)
          return {
            cells: [
              <span key="cust">{r.customer_name ?? '—'}</span>,
              <Action key="inv" onClick={() => navigate(`/billing/${r.billing_id}`)}>
                <Mono>{r.invoice_number ?? r.billing_id.slice(0, 8)}</Mono>
              </Action>,
              <Mono key="bal">{formatNgn(r.amount_ngn)}</Mono>,
              <div key="limit" className={styles.actionRow}>
                {r.exceeds_credit_limit ? (
                  <Badge variant="error">Exceeds limit (admin only)</Badge>
                ) : (
                  <Badge variant="success">Within limit</Badge>
                )}
              </div>,
              <span key="reason">{r.reason}</span>,
              <span key="date">{formatDate(r.created_at)}</span>,
              <div key="actions" className={styles.actionRow}>
                {r.status === 'pending' && isFinanceApprover ? (
                  <>
                    <Button
                      size="sm"
                      variant="primary"
                      disabled={selfBlocked || adminOnly}
                      title={
                        adminOnly
                          ? 'Exceeds customer credit limit — requires Tenant Admin override.'
                          : selfBlocked
                            ? 'Maker-checker: another finance manager or tenant admin must approve.'
                            : undefined
                      }
                      onClick={() => {
                        setModalError(null)
                        setNotes('')
                        setDecisionTarget({ item: r, mode: 'approve' })
                      }}
                    >
                      Approve
                    </Button>
                    <Button
                      size="sm"
                      variant="danger-ghost"
                      onClick={() => {
                        setModalError(null)
                        setNotes('')
                        setDecisionTarget({ item: r, mode: 'reject' })
                      }}
                    >
                      Reject
                    </Button>
                  </>
                ) : (
                  <span className={styles.mutedNote}>
                    {r.status === 'pending'
                      ? 'Pending finance manager'
                      : r.decision_notes ?? r.status}
                  </span>
                )}
              </div>,
            ],
          }
        })}
        emptyState={
          !query.isLoading && items.length === 0 ? (
            <EmptyState compact title={`No ${statusFilter} credit release requests`} />
          ) : undefined
        }
      />

      {decisionTarget && (
        <Modal
          open
          onClose={() => setDecisionTarget(null)}
          title={decisionTarget.mode === 'approve' ? 'Approve credit release' : 'Reject credit release'}
          footer={
            <>
              <Button variant="ghost" onClick={() => setDecisionTarget(null)} disabled={submitting}>
                Cancel
              </Button>
              <Button
                variant={decisionTarget.mode === 'approve' ? 'primary' : 'danger'}
                disabled={(decisionTarget.mode === 'reject' && !notes.trim()) || submitting}
                onClick={() => void handleDecide()}
              >
                {submitting
                  ? 'Saving…'
                  : decisionTarget.mode === 'approve'
                    ? 'Approve & issue release note'
                    : 'Reject request'}
              </Button>
            </>
          }
        >
          <div className={styles.modalStack}>
            {modalError && <Banner variant="error">{modalError}</Banner>}
            <Field
              label={decisionTarget.mode === 'reject' ? 'Rejection reason' : 'Approval notes (optional)'}
              required={decisionTarget.mode === 'reject'}
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder={
                decisionTarget.mode === 'reject'
                  ? 'Explain why credit release is declined…'
                  : 'Optional note recorded on the release note…'
              }
            />
          </div>
        </Modal>
      )}
    </ListPage>
  )
}
