/**
 * The customer's refunds as cards (journey audit CU-09): every refund opened for them, its status, and the ones that
 * wait for their answer (JD-3) first. Used on an invoice (that invoice's refunds) and in Billing (all of them,
 * compensation from claims included).
 */

import type { JSX } from 'react'
import { Link } from 'react-router-dom'
import type { Refund } from '../../api/refunds'
import { refundAmount, refundTypeLabel } from '../../api/refundsRules'
import { Banner, Icon, Mono, StatusBadge } from '../../design/components'
import { formatDate, formatNgn } from '../../lib/format'
import { Section } from '../../shell/Section'
import styles from './customer.module.css'

export interface RefundListProps {
  refunds: readonly Refund[]
  /** Leave out the "for" line, e.g. on the invoice the refunds belong to. */
  hideSource?: boolean
}

function sourceLine(refund: Refund): string | null {
  if (refund.billing_id) return refund.invoice_number ? `Invoice ${refund.invoice_number}` : 'For an invoice'
  if (refund.damage_claim_id) return refund.claim_reference ? `Claim ${refund.claim_reference}` : 'For a claim'
  if (refund.missing_item_id || refund.refund_type === 'missing_item') {
    return refund.missing_item_reference ? `Missing item ${refund.missing_item_reference}` : 'Missing item'
  }
  if (refund.seized_item_id || refund.refund_type === 'seized_item') {
    return refund.seized_item_reference ? `Seized item ${refund.seized_item_reference}` : 'Seized item'
  }
  return null
}

/**
 * The banner that sends the customer to a refund waiting for their answer (JD-3); nothing when none waits. Goes in the
 * page's notices, beside its other banners.
 */
export function RefundWaitingBanner({ refunds }: { refunds: readonly Refund[] }): JSX.Element | null {
  const first = refunds.find((r) => r.awaiting_customer)
  if (!first) return null
  return (
    <Banner variant="info" title="A refund is waiting for your answer">
      You are owed <Mono>{formatNgn(refundAmount(first))}</Mono>. Choose credit on your next invoice or a transfer to
      your bank account. <Link to={`/my-refunds/${first.id}`}>Choose how to get it back</Link>
    </Banner>
  )
}

/** The refunds section, waiting ones first; renders nothing when there are none. */
export function RefundList({ refunds, hideSource = false }: RefundListProps): JSX.Element | null {
  if (refunds.length === 0) return null
  const waiting = refunds.filter((r) => r.awaiting_customer)
  const ordered = [...waiting, ...refunds.filter((r) => !r.awaiting_customer)]

  return (
    <Section title="Refunds" sub={waiting.length > 0 ? `${waiting.length} waiting for your answer` : undefined}>
      <div className={styles.cardList}>
        {ordered.map((refund) => {
          const source = hideSource ? null : sourceLine(refund)
          return (
            <Link
              key={refund.id}
              to={`/my-refunds/${refund.id}`}
              className={styles.card}
              aria-label={`Open ${refundTypeLabel(refund.refund_type).toLowerCase()} of ${formatNgn(refundAmount(refund))}`}
            >
              <div className={styles.cardLeft}>
                <p className={styles.cardTitle}>
                  <Mono>{formatNgn(refundAmount(refund))}</Mono>
                </p>
                <div className={styles.cardMeta}>
                  <span>{refundTypeLabel(refund.refund_type)}</span>
                  {source && <span>· {source}</span>}
                  <span>· Opened {formatDate(refund.created_at)}</span>
                </div>
              </div>
              <div className={styles.cardTrailing}>
                {refund.awaiting_customer ? (
                  <strong>Answer needed</strong>
                ) : (
                  <StatusBadge kind="refund" status={refund.status} audience="customer" />
                )}
                <Icon name="chevright" size={16} color="var(--color-ink-4)" />
              </div>
            </Link>
          )
        })}
      </div>
    </Section>
  )
}
