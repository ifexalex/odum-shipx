/**
 * Container Costs & P&L tab on ContainerDetail (Finance & Admin ONLY — hidden from ops).
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useContext, useState, type JSX } from 'react'
import { ApiError } from '../../api/client'
import {
  COST_CATEGORY_LABELS,
  financePnlApi,
  type ContainerCost,
  type ContainerCostCategory,
  type ContainerCostCurrency,
} from '../../api/financePnl'
import { sessionHasRole } from '../../auth/permissions'
import { SessionContext } from '../../auth/SessionContext'
import {
  Badge,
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
  ToggleSwitch,
} from '../../design/components'
import { toast } from '../../design/toast'
import { formatAmount, formatDate, formatNgn } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { SectionHead } from '../../shell/SectionHead'
import styles from './finance.module.css'

const CATEGORY_OPTIONS = Object.entries(COST_CATEGORY_LABELS).map(([value, label]) => ({ value, label }))
const CURRENCY_OPTIONS: Array<{ value: ContainerCostCurrency; label: string }> = [
  { value: 'NGN', label: 'NGN (₦)' },
  { value: 'USD', label: 'USD ($)' },
  { value: 'RMB', label: 'RMB (¥)' },
]

export function ContainerCostsTab({ containerId }: { containerId: string }): JSX.Element {
  const qc = useQueryClient()
  const session = useContext(SessionContext)?.session ?? null
  const isAdmin = !session || sessionHasRole(session, 'tenant_admin')
  const isFinanceApprover = !session || sessionHasRole(session, 'finance_manager', 'tenant_admin')

  const [addOpen, setAddOpen] = useState(false)
  const [category, setCategory] = useState<ContainerCostCategory>('ocean_freight')
  const [vendorName, setVendorName] = useState('')
  const [description, setDescription] = useState('')
  const [currency, setCurrency] = useState<ContainerCostCurrency>('USD')
  const [amountOriginal, setAmountOriginal] = useState('')
  const [fxRate, setFxRate] = useState('1550')
  const [isPassThrough, setIsPassThrough] = useState(false)
  const [whtRate, setWhtRate] = useState('0')
  const [submitting, setSubmitting] = useState(false)
  const [modalError, setModalError] = useState<string | null>(null)

  const [payTarget, setPayTarget] = useState<ContainerCost | null>(null)
  const [payRef, setPayRef] = useState('')
  const [busyId, setBusyId] = useState<string | null>(null)

  const pnlQuery = useQuery({
    queryKey: ['finance', 'container-pnl', containerId],
    queryFn: () => financePnlApi.getContainerPnl(containerId),
    staleTime: STALE_30S,
  })

  function refresh(): void {
    void qc.invalidateQueries({ queryKey: ['finance', 'container-pnl', containerId] })
    void qc.invalidateQueries({ queryKey: ['finance', 'portfolio-pnl'] })
  }

  async function handleCreateCost(): Promise<void> {
    if (!vendorName.trim() || !description.trim() || !amountOriginal.trim() || submitting) return
    setSubmitting(true)
    setModalError(null)
    try {
      await financePnlApi.createContainerCost(containerId, {
        category,
        vendor_name: vendorName.trim(),
        description: description.trim(),
        currency,
        amount_original: amountOriginal.trim(),
        fx_rate_to_ngn: currency === 'NGN' ? '1' : fxRate.trim() || '1',
        is_pass_through_duty: isPassThrough,
        wht_rate_pct: whtRate.trim() || '0',
      })
      toast.success('Container cost added')
      setAddOpen(false)
      setVendorName('')
      setDescription('')
      setAmountOriginal('')
      setIsPassThrough(false)
      setWhtRate('0')
      refresh()
    } catch (err) {
      setModalError(err instanceof ApiError ? err.message : 'Could not add container cost.')
    } finally {
      setSubmitting(false)
    }
  }

  async function handleApprove(cost: ContainerCost): Promise<void> {
    setBusyId(cost.id)
    try {
      await financePnlApi.approveContainerCost(containerId, cost.id)
      toast.success('Cost approved')
      refresh()
    } catch (err) {
      toast.error('Approval failed', err instanceof ApiError ? err.message : 'Could not approve cost.')
    } finally {
      setBusyId(null)
    }
  }

  async function handleDelete(cost: ContainerCost): Promise<void> {
    setBusyId(cost.id)
    try {
      await financePnlApi.deleteContainerCost(containerId, cost.id)
      toast.success('Draft cost deleted')
      refresh()
    } catch (err) {
      toast.error('Delete failed', err instanceof ApiError ? err.message : 'Could not delete cost.')
    } finally {
      setBusyId(null)
    }
  }

  async function handlePay(): Promise<void> {
    if (!payTarget || payRef.trim().length < 2 || submitting) return
    setSubmitting(true)
    setModalError(null)
    try {
      await financePnlApi.payContainerCost(containerId, payTarget.id, payRef.trim())
      toast.success('Disbursement recorded')
      setPayTarget(null)
      setPayRef('')
      refresh()
    } catch (err) {
      setModalError(err instanceof ApiError ? err.message : 'Could not record disbursement.')
    } finally {
      setSubmitting(false)
    }
  }

  if (pnlQuery.error) {
    return (
      <ErrorState
        compact
        title="Couldn't load container P&L"
        error={pnlQuery.error}
        onRetry={() => void pnlQuery.refetch()}
      />
    )
  }

  const pnl = pnlQuery.data
  const costs = pnl?.costs ?? []
  const previewNgn =
    Number(amountOriginal) > 0
      ? Number(amountOriginal) * (currency === 'NGN' ? 1 : Number(fxRate) || 0)
      : 0

  return (
    <div className={styles.page}>
      <div className={styles.statsGrid}>
        <StatCard
          label="Net revenue"
          value={pnlQuery.isLoading ? '…' : pnl ? formatNgn(pnl.net_revenue_ngn) : '—'}
          sublabel={pnl ? `Billed ${formatNgn(pnl.total_billed_ngn)} · Collected ${formatNgn(pnl.total_collected_ngn)}` : undefined}
        />
        <StatCard
          label="Total costs"
          value={pnlQuery.isLoading ? '…' : pnl ? formatNgn(pnl.total_costs_ngn) : '—'}
          sublabel={pnl ? `Operating ${formatNgn(pnl.operating_costs_ngn)} · Pass-through duty ${formatNgn(pnl.pass_through_duty_ngn)}` : undefined}
        />
        <StatCard
          label="Gross margin"
          value={pnlQuery.isLoading ? '…' : pnl ? formatNgn(pnl.gross_margin_ngn) : '—'}
          sublabel={pnl ? `${pnl.gross_margin_pct}% of net revenue` : undefined}
        />
        <StatCard
          label="Cash margin"
          value={pnlQuery.isLoading ? '…' : pnl ? formatNgn(pnl.cash_margin_ngn) : '—'}
          sublabel="Collected minus approved/paid costs"
        />
      </div>

      <Card>
        <SectionHead
          title="Container expenses (vendor AP)"
          sub="Multi-currency costs converted to NGN with maker-checker approval before disbursement."
          action={
            <Button
              variant="primary"
              size="sm"
              onClick={() => {
                setModalError(null)
                setAddOpen(true)
              }}
            >
              Add cost
            </Button>
          }
        />
        <Table
          columns={[
            { title: 'Date', type: 'date' },
            { title: 'Category' },
            { title: 'Vendor & description' },
            { title: 'Original' },
            { title: 'NGN (₦)', type: 'money' },
            { title: 'Status', type: 'status' },
            { title: 'Actions' },
          ]}
          loading={pnlQuery.isLoading}
          rows={costs.map((c) => {
            const selfApproveBlocked = !isAdmin && Boolean(session?.userId && c.created_by === session.userId)
            const selfPayBlocked = !isAdmin && Boolean(session?.userId && c.approved_by === session.userId)
            return {
              cells: [
                <span key="date">{formatDate(c.incurred_date)}</span>,
                <div key="cat" className={styles.actionRow}>
                  <span>{COST_CATEGORY_LABELS[c.category] ?? c.category}</span>
                  {c.is_pass_through_duty && <Badge variant="info">Pass-through</Badge>}
                </div>,
                <span key="desc">
                  <strong>{c.vendor_name}</strong> — {c.description}
                </span>,
                <Mono key="orig">
                  {c.currency} {formatAmount(c.amount_original)}
                </Mono>,
                <Mono key="ngn">{formatNgn(c.amount_ngn)}</Mono>,
                <StatusBadge key="st" kind="containerCost" status={c.status} />,
                <div key="act" className={styles.actionRow}>
                  {c.status === 'draft' && isFinanceApprover && (
                    <Button
                      size="sm"
                      variant="primary"
                      disabled={busyId === c.id || selfApproveBlocked}
                      title={selfApproveBlocked ? 'Maker-checker: another finance manager or admin must approve.' : undefined}
                      onClick={() => void handleApprove(c)}
                    >
                      Approve
                    </Button>
                  )}
                  {c.status === 'draft' && (
                    <Button
                      size="sm"
                      variant="danger-ghost"
                      disabled={busyId === c.id}
                      onClick={() => void handleDelete(c)}
                    >
                      Delete
                    </Button>
                  )}
                  {c.status === 'approved' && (
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={busyId === c.id || selfPayBlocked}
                      title={selfPayBlocked ? 'Maker-checker: approver cannot record disbursement.' : undefined}
                      onClick={() => {
                        setModalError(null)
                        setPayRef('')
                        setPayTarget(c)
                      }}
                    >
                      Mark paid
                    </Button>
                  )}
                  {c.status === 'paid' && (
                    <Mono>{c.payment_reference ?? 'Paid'}</Mono>
                  )}
                </div>,
              ],
            }
          })}
          emptyState={
            !pnlQuery.isLoading && costs.length === 0 ? (
              <EmptyState compact title="No container expenses recorded yet" />
            ) : undefined
          }
        />
      </Card>

      {addOpen && (
        <Modal
          open
          onClose={() => setAddOpen(false)}
          title="Add container cost"
          footer={
            <>
              <Button variant="ghost" onClick={() => setAddOpen(false)} disabled={submitting}>
                Cancel
              </Button>
              <Button
                variant="primary"
                disabled={!vendorName.trim() || !description.trim() || !amountOriginal.trim() || submitting}
                onClick={() => void handleCreateCost()}
              >
                {submitting ? 'Saving…' : 'Save draft cost'}
              </Button>
            </>
          }
        >
          <div className={styles.modalStack}>
            {modalError && <Banner variant="error">{modalError}</Banner>}
            <Select
              label="Category"
              value={category}
              onChange={(e) => {
                const next = e.target.value as ContainerCostCategory
                setCategory(next)
                if (next === 'customs_duty') setIsPassThrough(true)
              }}
              options={CATEGORY_OPTIONS}
            />
            <Field label="Vendor name" required value={vendorName} onChange={(e) => setVendorName(e.target.value)} placeholder="Maersk / Customs / Clearing agent…" />
            <Field label="Description" required value={description} onChange={(e) => setDescription(e.target.value)} placeholder="40ft ocean freight Guangzhou → Apapa…" />
            <Select
              label="Currency"
              value={currency}
              onChange={(e) => setCurrency(e.target.value as ContainerCostCurrency)}
              options={CURRENCY_OPTIONS}
            />
            <Field label="Amount (original currency)" required type="number" value={amountOriginal} onChange={(e) => setAmountOriginal(e.target.value)} placeholder="2500.00" />
            {currency !== 'NGN' && (
              <Field label={`FX rate (${currency} → NGN)`} required type="number" value={fxRate} onChange={(e) => setFxRate(e.target.value)} placeholder="1550" />
            )}
            {previewNgn > 0 && (
              <Banner variant="info">NGN equivalent: {formatNgn(previewNgn.toFixed(2))}</Banner>
            )}
            <Field label="WHT rate (%)" type="number" value={whtRate} onChange={(e) => setWhtRate(e.target.value)} placeholder="0" />
            <div className={styles.rowActions}>
              <ToggleSwitch
                label="Statutory pass-through customs duty (excluded from VAT base)"
                checked={isPassThrough}
                onChange={setIsPassThrough}
              />
              <span>Statutory pass-through customs duty (excluded from VAT base)</span>
            </div>
          </div>
        </Modal>
      )}

      {payTarget && (
        <Modal
          open
          onClose={() => setPayTarget(null)}
          title="Record vendor disbursement"
          footer={
            <>
              <Button variant="ghost" onClick={() => setPayTarget(null)} disabled={submitting}>
                Cancel
              </Button>
              <Button
                variant="primary"
                disabled={payRef.trim().length < 2 || submitting}
                onClick={() => void handlePay()}
              >
                {submitting ? 'Recording…' : 'Mark as paid'}
              </Button>
            </>
          }
        >
          <div className={styles.modalStack}>
            <Banner variant="info">
              Disbursing {formatNgn(payTarget.amount_ngn)} to {payTarget.vendor_name}.
            </Banner>
            {modalError && <Banner variant="error">{modalError}</Banner>}
            <Field
              label="Bank / transfer reference"
              required
              value={payRef}
              onChange={(e) => setPayRef(e.target.value)}
              placeholder="NIP-20261212-0042…"
            />
          </div>
        </Modal>
      )}
    </div>
  )
}
