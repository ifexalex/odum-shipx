/**
 * Portfolio Container P&L Report (/finance/pnl, Phase 4).
 */
import { useQuery } from '@tanstack/react-query'
import type { JSX } from 'react'
import { useNavigate } from 'react-router-dom'
import { financePnlApi } from '../../api/financePnl'
import {
  Action,
  DateRangeFilter,
  EmptyState,
  ErrorState,
  ExportButton,
  Mono,
  StatCard,
  StatusBadge,
  Table,
} from '../../design/components'
import { toast } from '../../design/toast'
import { useDateRangeFilter } from '../../hooks/useDateRangeFilter'
import { formatDate, formatNgn } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { PageHeader } from '../../shell/PageHeader'
import styles from './finance.module.css'

export function FinancePnlPage(): JSX.Element {
  const navigate = useNavigate()
  const dateRange = useDateRangeFilter()
  const { createdAfter, createdBefore } = dateRange

  const query = useQuery({
    queryKey: ['finance', 'portfolio-pnl', { createdAfter, createdBefore }],
    queryFn: () =>
      financePnlApi.getPortfolioPnl({
        created_after: createdAfter,
        created_before: createdBefore,
      }),
    staleTime: STALE_30S,
  })

  async function handleExport(format: 'xlsx' | 'csv'): Promise<void> {
    try {
      await financePnlApi.exportPortfolioPnl({ created_after: createdAfter, created_before: createdBefore }, format)
      toast.success('Container P&L exported', `Downloaded container-pnl.${format}`)
    } catch {
      toast.error('Export failed', 'Could not export container P&L.')
    }
  }

  const summary = query.data?.summary
  const rows = query.data?.containers ?? []

  return (
    <div className={styles.page}>
      <PageHeader
        title="Container P&L"
        meta="Revenue, vendor expenses, pass-through customs duties, and gross margin per container."
        actions={
          <ExportButton
            formats={['xlsx', 'csv']}
            onExport={(fmt) => handleExport(fmt as 'xlsx' | 'csv')}
          />
        }
      />

      <DateRangeFilter label="Container created" range={dateRange} />

      {query.error ? (
        <ErrorState compact title="Couldn't load container P&L" error={query.error} onRetry={() => void query.refetch()} />
      ) : (
        <>
          <div className={styles.statsGrid}>
            <StatCard
              label="Net revenue"
              value={query.isLoading ? '…' : summary ? formatNgn(summary.net_revenue_ngn) : '—'}
              sublabel={summary ? `${summary.container_count} containers` : undefined}
            />
            <StatCard
              label="Total container costs"
              value={query.isLoading ? '…' : summary ? formatNgn(summary.total_costs_ngn) : '—'}
              sublabel={summary ? `Pass-through duty ${formatNgn(summary.pass_through_duty_ngn)}` : undefined}
            />
            <StatCard
              label="Portfolio gross margin"
              value={query.isLoading ? '…' : summary ? formatNgn(summary.gross_margin_ngn) : '—'}
              sublabel={summary ? `${summary.gross_margin_pct}% margin` : undefined}
            />
            <StatCard
              label="Cash collected"
              value={query.isLoading ? '…' : summary ? formatNgn(summary.total_collected_ngn) : '—'}
            />
          </div>

          <Table
            columns={[
              { title: 'Container', type: 'reference' },
              { title: 'Status', type: 'status' },
              { title: 'Created', type: 'date' },
              { title: 'Net revenue (₦)', type: 'money' },
              { title: 'Total costs (₦)', type: 'money' },
              { title: 'Gross margin (₦)', type: 'money' },
              { title: 'Margin %' },
            ]}
            loading={query.isLoading}
            rows={rows.map((r) => ({
              onOpen: () => navigate(`/containers/${r.container_id}`),
              cells: [
                <Action key="c" onClick={() => navigate(`/containers/${r.container_id}`)}>
                  <Mono>{r.container_number}</Mono>
                </Action>,
                <StatusBadge key="st" kind="container" status={r.container_status} />,
                <span key="dt">{formatDate(r.created_at)}</span>,
                <Mono key="rev">{formatNgn(r.net_revenue_ngn)}</Mono>,
                <Mono key="cost">{formatNgn(r.total_costs_ngn)}</Mono>,
                <Mono key="margin">{formatNgn(r.gross_margin_ngn)}</Mono>,
                <Mono key="pct">{r.gross_margin_pct}%</Mono>,
              ],
            }))}
            emptyState={
              !query.isLoading && rows.length === 0 ? (
                <EmptyState compact title="No containers in this date range" />
              ) : undefined
            }
          />
        </>
      )}
    </div>
  )
}
