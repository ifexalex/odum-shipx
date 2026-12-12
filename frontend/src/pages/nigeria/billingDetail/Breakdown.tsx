import { useState, type JSX } from 'react'
import { billingApi, type Billing } from '../../../api/billing'
import { ApiError } from '../../../api/client'
import { reconciliationApi } from '../../../api/reconciliation'
import { paymentMethodLabel } from '../../../lib/paymentMethods'
import { Banner, Button, Field, Modal, Mono, Table } from '../../../design/components'
import { toast } from '../../../design/toast'
import { formatDate, formatNgn } from '../../../lib/format'
import { Section } from '../../../shell/Section'
import { runDocument } from '../../../lib/documents'

/**
 * The payments recorded against the invoice; nothing when there are none. Staff and customer invoices share it.
 * Columns run date, reference, method, amount (FD-13), then each payment's receipt (FD-43): the date names the row in
 * the phone card.
 */
export function PaymentsTable({
  payments,
  title = 'Payments',
  canRequestReversal = false,
  onReversalRequested,
}: {
  payments: Billing['payments']
  title?: string
  canRequestReversal?: boolean
  onReversalRequested?: () => void
}): JSX.Element | null {
  const [reversalTarget, setReversalTarget] = useState<Billing['payments'][number] | null>(null)
  const [reason, setReason] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  if (payments.length === 0) return null

  async function handleRequestReversal(): Promise<void> {
    if (!reversalTarget || reason.trim().length < 5 || submitting) return
    setSubmitting(true)
    setError(null)
    try {
      await reconciliationApi.requestPaymentReversal(reversalTarget.id, reason.trim())
      toast.success('Reversal requested', 'Submitted for finance manager approval.')
      setReversalTarget(null)
      setReason('')
      onReversalRequested?.()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not request payment reversal.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Section title={title} sub={`${payments.length} ${payments.length === 1 ? 'payment' : 'payments'} recorded`} flush>
      <Table
        columns={[
          { title: 'Confirmed', type: 'date' },
          { title: 'Reference', type: 'reference' },
          { title: 'Method' },
          { title: 'Amount (₦)', type: 'money' },
          { title: 'Receipt', type: 'action' },
        ]}
        rows={payments.map((p) => {
          const isPositive = Number(p.amount_ngn) > 0
          return {
            cells: [
              <span key="date">{formatDate(p.confirmed_at)}</span>,
              <Mono key="ref">{p.payment_reference ?? '—'}</Mono>,
              <span key="method">{paymentMethodLabel(p.payment_method)}</span>,
              <Mono key="amount">{formatNgn(p.amount_ngn)}</Mono>,
              // Proof of payment for each confirmed payment, for staff to hand over and customers to keep (FD-43).
              <div key="receipt" style={{ display: 'flex', gap: 'var(--space-2)', justifyContent: 'flex-end', flexWrap: 'wrap' }}>
                {isPositive && (
                  <Button
                    variant="secondary"
                    size="sm"
                    icon="download"
                    aria-label={`Download receipt for ${formatNgn(p.amount_ngn)} paid ${formatDate(p.confirmed_at)}`}
                    onClick={() => void runDocument('the receipt', () => billingApi.receiptPdf(p.id))}
                  >
                    Receipt
                  </Button>
                )}
                {canRequestReversal && isPositive && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => {
                      setError(null)
                      setReason('')
                      setReversalTarget(p)
                    }}
                  >
                    Request reversal
                  </Button>
                )}
              </div>,
            ],
          }
        })}
      />

      {reversalTarget && (
        <Modal
          open
          onClose={() => setReversalTarget(null)}
          title="Request payment reversal"
          footer={
            <>
              <Button variant="ghost" onClick={() => setReversalTarget(null)} disabled={submitting}>
                Cancel
              </Button>
              <Button
                variant="danger"
                disabled={reason.trim().length < 5 || submitting}
                onClick={() => void handleRequestReversal()}
              >
                {submitting ? 'Submitting…' : 'Submit reversal request'}
              </Button>
            </>
          }
        >
          <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)' }}>
            <Banner variant="warning">
              Reversing {formatNgn(reversalTarget.amount_ngn)} posts a negative ledger entry and recalculates the
              invoice once approved by a Finance Manager or Tenant Admin.
            </Banner>
            {error && <Banner variant="error">{error}</Banner>}
            <Field
              label="Reason for reversal"
              required
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="Explain why this payment must be reversed (min 5 characters)…"
            />
          </div>
        </Modal>
      )}
    </Section>
  )
}
