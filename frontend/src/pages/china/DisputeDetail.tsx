import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type JSX } from 'react'
import { useParams } from 'react-router-dom'
import { disputeApi, type DisputeDetail as DisputeDetailData, type ResolveCBMDisputeInput } from '../../api/billing'
import { canAcknowledgeDispute, canRepriceDispute, canResolveDispute, isTerminalDisputeStatus } from '../../api/billingRules'
import { ApiError } from '../../api/client'
import { disputeKeys } from '../../api/keys'
import { useSession } from '../../auth/useSession'
import { Banner, Button, Card, Field, Mono, Table, StatusBadge, PageSkeleton, EmptyState } from '../../design/components'
import { STALE_30S } from '../../lib/queryClient'
import { SectionHead } from '../../shell/SectionHead'
import styles from './DisputeDetail.module.css'
import { useBreadcrumbLabel } from '../../shell/breadcrumbs'
import { PageHeader } from '../../shell/PageHeader'
import { formatCbm, formatDate } from '../../lib/format'
import { toast } from '../../design/toast'
import { DetailPage } from '../../shell/DetailPage'
import { nextActionLabel } from '../../design/nextAction'

/** Where the header's "Resolve dispute" takes the reader (FD-23). */
const RESOLVE_ID = 'resolve-dispute'

function AcknowledgePanel({
  dispute,
  canAcknowledge,
  onAcknowledged,
}: {
  dispute: DisputeDetailData
  canAcknowledge: boolean
  onAcknowledged: () => void
}): JSX.Element {
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function acknowledge(): Promise<void> {
    setSubmitting(true)
    setError(null)
    try {
      await disputeApi.acknowledge(dispute.id)
      toast.success('Dispute acknowledged')
      onAcknowledged()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not acknowledge the dispute. Please try again.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div id={RESOLVE_ID} tabIndex={-1} className={styles.resolveAnchor}>
      <Card padding="large">
        <SectionHead
          title="Acknowledge dispute"
          sub="Confirm receipt of the customer's measurement before resolving or adjusting the invoice."
        />
        <div style={{ height: 12 }} />
        {error && (
          <div style={{ marginBottom: 'var(--space-3)' }}>
            <Banner variant="error" title="Could not acknowledge">{error}</Banner>
          </div>
        )}
        {canAcknowledge ? (
          <div className={styles.actions}>
            <Button variant="primary" icon="check" loading={submitting} onClick={() => void acknowledge()}>
              Acknowledge dispute
            </Button>
          </div>
        ) : (
          <Banner variant="info" title="Awaiting acknowledgement">
            Nigeria office staff or a tenant admin must acknowledge this dispute before it can be resolved.
          </Banner>
        )}
      </Card>
    </div>
  )
}

function ResolvePanel({
  dispute,
  canReprice = true,
  onResolved,
}: {
  dispute: DisputeDetailData
  canReprice?: boolean
  onResolved: () => void
}): JSX.Element {
  const [outcome, setOutcome] = useState<'resolved_adjusted' | 'resolved_no_change'>('resolved_no_change')
  const [correctedCbm, setCorrectedCbm] = useState('')
  const [notes, setNotes] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const canSubmit =
    notes.trim().length > 0 && (outcome === 'resolved_no_change' || Number(correctedCbm) > 0)

  async function submit(): Promise<void> {
    setSubmitting(true)
    setError(null)
    try {
      const body: ResolveCBMDisputeInput = { status: outcome, resolution_notes: notes.trim() }
      if (outcome === 'resolved_adjusted') body.corrected_cbm = correctedCbm
      await disputeApi.resolve(dispute.id, body)
      toast.success('Dispute resolved')
      onResolved()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not resolve the dispute. Please try again.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <div id={RESOLVE_ID} tabIndex={-1} className={styles.resolveAnchor}>
    <Card padding="large">
      <SectionHead title="Resolve" sub="Decide whether the billed CBM stands or needs correcting." />
      <div style={{ height: 12 }} />
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Could not resolve">{error}</Banner>
        </div>
      )}
      <div className={styles.outcome}>
        <Button variant={outcome === 'resolved_no_change' ? 'primary' : 'secondary'} onClick={() => setOutcome('resolved_no_change')}>
          No change: CBM stands
        </Button>
        {canReprice && (
          <Button variant={outcome === 'resolved_adjusted' ? 'primary' : 'secondary'} onClick={() => setOutcome('resolved_adjusted')}>
            Adjust CBM
          </Button>
        )}
      </div>
      {!canReprice && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="info">
            Only Finance or an admin can adjust CBM and reprice an invoice.
          </Banner>
        </div>
      )}
      {outcome === 'resolved_adjusted' && (
        <>
          <Field
            label="Corrected CBM"
            name="corrected_cbm"
            type="number"
            required
            placeholder={`Billed: ${formatCbm(dispute.billed_cbm)}`}
            value={correctedCbm}
            onChange={(e) => setCorrectedCbm(e.target.value)}
          />
          {dispute.customer_measured_cbm && (
            <div style={{ marginTop: 'var(--space-1)', marginBottom: 'var(--space-2)' }}>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setCorrectedCbm(dispute.customer_measured_cbm ?? '')}
              >
                Use customer&apos;s {formatCbm(dispute.customer_measured_cbm)} CBM
              </Button>
            </div>
          )}
        </>
      )}
      <Field
        label="Resolution notes"
        name="resolution_notes"
        multiline
        required
        placeholder="Explain the decision…"
        value={notes}
        onChange={(e) => setNotes(e.target.value)}
      />
      <div className={styles.actions}>
        <Button variant="primary" loading={submitting} disabled={!canSubmit} onClick={() => void submit()}>
          Resolve dispute
        </Button>
      </div>
    </Card>
    </div>
  )
}

/**
 * A CBM dispute as China staff see it (audit UX-01).
 *
 * China staff are asked to resolve escalated disputes but may not open invoices, so the invoice page, where Nigeria
 * staff and admins resolve them inline, was closed to them and no screen let them do it. This shows what they
 * need to judge a measurement (what the customer claims, what was billed, the packing-list lines it was summed
 * from) and the resolve action. It carries no amount or payment.
 */
export function DisputeDetail(): JSX.Element {
  const { id } = useParams<{ id: string }>()
  const { session } = useSession()
  const qc = useQueryClient()
  const [acknowledging, setAcknowledging] = useState(false)

  const { data: dispute, isLoading, error } = useQuery({
    queryKey: disputeKeys.detail(id ?? ''),
    queryFn: () => disputeApi.get(id!),
    enabled: !!id,
    staleTime: STALE_30S,
  })
  // Names this record in the breadcrumb once loaded (FD-46).
  useBreadcrumbLabel(dispute?.container_number)

  if (isLoading) return <PageSkeleton kind="detail" label="Loading dispute" />

  if (error || !dispute) {
    return (
      <div className={styles.page}>
        <PageHeader title="CBM dispute" />
        <Banner variant="error" title="Couldn't open this dispute">
          {error instanceof ApiError && error.status === 404 ? 'Dispute not found.' : 'Please try again.'}
        </Banner>
      </div>
    )
  }

  const terminal = isTerminalDisputeStatus(dispute.status)
  const role = session?.role
  const canAck = role ? canAcknowledgeDispute(dispute, role) : false
  const canResolve = role ? canResolveDispute(dispute, role) : !terminal && dispute.status !== 'submitted'
  const totalLineCbm = dispute.lines.reduce((sum, line) => sum + Number(line.cbm), 0)
  const billedCbmValue = dispute.billed_cbm ?? dispute.original_cbm
  const billedNum = billedCbmValue != null ? Number(billedCbmValue) : null
  const claimedNum = dispute.customer_measured_cbm != null ? Number(dispute.customer_measured_cbm) : null
  const varianceCbm =
    billedNum != null && claimedNum != null && Number.isFinite(billedNum) && Number.isFinite(claimedNum)
      ? claimedNum - billedNum
      : null
  const variancePct =
    varianceCbm != null && billedNum && billedNum > 0
      ? (varianceCbm / billedNum) * 100
      : null

  async function handleQuickAcknowledge(): Promise<void> {
    if (!dispute) return
    setAcknowledging(true)
    try {
      await disputeApi.acknowledge(dispute.id)
      toast.success('Dispute acknowledged')
      void qc.invalidateQueries({ queryKey: disputeKeys.detail(dispute.id) })
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : 'Could not acknowledge the dispute.')
    } finally {
      setAcknowledging(false)
    }
  }

  return (
    <DetailPage
      header={
        <PageHeader
          title={
            dispute.container_number ? `CBM dispute on ${dispute.container_number}` : 'CBM dispute'
          }
          status={<StatusBadge kind="dispute" status={dispute.status} />}
          meta={[
            dispute.customer_name,
            dispute.invoice_number,
            `Filed ${formatDate(dispute.submitted_at)}`,
          ]}
          // The next step (FD-23): acknowledge if submitted, or jump straight to the resolve panel.
          primary={
            terminal ? null : dispute.status === 'submitted' && canAck ? (
              <Button
                variant="primary"
                icon="check"
                loading={acknowledging}
                onClick={() => void handleQuickAcknowledge()}
              >
                {nextActionLabel('dispute', 'submitted')}
              </Button>
            ) : canResolve ? (
              <Button
                variant="primary"
                icon="check"
                onClick={() => {
                  const panel = document.getElementById(RESOLVE_ID)
                  panel?.scrollIntoView({ behavior: 'smooth', block: 'start' })
                  panel?.querySelector<HTMLElement>('input, textarea, select, button')?.focus({ preventScroll: true })
                }}
              >
                {nextActionLabel('dispute', 'acknowledged')}
              </Button>
            ) : null
          }
        />
      }
      aside={
        terminal ? (
          <Banner variant="success" title="This dispute is resolved">
            {dispute.resolution_notes ?? 'No further action is needed.'}
          </Banner>
        ) : dispute.status === 'submitted' ? (
          <AcknowledgePanel
            dispute={dispute}
            canAcknowledge={canAck}
            onAcknowledged={() => {
              void qc.invalidateQueries({ queryKey: disputeKeys.detail(dispute.id) })
            }}
          />
        ) : (
          <ResolvePanel
            dispute={dispute}
            canReprice={role ? canRepriceDispute(role) : true}
            onResolved={() => {
              // The central rule for PATCH /v1/billing/disputes/ refreshes the lists; this page's own read is
              // keyed separately, so refresh it too.
              void qc.invalidateQueries({ queryKey: disputeKeys.detail(dispute.id) })
            }}
          />
        )
      }
    >
      <Card padding="large">
        <SectionHead title="Measurement" sub="What the customer claims against what was billed" />
        <div style={{ height: 16 }} />
        <div className={styles.compare}>
          <div className={styles.fact}>
            <span className={styles.factLabel}>Billed CBM</span>
            <span className={styles.factValue}>{formatCbm(billedCbmValue)}</span>
          </div>
          <div className={styles.fact}>
            <span className={styles.factLabel}>Customer measured</span>
            <span className={styles.factValue}>{formatCbm(dispute.customer_measured_cbm)}</span>
          </div>
          {varianceCbm !== null && (
            <div className={styles.fact}>
              <span className={styles.factLabel}>Variance</span>
              <span
                className={styles.factValue}
                style={{
                  color:
                    varianceCbm < 0
                      ? 'var(--color-error)'
                      : varianceCbm > 0
                        ? 'var(--color-info)'
                        : 'var(--color-ink)',
                }}
              >
                {varianceCbm > 0 ? '+' : ''}
                {formatCbm(varianceCbm)}
                {variancePct !== null ? ` (${variancePct > 0 ? '+' : ''}${variancePct.toFixed(1)}%)` : ''}
              </span>
            </div>
          )}
          {dispute.corrected_cbm && (
            <div className={styles.fact}>
              <span className={styles.factLabel}>Corrected CBM</span>
              <span className={styles.factValue}>{formatCbm(dispute.corrected_cbm)}</span>
            </div>
          )}
        </div>
        {dispute.reason && (
          <>
            <div style={{ height: 16 }} />
            <p className={styles.reason}>
              <strong>Customer&apos;s reason:</strong> {dispute.reason}
            </p>
          </>
        )}
        {dispute.resolution_notes && (
          <p className={styles.reason} style={{ marginTop: 'var(--space-2)' }}>
            <strong>Resolution:</strong> {dispute.resolution_notes}
          </p>
        )}
      </Card>

      <Card padding="none">
        <div style={{ padding: 'var(--space-5) var(--space-5)' }}>
          <SectionHead
            title="Packing-list lines"
            sub={`${dispute.lines.length} line${dispute.lines.length === 1 ? '' : 's'} · ${formatCbm(totalLineCbm)} CBM in total`}
          />
        </div>
        <Table
          dense
          cardBreakpoint={640}
          columns={[
            { title: 'List' },
            { title: 'Tag', type: 'reference' },
            { title: 'Description' },
            { title: 'Qty', type: 'number' },
            { title: 'L × W × H (cm)' },
            { title: 'Volume (CBM)', type: 'number' },
          ]}
          rows={dispute.lines.map((line) => ({
            cells: [
              <Mono key="ref">{line.reference ?? '—'}</Mono>,
              <Mono key="tag">{line.carton_tag}</Mono>,
              <span key="desc">{line.description}</span>,
              <span key="qty">
                {line.quantity}
                {line.package_unit ? ` ${line.package_unit}` : ''}
              </span>,
              <Mono key="dims">
                {line.length_cm && line.width_cm && line.height_cm
                  ? `${line.length_cm} × ${line.width_cm} × ${line.height_cm}`
                  : '—'}
              </Mono>,
              <Mono key="cbm">{line.cbm}</Mono>,
            ],
          }))}
          emptyState={
            <EmptyState
              compact
              title="No approved packing-list lines for this customer on this container"
            />
          }
        />
      </Card>
    </DetailPage>
  )
}
