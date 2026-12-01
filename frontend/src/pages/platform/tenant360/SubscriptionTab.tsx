/**
 * Tenant 360 → Subscription and invoices (platform audit Phase 4a, C-13; Phase 4b, C-04, C-14; decisions D1, D8, D10).
 *
 * The plan version the tenant is on (it keeps its version and price until moved), its renewal date and monthly amount,
 * and the invoices the platform has raised outside ShipX and recorded here: record one (amount in the currency
 * actually billed), mark it paid with the date and a reference, or void one raised in error. The tenant sees the same
 * invoices on its Plan page.
 *
 * Phase 4b: a trial shows its end date and the reminders sent, and can be converted to paid or extended (an expired
 * one too; either lifts its trial-ended suspension). Each overdue invoice shows how far the chase has gone (reminders
 * at 1, 7 and 14 days, then a proposed suspension), and "Propose suspension" asks a second admin to suspend the
 * tenant for non-payment now.
 */
import { useState, type JSX } from 'react'
import { ApiError } from '../../../api/client'
import { describeOutcome, isProtectedOutcome } from '../../../api/platformSecurity'
import { platformRevenueApi, type DunningSettlement, type SubscriptionInvoice, type TenantSubscription } from '../../../api/platformRevenue'
import type { Tenant } from '../../../api/tenantManagement'
import { Banner, Button, Card, ConfirmDialog, DateField, EmptyState, Field, Kvp, Modal, Select, StatusBadge, Table } from '../../../design/components'
import { toast } from '../../../design/toast'
import { useTenantSubscription } from '../../../hooks/usePlatformRevenue'
import { useCanPlatform } from '../../../hooks/usePlatformSecurity'
import { dunningText, REMINDER_STAGES } from '../../../lib/dunning'
import { formatDate, formatDateTime, formatMinor, isoDateOffset } from '../../../lib/format'
import { SectionHead } from '../../../shell/SectionHead'
import styles from '../admin.module.css'

const CURRENCIES = ['USD', 'NGN']
/** The follow-up line for a toast after paying or voiding: what happened to the chase. */
function settlementNote(dunning: DunningSettlement | null | undefined): string | undefined {
  if (!dunning) return undefined
  if (dunning.suspended_for_non_payment) return 'The tenant is still suspended for non-payment. Lift it from the header when you are ready.'
  if (dunning.suspension_cancelled) return 'The scheduled non-payment suspension was cancelled.'
  if (dunning.proposal_withdrawn) return 'The suspension proposal was withdrawn.'
  return undefined
}

function RecordInvoiceModal({ tenantId, defaultMinor, onClose }: { tenantId: string; defaultMinor: number; onClose: () => void }): JSX.Element {
  const [periodStart, setPeriodStart] = useState('')
  const [periodEnd, setPeriodEnd] = useState('')
  const [amount, setAmount] = useState(defaultMinor ? (defaultMinor / 100).toFixed(2) : '')
  const [currency, setCurrency] = useState('USD')
  const [due, setDue] = useState(isoDateOffset(14))
  const [notes, setNotes] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const amountMinor = Math.round(Number(amount) * 100)
  const ready = Boolean(periodStart && periodEnd && due && amount) && Number.isFinite(amountMinor) && amountMinor >= 0

  async function save(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      const invoice = await platformRevenueApi.recordInvoice(tenantId, {
        period_start: periodStart,
        period_end: periodEnd,
        amount_minor: amountMinor,
        currency,
        due_at: due,
        ...(notes.trim() ? { notes: notes.trim() } : {}),
      })
      toast.success(`Invoice ${invoice.number} recorded`)
      onClose()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The invoice was not recorded.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title="Record an invoice"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" loading={saving} disabled={!ready} onClick={() => void save()}>
            Record invoice
          </Button>
        </>
      }
    >
      <p style={{ marginTop: 0, fontSize: 'var(--text-sm)' }}>
        An invoice you have sent the tenant from your accounting system. ShipX numbers it and shows it on the tenant&apos;s Plan
        page.
      </p>
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Not recorded">
            {error}
          </Banner>
        </div>
      )}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 'var(--space-3)' }}>
        <DateField label="Period from" value={periodStart} onChange={(e) => setPeriodStart(e.target.value)} />
        <DateField label="Period to" value={periodEnd} onChange={(e) => setPeriodEnd(e.target.value)} />
        <Field label="Amount" type="number" value={amount} onChange={(e) => setAmount(e.target.value)} />
        <Select label="Currency billed" value={currency} onChange={(e) => setCurrency(e.target.value)} options={CURRENCIES.map((c) => ({ value: c, label: c }))} />
        <DateField label="Due" value={due} onChange={(e) => setDue(e.target.value)} />
      </div>
      <Field label="Notes" optional multiline rows={2} maxLength={1000} value={notes} onChange={(e) => setNotes(e.target.value)} />
    </Modal>
  )
}

function MarkPaidModal({ tenantId, invoice, onClose }: { tenantId: string; invoice: SubscriptionInvoice; onClose: () => void }): JSX.Element {
  const [paidAt, setPaidAt] = useState(isoDateOffset(0))
  const [reference, setReference] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function save(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      const paid = await platformRevenueApi.markInvoicePaid(tenantId, invoice.id, {
        paid_at: paidAt,
        ...(reference.trim() ? { payment_reference: reference.trim() } : {}),
      })
      toast.success(`Invoice ${invoice.number} marked paid`, settlementNote(paid.dunning))
      onClose()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The invoice was not updated.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={`Mark ${invoice.number} paid`}
      size="sm"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" loading={saving} disabled={!paidAt} onClick={() => void save()}>
            Mark paid
          </Button>
        </>
      }
    >
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Not updated">
            {error}
          </Banner>
        </div>
      )}
      <DateField label="Paid on" value={paidAt} onChange={(e) => setPaidAt(e.target.value)} />
      <Field label="Payment reference" optional maxLength={120} value={reference} onChange={(e) => setReference(e.target.value)} />
    </Modal>
  )
}

function ConvertTrialModal({ tenantId, sub, onClose }: { tenantId: string; sub: TenantSubscription; onClose: () => void }): JSX.Element {
  const [note, setNote] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function save(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      await platformRevenueApi.convertTrial(tenantId, note.trim() ? { note: note.trim() } : {})
      toast.success('Trial converted', sub.status === 'expired' ? 'The trial-ended suspension was lifted.' : undefined)
      onClose()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The trial was not converted.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title="Convert to a paid plan"
      size="sm"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" loading={saving} onClick={() => void save()}>
            Convert to paid
          </Button>
        </>
      }
    >
      <p style={{ marginTop: 0, fontSize: 'var(--text-sm)' }}>
        {sub.plan_name} at {formatMinor(sub.price_minor, sub.currency)} a {sub.billing_cycle === 'annual' ? 'year' : 'month'}, renewing
        from today. {sub.status === 'expired' ? 'The suspension applied when the trial ended is lifted.' : ''}
      </p>
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Not converted">
            {error}
          </Banner>
        </div>
      )}
      <Field label="Note" optional maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
    </Modal>
  )
}

function ExtendTrialModal({ tenantId, sub, onClose }: { tenantId: string; sub: TenantSubscription; onClose: () => void }): JSX.Element {
  const [endsOn, setEndsOn] = useState(isoDateOffset(14))
  const [reason, setReason] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function save(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      await platformRevenueApi.extendTrial(tenantId, { trial_ends_at: `${endsOn}T23:59:00Z`, reason: reason.trim() })
      toast.success(`Trial now ends ${formatDate(endsOn)}`, sub.status === 'expired' ? 'The trial-ended suspension was lifted.' : undefined)
      onClose()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The trial was not extended.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={sub.status === 'expired' ? 'Restart the trial' : 'Extend the trial'}
      size="sm"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" loading={saving} disabled={!endsOn || !reason.trim()} onClick={() => void save()}>
            Save end date
          </Button>
        </>
      }
    >
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Not extended">
            {error}
          </Banner>
        </div>
      )}
      <DateField label="Trial ends on" value={endsOn} onChange={(e) => setEndsOn(e.target.value)} helper="At the end of the day, UTC" />
      <Field label="Reason" maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
    </Modal>
  )
}

export function SubscriptionTab({ tenant }: { tenant: Pick<Tenant, 'id' | 'status' | 'slug' | 'company_name'> }): JSX.Element {
  const query = useTenantSubscription(tenant.id)
  const canEdit = useCanPlatform('plans')
  const canSuspend = useCanPlatform('tenant_lifecycle')
  const [recording, setRecording] = useState(false)
  const [converting, setConverting] = useState(false)
  const [extending, setExtending] = useState(false)
  const [proposing, setProposing] = useState(false)
  const [proposeError, setProposeError] = useState<string | null>(null)
  const [paying, setPaying] = useState<SubscriptionInvoice | null>(null)
  const [voiding, setVoiding] = useState<SubscriptionInvoice | null>(null)
  const [busy, setBusy] = useState(false)
  const [voidError, setVoidError] = useState<string | null>(null)
  const sub = query.data?.subscription ?? null
  const invoices = query.data?.invoices ?? []
  const error = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load the subscription.') : null
  const overdue = invoices.filter((inv) => inv.state === 'overdue')
  const proposed = overdue.some((inv) => inv.dunning_stage > REMINDER_STAGES)
  const onTrial = sub?.status === 'trialing' || sub?.status === 'expired'

  async function propose(): Promise<void> {
    setBusy(true)
    setProposeError(null)
    try {
      const outcome = await platformRevenueApi.proposeSuspension(tenant.id, { confirm: tenant.slug })
      toast.success(
        outcome.outcome === 'executed' ? 'Suspension scheduled' : 'Suspension sent for approval',
        isProtectedOutcome(outcome) ? describeOutcome(outcome) : undefined,
      )
      setProposing(false)
    } catch (err) {
      setProposeError(err instanceof ApiError ? err.message : 'The suspension was not proposed.')
    } finally {
      setBusy(false)
    }
  }

  async function voidInvoice(): Promise<void> {
    if (!voiding) return
    setBusy(true)
    setVoidError(null)
    try {
      const voided = await platformRevenueApi.voidInvoice(tenant.id, voiding.id)
      toast.success(`Invoice ${voiding.number} voided`, settlementNote(voided.dunning))
      setVoiding(null)
    } catch (err) {
      setVoidError(err instanceof ApiError ? err.message : 'The invoice was not voided.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div style={{ display: 'grid', gap: 'var(--space-4)' }}>
      {error && (
        <Banner variant="error" title="Couldn't load">
          {error}
        </Banner>
      )}
      <Card padding="large">
        <SectionHead
          title="Subscription"
          action={
            canEdit && onTrial && tenant.status !== 'offboarded' ? (
              <span style={{ display: 'inline-flex', gap: 'var(--space-2)' }}>
                <Button size="sm" variant="secondary" onClick={() => setExtending(true)}>
                  {sub?.status === 'expired' ? 'Restart trial' : 'Extend trial'}
                </Button>
                <Button size="sm" variant="primary" onClick={() => setConverting(true)}>
                  Convert to paid
                </Button>
              </span>
            ) : undefined
          }
        />
        {sub ? (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 'var(--space-3)', marginTop: 'var(--space-3)' }}>
            <Kvp label="Plan" value={`${sub.plan_name}, version ${sub.version}${sub.on_current_version ? '' : ` (current is ${sub.current_version})`}`} />
            <Kvp label="Price" value={`${formatMinor(sub.price_minor, sub.currency)} / ${sub.billing_cycle === 'annual' ? 'year' : 'month'}`} />
            <Kvp label="Status" value={<StatusBadge kind="subscription" status={sub.status} size="sm" />} />
            {onTrial ? (
              <Kvp
                label={sub.status === 'expired' ? 'Trial ended' : 'Trial ends'}
                value={`${formatDateTime(sub.trial_ends_at)}${sub.status === 'trialing' ? ` · ${sub.trial_reminders_sent} of 2 reminders sent` : ''}`}
              />
            ) : (
              <Kvp label="Renews" value={sub.renews_on ? formatDate(sub.renews_on) : sub.status === 'cancelled' ? `Cancelled ${formatDate(sub.cancelled_at)}` : '—'} />
            )}
            <Kvp label="Since" value={formatDate(sub.converted_at ?? sub.started_at)} />
          </div>
        ) : (
          !query.isLoading && <p style={{ fontSize: 'var(--text-sm)' }}>No subscription yet; the hourly job adds one.</p>
        )}
      </Card>
      <Card padding="none">
        <div className={styles.cardHeader}>
          <SectionHead
            title="Invoices"
            sub="Raised outside ShipX and recorded here"
            action={
              <span style={{ display: 'inline-flex', gap: 'var(--space-2)' }}>
                {canSuspend && tenant.status === 'active' && overdue.length > 0 && !proposed && (
                  <Button size="sm" variant="danger" onClick={() => setProposing(true)}>
                    Propose suspension
                  </Button>
                )}
                {canEdit && tenant.status !== 'offboarded' && (
                  <Button size="sm" variant="primary" icon="plus" onClick={() => setRecording(true)}>
                    Record invoice
                  </Button>
                )}
              </span>
            }
          />
        </div>
        <Table
          columns={[
            { title: 'Invoice' },
            { title: 'Period' },
            { title: 'Amount', align: 'right' },
            { title: 'Due' },
            { title: 'State' },
            { title: 'Chased' },
            { title: 'Actions', align: 'right' },
          ]}
          rows={invoices.map((inv) => ({
            cells: [
              <span key="n">
                {inv.number}
                {inv.payment_reference && (
                  <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>Ref {inv.payment_reference}</span>
                )}
              </span>,
              `${formatDate(inv.period_start)} to ${formatDate(inv.period_end)}`,
              formatMinor(inv.amount_minor, inv.currency),
              inv.paid_at ? `Paid ${formatDate(inv.paid_at)}` : formatDate(inv.due_at),
              <StatusBadge key="s" kind="subscriptionInvoice" status={inv.state} size="sm" />,
              inv.state === 'overdue' ? `${dunningText(inv)} (${inv.days_overdue} days late)` : dunningText(inv),
              canEdit && inv.status === 'issued' ? (
                <span key="a" style={{ display: 'inline-flex', gap: 'var(--space-2)' }}>
                  <Button size="sm" variant="secondary" onClick={() => setPaying(inv)}>
                    Mark paid
                  </Button>
                  <Button size="sm" variant="danger" onClick={() => setVoiding(inv)}>
                    Void
                  </Button>
                </span>
              ) : (
                ''
              ),
            ],
          }))}
          emptyState={<EmptyState compact title="No invoices recorded" icon="file" />}
        />
      </Card>
      {recording && <RecordInvoiceModal tenantId={tenant.id} defaultMinor={sub?.monthly_amount_minor ?? 0} onClose={() => setRecording(false)} />}
      {paying && <MarkPaidModal tenantId={tenant.id} invoice={paying} onClose={() => setPaying(null)} />}
      {converting && sub && <ConvertTrialModal tenantId={tenant.id} sub={sub} onClose={() => setConverting(false)} />}
      {extending && sub && <ExtendTrialModal tenantId={tenant.id} sub={sub} onClose={() => setExtending(false)} />}
      <ConfirmDialog
        open={proposing}
        title={`Suspend ${tenant.company_name} for non-payment?`}
        confirmLabel="Propose suspension"
        cancelLabel="Keep chasing"
        undo="A second admin must approve it first, and it can be cancelled until it starts."
        typeToConfirm={tenant.slug}
        busy={busy}
        error={proposeError}
        onConfirm={() => void propose()}
        onCancel={() => setProposing(false)}
      >
        Another platform admin approves it. The account is then suspended 3 days later, and its admins are told the date.
        Paying the overdue {overdue.length === 1 ? 'invoice' : 'invoices'} before then cancels it.
      </ConfirmDialog>
      <ConfirmDialog
        open={voiding !== null}
        title={`Void ${voiding?.number ?? 'this invoice'}?`}
        confirmLabel="Void invoice"
        cancelLabel="Keep it"
        undo={false}
        busy={busy}
        error={voidError}
        onConfirm={() => void voidInvoice()}
        onCancel={() => setVoiding(null)}
      >
        For an invoice recorded in error. It stays in the list as void and disappears from the tenant&apos;s Plan page.
      </ConfirmDialog>
    </div>
  )
}
