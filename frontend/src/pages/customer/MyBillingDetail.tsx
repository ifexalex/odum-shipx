import { useState, type JSX } from 'react'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { ApiError } from '../../api/client'
import {
  billingApi,
  disputeApi,
  paymentClaimApi,
  type Billing,
  type CardCheckoutSession,
} from '../../api/billing'
import { billingKeys } from '../../api/keys'
import { usePaymentConfig } from '../../hooks/useConfig'
import { useMyRefunds } from '../../hooks/useRefunds'
import { STALE_30S } from '../../lib/queryClient'
import { Field, Modal, StatusBadge, PageSkeleton } from '../../design/components'
import { Banner, Button, Kvp, Mono } from '../../design/components'
import { PaymentsTable } from '../nigeria/billingDetail/Breakdown'
import { InvoiceBreakdown } from '../shared/InvoiceBreakdown'
import { DetailPage } from '../../shell/DetailPage'
import { Section } from '../../shell/Section'
import { RefundList, RefundWaitingBanner } from './RefundList'
import { ReleaseNoteCard } from './ReleaseNoteCard'
import { DisputeOutcomeCard } from './DisputeOutcomeCard'
import styles from './customer.module.css'
import { formatCbm, formatDate, formatNgn } from '../../lib/format'
import { useBreadcrumbLabel } from '../../shell/breadcrumbs'
import { PageHeader } from '../../shell/PageHeader'
import { toast } from '../../design/toast'
import { runDocument } from '../../lib/documents'

// 10.4 — CbmDisputeModal (customer-screens.jsx:574): the customer disputes the
// measured CBM with their own measurement + reason. One active dispute per
// billing (backend guard DISPUTE_ALREADY_OPEN).
function CbmDisputeModal({ billing, onCancel, onSuccess }: { billing: Billing; onCancel: () => void; onSuccess: () => void }): JSX.Element {
  const [measuredCbm, setMeasuredCbm] = useState('')
  const [reason, setReason] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const canSubmit = Number(measuredCbm) > 0 && reason.trim().length > 0 && !submitting
  // JD-8: a paid invoice can still be disputed for the tenant's window; a correction is refunded or credited.
  const paid = billing.payment_status === 'paid' || billing.payment_status === 'overpaid'

  async function handleSubmit(): Promise<void> {
    setSubmitting(true)
    setError(null)
    try {
      await disputeApi.file(billing.id, { customer_measured_cbm: measuredCbm, reason })
      toast.success('CBM dispute filed', 'We will look into it and reply on this invoice.')
      onSuccess()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not file the dispute.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal open onClose={onCancel} title="Dispute the CBM measurement" size="sm">
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && <Banner variant="error" title="Could not file dispute">{error}</Banner>}
        <Banner variant="info" title={`We measured ${formatCbm(billing.total_cbm)} CBM`}>
          If your own measurement differs, file a dispute — our team acknowledges within 24 hours and
          re-measures. Your invoice is adjusted automatically if the correction is upheld.
          {paid &&
            ' You have paid this invoice, so any difference comes back to you as a refund or account credit.'}
        </Banner>
        {paid && billing.cbm_dispute_closes_on && (
          <p className={styles.fieldHint}>
            Disputes on this invoice close after {formatDate(billing.cbm_dispute_closes_on)}.
          </p>
        )}
        <Field
          label="Your measured CBM"
          name="disputed_cbm"
          required
          type="number"
          placeholder={`e.g. ${formatCbm(Math.max(0, Number(billing.total_cbm) - 0.07))}`}
          value={measuredCbm}
          onChange={(e) => setMeasuredCbm(e.target.value)}
        />
        <Field
          label="Why do you believe the measurement is wrong?"
          name="dispute_reason"
          required
          multiline
          placeholder="e.g. I measured the cartons at pickup and totalled 0.86 CBM…"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
        <div className={styles.dialogActions}>
          <Button variant="ghost" size="lg" onClick={onCancel} disabled={submitting}>Cancel</Button>
          <Button variant="primary" size="lg" loading={submitting} disabled={!canSubmit} onClick={() => void handleSubmit()}>
            File dispute
          </Button>
        </div>
      </div>
    </Modal>
  )
}

/**
 * What a card payment costs before the customer leaves for Paystack (card_checkout.py, migration 098): the invoice,
 * ShipX's payment verification fee and Paystack's card fee are shown line by line; the fees are on top, so the
 * shipping company receives the invoice amount.
 */
function CardCheckoutModal({
  session,
  onCancel,
}: {
  session: CardCheckoutSession
  onCancel: () => void
}): JSX.Element {
  const { breakdown } = session
  const verificationFee = Number(breakdown.verification_fee_ngn)
  return (
    <Modal open onClose={onCancel} title="Pay by card" size="sm">
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        <div>
          <Kvp label="Invoice" value={formatNgn(Number(breakdown.invoice_ngn))} />
          {verificationFee > 0 && <Kvp label="Payment verification fee" value={formatNgn(verificationFee)} />}
          <Kvp label="Card fee (Paystack)" value={formatNgn(Number(breakdown.card_fee_ngn))} />
          <Kvp
            label="Total to pay"
            divider={false}
            value={<strong data-testid="card-total">{formatNgn(Number(breakdown.total_ngn))}</strong>}
          />
        </div>
        <p className={styles.fieldHint}>
          Paying by instant bank transfer costs less: it has no card fee.
        </p>
        <div className={styles.dialogActions}>
          <Button variant="ghost" size="lg" onClick={onCancel}>Cancel</Button>
          <Button variant="accent" size="lg" onClick={() => window.location.assign(session.authorization_url)}>
            Continue to Paystack
          </Button>
        </div>
      </div>
    </Modal>
  )
}

export function MyBillingDetail(): JSX.Element {
  const { id } = useParams<{ id: string }>()
  const location = useLocation()
  const navigate = useNavigate()

  // Router state from MyBilling seeds the first paint; the record itself lives
  // at billingKeys.detail(id), the same cache slot the staff BillingDetail uses,
  // so a mutation on either side is seen by both.
  const stateBilling = (location.state as { billing?: Billing } | null)?.billing ?? null
  const {
    data: billing = null,
    isLoading,
    error: loadError,
  } = useQuery({
    queryKey: billingKeys.detail(id ?? ''),
    queryFn: () => billingApi.get(id!),
    enabled: !!id,
    ...(stateBilling ? { initialData: stateBilling } : {}),
    staleTime: STALE_30S,
  })
  // Names this invoice in the breadcrumb once loaded (FD-46).
  useBreadcrumbLabel(billing?.invoice_number)
  // This invoice's refunds (CU-09), and the one waiting for the customer's answer, if any (JD-3).
  const { data: refundPage, error: refundError } = useMyRefunds(id)
  const refunds = refundPage?.data ?? []
  const waitingRefund = refunds.find((r) => r.awaiting_customer)

  const [payLoading, setPayLoading] = useState(false)
  const [payError, setPayError] = useState<string | null>(null)
  const [cardCheckout, setCardCheckout] = useState<CardCheckoutSession | null>(null)
  const [dvaLoading, setDvaLoading] = useState(false)
  const [dvaQuote, setDvaQuote] = useState<Awaited<ReturnType<typeof billingApi.getDvaQuote>> | null>(null)
  const [invoiceLoading, setInvoiceLoading] = useState(false)

  // Customers pay by instant bank transfer (DVA) or card only (owner's decision 2026-12-06): `enabled` says whether the
  // tenant is accepting payments that way, and both channels go through Paystack so ODUM's fee is never bypassed.
  const { paystackConfig, branding } = usePaymentConfig()
  const paymentsOpen = paystackConfig?.enabled === true

  const claimsKey = [...billingKeys.detail(id ?? ''), 'payment-claims']
  const { data: claims = [] } = useQuery({
    queryKey: claimsKey,
    queryFn: () => paymentClaimApi.listForBilling(id!),
    enabled: !!id,
    staleTime: STALE_30S,
  })

  const error = loadError
    ? loadError instanceof ApiError && loadError.status === 404
      ? 'Billing record not found.'
      : loadError instanceof ApiError
        ? loadError.message
        : 'Could not load this billing record.'
    : null

  // The branded invoice PDF (FD-39), not the data export; feedback while it is prepared and if it fails (FD-44).
  async function handleDownloadInvoice(): Promise<void> {
    if (!billing) return
    setInvoiceLoading(true)
    try {
      await runDocument('your invoice', () => billingApi.invoicePdf(billing.id))
    } finally {
      setInvoiceLoading(false)
    }
  }

  async function handleCopyText(label: string, value: string): Promise<void> {
    try {
      await navigator.clipboard.writeText(value)
      toast.success(`${label} copied`)
    } catch {
      toast.error(`Could not copy ${label.toLowerCase()}`)
    }
  }

  async function handleGetDvaQuote(): Promise<void> {
    if (!billing) return
    setDvaLoading(true)
    setPayError(null)
    try {
      const quote = await billingApi.getDvaQuote([billing.id])
      setDvaQuote(quote)
    } catch (err) {
      setPayError(err instanceof ApiError ? err.message : 'Could not generate instant transfer account.')
    } finally {
      setDvaLoading(false)
    }
  }

  // B12 — Paystack hosted checkout. The redirect is UX only; the webhook is
  // the source of truth, so PaymentSuccess honestly says "being confirmed".
  async function handlePayOnline(): Promise<void> {
    if (!billing) return
    setPayLoading(true)
    setPayError(null)
    try {
      const callbackUrl = `${window.location.origin}/my-billing/${billing.id}/payment-success`
      // The fees are on top of the invoice, so the customer sees the total before leaving for Paystack.
      setCardCheckout(await billingApi.initializePayment(billing.id, callbackUrl))
    } catch (err) {
      setPayError(err instanceof ApiError ? err.message : 'Could not start the payment. Try again, or pay by instant bank transfer.')
    } finally {
      setPayLoading(false)
    }
  }
  const [showDispute, setShowDispute] = useState(false)
  const [disputeFiled, setDisputeFiled] = useState(false)

  if (isLoading && !billing) return <PageSkeleton kind="detail" label="Loading the page" />
  if (error && !billing) return (
    <div className={styles.page}>
      <PageHeader title="Invoice" />
      <Banner variant="error">{error ?? 'Not found.'}</Banner>
    </div>
  )
  if (!billing) return <></>

  // What can still be paid here, from the server (CU-03): 0 when cancelled, waived, settled, or carried over to
  // another invoice (CU-08). The raw balance (`outstanding_ngn`) stays on those, so it only feeds the overpayment note.
  const outstanding = Number(billing.amount_due_ngn ?? 0)
  const balance = Number(billing.outstanding_ngn)
  const isPaid = billing.payment_status === 'paid' || billing.payment_status === 'overpaid'
  const isCancelled = billing.payment_status === 'cancelled'
  const movedTo = billing.carried_over_to ?? null
  const needsPayment = outstanding > 0
  const pendingClaim = claims.find((c) => c.status === 'pending') ?? null
  const latestClaim = claims[0] ?? null

  return (
    <>
      <DetailPage
        header={
          <PageHeader
            title={billing.invoice_number ? `Invoice ${billing.invoice_number}` : 'Invoice'}
            status={
              <StatusBadge kind="invoice" status={billing.payment_status} audience="customer" />
            }
            meta={[
              billing.container_number && (
                <>
                  Container <Mono>{billing.container_number}</Mono>
                </>
              ),
              billing.billed_at && `Billed ${formatDate(billing.billed_at)}`,
            ]}
            // The next step is paying (FD-22): it leads, and on a phone it is the bar at the bottom of the screen. It
            // gets the instant transfer account, the cheaper way to pay. Not while a bank-transfer claim is pending,
            // which would invite a second payment.
            primary={
              needsPayment &&
              paymentsOpen &&
              !pendingClaim && (
                <Button
                  variant="accent"
                  loading={dvaLoading}
                  onClick={() => {
                    document.getElementById('pay-now')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
                    if (!dvaQuote) void handleGetDvaQuote()
                  }}
                >
                  Pay {formatNgn(outstanding)}
                </Button>
              )
            }
            // A refund opens on its own (an overpayment, a CBM correction); the customer only answers it (JD-3), so
            // the action is offered only while one waits. The old free-amount request always failed (CU-05).
            more={
              waitingRefund
                ? [
                    {
                      label: 'Choose how to get your refund',
                      icon: 'refresh',
                      onSelect: () => navigate(`/my-refunds/${waitingRefund.id}`),
                    },
                  ]
                : []
            }
            moreLabel="More invoice actions"
            // The server decides (JD-8): a paid invoice stays disputable for the tenant's window after its date.
            actions={
              billing.can_dispute_cbm === true &&
              !disputeFiled && (
                <Button variant="secondary" onClick={() => setShowDispute(true)}>
                  Dispute CBM
                </Button>
              )
            }
          />
        }
        notices={
          <>
            {payError && (
              <Banner variant="error" title="Couldn't start the payment">
                {payError}
              </Banner>
            )}
            {isCancelled && (
              <Banner variant="info" title="This invoice was cancelled">
                Nothing is due on it.
              </Banner>
            )}
            {movedTo && (
              <Banner variant="info" title="This balance was moved">
                What you owed on this invoice was added to{' '}
                <Link to={`/my-billing/${movedTo.billing_id}`}>
                  {movedTo.invoice_number ? `invoice ${movedTo.invoice_number}` : 'a newer invoice'}
                </Link>
                . Pay it there.
              </Banner>
            )}
            {(disputeFiled || billing._active_disputes.length > 0) && (
              <Banner variant="info" title="CBM dispute open">
                Your dispute is with our team — we acknowledge within 24 hours and re-measure. We&apos;ll
                message you when we start checking and when it is decided, and the outcome shows here.
              </Banner>
            )}
            <RefundWaitingBanner refunds={refunds} />
            {isPaid && balance < 0 && refunds.length === 0 && (
              <Banner variant="info" title="Overpayment">
                You have overpaid by {formatNgn(Math.abs(balance))}. A refund or credit will be
                arranged by our team.
              </Banner>
            )}
          </>
        }
        // The totals, once (FD-19): they were three stat cards above a breakdown that repeated them.
        aside={
          <Section title="Summary">
            <Kvp
              label="Total due"
              value={isCancelled ? 'Cancelled' : <Mono>{formatNgn(billing.total_due_ngn)}</Mono>}
            />
            <Kvp label="Paid" value={<Mono>{formatNgn(billing.total_paid_ngn)}</Mono>} />
            <Kvp
              label="Outstanding"
              value={
                isCancelled ? (
                  'Cancelled'
                ) : (
                  <Mono color={outstanding > 0 ? 'var(--color-error)' : 'var(--color-success)'}>
                    {formatNgn(outstanding)}
                  </Mono>
                )
              }
            />
          </Section>
        }
      >
        <ReleaseNoteCard containerId={billing.container_id} />
        {billing.dispute_outcome && !disputeFiled && <DisputeOutcomeCard outcome={billing.dispute_outcome} />}
        <Section
          title="Invoice breakdown"
          action={
            <Button
              variant="secondary"
              size="sm"
              loading={invoiceLoading}
              onClick={() => void handleDownloadInvoice()}
            >
              Download invoice
            </Button>
          }
        >
          {/* The same breakdown staff read (FD-19). */}
          <InvoiceBreakdown billing={billing} />
        </Section>
        {refundError && (
          <Banner variant="warning" title="Could not load refunds">
            {refundError instanceof ApiError ? refundError.message : 'Refunds for this invoice could not be loaded right now.'}
          </Banner>
        )}
        <RefundList refunds={refunds} hideSource />
        {needsPayment && (
          <div id="pay-now">
          <Section title="Pay now" sub={`${formatNgn(outstanding)} outstanding`}>
            {/* A pending bank-transfer claim means money may already be on its
                way — showing "Pay online" / bank-transfer instructions here too
                would openly invite a second, real payment on top of it. Ground-
                truth gap found live: the outstanding amount and "Pay online"
                stayed fully active and clickable even after the customer had
                already told us they'd paid, with nothing on the page saying so. */}
            {pendingClaim ? (
              <Banner variant="warning" title="Payment submitted — awaiting confirmation">
                You told us you sent {formatNgn(pendingClaim.amount_ngn)} on{' '}
                {formatDate(pendingClaim.submitted_at)} (evidence: {pendingClaim.evidence_file_name}
                ). Staff will confirm it against your evidence shortly — the outstanding balance
                above will update automatically once they do. To avoid a duplicate payment, "Pay
                online" is disabled while this claim is pending.
              </Banner>
            ) : (
              <>
                {latestClaim?.status === 'rejected' && (
                  <div className={styles.sectionGap}>
                    <Banner variant="error" title="Your last payment claim was rejected">
                      {latestClaim.rejection_reason ?? 'Contact your shipping company for details.'}{' '}
                      You can pay by instant bank transfer or card below.
                    </Banner>
                  </div>
                )}
                {!paymentsOpen && (
                  <Banner variant="warning" title="Payment isn't available yet">
                    {branding?.display_name?.trim() || 'Your shipping company'} hasn&apos;t set up instant bank
                    transfer yet. Contact them to pay this invoice.
                  </Banner>
                )}
                {/* A payment made straight to the company is recorded by its staff (canRecordPayment), never blocked. */}
                <p className={styles.fieldHint}>
                  Already paid {branding?.display_name?.trim() || 'your shipping company'} directly? Their staff will
                  record it and this invoice will update.
                </p>
                <div className={styles.paymentOptions}>
                  {/* Instant verified bank transfer (DVA): the main way to pay. */}
                  {paymentsOpen && (
                    <div className={styles.paymentOption}>
                      <p className={styles.paymentOptionTitle}>Instant verified transfer (DVA)</p>
                      <p className={styles.paymentOptionDesc}>
                        Transfer to your dedicated virtual account for instant verification and automatic QR release note delivery.
                      </p>
                      {dvaQuote ? (
                        <div className={styles.bankDetails}>
                          <p style={{ margin: '0 0 var(--space-2)', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                            Verified ShipX instant-release account for{' '}
                            <strong>{branding?.display_name?.trim() || 'your shipping company'}</strong> — transfer the exact
                            total below so your payment confirms automatically and unlocks your QR Release Note.
                          </p>
                          <strong>Bank:</strong> {dvaQuote.bank_name}<br />
                          <strong>Account number:</strong> <Mono>{dvaQuote.account_number}</Mono>{' '}
                          <Button
                            variant="ghost"
                            size="sm"
                            icon="copy"
                            onClick={() => void handleCopyText('Account number', dvaQuote.account_number)}
                          >
                            Copy account
                          </Button><br />
                          <strong>Account name:</strong> {dvaQuote.account_name}<br />
                          <strong>Invoice subtotal:</strong> {formatNgn(dvaQuote.invoice_subtotal_ngn)}<br />
                          <strong>Verification fee:</strong> {formatNgn(dvaQuote.verification_fee_ngn)}<br />
                          <strong>Transfer exact total:</strong> <Mono>{formatNgn(dvaQuote.total_to_transfer_ngn)}</Mono>{' '}
                          <Button
                            variant="ghost"
                            size="sm"
                            icon="copy"
                            onClick={() => void handleCopyText('Exact total', dvaQuote.total_to_transfer_ngn)}
                          >
                            Copy total
                          </Button>
                          <p className={styles.fieldHint}>
                            This account number stays yours. A transfer made without a new quote pays your oldest
                            unpaid invoices first, less the verification fee; anything left over is queued as credit
                            for your next invoice once reviewed.
                          </p>
                        </div>
                      ) : (
                        <Button variant="primary" loading={dvaLoading} onClick={() => void handleGetDvaQuote()}>
                          Get instant transfer account
                        </Button>
                      )}
                    </div>
                  )}

                  {/* Card — Paystack hosted checkout, the fees on top (card_checkout.py) */}
                  {paymentsOpen && (
                    <div className={styles.paymentOption}>
                      <p className={styles.paymentOptionTitle}>Pay online</p>
                      <p className={styles.paymentOptionDesc}>
                        Card, transfer, or USSD payment via Paystack. A payment verification fee and the
                        card fee are added; you see the total before you're taken to the secure checkout page.
                      </p>
                      <Button
                        variant="accent"
                        loading={payLoading}
                        onClick={() => void handlePayOnline()}
                      >
                        Pay {formatNgn(outstanding)} online
                      </Button>
                      <p className={styles.fieldHint}>
                        {billing.released_with_outstanding
                          ? 'Payments are confirmed automatically and your balance updates right away.'
                          : 'Payments are confirmed automatically — your release note is issued once settled.'}
                      </p>
                    </div>
                  )}

                </div>
              </>
            )}
          </Section>
          </div>
        )}
        {/* Payment history: the same table staff see (FD-13). */}
        <PaymentsTable payments={billing.payments} title="Payment history" />
      </DetailPage>
      {cardCheckout && <CardCheckoutModal session={cardCheckout} onCancel={() => setCardCheckout(null)} />}
      {showDispute && (
        <CbmDisputeModal
          billing={billing}
          onCancel={() => setShowDispute(false)}
          onSuccess={() => {
            setShowDispute(false)
            setDisputeFiled(true)
          }}
        />
      )}
    </>
  )
}
