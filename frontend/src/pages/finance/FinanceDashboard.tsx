/**
 * Finance Workbench (/finance) — home screen for accounting_staff & finance_manager (Phase 3).
 *
 * Surfaces:
 *   - Reconciliation Health indicator (pending transfer claims + unapplied DVA receipts + pending reversals)
 *   - Core revenue & collections KPI StatCards
 *   - Unbilled containers queue (<UnbilledQueue />)
 *   - Live recent payments feed with 1-click Daily Cashbook export
 */
import { useQuery } from '@tanstack/react-query'
import { useContext, type JSX } from 'react'
import { useNavigate } from 'react-router-dom'
import { billingApi } from '../../api/billing'
import { billingKeys, reconciliationKeys } from '../../api/keys'
import { reconciliationApi } from '../../api/reconciliation'
import { sessionHasRole } from '../../auth/permissions'
import { SessionContext } from '../../auth/SessionContext'
import {
  Action,
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorState,
  ExportButton,
  Mono,
  StatCard,
  Table,
} from '../../design/components'
import { toast } from '../../design/toast'
import { formatDate, formatNgn } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { PageHeader } from '../../shell/PageHeader'
import { SectionHead } from '../../shell/SectionHead'
import { UnbilledQueue } from '../../shell/UnbilledQueue'
import styles from './finance.module.css'

export function FinanceDashboard(): JSX.Element {
  const navigate = useNavigate()
  const session = useContext(SessionContext)?.session ?? null
  const canApprove = !session || sessionHasRole(session, 'finance_manager', 'tenant_admin')

  const statsQuery = useQuery({
    queryKey: billingKeys.stats(),
    queryFn: billingApi.stats,
    staleTime: STALE_30S,
  })

  const paymentsQuery = useQuery({
    queryKey: billingKeys.recentPayments(10),
    queryFn: () => billingApi.recentPayments(10),
    staleTime: STALE_30S,
  })

  const pendingClaimsQuery = useQuery({
    queryKey: reconciliationKeys.claims({ status: 'pending', limit: 25 }),
    queryFn: () => reconciliationApi.listClaims({ status: 'pending', limit: 25 }),
    staleTime: STALE_30S,
  })

  const openUnappliedQuery = useQuery({
    queryKey: reconciliationKeys.unappliedReceipts({ status: 'open', limit: 25 }),
    queryFn: () => reconciliationApi.listUnappliedReceipts({ status: 'open', limit: 25 }),
    staleTime: STALE_30S,
  })

  const pendingReversalsQuery = useQuery({
    queryKey: reconciliationKeys.reversals({ status: 'pending_approval', limit: 25 }),
    queryFn: () => reconciliationApi.listPaymentReversals({ status: 'pending_approval', limit: 25 }),
    staleTime: STALE_30S,
  })

  const pendingClaimsCount = pendingClaimsQuery.data?.data.length ?? 0
  const openUnappliedCount = openUnappliedQuery.data?.data.length ?? 0
  const pendingReversalsCount = pendingReversalsQuery.data?.data.length ?? 0
  const totalReconItems = pendingClaimsCount + openUnappliedCount + pendingReversalsCount
  const reconLoading =
    pendingClaimsQuery.isLoading || openUnappliedQuery.isLoading || pendingReversalsQuery.isLoading

  const stats = statsQuery.data
  const recentPayments = paymentsQuery.data ?? []

  async function handleExportCashbook(format: 'xlsx' | 'csv'): Promise<void> {
    try {
      await reconciliationApi.exportCashbook({}, format)
      toast.success('Cashbook ready', `Downloaded daily-cashbook.${format}`)
    } catch {
      toast.error('Export failed', 'Could not export the cashbook.')
    }
  }

  return (
    <div className={styles.page}>
      <PageHeader
        title="Finance workbench"
        meta="Collections, reconciliation health, unbilled containers, and recent cash receipts."
        actions={
          <>
            <ExportButton
              formats={['xlsx', 'csv']}
              onExport={(fmt) => handleExportCashbook(fmt as 'xlsx' | 'csv')}
            />
            <Button variant="primary" onClick={() => navigate('/finance/reconciliation')}>
              Open reconciliation
            </Button>
          </>
        }
      />

      <div className={styles.healthBar} data-testid="reconciliation-health">
        <div className={styles.healthLeft}>
          <Badge variant={reconLoading ? 'neutral' : totalReconItems === 0 ? 'success' : 'warning'}>
            {reconLoading ? 'Checking…' : totalReconItems === 0 ? 'Reconciled' : `${totalReconItems} items need action`}
          </Badge>
          <span className={styles.healthTitle}>Reconciliation health</span>
          <span className={styles.healthSub}>
            {pendingClaimsCount} pending claims · {openUnappliedCount} unapplied DVA receipts · {pendingReversalsCount} pending
            reversals
          </span>
        </div>
        <div className={styles.quickLinks}>
          <Action onClick={() => navigate('/finance/reconciliation')}>Review queue</Action>
          <Action onClick={() => navigate('/finance/credit-requests')}>Credit requests</Action>
          <Action onClick={() => navigate('/refunds')}>Refunds</Action>
          {canApprove && <Action onClick={() => navigate('/admin/approvals')}>Approvals</Action>}
        </div>
      </div>

      {statsQuery.error ? (
        <ErrorState
          compact
          title="Couldn't load billing summary"
          error={statsQuery.error}
          onRetry={() => void statsQuery.refetch()}
        />
      ) : (
        <div className={styles.statsGrid}>
          <StatCard
            label="Paid this month"
            value={statsQuery.isLoading ? '…' : stats ? formatNgn(stats.paid_this_month_ngn) : '—'}
          />
          <StatCard
            label="Outstanding balance"
            value={statsQuery.isLoading ? '…' : stats ? formatNgn(stats.outstanding_ngn) : '—'}
          />
          <StatCard
            label="Unapplied DVA transfers"
            value={openUnappliedQuery.isLoading ? '…' : String(openUnappliedCount)}
            sublabel="Held awaiting allocation or refund"
          />
          <StatCard
            label="Pending transfer claims"
            value={pendingClaimsQuery.isLoading ? '…' : String(pendingClaimsCount)}
            sublabel="Submitted proofs awaiting verification"
          />
        </div>
      )}

      <UnbilledQueue />

      <Card>
        <SectionHead
          title="Recent payments"
          sub="Latest confirmed receipts and approved reversals across all invoices."
          action={<Action onClick={() => navigate('/billing')}>View all invoices</Action>}
        />
        {paymentsQuery.error ? (
          <ErrorState
            compact
            title="Couldn't load recent payments"
            error={paymentsQuery.error}
            onRetry={() => void paymentsQuery.refetch()}
          />
        ) : (
          <Table
            columns={[
              { title: 'Invoice', type: 'reference' },
              { title: 'Customer' },
              { title: 'Method' },
              { title: 'Amount (₦)', type: 'money' },
              { title: 'Date', type: 'date' },
            ]}
            loading={paymentsQuery.isLoading}
            rows={recentPayments.map((p) => ({
              onOpen: () => navigate(`/billing/${p.billing_id}`),
              cells: [
                <Mono key="inv">{p.reference_number ?? p.billing_id.slice(0, 8)}</Mono>,
                <span key="cust">{p.customer_name ?? '—'}</span>,
                <span key="method">{(p.payment_method ?? 'bank_transfer').replace(/_/g, ' ')}</span>,
                <Mono key="amt">{formatNgn(p.amount_ngn)}</Mono>,
                <span key="date">{formatDate(p.payment_date ?? p.created_at)}</span>,
              ],
            }))}
            emptyState={
              !paymentsQuery.isLoading && recentPayments.length === 0 ? (
                <EmptyState compact title="No payments recorded yet" />
              ) : undefined
            }
          />
        )}
      </Card>
    </div>
  )
}
