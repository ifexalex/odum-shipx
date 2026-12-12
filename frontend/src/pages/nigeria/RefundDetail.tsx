import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type JSX } from 'react'
import { useLocation, useParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { carryoverApi } from '../../api/billing'
import { refundsApi, type AccountsReviewInput, type ApproveRefundInput, type CustomerChoice, type Refund } from '../../api/refunds'
import { billingKeys, refundKeys } from '../../api/keys'
import { STALE_30S } from '../../lib/queryClient'
import {
  approvalLevelLabel,
  bankDetailsProblem,
  canApproveRefund,
  canProcessRefund,
  canRejectRefund,
  canReviewRefund,
  customerChoiceLabel,
  isApprovalPending,
  isTerminalRefundStatus,
  refundTypeLabel,
} from '../../api/refundsRules'
import { useSession } from '../../auth/useSession'
import { Action, Banner, Button, Card, Field, Kvp, LinesSkeleton, Modal, Mono, StatCard, StatusBadge, RadioGroup, Stepper, PageSkeleton, ErrorState } from '../../design/components'
import { SectionHead } from '../../shell/SectionHead'
import styles from './RefundDetail.module.css'
import { formatDate, formatNgn } from '../../lib/format'
import { useBreadcrumbLabel } from '../../shell/breadcrumbs'
import { PageHeader } from '../../shell/PageHeader'
import { RecordLink } from '../../shell/RecordLink'
import { toast } from '../../design/toast'
import { Section } from '../../shell/Section'
import { DetailPage } from '../../shell/DetailPage'
import { nextActionLabel } from '../../design/nextAction'

// ---------------------------------------------------------------------------
// Status helpers
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// RefundStepper
// ---------------------------------------------------------------------------

interface StepDef {
  label: string
  sub?: string
}

function buildSteps(refund: Refund): { steps: StepDef[]; activeIndex: number; isRejected: boolean } {
  const isRejected = refund.status === 'rejected'
  const approvalPending = isApprovalPending(refund.status)

  const steps: StepDef[] = [
    { label: 'Accounts review', sub: refund.debt_check_notes ? (refund.debt_check_passed ? '✓ Debt clear' : '✗ Debt found') : undefined },
    {
      label: refund.approval_level === 'head_of_finance' ? 'Head of finance' : 'Manager approval',
      sub: approvalPending && refund.approval_level === 'head_of_finance'
        ? 'Finance manager or admin required'
        : refund.approved_at
          ? `Approved ${formatDate(refund.approved_at)}`
          : undefined,
    },
    {
      label: refund.customer_choice === 'credit_next_shipment' ? 'Credit applied' : 'Payout disbursement',
      sub: refund.payout_reference
        ? `Ref: ${refund.payout_reference}`
        : refund.status === 'approved'
          ? 'Awaiting payout reference'
          : undefined,
    },
  ]

  let activeIndex = 0
  if (refund.status === 'pending_approval' || refund.status === 'accounts_reviewed') activeIndex = 1
  if (refund.status === 'processed' || refund.status === 'applied_as_credit' || refund.status === 'approved') activeIndex = 2
  if (isRejected) {
    // Active index is where it was rejected
    activeIndex = refund.debt_check_passed === false ? 0 : 1
  }

  return { steps, activeIndex, isRejected }
}

function RefundStepper({ refund }: { refund: Refund }): JSX.Element {
  const { steps, activeIndex, isRejected } = buildSteps(refund)
  return (
    <Stepper
      steps={steps.map((step) => ({ key: step.label, label: step.label, sub: step.sub }))}
      current={activeIndex}
      failed={isRejected}
      complete={isTerminalRefundStatus(refund.status) && !isRejected}
      label="Refund progress"
    />
  )
}

// ---------------------------------------------------------------------------
// AccountsReviewModal
// ---------------------------------------------------------------------------

interface AccountsReviewModalProps {
  refund: Refund
  onCancel: () => void
  onSuccess: (updated: Refund) => void
}

function AccountsReviewModal({ refund, role, onCancel, onSuccess }: AccountsReviewModalProps & { role: string }): JSX.Element {
  const debtSummary = refund.debt_summary ?? null
  const unpaidBillingTotal = Number(debtSummary?.unpaid_billing_total_ngn ?? 0)
  const carryoversQ = useQuery({
    queryKey: billingKeys.carryovers({ status: 'outstanding', customer_id: refund.customer_id ?? undefined }),
    queryFn: () =>
      carryoverApi.list({
        status: 'outstanding',
        ...(refund.customer_id ? { customer_id: refund.customer_id } : {}),
      }),
    enabled: Boolean(refund.customer_id) && debtSummary === null,
    staleTime: STALE_30S,
  })
  const outstandingCarryovers = carryoversQ.data?.data ?? []
  const outstandingCarryoverTotal =
    debtSummary !== null
      ? Number(debtSummary.carryover_total_ngn ?? 0)
      : outstandingCarryovers.reduce((sum, c) => sum + Number(c.amount_ngn ?? 0), 0)
  const carryoverCount = debtSummary !== null ? debtSummary.carryover_count : outstandingCarryovers.length
  const totalDebt =
    debtSummary !== null
      ? Number(debtSummary.total_debt_ngn ?? 0)
      : outstandingCarryoverTotal + unpaidBillingTotal
  const hasDebt = totalDebt > 0
  const isCashRefund = refund.customer_choice !== 'credit_next_shipment'
  const blockedByDebt = hasDebt && isCashRefund && role !== 'tenant_admin' && role !== 'finance_manager'

  const [passed, setPassed] = useState(!blockedByDebt)
  const [notes, setNotes] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleSubmit(): Promise<void> {
    setSubmitting(true)
    setError(null)
    try {
      const body: AccountsReviewInput = { debt_check_passed: passed, debt_check_notes: notes }
      const updated = await refundsApi.review(refund.id, body)
      toast.success('Accounts review saved')
      onSuccess(updated)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not complete review.')
    } finally {
      setSubmitting(false)
    }
  }

  const debtBreakdownParts: string[] = []
  if (unpaidBillingTotal > 0) debtBreakdownParts.push(`${formatNgn(unpaidBillingTotal)} in unpaid invoices`)
  if (outstandingCarryoverTotal > 0) {
    debtBreakdownParts.push(
      `${formatNgn(outstandingCarryoverTotal)} across ${carryoverCount} outstanding ${carryoverCount === 1 ? 'carryover' : 'carryovers'}`,
    )
  }

  return (
    <Modal
      open
      onClose={onCancel}
      title="Accounts review"
      size="sm"
      footer={
        <>
          <Button variant="ghost" onClick={onCancel} disabled={submitting}>Cancel</Button>
          <Button
            variant={passed ? 'primary' : 'danger'}
            loading={submitting}
            disabled={!notes.trim() || (passed && blockedByDebt)}
            onClick={() => void handleSubmit()}
          >
            {passed ? 'Advance to approval' : 'Reject — debt offset'}
          </Button>
        </>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && <Banner variant="error" title="Action failed">{error}</Banner>}
        {refund.customer_id ? (
          debtSummary === null && carryoversQ.isLoading ? (
            <LinesSkeleton label="Checking customer debt balances" />
          ) : hasDebt ? (
            <Banner variant="warning" title={`Customer has ${formatNgn(totalDebt)} in outstanding debt`}>
              {debtBreakdownParts.join(' and ')}.{' '}
              {blockedByDebt
                ? 'Cash refunds cannot pass debt check while unpaid debt remains — reject to offset debt or escalate to a Finance Manager or admin.'
                : ''}{' '}
              <RecordLink to={`/admin/customers/${refund.customer_id}`}>Review customer account</RecordLink>
            </Banner>
          ) : (
            <Banner variant="success" title="No outstanding debt found">
              No unpaid invoices or outstanding carryovers on file for{' '}
              <RecordLink to={`/admin/customers/${refund.customer_id}`}>
                {refund.customer_name ?? 'this customer'}
              </RecordLink>
              .
            </Banner>
          )
        ) : (
          <Banner variant="info">
            Check customer debt records (unpaid billing, outstanding carryovers) before advancing this refund.
          </Banner>
        )}
        <RadioGroup
          label="Debt check"
          name="debt_check"
          value={passed ? 'passed' : 'failed'}
          onChange={(v) => setPassed(v === 'passed')}
          options={[
            { value: 'passed', label: 'Debt check passed', hint: 'Advance to manager approval.' },
            { value: 'failed', label: 'Debt check failed', hint: 'Reject, to offset the debt.' },
          ]}
        />
        <Field
          label="Review notes"
          name="debt_check_notes"
          required
          multiline
          placeholder={passed ? 'e.g. No outstanding debt found' : 'e.g. Outstanding balance of ₦12,000 on container ACME-001'}
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
        />
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------------------
// ApproveModal
// ---------------------------------------------------------------------------

interface ApproveModalProps {
  refund: Refund
  role: string
  onCancel: () => void
  onSuccess: (updated: Refund) => void
}

function ApproveModal({ refund, role, onCancel, onSuccess }: ApproveModalProps): JSX.Element {
  const hasBankDetails = Boolean(
    refund.bank_details?.bank_name &&
      refund.bank_details?.account_number &&
      refund.bank_details?.account_name,
  )
  const [amountApproved, setAmountApproved] = useState(refund.amount_requested_ngn)
  const [settlementChoice, setSettlementChoice] = useState<CustomerChoice>(
    refund.customer_choice === 'credit_next_shipment'
      ? 'credit_next_shipment'
      : hasBankDetails
        ? 'immediate_refund'
        : 'credit_next_shipment',
  )
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const isStaff = role === 'accounting_staff'
  const approvalLevel = refund.approval_level ?? 'manager'
  const enteredAmount = Number(amountApproved)
  const requestedAmount = Number(refund.amount_requested_ngn)
  const isPartial = enteredAmount > 0 && enteredAmount < requestedAmount
  const exceedsRequested = enteredAmount > requestedAmount
  const missingBankDetails = settlementChoice === 'immediate_refund' && !hasBankDetails

  // Threshold from backend config. May be null (config read failed) or undefined
  // (refund arrived via route state from the list, which omits `threshold`) — in
  // both cases skip the client-side gate and let the server enforce the limit.
  const th = refund.threshold ?? null
  const staffLimitNgn = th?.staff_limit_ngn ?? 0
  const exceedsThreshold = isStaff && th !== null && staffLimitNgn > 0 && enteredAmount > staffLimitNgn
  const staffLimitUsd = th?.staff_limit_usd ?? 0
  const hof_blocked = approvalLevel === 'head_of_finance' && isStaff

  async function handleSubmit(): Promise<void> {
    setSubmitting(true)
    setError(null)
    try {
      const body: ApproveRefundInput = {
        amount_approved_ngn: amountApproved,
        approval_level: approvalLevel,
        customer_choice: settlementChoice,
      }
      const updated = await refundsApi.approve(refund.id, body)
      toast.success(
        updated.status === 'applied_as_credit'
          ? 'Refund applied as customer credit'
          : 'Refund approved — ready for payout disbursement',
      )
      onSuccess(updated)
    } catch (err) {
      if (err instanceof ApiError && err.status === 403) {
        setError(`Approval limit exceeded. Escalate to Finance Manager or tenant admin — staff limit is ${formatNgn(staffLimitNgn)} ($${staffLimitUsd} USD).`)
      } else {
        setError(err instanceof ApiError ? err.message : 'Could not approve refund.')
      }
    } finally {
      setSubmitting(false)
    }
  }

  // Meter percentage — cap at 100% for display; show overflow state when >100%
  const meterPct = staffLimitNgn > 0 ? Math.min((enteredAmount / staffLimitNgn) * 100, 100) : 0
  const meterColor = exceedsThreshold ? 'var(--color-error)' : 'var(--color-success)'

  return (
    <Modal
      open
      onClose={onCancel}
      title="Approve refund"
      size="sm"
      footer={
        <>
          <Button variant="ghost" onClick={onCancel} disabled={submitting}>Cancel</Button>
          <Button
            variant="primary"
            loading={submitting}
            disabled={enteredAmount <= 0 || hof_blocked || exceedsThreshold || missingBankDetails}
            onClick={() => void handleSubmit()}
          >
            Confirm approval
          </Button>
        </>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && <Banner variant="error" title="Action failed">{error}</Banner>}

        {hof_blocked && (
          <Banner variant="error">
            This refund type requires Head of Finance (Finance Manager or tenant admin) approval. You cannot approve it as accounting staff.
          </Banner>
        )}

        {isPartial && (
          <Banner variant="info">
            Partial approval: {formatNgn(enteredAmount)} of {formatNgn(requestedAmount)} requested.
          </Banner>
        )}

        {exceedsRequested && (
          <Banner variant="warning" title="Amount exceeds request">
            Approving {formatNgn(enteredAmount)} is more than the {formatNgn(requestedAmount)} requested. Double-check the figure before confirming.
          </Banner>
        )}

        <Field
          label="Amount to approve (₦)"
          name="amount_approved_ngn"
          required
          type="number"
          value={amountApproved}
          onChange={(e) => setAmountApproved(e.target.value)}
        />

        <RadioGroup
          label="Settlement method"
          name="customer_choice"
          value={settlementChoice}
          onChange={(v) => setSettlementChoice(v as CustomerChoice)}
          options={[
            {
              value: 'immediate_refund',
              label: 'Bank transfer payout',
              hint: 'Moves to Approved so finance records the bank transfer reference on payout.',
            },
            {
              value: 'credit_next_shipment',
              label: 'Apply as customer account credit',
              hint: 'Applies immediately as credit that automatically reduces future invoices.',
            },
          ]}
        />

        {missingBankDetails && (
          <Banner variant="warning" title="Bank details required">
            No bank account is on file for this refund yet. Record the customer&apos;s bank details via &ldquo;Add bank
            details&rdquo; first, or apply this refund as customer account credit.
          </Banner>
        )}

        {/* Staff approval threshold meter */}
        {isStaff && th !== null && staffLimitNgn > 0 && (
          <div className={styles.thresholdMeter}>
            <div className={styles.thresholdMeterBar}>
              <div
                className={styles.thresholdMeterFill}
                style={{ width: `${meterPct}%`, background: meterColor }}
                role="meter"
                aria-valuenow={enteredAmount}
                aria-valuemin={0}
                aria-valuemax={staffLimitNgn}
                aria-label="Staff approval limit"
              />
            </div>
            <div className={styles.thresholdMeterLabel}>
              {exceedsThreshold ? (
                <span style={{ color: 'var(--color-error)', fontWeight: 600 }}>
                  {formatNgn(enteredAmount)} exceeds staff limit of {formatNgn(staffLimitNgn)} (${staffLimitUsd} USD)
                </span>
              ) : (
                <span style={{ color: 'var(--color-ink-4)' }}>
                  {formatNgn(enteredAmount)} of {formatNgn(staffLimitNgn)} staff limit (${staffLimitUsd} USD)
                </span>
              )}
            </div>
            {exceedsThreshold && (
              <Banner variant="warning" title="Exceeds staff approval limit">
                This amount requires escalation to the Head of Finance (Finance Manager or tenant admin). You cannot approve it as accounting staff.
              </Banner>
            )}
          </div>
        )}
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------------------
// ProcessPayoutModal
// ---------------------------------------------------------------------------

interface ProcessPayoutModalProps {
  refund: Refund
  onCancel: () => void
  onSuccess: (updated: Refund) => void
}

function ProcessPayoutModal({ refund, onCancel, onSuccess }: ProcessPayoutModalProps): JSX.Element {
  const [payoutRef, setPayoutRef] = useState('')
  const [notes, setNotes] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleSubmit(): Promise<void> {
    setSubmitting(true)
    setError(null)
    try {
      const updated = await refundsApi.process(refund.id, {
        payout_reference: payoutRef.trim(),
        notes: notes.trim() || undefined,
      })
      toast.success('Refund payout recorded', payoutRef.trim())
      onSuccess(updated)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not record payout.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open
      onClose={onCancel}
      title="Record bank payout"
      size="sm"
      footer={
        <>
          <Button variant="ghost" onClick={onCancel} disabled={submitting}>Cancel</Button>
          <Button
            variant="primary"
            loading={submitting}
            disabled={!payoutRef.trim()}
            onClick={() => void handleSubmit()}
          >
            Confirm payout
          </Button>
        </>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && <Banner variant="error" title="Action failed">{error}</Banner>}
        <Banner variant="info" title={`Amount to disburse: ${formatNgn(refund.amount_approved_ngn ?? refund.amount_requested_ngn)}`}>
          {refund.bank_details
            ? `Transfer to ${refund.bank_details.bank_name ?? 'Bank'} · ${refund.bank_details.account_number ?? '—'} (${refund.bank_details.account_name ?? '—'}), then enter the transfer reference below.`
            : 'Complete the bank transfer to the customer and record the transfer reference below.'}
        </Banner>
        <Field
          label="Bank transfer / payout reference"
          name="payout_reference"
          required
          placeholder="e.g. GTB-TRF-20261202-001"
          value={payoutRef}
          onChange={(e) => setPayoutRef(e.target.value)}
        />
        <Field
          label="Payout notes"
          name="payout_notes"
          optional
          multiline
          placeholder="Optional bank narration or receipt notes…"
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
        />
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------------------
// RejectConfirmModal
// ---------------------------------------------------------------------------

interface RejectModalProps {
  onCancel: () => void
  onSuccess: (updated: Refund) => void
  refundId: string
}

function RejectModal({ onCancel, onSuccess, refundId }: RejectModalProps): JSX.Element {
  const [reason, setReason] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleSubmit(): Promise<void> {
    setSubmitting(true)
    setError(null)
    try {
      const updated = await refundsApi.reject(refundId, reason)
      toast.success('Refund rejected')
      onSuccess(updated)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not reject refund.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open
      onClose={onCancel}
      title="Reject refund request"
      size="sm"
      footer={
        <>
          <Button variant="ghost" onClick={onCancel} disabled={submitting}>Cancel</Button>
          <Button variant="danger" loading={submitting} disabled={!reason.trim()} onClick={() => void handleSubmit()}>
            Confirm rejection
          </Button>
        </>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && <Banner variant="error" title="Action failed">{error}</Banner>}
        <Field
          label="Rejection reason"
          name="rejection_reason"
          required
          multiline
          placeholder="Why is this refund request being rejected?"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------------------
// UpdateBankDetailsModal (audited pre-payout update)
// ---------------------------------------------------------------------------

interface UpdateBankDetailsModalProps {
  refund: Refund
  onCancel: () => void
  onSuccess: (updated: Refund) => void
}

function UpdateBankDetailsModal({ refund, onCancel, onSuccess }: UpdateBankDetailsModalProps): JSX.Element {
  const [bankName, setBankName] = useState(refund.bank_details?.bank_name ?? '')
  const [accountNumber, setAccountNumber] = useState('')
  const [accountName, setAccountName] = useState(refund.bank_details?.account_name ?? '')
  const [reason, setReason] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const problem = bankDetailsProblem({ bankName, accountNumber, accountName })
  const canSubmit = !problem && reason.trim().length >= 3 && !submitting

  async function handleSubmit(): Promise<void> {
    if (problem) {
      setError(problem)
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      const updated = await refundsApi.updateBankDetails(refund.id, {
        bank_name: bankName.trim(),
        account_number: accountNumber.trim(),
        account_name: accountName.trim(),
        reason: reason.trim(),
      })
      toast.success('Bank details updated', 'The customer has been sent a confirmation with the last 4 digits.')
      onSuccess(updated)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not update bank details.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open
      onClose={onCancel}
      title={refund.bank_details ? 'Update bank details' : 'Add bank details'}
      size="sm"
      footer={
        <>
          <Button variant="ghost" onClick={onCancel} disabled={submitting}>Cancel</Button>
          <Button variant="primary" loading={submitting} disabled={!canSubmit} onClick={() => void handleSubmit()}>
            Save bank details
          </Button>
        </>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && <Banner variant="error" title="Action failed">{error}</Banner>}
        {refund.status === 'approved' && (
          <Banner variant="warning" title="Re-approval required">
            Changing bank details after approval resets this refund to Pending approval so another approver can verify the new destination account.
          </Banner>
        )}
        <Banner variant="info">
          Confirm the customer&apos;s identity through a contact already on file before changing payout details. We will
          send them an SMS/email confirmation naming the bank and the last 4 digits.
        </Banner>
        <Field
          label="Bank name"
          name="bank_name"
          required
          autoComplete="off"
          placeholder="e.g. Zenith Bank"
          value={bankName}
          onChange={(e) => setBankName(e.target.value)}
        />
        <Field
          label="Account number (10-digit NUBAN)"
          name="account_number"
          required
          inputMode="numeric"
          maxLength={10}
          autoComplete="off"
          placeholder="10 digits"
          value={accountNumber}
          onChange={(e) => setAccountNumber(e.target.value.replace(/\D/g, ''))}
        />
        <Field
          label="Account name"
          name="account_name"
          required
          autoComplete="off"
          placeholder="As it appears on the account"
          value={accountName}
          onChange={(e) => setAccountName(e.target.value)}
        />
        <Field
          label="Reason for update"
          name="reason"
          required
          multiline
          placeholder="e.g. Verified customer request by phone — closed old GTB account"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------------------
// Main page
// ---------------------------------------------------------------------------

export function RefundDetail(): JSX.Element {
  const { id } = useParams<{ id: string }>()
  const location = useLocation()
  const { session } = useSession()
  const role = session?.role ?? 'nigeria_office_staff'

  const qc = useQueryClient()
  const stateRefund = (location.state as { refund?: Refund } | null)?.refund ?? null
  const { data: refund = null, isLoading: loading, error: loadError, refetch } = useQuery({
    queryKey: refundKeys.detail(id ?? ''),
    queryFn: () => refundsApi.get(id!),
    enabled: !!id,
    ...(stateRefund ? { placeholderData: stateRefund } : {}),
    staleTime: STALE_30S,
  })
  // Names this record in the breadcrumb once loaded (FD-46).
  useBreadcrumbLabel(refund ? refundTypeLabel(refund.refund_type) : null)
  const applyUpdated = (updated: Refund): void => {
    qc.setQueryData<Refund | undefined>(refundKeys.detail(id ?? ''), (prev) =>
      prev
        ? {
            ...prev,
            ...updated,
            customer_name: updated.customer_name ?? prev.customer_name,
            invoice_number: updated.invoice_number ?? prev.invoice_number,
            claim_reference: updated.claim_reference ?? prev.claim_reference,
            threshold: updated.threshold ?? prev.threshold,
          }
        : updated,
    )
    void qc.invalidateQueries({ queryKey: refundKeys.detail(id ?? '') })
  }

  const error = loadError
    ? loadError instanceof ApiError
      ? loadError.message
      : 'Could not load this refund request.'
    : null

  const [showReview, setShowReview] = useState(false)
  const [showApprove, setShowApprove] = useState(false)
  const [showProcess, setShowProcess] = useState(false)
  const [showReject, setShowReject] = useState(false)
  const [showBankDetails, setShowBankDetails] = useState(false)


  if (loading && !refund) return <PageSkeleton kind="detail" label="Loading refund" />
  if (error && !refund) {
    return (
      <>
        <PageHeader title="Refund" />
        <ErrorState title="Couldn't load this refund" error={loadError} message="We couldn't find this record. It may have been removed, or the link is out of date." onRetry={() => void refetch()} />
      </>
    )
  }
  if (!refund) return <></>

  const r = role as Parameters<typeof canReviewRefund>[1]
  const actorUserId = session?.userId ?? null
  const showReviewBtn = canReviewRefund(refund, r)
  const showApproveBtn = canApproveRefund(refund, r, actorUserId)
  const showProcessBtn = canProcessRefund(refund, r, actorUserId)
  const showRejectBtn = canRejectRefund(refund, r)
  const sodBlockedApprove =
    refund.status === 'pending_approval' &&
    role !== 'tenant_admin' &&
    Boolean(actorUserId && refund.reviewed_by && refund.reviewed_by === actorUserId)
  const sodBlockedProcess =
    refund.status === 'approved' &&
    role !== 'tenant_admin' &&
    Boolean(actorUserId && refund.approved_by && refund.approved_by === actorUserId)
  const canEditBankDetails =
    !isTerminalRefundStatus(refund.status) &&
    refund.customer_choice !== 'credit_next_shipment' &&
    (role === 'tenant_admin' ||
      role === 'finance_manager' ||
      (role === 'accounting_staff' && refund.status !== 'approved'))

  const moreActions: Array<{ label: string; icon?: 'x' | 'edit'; tone?: 'danger'; onSelect: () => void }> = []
  if (canEditBankDetails) {
    moreActions.push({
      label: refund.bank_details ? 'Update bank details' : 'Add bank details',
      icon: 'edit',
      onSelect: () => setShowBankDetails(true),
    })
  }
  if (!isTerminalRefundStatus(refund.status) && showRejectBtn) {
    moreActions.push({ label: 'Reject refund', icon: 'x', tone: 'danger', onSelect: () => setShowReject(true) })
  }

  return (
    <DetailPage
      header={
        <PageHeader
          title={refundTypeLabel(refund.refund_type)}
          status={<StatusBadge kind="refund" status={refund.status} />}
          meta={[
            refund.customer_name && refund.customer_id && (
              <RecordLink to={`/admin/customers/${refund.customer_id}`}>
                {refund.customer_name}
              </RecordLink>
            ),
            `Requested ${formatDate(refund.created_at)}`,
            isApprovalPending(refund.status) && refund.approval_level && approvalLevelLabel(refund.approval_level),
          ]}
          primary={
            isTerminalRefundStatus(refund.status) ? null : showReviewBtn ? (
              <Action variant="primary" icon="check" onClick={() => setShowReview(true)}>
                {nextActionLabel('refund', 'pending_review')}
              </Action>
            ) : showApproveBtn ? (
              <Action variant="primary" icon="check" onClick={() => setShowApprove(true)}>
                {nextActionLabel('refund', 'pending_approval')}
              </Action>
            ) : showProcessBtn ? (
              <Action variant="primary" icon="check" onClick={() => setShowProcess(true)}>
                {nextActionLabel('refund', 'approved')}
              </Action>
            ) : null
          }
          more={moreActions}
          moreLabel="More refund actions"
        />
      }
    >
      {/* Status stepper */}
      <div className={styles.section}>
        <Card padding="default">
          <SectionHead title="Approval progress" />
          <RefundStepper refund={refund} />
        </Card>
      </div>

      {sodBlockedApprove && (
        <div className={styles.section}>
          <Banner variant="info" title="Awaiting another approver">
            You completed the accounts review for this refund. Separation of duties requires another Finance team member or tenant admin to approve it.
          </Banner>
        </div>
      )}

      {sodBlockedProcess && (
        <div className={styles.section}>
          <Banner variant="info" title="Awaiting another disburser">
            You approved this refund. Separation of duties requires another Finance team member or tenant admin to record the payout.
          </Banner>
        </div>
      )}

      {/* Rejection detail */}
      {refund.status === 'rejected' && refund.rejection_reason && (
        <div className={styles.section}>
          <Banner variant="error" title="Rejection reason">
            {refund.rejection_reason}
          </Banner>
        </div>
      )}

      {/* The refund opened on its own and the customer has not said how to receive it yet (JD-3). */}
      {refund.awaiting_customer && (
        <div className={styles.section}>
          <Banner variant="info" title="Waiting for the customer's choice">
            The customer has been asked to choose credit or a bank transfer, and to give their bank details. You can
            still review it; settling it before they answer uses the method you pick.
          </Banner>
        </div>
      )}

      {/* Debt check result — skip duplicate alert when debt-offset rejection already shows the exact same text */}
      {refund.debt_check_notes &&
        !(refund.status === 'rejected' && refund.rejection_reason === refund.debt_check_notes) && (
        <div className={styles.section}>
          <Banner
            variant={refund.debt_check_passed ? 'success' : 'warning'}
            title={refund.debt_check_passed ? 'Debt check passed' : 'Outstanding debt found'}
          >
            {refund.debt_check_notes}
          </Banner>
        </div>
      )}

      {/* Stats */}
      <div className={styles.statsRow}>
        <StatCard label="Requested" value={formatNgn(refund.amount_requested_ngn)} />
        <StatCard
          label="Approved"
          value={refund.amount_approved_ngn ? formatNgn(refund.amount_approved_ngn) : '—'}
        />
        {/* A credit is spent only as far as each invoice needs it, so part of one can still be unused. */}
        {refund.customer_choice === 'credit_next_shipment' && refund.amount_approved_ngn && (
          <StatCard
            label="Credit used"
            value={`${formatNgn(refund.credit_applied_ngn ?? '0')} of ${formatNgn(refund.amount_approved_ngn)}`}
          />
        )}
      </div>

      {/* Details card */}
      <Section title="Request details">
        <Kvp label="Refund type" value={refundTypeLabel(refund.refund_type)} />
        {refund.reason && <Kvp label="Reason" value={refund.reason} />}
        {refund.customer_id && (
          <Kvp
            label="Customer"
            value={
              <RecordLink to={`/admin/customers/${refund.customer_id}`}>
                {refund.customer_name ?? 'Customer'}
              </RecordLink>
            }
          />
        )}
        {refund.billing_id && (
          <Kvp
            label="Invoice"
            value={
              <RecordLink to={`/billing/${refund.billing_id}`}>
                {refund.invoice_number ?? 'Invoice'}
              </RecordLink>
            }
          />
        )}
        {refund.damage_claim_id && (
          <Kvp
            label="Damage claim"
            value={
              <RecordLink to={`/claims/${refund.damage_claim_id}`}>
                {refund.claim_reference ?? 'Claim'}
              </RecordLink>
            }
          />
        )}
        {refund.missing_item_id && (
          <Kvp
            label="Missing item"
            value={
              <RecordLink to="/claims/missing-items">
                {refund.missing_item_reference ?? 'View missing items'}
              </RecordLink>
            }
          />
        )}
        {refund.seized_item_id && (
          <Kvp
            label="Seized item"
            value={
              <RecordLink to="/claims/seized-items">
                {refund.seized_item_reference ?? 'View seized items'}
              </RecordLink>
            }
          />
        )}
        {/* Who set the method (JD-3): the customer answers once; until then show clearly if unset or defaulted. */}
        <Kvp
          label="Settlement method"
          value={
            refund.awaiting_customer
              ? refund.customer_choice
                ? `${customerChoiceLabel(refund.customer_choice)} (default; waiting for the customer's choice)`
                : "Waiting for the customer's choice"
              : refund.customer_choice_at
                ? `${customerChoiceLabel(refund.customer_choice)} (chosen by the customer ${formatDate(refund.customer_choice_at)})`
                : customerChoiceLabel(refund.customer_choice)
          }
          divider={Boolean(refund.bank_details || refund.payout_reference || refund.processed_at)}
        />
        {refund.payout_reference && (
          <Kvp
            label="Payout reference"
            value={<Mono>{refund.payout_reference}</Mono>}
            divider={Boolean(refund.payout_notes || refund.processed_at || refund.bank_details)}
          />
        )}
        {refund.payout_notes && (
          <Kvp
            label="Payout notes"
            value={refund.payout_notes}
            divider={Boolean(refund.processed_at || refund.bank_details)}
          />
        )}
        {refund.processed_at && (
          <Kvp
            label="Paid out"
            value={formatDate(refund.processed_at)}
            divider={Boolean(refund.bank_details)}
          />
        )}
        {refund.bank_details && (
          <>
            <Kvp label="Bank" value={refund.bank_details.bank_name ?? '—'} />
            <Kvp
              label="Account number"
              value={<Mono>{refund.bank_details.account_number ?? '—'}</Mono>}
            />
            <Kvp
              label="Account name"
              value={refund.bank_details.account_name ?? '—'}
              divider={false}
            />
          </>
        )}
      </Section>

      {/* Modals */}
      {showReview && (
        <AccountsReviewModal
          refund={refund}
          role={role}
          onCancel={() => setShowReview(false)}
          onSuccess={(updated) => {
            setShowReview(false)
            applyUpdated(updated)
          }}
        />
      )}
      {showApprove && (
        <ApproveModal
          refund={refund}
          role={role}
          onCancel={() => setShowApprove(false)}
          onSuccess={(updated) => {
            setShowApprove(false)
            applyUpdated(updated)
          }}
        />
      )}
      {showProcess && (
        <ProcessPayoutModal
          refund={refund}
          onCancel={() => setShowProcess(false)}
          onSuccess={(updated) => {
            setShowProcess(false)
            applyUpdated(updated)
          }}
        />
      )}
      {showReject && (
        <RejectModal
          refundId={refund.id}
          onCancel={() => setShowReject(false)}
          onSuccess={(updated) => {
            setShowReject(false)
            applyUpdated(updated)
          }}
        />
      )}
      {showBankDetails && (
        <UpdateBankDetailsModal
          refund={refund}
          onCancel={() => setShowBankDetails(false)}
          onSuccess={(updated) => {
            setShowBankDetails(false)
            applyUpdated(updated)
          }}
        />
      )}
    </DetailPage>
  )
}
