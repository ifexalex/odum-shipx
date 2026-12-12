/**
 * Period Close, Credit/Debit Notes, Nigeria VAT/WHT & 1-Click ERP Export Pack (/finance/close, Phase 5).
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useContext, useState, type JSX } from 'react'
import { ApiError } from '../../api/client'
import {
  financeCloseApi,
  type AccountingPeriod,
  type CreditDebitNote,
  type CreditDebitNoteType,
  type ErpExportFormat,
} from '../../api/financeClose'
import { sessionHasRole } from '../../auth/permissions'
import { SessionContext } from '../../auth/SessionContext'
import {
  Action,
  Banner,
  Button,
  Card,
  EmptyState,
  ErrorState,
  Field,
  Modal,
  Mono,
  Select,
  StatCard,
  StatusBadge,
  Table,
} from '../../design/components'
import { toast } from '../../design/toast'
import { formatDate, formatNgn } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { PageHeader } from '../../shell/PageHeader'
import { SectionHead } from '../../shell/SectionHead'
import { Tabs } from '../../shell/Tabs'
import styles from './finance.module.css'

function currentYm(): string {
  const now = new Date()
  return `${now.getUTCFullYear()}-${String(now.getUTCMonth() + 1).padStart(2, '0')}`
}

const ERP_OPTIONS: { value: ErpExportFormat; label: string }[] = [
  { value: 'quickbooks', label: 'QuickBooks Online (Journal CSV)' },
  { value: 'xero', label: 'Xero (Manual Journal CSV)' },
  { value: 'sage', label: 'Sage Accounting (Nominal CSV)' },
  { value: 'tally', label: 'TallyPrime (Voucher CSV)' },
  { value: 'csv', label: 'Generic Double-Entry CSV' },
]

const NOTE_TYPE_OPTIONS: { value: CreditDebitNoteType; label: string }[] = [
  { value: 'credit_note', label: 'Credit Note (reduces customer balance)' },
  { value: 'debit_note', label: 'Debit Note (additional charge adjustment)' },
]

export function PeriodClosePage(): JSX.Element {
  const sessionCtx = useContext(SessionContext)
  const session = sessionCtx?.session
  const canClose = sessionHasRole(session, 'finance_manager', 'tenant_admin')
  const isTenantAdmin = sessionHasRole(session, 'tenant_admin')
  const qc = useQueryClient()

  const [selectedPeriod, setSelectedPeriod] = useState(currentYm)
  const [erpFormat, setErpFormat] = useState<ErpExportFormat>('quickbooks')
  const [activeTab, setActiveTab] = useState<'periods' | 'notes'>('periods')
  const [exporting, setExporting] = useState(false)

  // Close period modal
  const [closeOpen, setCloseOpen] = useState(false)
  const [closeNotes, setCloseNotes] = useState('')
  const [submitting, setSubmitting] = useState(false)

  // Reopen modal (Tenant Admin only)
  const [reopenTarget, setReopenTarget] = useState<AccountingPeriod | null>(null)
  const [reopenReason, setReopenReason] = useState('')

  // Issue Credit/Debit Note modal
  const [noteOpen, setNoteOpen] = useState(false)
  const [noteType, setNoteType] = useState<CreditDebitNoteType>('credit_note')
  const [noteBillingId, setNoteBillingId] = useState('')
  const [noteAmount, setNoteAmount] = useState('')
  const [noteReason, setNoteReason] = useState('')

  const periodsQ = useQuery({
    queryKey: ['finance', 'periods'],
    queryFn: () => financeCloseApi.listPeriods(),
    staleTime: STALE_30S,
  })

  const taxQ = useQuery({
    queryKey: ['finance', 'tax-summary', selectedPeriod],
    queryFn: () => financeCloseApi.getTaxSummary(selectedPeriod),
    staleTime: STALE_30S,
  })

  const notesQ = useQuery({
    queryKey: ['finance', 'notes', selectedPeriod],
    queryFn: () => financeCloseApi.listNotes({ period: selectedPeriod }),
    staleTime: STALE_30S,
  })

  function invalidateAll(): void {
    void qc.invalidateQueries({ queryKey: ['finance', 'periods'] })
    void qc.invalidateQueries({ queryKey: ['finance', 'tax-summary'] })
    void qc.invalidateQueries({ queryKey: ['finance', 'notes'] })
  }

  async function handleClosePeriod(): Promise<void> {
    setSubmitting(true)
    try {
      await financeCloseApi.closePeriod(selectedPeriod, closeNotes.trim() || undefined)
      toast.success('Accounting period closed', `${selectedPeriod} is now locked against further financial postings.`)
      setCloseOpen(false)
      setCloseNotes('')
      invalidateAll()
    } catch (err) {
      toast.error('Could not close period', err instanceof ApiError ? err.detail : 'Please check period status.')
    } finally {
      setSubmitting(false)
    }
  }

  async function handleReopenPeriod(): Promise<void> {
    if (!reopenTarget || reopenReason.trim().length < 5) return
    setSubmitting(true)
    try {
      await financeCloseApi.reopenPeriod(reopenTarget.period, reopenReason.trim())
      toast.success('Accounting period reopened', `${reopenTarget.period} unlocked with audit reason.`)
      setReopenTarget(null)
      setReopenReason('')
      invalidateAll()
    } catch (err) {
      toast.error('Could not reopen period', err instanceof ApiError ? err.detail : 'Admin privileges required.')
    } finally {
      setSubmitting(false)
    }
  }

  async function handleIssueNote(): Promise<void> {
    if (!noteBillingId.trim() || !noteAmount.trim() || noteReason.trim().length < 3) return
    setSubmitting(true)
    try {
      const created = await financeCloseApi.issueNote({
        note_type: noteType,
        billing_id: noteBillingId.trim(),
        amount_ngn: noteAmount.trim(),
        reason: noteReason.trim(),
      })
      toast.success('Note issued', `${created.note_number} created against invoice.`)
      setNoteOpen(false)
      setNoteBillingId('')
      setNoteAmount('')
      setNoteReason('')
      invalidateAll()
    } catch (err) {
      toast.error('Could not issue note', err instanceof ApiError ? err.detail : 'Check invoice ID and period lock.')
    } finally {
      setSubmitting(false)
    }
  }

  async function handleErpExport(): Promise<void> {
    setExporting(true)
    try {
      await financeCloseApi.exportErpPack(selectedPeriod, erpFormat)
      toast.success('ERP export ready', `Downloaded erp_${erpFormat}_${selectedPeriod}.csv`)
    } catch (err) {
      toast.error('ERP export failed', err instanceof ApiError ? err.detail : 'Could not build export pack.')
    } finally {
      setExporting(false)
    }
  }

  async function handleNotePdf(note: CreditDebitNote): Promise<void> {
    try {
      await financeCloseApi.downloadNotePdf(note.id, note.note_number)
      toast.success('PDF downloaded', note.note_number)
    } catch {
      toast.error('Download failed', `Could not download PDF for ${note.note_number}.`)
    }
  }

  const tax = taxQ.data
  const periods = periodsQ.data?.items ?? []
  const notes = notesQ.data?.items ?? []
  const isSelectedClosed = periods.some((p) => p.period === selectedPeriod && p.status === 'closed')

  return (
    <div className={styles.page}>
      <PageHeader
        title="Period close and ERP export"
        meta="Lock monthly books, review Nigeria VAT/WHT, issue Credit/Debit Notes, and export 1-click ERP journals."
        actions={
          <div className={styles.rowActions}>
            <Field
              label="Accounting month"
              value={selectedPeriod}
              onChange={(e) => setSelectedPeriod(e.target.value)}
              placeholder="YYYY-MM"
            />
            {canClose && !isSelectedClosed && (
              <Button variant="primary" onClick={() => setCloseOpen(true)}>
                Close {selectedPeriod}
              </Button>
            )}
          </div>
        }
      />

      {isSelectedClosed && (
        <Banner variant="warning">
          Period {selectedPeriod} is closed. Financial writes for this month are blocked until a Tenant Admin reopens it.
        </Banner>
      )}

      {taxQ.error ? (
        <ErrorState compact title="Couldn't load Nigeria VAT & WHT summary" error={taxQ.error} onRetry={() => void taxQ.refetch()} />
      ) : (
        <div className={styles.statsGrid}>
          <StatCard
            label="Gross service revenue"
            value={taxQ.isLoading ? '…' : tax ? formatNgn(tax.gross_service_revenue_ngn) : '—'}
            sublabel={tax ? `${tax.invoice_count} invoices in ${tax.period}` : undefined}
          />
          <StatCard
            label="Pass-through customs duty"
            value={taxQ.isLoading ? '…' : tax ? formatNgn(tax.pass_through_customs_duty_ngn) : '—'}
            sublabel="Excluded from VAT base"
          />
          <StatCard
            label="Output VAT (7.5%)"
            value={taxQ.isLoading ? '…' : tax ? formatNgn(tax.output_vat_ngn) : '—'}
            sublabel={tax ? `Taxable base ${formatNgn(tax.taxable_revenue_base_ngn)}` : undefined}
          />
          <StatCard
            label="WHT payable"
            value={taxQ.isLoading ? '…' : tax ? formatNgn(tax.wht_payable_ngn) : '—'}
            sublabel={tax ? `On ${formatNgn(tax.vendor_costs_total_ngn)} vendor costs` : undefined}
          />
        </div>
      )}

      <Card>
        <SectionHead
          title="1-click ERP journal export pack"
          sub="Formula-safe double-entry journals covering sales invoices, receipts/reversals, notes, and container AP."
        />
        <div className={styles.rowActions}>
          <Select
            label="ERP format"
            value={erpFormat}
            onChange={(e) => setErpFormat(e.target.value as ErpExportFormat)}
            options={ERP_OPTIONS}
          />
          <Button variant="primary" loading={exporting} onClick={() => void handleErpExport()}>
            Download {selectedPeriod} pack
          </Button>
        </div>
      </Card>

      <Tabs
        active={activeTab}
        onChange={(v) => setActiveTab(v as 'periods' | 'notes')}
        items={[
          { key: 'periods', label: 'Accounting periods', count: periods.length },
          { key: 'notes', label: 'Credit & Debit Notes', count: notes.length },
        ]}
      />

      {activeTab === 'periods' ? (
        periodsQ.error ? (
          <ErrorState compact title="Couldn't load accounting periods" error={periodsQ.error} onRetry={() => void periodsQ.refetch()} />
        ) : periods.length === 0 ? (
          <EmptyState
            title="No closed periods yet"
            body="All accounting months are open by default. Close a reconciled month to lock postings."
          />
        ) : (
          <Table
            columns={[
              { title: 'Period' },
              { title: 'Status', type: 'status' },
              { title: 'Closed by' },
              { title: 'Last reopen' },
              { title: 'Actions' },
            ]}
            rows={periods.map((r) => ({
              cells: [
                <Mono key="p">{r.period}</Mono>,
                <StatusBadge key="s" kind="accountingPeriod" status={r.status} />,
                <span key="c">{r.closed_at ? `${r.closed_by_name ?? 'Staff'} · ${formatDate(r.closed_at)}` : '—'}</span>,
                <span key="r">{r.reopened_at ? `${r.reopened_by_name ?? 'Admin'} · ${r.reopen_reason ?? ''}` : '—'}</span>,
                <div key="a">
                  {r.status === 'closed' && isTenantAdmin ? (
                    <Action onClick={() => setReopenTarget(r)}>Reopen (Admin)</Action>
                  ) : null}
                </div>,
              ],
            }))}
          />
        )
      ) : (
        <div className={styles.stack}>
          <div className={styles.rowActions}>
            <Button variant="primary" onClick={() => setNoteOpen(true)}>
              Issue Credit / Debit Note
            </Button>
          </div>
          {notesQ.error ? (
            <ErrorState compact title="Couldn't load Credit/Debit Notes" error={notesQ.error} onRetry={() => void notesQ.refetch()} />
          ) : notes.length === 0 ? (
            <EmptyState
              title={`No notes issued in ${selectedPeriod}`}
              body="Issue sequential Credit Notes or Debit Notes to document invoice adjustments."
            />
          ) : (
            <Table
              columns={[
                { title: 'Note #' },
                { title: 'Type', type: 'status' },
                { title: 'Customer' },
                { title: 'Invoice' },
                { title: 'Amount (₦)', type: 'money' },
                { title: 'Issued', type: 'date' },
                { title: 'Actions' },
              ]}
              rows={notes.map((r) => ({
                cells: [
                  <Mono key="num">{r.note_number}</Mono>,
                  <StatusBadge key="type" kind="creditDebitNote" status={r.note_type} />,
                  <span key="cust">{r.customer_name ?? '—'}</span>,
                  <Mono key="inv">{r.invoice_number ?? r.billing_id}</Mono>,
                  <Mono key="amt">{formatNgn(r.amount_ngn)}</Mono>,
                  <span key="dt">{formatDate(r.issued_at)}</span>,
                  <Action key="pdf" onClick={() => void handleNotePdf(r)}>
                    PDF
                  </Action>,
                ],
              }))}
            />
          )}
        </div>
      )}

      {closeOpen && (
        <Modal
          open
          onClose={() => setCloseOpen(false)}
          title={`Close accounting period ${selectedPeriod}`}
          footer={
            <>
              <Button variant="ghost" onClick={() => setCloseOpen(false)} disabled={submitting}>
                Cancel
              </Button>
              <Button variant="primary" loading={submitting} onClick={() => void handleClosePeriod()}>
                Lock period
              </Button>
            </>
          }
        >
          <div className={styles.formStack}>
            <Banner variant="info">
              Closing {selectedPeriod} blocks new payments, reversals, refunds, vendor costs, and Credit/Debit Notes posted to this month. Only a Tenant Admin can reopen it.
            </Banner>
            <Field
              label="Close notes (optional)"
              value={closeNotes}
              onChange={(e) => setCloseNotes(e.target.value)}
              placeholder="Bank statements reconciled and container costs approved"
            />
          </div>
        </Modal>
      )}

      {reopenTarget && (
        <Modal
          open
          onClose={() => setReopenTarget(null)}
          title={`Reopen ${reopenTarget.period} (Tenant Admin)`}
          footer={
            <>
              <Button variant="ghost" onClick={() => setReopenTarget(null)} disabled={submitting}>
                Cancel
              </Button>
              <Button
                variant="primary"
                loading={submitting}
                disabled={reopenReason.trim().length < 5}
                onClick={() => void handleReopenPeriod()}
              >
                Reopen period
              </Button>
            </>
          }
        >
          <div className={styles.formStack}>
            <Field
              label="Audit reason for reopening"
              required
              value={reopenReason}
              onChange={(e) => setReopenReason(e.target.value)}
              placeholder="Late customs duty receipt adjustment required"
            />
          </div>
        </Modal>
      )}

      {noteOpen && (
        <Modal
          open
          onClose={() => setNoteOpen(false)}
          title="Issue Credit or Debit Note"
          footer={
            <>
              <Button variant="ghost" onClick={() => setNoteOpen(false)} disabled={submitting}>
                Cancel
              </Button>
              <Button
                variant="primary"
                loading={submitting}
                disabled={!noteBillingId.trim() || !noteAmount.trim() || noteReason.trim().length < 3}
                onClick={() => void handleIssueNote()}
              >
                Issue note
              </Button>
            </>
          }
        >
          <div className={styles.formStack}>
            <Select
              label="Note type"
              value={noteType}
              onChange={(e) => setNoteType(e.target.value as CreditDebitNoteType)}
              options={NOTE_TYPE_OPTIONS}
            />
            <Field
              label="Billing invoice ID"
              required
              value={noteBillingId}
              onChange={(e) => setNoteBillingId(e.target.value)}
              placeholder="Invoice UUID"
            />
            <Field
              label="Amount (NGN)"
              required
              type="number"
              value={noteAmount}
              onChange={(e) => setNoteAmount(e.target.value)}
              placeholder="50000.00"
            />
            <Field
              label="Reason"
              required
              value={noteReason}
              onChange={(e) => setNoteReason(e.target.value)}
              placeholder="CBM re-measurement credit adjustment"
            />
          </div>
        </Modal>
      )}
    </div>
  )
}
