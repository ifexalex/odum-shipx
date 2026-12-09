/**
 * One of the customer's refunds, at /my-refunds/:id (journey audit CU-05 / CU-09, owner decision JD-3).
 *
 * Every refund opens on its own: an overpayment, a CBM correction, or compensation from a claim. While it waits for the
 * customer (`awaiting_customer`), they choose, once, between credit on their next invoice and a transfer to a bank
 * account they name. Afterwards the page shows where the refund stands. The old form here asked for any amount and
 * always failed, because the automatic refund already held the whole overpayment.
 *
 * Security: account_number and account_name are PII. Never log them. They go over HTTPS, are stored encrypted, and are
 * read back masked.
 */

import { useState, type JSX } from 'react'
import { Link, useParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import type { CustomerChoice, Refund } from '../../api/refunds'
import { bankDetailsProblem, refundAmount, refundTypeLabel } from '../../api/refundsRules'
import { Banner, Button, Field, Kvp, Mono, PageSkeleton, RadioGroup, StatusBadge } from '../../design/components'
import { toast } from '../../design/toast'
import { useChooseRefund, useRefund } from '../../hooks/useRefunds'
import { formatDate, formatNgn } from '../../lib/format'
import { useBreadcrumbLabel } from '../../shell/breadcrumbs'
import { PageHeader } from '../../shell/PageHeader'
import { Section } from '../../shell/Section'
import { UnsavedChangesGuard } from '../../shell/UnsavedChangesGuard'
import styles from './customer.module.css'

const ACCOUNT_NUMBER_MESSAGE = 'Enter your 10-digit account number.'

/** What a refund is for, in the customer's terms, linked where they can open it. */
function RefundSource({ refund }: { refund: Refund }): JSX.Element {
  if (refund.billing_id) {
    return (
      <Link to={`/my-billing/${refund.billing_id}`}>
        <Mono>{refund.invoice_number ?? 'Your invoice'}</Mono>
      </Link>
    )
  }
  if (refund.damage_claim_id) {
    return (
      <Link to={`/my-claims/${refund.damage_claim_id}`}>
        <Mono>{refund.claim_reference ?? 'Your claim'}</Mono>
      </Link>
    )
  }
  if (refund.missing_item_id || refund.refund_type === 'missing_item') {
    return refund.missing_item_reference ? <>Missing item <Mono>{refund.missing_item_reference}</Mono></> : <>Missing item</>
  }
  if (refund.seized_item_id || refund.refund_type === 'seized_item') {
    return refund.seized_item_reference ? <>Seized item <Mono>{refund.seized_item_reference}</Mono></> : <>Seized item</>
  }
  return <>—</>
}

function choiceWords(refund: Refund): string {
  if (refund.customer_choice === 'credit_next_shipment') return 'Credit on your next invoice'
  if (refund.customer_choice === 'immediate_refund') {
    const bank = refund.bank_details
    return bank?.account_number ? `Transfer to ${bank.bank_name ?? 'your bank'} ${bank.account_number}` : 'Transfer to your bank'
  }
  return 'Not chosen yet'
}

export function MyRefund(): JSX.Element {
  const { id = '' } = useParams<{ id: string }>()
  const { data: refund, isLoading, error } = useRefund(id)
  const choose = useChooseRefund(id)
  useBreadcrumbLabel(refund ? refundTypeLabel(refund.refund_type) : null)

  const [choice, setChoice] = useState<CustomerChoice>('credit_next_shipment')
  const [bankName, setBankName] = useState('')
  const [accountNumber, setAccountNumber] = useState('')
  const [accountName, setAccountName] = useState('')
  const [showBankProblem, setShowBankProblem] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)

  if (isLoading) return <PageSkeleton kind="detail" label="Loading your refund" />
  if (error || !refund) {
    return (
      <div className={styles.page}>
        <PageHeader title="Refund" />
        <Banner variant="error">{error instanceof ApiError ? error.message : 'Refund not found.'}</Banner>
      </div>
    )
  }

  const toBank = choice === 'immediate_refund'
  const bankProblem = toBank ? bankDetailsProblem({ bankName, accountNumber, accountName }) : null
  const dirty = bankName.trim() !== '' || accountNumber !== '' || accountName.trim() !== ''
  const accountNumberError =
    toBank &&
    ((accountNumber.length > 0 && accountNumber.length !== 10) || (showBankProblem && bankProblem === ACCOUNT_NUMBER_MESSAGE))
      ? ACCOUNT_NUMBER_MESSAGE
      : undefined
  const amount = refundAmount(refund)

  async function handleSubmit(): Promise<void> {
    if (bankProblem) {
      setShowBankProblem(true)
      return
    }
    setSubmitError(null)
    try {
      await choose.mutateAsync({
        customer_choice: choice,
        ...(toBank
          ? { bank_name: bankName.trim(), account_number: accountNumber.trim(), account_name: accountName.trim() }
          : {}),
      })
      toast.success('We have your answer', 'Our accounts team will review your refund.')
    } catch (err) {
      setSubmitError(err instanceof ApiError ? err.message : 'Could not send your answer.')
    }
  }

  return (
    <div className={styles.page}>
      <UnsavedChangesGuard when={!!refund.awaiting_customer && dirty && !choose.isPending}>
        You have not sent your refund details yet.
      </UnsavedChangesGuard>
      <PageHeader
        title={refundTypeLabel(refund.refund_type)}
        status={<StatusBadge kind="refund" status={refund.status} audience="customer" />}
        meta={[`Opened ${formatDate(refund.created_at)}`]}
      />

      {refund.status === 'rejected' && refund.rejection_reason && (
        <div className={styles.banner}>
          <Banner variant="error" title="Not approved">
            {refund.rejection_reason}
          </Banner>
        </div>
      )}

      <Section title="Summary">
        {(() => {
          const showCreditUsed = refund.status === 'applied_as_credit' || (refund.customer_choice === 'credit_next_shipment' && Boolean(refund.amount_approved_ngn))
          const showPayoutRef = Boolean(refund.payout_reference)
          const showPaidOn = Boolean(refund.processed_at)
          return (
            <>
              <Kvp label="Amount" value={<Mono>{formatNgn(amount)}</Mono>} />
              <Kvp label="For" value={<RefundSource refund={refund} />} />
              <Kvp
                label="How you get it"
                value={choiceWords(refund)}
                divider={showCreditUsed || showPayoutRef || showPaidOn}
              />
              {showCreditUsed && (
                <Kvp
                  label="Credit used"
                  value={<Mono>{`${formatNgn(refund.credit_applied_ngn ?? '0')} of ${formatNgn(amount)}`}</Mono>}
                  divider={showPayoutRef || showPaidOn}
                />
              )}
              {showPayoutRef && (
                <Kvp
                  label="Transfer reference"
                  value={<Mono>{refund.payout_reference}</Mono>}
                  divider={showPaidOn}
                />
              )}
              {showPaidOn && <Kvp label="Paid on" value={formatDate(refund.processed_at)} divider={false} />}
            </>
          )
        })()}
      </Section>

      {refund.awaiting_customer && (
        <form
          className={styles.formCard}
          onSubmit={(e) => {
            e.preventDefault()
            if (!choose.isPending) void handleSubmit()
          }}
        >
          <p>
            You are owed <Mono>{formatNgn(amount)}</Mono>. Choose how to get it back. You can answer once; to change it
            afterwards, contact us.
          </p>
          {submitError && <Banner variant="error" title="Not sent">{submitError}</Banner>}
          <RadioGroup
            label="How would you like it?"
            name="refund_choice"
            value={choice}
            onChange={setChoice}
            options={[
              {
                value: 'credit_next_shipment',
                label: 'Credit on my next invoice',
                hint: 'Taken off your next container invoice; anything left over stays as credit for the one after.',
              },
              { value: 'immediate_refund', label: 'Transfer to my bank account', hint: 'Paid once our accounts team approves it.' },
            ]}
          />
          {toBank && (
            <div>
              <Field
                label="Bank"
                name="bank_name"
                required
                autoComplete="off"
                placeholder="e.g. Zenith Bank"
                value={bankName}
                onChange={(e) => setBankName(e.target.value)}
              />
              <Field
                label="Account number"
                name="account_number"
                required
                inputMode="numeric"
                maxLength={10}
                autoComplete="off"
                placeholder="10 digits"
                value={accountNumber}
                onChange={(e) => setAccountNumber(e.target.value.replace(/\D/g, ''))}
                error={accountNumberError}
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
              {showBankProblem && bankProblem && bankProblem !== accountNumberError && (
                <Banner variant="error">{bankProblem}</Banner>
              )}
            </div>
          )}
          <div className={styles.formActions}>
            <Button type="submit" variant="primary" loading={choose.isPending}>
              Send my answer
            </Button>
          </div>
        </form>
      )}
    </div>
  )
}
