/**
 * Finance Reconciliation Workspace (/finance/reconciliation, Phase 3).
 *
 * Three tabs:
 *   1. Pending transfer claims (cross-invoice GET /v1/payments/claims) — Confirm / Reject / View receipt
 *   2. Unapplied DVA receipts (GET /v1/payments/unapplied-receipts) — Allocate to invoice / Refund / Dismiss (FM/TA)
 *   3. Payment reversals (GET /v1/payments/reversal-requests) — Maker-checker Approve / Reject (FM/TA, SoD-checked)
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useContext, useState, type JSX } from 'react'
import { useNavigate } from 'react-router-dom'
import { billingApi, paymentClaimApi } from '../../api/billing'
import { ApiError } from '../../api/client'
import { billingKeys, reconciliationKeys } from '../../api/keys'
import {
  reconciliationApi,
  type CrossInvoicePaymentClaim,
  type PaymentReversalRequest,
  type PaymentReversalStatus,
  type UnappliedDvaReceipt,
  type UnappliedReceiptStatus,
} from '../../api/reconciliation'
import { sessionHasRole } from '../../auth/permissions'
import { SessionContext } from '../../auth/SessionContext'
import {
  Action,
  Banner,
  Button,
  Chip,
  EmptyState,
  ErrorState,
  ExportButton,
  Field,
  Kvp,
  LinesSkeleton,
  Modal,
  Mono,
  Select,
  StatusBadge,
  Table,
} from '../../design/components'
import { toast } from '../../design/toast'
import { formatDate, formatDateTime, formatNgn } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { FilterBar } from '../../shell/FilterBar'
import { ListPage } from '../../shell/ListPage'
import { PageHeader } from '../../shell/PageHeader'
import { Tabs } from '../../shell/Tabs'
import styles from './finance.module.css'

type ReconTab = 'claims' | 'unapplied' | 'reversals'

function AllocateReceiptModal({
  receipt,
  onClose,
  onDone,
}: {
  receipt: UnappliedDvaReceipt
  onClose: () => void
  onDone: () => void
}): JSX.Element {
  const [billingId, setBillingId] = useState('')
  const [notes, setNotes] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const customerInvoices = useQuery({
    queryKey: billingKeys.forCustomer(receipt.customer_id),
    queryFn: () => billingApi.listForCustomer(receipt.customer_id),
    staleTime: STALE_30S,
  })

  const payableInvoices = (customerInvoices.data ?? []).filter(
    (b) => b.payment_status !== 'cancelled' && b.payment_status !== 'waived',
  )

  async function handleSubmit(): Promise<void> {
    if (!billingId || submitting) return
    setSubmitting(true)
    setError(null)
    try {
      const res = await reconciliationApi.allocateUnappliedReceipt(receipt.id, {
        billing_id: billingId,
        notes: notes.trim() || undefined,
      })
      toast.success('Receipt allocated', `Payment recorded (${res.payment.new_payment_status.replace(/_/g, ' ')})`)
      onDone()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Allocation failed.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title="Allocate unapplied DVA receipt"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={submitting}>
            Cancel
          </Button>
          <Button variant="primary" onClick={() => void handleSubmit()} disabled={!billingId || submitting}>
            {submitting ? 'Allocating…' : 'Allocate payment'}
          </Button>
        </>
      }
    >
      <div className={styles.modalStack}>
        <div className={styles.kvpList}>
          <Kvp label="Customer" value={receipt.customer_name ?? receipt.customer_id} />
          <Kvp label="Amount" value={<Mono>{formatNgn(receipt.amount_ngn)}</Mono>} />
          <Kvp label="Reference" value={<Mono>{receipt.payment_reference ?? receipt.gateway_transaction_id}</Mono>} />
        </div>
        {error && <Banner variant="error">{error}</Banner>}
        {customerInvoices.isLoading ? (
          <LinesSkeleton label="Loading customer invoices" lines={2} />
        ) : payableInvoices.length === 0 ? (
          <Banner variant="warning">
            No payable invoices exist for this customer. Consider opening a refund instead.
          </Banner>
        ) : (
          <Select
            label="Target invoice"
            value={billingId}
            onChange={(e) => setBillingId(e.target.value)}
            placeholder="Select an invoice…"
            options={payableInvoices.map((inv) => ({
              value: inv.id,
              label: `${inv.invoice_number ?? inv.id.slice(0, 8)} — Balance ${formatNgn(inv.outstanding_ngn)} (${inv.payment_status.replace(/_/g, ' ')})`,
            }))}
          />
        )}
        <Field
          label="Notes (optional)"
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
          placeholder="Matched with customer transfer confirmation…"
        />
      </div>
    </Modal>
  )
}

export function ReconciliationPage(): JSX.Element {
  const navigate = useNavigate()
  const qc = useQueryClient()
  const session = useContext(SessionContext)?.session ?? null
  const isAdmin = !session || sessionHasRole(session, 'tenant_admin')
  const isFinanceApprover = !session || sessionHasRole(session, 'finance_manager', 'tenant_admin')

  const [tab, setTab] = useState<ReconTab>('claims')
  const [claimStatus, setClaimStatus] = useState<string>('pending')
  const [unappliedStatus, setUnappliedStatus] = useState<UnappliedReceiptStatus | ''>('open')
  const [reversalStatus, setReversalStatus] = useState<PaymentReversalStatus | ''>('pending_approval')

  const [rejectClaimTarget, setRejectClaimTarget] = useState<CrossInvoicePaymentClaim | null>(null)
  const [rejectClaimReason, setRejectClaimReason] = useState('')
  const [allocateTarget, setAllocateTarget] = useState<UnappliedDvaReceipt | null>(null)
  const [refundTarget, setRefundTarget] = useState<UnappliedDvaReceipt | null>(null)
  const [refundNotes, setRefundNotes] = useState('')
  const [dismissTarget, setDismissTarget] = useState<UnappliedDvaReceipt | null>(null)
  const [dismissReason, setDismissReason] = useState('')
  const [rejectRevTarget, setRejectRevTarget] = useState<PaymentReversalRequest | null>(null)
  const [rejectRevReason, setRejectRevReason] = useState('')
  const [busyId, setBusyId] = useState<string | null>(null)
  const [modalError, setModalError] = useState<string | null>(null)

  const claimsQuery = useQuery({
    queryKey: reconciliationKeys.claims({ status: claimStatus || 'all' }),
    queryFn: () => reconciliationApi.listClaims(claimStatus ? { status: claimStatus } : {}),
    staleTime: STALE_30S,
  })

  const unappliedQuery = useQuery({
    queryKey: reconciliationKeys.unappliedReceipts({ status: unappliedStatus || 'all' }),
    queryFn: () => reconciliationApi.listUnappliedReceipts(unappliedStatus ? { status: unappliedStatus } : {}),
    staleTime: STALE_30S,
  })

  const reversalsQuery = useQuery({
    queryKey: reconciliationKeys.reversals({ status: reversalStatus || 'all' }),
    queryFn: () => reconciliationApi.listPaymentReversals(reversalStatus ? { status: reversalStatus } : {}),
    staleTime: STALE_30S,
  })

  function invalidateAll(): void {
    void qc.invalidateQueries({ queryKey: reconciliationKeys.all })
    void qc.invalidateQueries({ queryKey: billingKeys.all })
  }

  async function handleConfirmClaim(claim: CrossInvoicePaymentClaim): Promise<void> {
    setBusyId(claim.id)
    try {
      await paymentClaimApi.confirm(claim.id)
      toast.success('Payment claim confirmed', claim.invoice_number ?? undefined)
      invalidateAll()
    } catch (err) {
      toast.error('Confirm failed', err instanceof ApiError ? err.message : 'Could not confirm claim.')
    } finally {
      setBusyId(null)
    }
  }

  async function handleViewEvidence(claim: CrossInvoicePaymentClaim): Promise<void> {
    try {
      const { url } = await paymentClaimApi.getEvidenceUrl(claim.id)
      window.open(url, '_blank', 'noopener,noreferrer')
    } catch {
      toast.error('Could not open receipt')
    }
  }

  async function handleRejectClaim(): Promise<void> {
    if (!rejectClaimTarget || !rejectClaimReason.trim()) return
    setBusyId(rejectClaimTarget.id)
    setModalError(null)
    try {
      await paymentClaimApi.reject(rejectClaimTarget.id, rejectClaimReason.trim())
      toast.success('Payment claim rejected')
      setRejectClaimTarget(null)
      setRejectClaimReason('')
      invalidateAll()
    } catch (err) {
      setModalError(err instanceof ApiError ? err.message : 'Could not reject claim.')
    } finally {
      setBusyId(null)
    }
  }

  async function handleRefundReceipt(): Promise<void> {
    if (!refundTarget) return
    setBusyId(refundTarget.id)
    setModalError(null)
    try {
      await reconciliationApi.refundUnappliedReceipt(refundTarget.id, { notes: refundNotes.trim() || undefined })
      toast.success('Refund opened', 'Customer notified to choose credit or bank transfer.')
      setRefundTarget(null)
      setRefundNotes('')
      invalidateAll()
    } catch (err) {
      setModalError(err instanceof ApiError ? err.message : 'Could not open refund.')
    } finally {
      setBusyId(null)
    }
  }

  async function handleDismissReceipt(): Promise<void> {
    if (!dismissTarget || dismissReason.trim().length < 5) return
    setBusyId(dismissTarget.id)
    setModalError(null)
    try {
      await reconciliationApi.dismissUnappliedReceipt(dismissTarget.id, dismissReason.trim())
      toast.success('Unapplied receipt dismissed')
      setDismissTarget(null)
      setDismissReason('')
      invalidateAll()
    } catch (err) {
      setModalError(err instanceof ApiError ? err.message : 'Could not dismiss receipt.')
    } finally {
      setBusyId(null)
    }
  }

  async function handleApproveReversal(rev: PaymentReversalRequest): Promise<void> {
    setBusyId(rev.id)
    try {
      const res = await reconciliationApi.approvePaymentReversal(rev.id)
      toast.success(
        'Payment reversed',
        `Invoice status is now ${res.billing.status.replace(/_/g, ' ')}`,
      )
      invalidateAll()
    } catch (err) {
      toast.error('Approval failed', err instanceof ApiError ? err.message : 'Could not approve reversal.')
    } finally {
      setBusyId(null)
    }
  }

  async function handleRejectReversal(): Promise<void> {
    if (!rejectRevTarget || rejectRevReason.trim().length < 5) return
    setBusyId(rejectRevTarget.id)
    setModalError(null)
    try {
      await reconciliationApi.rejectPaymentReversal(rejectRevTarget.id, rejectRevReason.trim())
      toast.success('Reversal request rejected')
      setRejectRevTarget(null)
      setRejectRevReason('')
      invalidateAll()
    } catch (err) {
      setModalError(err instanceof ApiError ? err.message : 'Could not reject reversal.')
    } finally {
      setBusyId(null)
    }
  }

  async function handleExportCashbook(format: 'xlsx' | 'csv'): Promise<void> {
    try {
      await reconciliationApi.exportCashbook({}, format)
      toast.success('Cashbook exported', `Downloaded daily-cashbook.${format}`)
    } catch {
      toast.error('Export failed', 'Could not export cashbook.')
    }
  }

  const claims = claimsQuery.data?.data ?? []
  const unapplied = unappliedQuery.data?.data ?? []
  const reversals = reversalsQuery.data?.data ?? []

  const activeFilterBar =
    tab === 'claims' ? (
      <FilterBar
        label="Filter transfer claims"
        status={
          <>
            {[
              { value: 'pending', label: 'Pending' },
              { value: 'confirmed', label: 'Confirmed' },
              { value: 'rejected', label: 'Rejected' },
              { value: '', label: 'All' },
            ].map((opt) => (
              <Chip key={opt.label} active={claimStatus === opt.value} onClick={() => setClaimStatus(opt.value)}>
                {opt.label}
              </Chip>
            ))}
          </>
        }
      />
    ) : tab === 'unapplied' ? (
      <FilterBar
        label="Filter unapplied receipts"
        status={
          <>
            {(
              [
                { value: 'open', label: 'Unallocated' },
                { value: 'allocated', label: 'Allocated' },
                { value: 'refunded', label: 'Refund opened' },
                { value: 'dismissed', label: 'Dismissed' },
                { value: '', label: 'All' },
              ] as const
            ).map((opt) => (
              <Chip
                key={opt.label}
                active={unappliedStatus === opt.value}
                onClick={() => setUnappliedStatus(opt.value)}
              >
                {opt.label}
              </Chip>
            ))}
          </>
        }
      />
    ) : (
      <FilterBar
        label="Filter payment reversals"
        status={
          <>
            {(
              [
                { value: 'pending_approval', label: 'Pending approval' },
                { value: 'approved', label: 'Reversed' },
                { value: 'rejected', label: 'Rejected' },
                { value: '', label: 'All' },
              ] as const
            ).map((opt) => (
              <Chip
                key={opt.label}
                active={reversalStatus === opt.value}
                onClick={() => setReversalStatus(opt.value)}
              >
                {opt.label}
              </Chip>
            ))}
          </>
        }
      />
    )

  return (
    <ListPage
      header={
        <PageHeader
          title="Reconciliation"
          meta="Verify transfer proofs, allocate held DVA receipts, and approve payment reversals."
          actions={
            <ExportButton
              formats={['xlsx', 'csv']}
              onExport={(fmt) => handleExportCashbook(fmt as 'xlsx' | 'csv')}
            />
          }
        />
      }
      tabs={
        <Tabs
          active={tab}
          onChange={(k) => setTab(k as ReconTab)}
          items={[
            { key: 'claims', label: 'Transfer claims', count: claims.length },
            { key: 'unapplied', label: 'Unapplied DVA receipts', count: unapplied.length },
            { key: 'reversals', label: 'Payment reversals', count: reversals.length },
          ]}
        />
      }
      filters={activeFilterBar}
    >
      {tab === 'claims' && (
        <>
          {claimsQuery.error ? (
            <ErrorState compact title="Couldn't load transfer claims" error={claimsQuery.error} onRetry={() => void claimsQuery.refetch()} />
          ) : (
            <Table
              columns={[
                { title: 'Customer' },
                { title: 'Invoice', type: 'reference' },
                { title: 'Claimed (₦)', type: 'money' },
                { title: 'Submitted', type: 'date' },
                { title: 'Status', type: 'status' },
                { title: 'Actions' },
              ]}
              loading={claimsQuery.isLoading}
              rows={claims.map((c) => ({
                cells: [
                  <span key="cust">{c.customer_name ?? '—'}</span>,
                  <Action key="inv" onClick={() => navigate(`/billing/${c.billing_id}`)}>
                    <Mono>{c.invoice_number ?? c.billing_id.slice(0, 8)}</Mono>
                  </Action>,
                  <Mono key="amt">{formatNgn(c.amount_ngn)}</Mono>,
                  <span key="date">{formatDate(c.submitted_at)}</span>,
                  <StatusBadge key="status" kind="paymentClaim" status={c.status} />,
                  <div key="actions" className={styles.actionRow}>
                    <Action onClick={() => void handleViewEvidence(c)}>Receipt</Action>
                    {c.status === 'pending' && (
                      <>
                        <Button
                          size="sm"
                          variant="primary"
                          disabled={busyId === c.id}
                          onClick={() => void handleConfirmClaim(c)}
                        >
                          Confirm
                        </Button>
                        <Button
                          size="sm"
                          variant="danger-ghost"
                          disabled={busyId === c.id}
                          onClick={() => {
                            setModalError(null)
                            setRejectClaimReason('')
                            setRejectClaimTarget(c)
                          }}
                        >
                          Reject
                        </Button>
                      </>
                    )}
                  </div>,
                ],
              }))}
              emptyState={
                !claimsQuery.isLoading && claims.length === 0 ? (
                  <EmptyState compact title="No transfer claims in this queue" />
                ) : undefined
              }
            />
          )}
        </>
      )}

      {tab === 'unapplied' && (
        <>
          {unappliedQuery.error ? (
            <ErrorState
              compact
              title="Couldn't load unapplied DVA receipts"
              error={unappliedQuery.error}
              onRetry={() => void unappliedQuery.refetch()}
            />
          ) : (
            <Table
              columns={[
                { title: 'Customer' },
                { title: 'Reference', type: 'reference' },
                { title: 'Amount (₦)', type: 'money' },
                { title: 'Hold reason' },
                { title: 'Received', type: 'date' },
                { title: 'Status', type: 'status' },
                { title: 'Actions' },
              ]}
              loading={unappliedQuery.isLoading}
              rows={unapplied.map((r) => ({
                cells: [
                  <span key="cust">{r.customer_name ?? '—'}</span>,
                  <Mono key="ref">{r.payment_reference ?? r.gateway_transaction_id}</Mono>,
                  <Mono key="amt">{formatNgn(r.amount_ngn)}</Mono>,
                  <span key="reason">{r.reason.replace(/_/g, ' ')}</span>,
                  <span key="date">{formatDate(r.created_at)}</span>,
                  <StatusBadge key="status" kind="unappliedReceipt" status={r.status} />,
                  <div key="actions" className={styles.actionRow}>
                    {r.status === 'open' ? (
                      <>
                        <Button size="sm" variant="primary" onClick={() => setAllocateTarget(r)}>
                          Allocate
                        </Button>
                        <Button
                          size="sm"
                          variant="secondary"
                          onClick={() => {
                            setModalError(null)
                            setRefundNotes('')
                            setRefundTarget(r)
                          }}
                        >
                          Refund
                        </Button>
                        {isFinanceApprover && (
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => {
                              setModalError(null)
                              setDismissReason('')
                              setDismissTarget(r)
                            }}
                          >
                            Dismiss
                          </Button>
                        )}
                      </>
                    ) : r.allocated_billing_id ? (
                      <Action onClick={() => navigate(`/billing/${r.allocated_billing_id}`)}>
                        {r.allocated_invoice_number ?? 'View invoice'}
                      </Action>
                    ) : r.refund_request_id ? (
                      <Action onClick={() => navigate(`/refunds/${r.refund_request_id}`)}>View refund</Action>
                    ) : (
                      <span className={styles.mutedNote}>{r.resolution_note ?? '—'}</span>
                    )}
                  </div>,
                ],
              }))}
              emptyState={
                !unappliedQuery.isLoading && unapplied.length === 0 ? (
                  <EmptyState compact title="No unapplied DVA receipts match this filter" />
                ) : undefined
              }
            />
          )}
        </>
      )}

      {tab === 'reversals' && (
        <>
          {reversalsQuery.error ? (
            <ErrorState
              compact
              title="Couldn't load payment reversals"
              error={reversalsQuery.error}
              onRetry={() => void reversalsQuery.refetch()}
            />
          ) : (
            <Table
              columns={[
                { title: 'Invoice', type: 'reference' },
                { title: 'Customer' },
                { title: 'Amount (₦)', type: 'money' },
                { title: 'Reason' },
                { title: 'Requested by' },
                { title: 'Status', type: 'status' },
                { title: 'Actions' },
              ]}
              loading={reversalsQuery.isLoading}
              rows={reversals.map((rev) => {
                const isSelf = Boolean(session?.userId && rev.requested_by === session.userId)
                const selfBlocked = !isAdmin && isSelf
                return {
                  cells: [
                    <Action key="inv" onClick={() => navigate(`/billing/${rev.billing_id}`)}>
                      <Mono>{rev.invoice_number ?? rev.billing_id.slice(0, 8)}</Mono>
                    </Action>,
                    <span key="cust">{rev.customer_name ?? '—'}</span>,
                    <Mono key="amt">{formatNgn(rev.amount_ngn)}</Mono>,
                    <span key="reason">{rev.reason}</span>,
                    <span key="req">
                      {rev.requested_by_name ?? '—'} · {formatDateTime(rev.created_at)}
                    </span>,
                    <StatusBadge key="status" kind="paymentReversal" status={rev.status} />,
                    <div key="actions" className={styles.actionRow}>
                      {rev.status === 'pending_approval' && isFinanceApprover ? (
                        <>
                          <Button
                            size="sm"
                            variant="danger"
                            disabled={busyId === rev.id || selfBlocked}
                            title={
                              selfBlocked
                                ? 'Maker-checker: another finance manager or tenant admin must approve your reversal request.'
                                : undefined
                            }
                            onClick={() => void handleApproveReversal(rev)}
                          >
                            Approve reversal
                          </Button>
                          <Button
                            size="sm"
                            variant="danger-ghost"
                            disabled={busyId === rev.id}
                            onClick={() => {
                              setModalError(null)
                              setRejectRevReason('')
                              setRejectRevTarget(rev)
                            }}
                          >
                            Reject
                          </Button>
                        </>
                      ) : (
                        <span className={styles.mutedNote}>
                          {rev.status === 'rejected'
                            ? rev.rejection_reason ?? 'Rejected'
                            : rev.status === 'approved'
                              ? `Approved by ${rev.approved_by_name ?? 'finance'}`
                              : 'Awaiting finance manager'}
                        </span>
                      )}
                    </div>,
                  ],
                }
              })}
              emptyState={
                !reversalsQuery.isLoading && reversals.length === 0 ? (
                  <EmptyState compact title="No payment reversal requests" />
                ) : undefined
              }
            />
          )}
        </>
      )}

      {allocateTarget && (
        <AllocateReceiptModal
          receipt={allocateTarget}
          onClose={() => setAllocateTarget(null)}
          onDone={() => {
            setAllocateTarget(null)
            invalidateAll()
          }}
        />
      )}

      {rejectClaimTarget && (
        <Modal
          open
          onClose={() => setRejectClaimTarget(null)}
          title="Reject payment claim"
          footer={
            <>
              <Button variant="ghost" onClick={() => setRejectClaimTarget(null)}>
                Cancel
              </Button>
              <Button
                variant="danger"
                disabled={!rejectClaimReason.trim() || busyId === rejectClaimTarget.id}
                onClick={() => void handleRejectClaim()}
              >
                Reject claim
              </Button>
            </>
          }
        >
          <div className={styles.modalStack}>
            {modalError && <Banner variant="error">{modalError}</Banner>}
            <Field
              label="Rejection reason"
              required
              value={rejectClaimReason}
              onChange={(e) => setRejectClaimReason(e.target.value)}
              placeholder="Transfer not received on bank statement…"
            />
          </div>
        </Modal>
      )}

      {refundTarget && (
        <Modal
          open
          onClose={() => setRefundTarget(null)}
          title="Open refund for unapplied DVA receipt"
          footer={
            <>
              <Button variant="ghost" onClick={() => setRefundTarget(null)}>
                Cancel
              </Button>
              <Button
                variant="primary"
                disabled={busyId === refundTarget.id}
                onClick={() => void handleRefundReceipt()}
              >
                Open refund request
              </Button>
            </>
          }
        >
          <div className={styles.modalStack}>
            <Banner variant="info">
              Opens an overpayment refund for {formatNgn(refundTarget.amount_ngn)} and notifies the customer to select
              account credit or bank transfer.
            </Banner>
            {modalError && <Banner variant="error">{modalError}</Banner>}
            <Field
              label="Notes (optional)"
              value={refundNotes}
              onChange={(e) => setRefundNotes(e.target.value)}
              placeholder="No open invoice — return funds to customer…"
            />
          </div>
        </Modal>
      )}

      {dismissTarget && (
        <Modal
          open
          onClose={() => setDismissTarget(null)}
          title="Dismiss unapplied receipt"
          footer={
            <>
              <Button variant="ghost" onClick={() => setDismissTarget(null)}>
                Cancel
              </Button>
              <Button
                variant="danger"
                disabled={dismissReason.trim().length < 5 || busyId === dismissTarget.id}
                onClick={() => void handleDismissReceipt()}
              >
                Dismiss receipt
              </Button>
            </>
          }
        >
          <div className={styles.modalStack}>
            {modalError && <Banner variant="error">{modalError}</Banner>}
            <Field
              label="Dismissal reason"
              required
              value={dismissReason}
              onChange={(e) => setDismissReason(e.target.value)}
              placeholder="Duplicate transfer alert verified with Paystack / bank…"
            />
          </div>
        </Modal>
      )}

      {rejectRevTarget && (
        <Modal
          open
          onClose={() => setRejectRevTarget(null)}
          title="Reject payment reversal"
          footer={
            <>
              <Button variant="ghost" onClick={() => setRejectRevTarget(null)}>
                Cancel
              </Button>
              <Button
                variant="danger"
                disabled={rejectRevReason.trim().length < 5 || busyId === rejectRevTarget.id}
                onClick={() => void handleRejectReversal()}
              >
                Reject reversal
              </Button>
            </>
          }
        >
          <div className={styles.modalStack}>
            {modalError && <Banner variant="error">{modalError}</Banner>}
            <Field
              label="Rejection reason"
              required
              value={rejectRevReason}
              onChange={(e) => setRejectRevReason(e.target.value)}
              placeholder="Confirmed genuine settlement on bank statement…"
            />
          </div>
        </Modal>
      )}
    </ListPage>
  )
}
