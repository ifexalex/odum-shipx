import type { JSX } from 'react'
import { Link } from 'react-router-dom'
import type { DisputeOutcome } from '../../api/billing'
import { Kvp, Mono } from '../../design/components'
import { formatCbm, formatDate, formatNgn } from '../../lib/format'
import { Section } from '../../shell/Section'

/**
 * What the customer's CBM dispute decided, on their invoice (journey audit CU-16). Before this the open-dispute banner
 * vanished on resolution and a correction changed the total with no explanation.
 *
 * A correction shows both CBMs, the total before and after, and the `cbm_correction` refund when it left the invoice
 * overpaid (the customer chooses credit or bank on the refund page, JD-3). An unchanged or rejected dispute says the
 * invoiced CBM stands. Staff notes are not sent to the customer.
 */
export function DisputeOutcomeCard({ outcome }: { outcome: DisputeOutcome }): JSX.Element {
  const corrected = outcome.status === 'resolved_adjusted'
  return (
    <Section
      title={corrected ? 'Your CBM was corrected' : 'Your CBM dispute was reviewed'}
      sub={outcome.decided_at ? `Decided ${formatDate(outcome.decided_at)}` : undefined}
    >
      {corrected ? (
        <>
          <Kvp label="Invoiced CBM" value={<Mono>{formatCbm(outcome.original_cbm)}</Mono>} />
          <Kvp label="Corrected CBM" value={<Mono>{formatCbm(outcome.corrected_cbm)}</Mono>} />
          {outcome.total_before_ngn != null && outcome.total_after_ngn != null && (
            <Kvp
              label="Invoice total"
              value={
                <Mono>
                  {formatNgn(outcome.total_before_ngn)} → {formatNgn(outcome.total_after_ngn)}
                </Mono>
              }
            />
          )}
          {outcome.refund && (
            <Kvp
              label="Owed back to you"
              value={
                <>
                  <Mono>{formatNgn(outcome.refund.amount_ngn)}</Mono>{' '}
                  <Link to={`/my-refunds/${outcome.refund.id}`}>See the refund</Link>
                </>
              }
            />
          )}
        </>
      ) : (
        <p>
          We checked the measurement. The invoiced CBM of <Mono>{formatCbm(outcome.original_cbm)}</Mono> stays as it
          is.
        </p>
      )}
    </Section>
  )
}
