/**
 * Tenant 360 → Subscription and invoices (platform audit Phase 4a, C-13; decisions D1 and D10).
 *
 * The plan version the tenant is on (it keeps its version and price until moved), its renewal date and monthly amount,
 * and the invoices the platform has raised outside ShipX and recorded here: record one (amount in the currency
 * actually billed), mark it paid with the date and a reference, or void one raised in error. The tenant sees the same
 * invoices on its Plan page.
 */
import { useState, type JSX } from 'react'
import { ApiError } from '../../../api/client'
import { platformRevenueApi, type SubscriptionInvoice } from '../../../api/platformRevenue'
import type { Tenant } from '../../../api/tenantManagement'
import { Banner, Button, Card, ConfirmDialog, DateField, EmptyState, Field, Kvp, Modal, Select, StatusBadge, Table } from '../../../design/components'
import { toast } from '../../../design/toast'
import { useTenantSubscription } from '../../../hooks/usePlatformRevenue'
import { useCanPlatform } from '../../../hooks/usePlatformSecurity'
import { formatDate, formatMinor, isoDateOffset } from '../../../lib/format'
import { SectionHead } from '../../../shell/SectionHead'
import styles from '../admin.module.css'

const CURRENCIES = ['USD', 'NGN']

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
      await platformRevenueApi.markInvoicePaid(tenantId, invoice.id, { paid_at: paidAt, ...(reference.trim() ? { payment_reference: reference.trim() } : {}) })
      toast.success(`Invoice ${invoice.number} marked paid`)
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

export function SubscriptionTab({ tenant }: { tenant: Pick<Tenant, 'id' | 'status'> }): JSX.Element {
  const query = useTenantSubscription(tenant.id)
  const canEdit = useCanPlatform('plans')
  const [recording, setRecording] = useState(false)
  const [paying, setPaying] = useState<SubscriptionInvoice | null>(null)
  const [voiding, setVoiding] = useState<SubscriptionInvoice | null>(null)
  const [busy, setBusy] = useState(false)
  const [voidError, setVoidError] = useState<string | null>(null)
  const sub = query.data?.subscription ?? null
  const invoices = query.data?.invoices ?? []
  const error = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load the subscription.') : null

  async function voidInvoice(): Promise<void> {
    if (!voiding) return
    setBusy(true)
    setVoidError(null)
    try {
      await platformRevenueApi.voidInvoice(tenant.id, voiding.id)
      toast.success(`Invoice ${voiding.number} voided`)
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
        <SectionHead title="Subscription" />
        {sub ? (
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 'var(--space-3)', marginTop: 'var(--space-3)' }}>
            <Kvp label="Plan" value={`${sub.plan_name}, version ${sub.version}${sub.on_current_version ? '' : ` (current is ${sub.current_version})`}`} />
            <Kvp label="Price" value={`${formatMinor(sub.price_minor, sub.currency)} / ${sub.billing_cycle === 'annual' ? 'year' : 'month'}`} />
            <Kvp label="Status" value={sub.status === 'active' ? 'Active' : `Cancelled ${formatDate(sub.cancelled_at)}`} />
            <Kvp label="Renews" value={sub.renews_on ? formatDate(sub.renews_on) : '—'} />
            <Kvp label="Since" value={formatDate(sub.started_at)} />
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
              canEdit && tenant.status !== 'offboarded' ? (
                <Button size="sm" variant="primary" icon="plus" onClick={() => setRecording(true)}>
                  Record invoice
                </Button>
              ) : undefined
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
