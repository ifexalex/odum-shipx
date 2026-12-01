/**
 * Revenue → Overview (platform audit Phase 4a, C-13, PA-15): what the platform earns.
 *
 * GET /v1/platform/revenue: MRR (the monthly-equivalent list price of every active subscription; an annual price
 * counts a twelfth) and ARR (twelve times MRR), per currency; active subscriptions by plan version; churn over the last
 * 30 days; issued and overdue invoices; the latest invoices recorded. Invoices are raised outside ShipX and recorded on
 * each tenant's Subscription tab (decision D1).
 */
import { type JSX } from 'react'
import { Link } from 'react-router-dom'
import { ApiError } from '../../../api/client'
import type { MoneyByCurrency } from '../../../api/platformRevenue'
import { Banner, Card, EmptyState, PageSkeleton, StatCard, StatusBadge, Table } from '../../../design/components'
import { useRevenueSummary } from '../../../hooks/usePlatformRevenue'
import { formatCount, formatDate, formatMinor, formatNumber } from '../../../lib/format'
import { PageHeader } from '../../../shell/PageHeader'
import { SectionHead } from '../../../shell/SectionHead'
import styles from '../admin.module.css'

/** Amounts in several currencies, each in its own: "$1,234.00 · ₦150,000.00". */
function money(amounts: MoneyByCurrency): string {
  const parts = Object.entries(amounts).map(([currency, minor]) => formatMinor(minor, currency))
  return parts.length ? parts.join(' · ') : formatMinor(0, 'USD')
}

export function PlatformRevenue(): JSX.Element {
  const query = useRevenueSummary()
  if (query.isLoading) return <PageSkeleton kind="list" label="Loading revenue" />
  const data = query.data
  const error = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load revenue.') : null
  const overdue = (data?.open_invoices ?? []).filter((o) => o.overdue > 0)

  return (
    <div>
      <PageHeader title="Revenue" meta="Recurring revenue from tenant subscriptions, at list price." />
      {error && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="error" title="Couldn't load">
            {error}
          </Banner>
        </div>
      )}
      {data && (
        <>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 'var(--space-3)', marginBottom: 'var(--space-4)' }}>
            <StatCard label="MRR" value={money(data.mrr_minor)} sublabel="monthly recurring" />
            <StatCard label="ARR" value={money(data.arr_minor)} sublabel="twelve times MRR" />
            <StatCard label="Active subscriptions" value={formatCount(data.active_subscriptions)} />
            <StatCard
              label={`Churn, last ${data.churn.days} days`}
              value={data.churn.rate === null ? '—' : `${formatNumber(data.churn.rate, 1)}%`}
              sublabel={`${formatCount(data.churn.cancelled)} cancelled · ${money(data.churn.mrr_minor)} MRR`}
            />
            <StatCard
              label="Overdue invoices"
              value={formatCount(overdue.reduce((n, o) => n + o.overdue, 0))}
              sublabel={overdue.length ? overdue.map((o) => formatMinor(o.overdue_minor, o.currency)).join(' · ') : 'none overdue'}
            />
          </div>

          <Card padding="none">
            <div className={styles.cardHeader}>
              <SectionHead title="Subscriptions by plan" sub="Each plan version tenants are on, at its list price" />
            </div>
            <Table
              columns={[
                { title: 'Plan' },
                { title: 'Price' },
                { title: 'Subscriptions', align: 'right' },
                { title: 'MRR', align: 'right' },
              ]}
              rows={data.by_plan.map((p) => ({
                cells: [
                  `${p.name} (version ${p.version})`,
                  `${formatMinor(p.price_minor, p.currency)} / ${p.billing_cycle === 'annual' ? 'year' : 'month'}`,
                  formatCount(p.subscriptions),
                  formatMinor(p.mrr_minor, p.currency),
                ],
              }))}
              emptyState={<EmptyState compact title="No active subscriptions" icon="pie" />}
            />
          </Card>

          <div style={{ height: 'var(--space-4)' }} />
          <Card padding="none">
            <div className={styles.cardHeader}>
              <SectionHead title="Latest invoices" sub="Recorded on each tenant's Subscription tab" />
            </div>
            <Table
              columns={[
                { title: 'Invoice' },
                { title: 'Tenant' },
                { title: 'Amount', align: 'right' },
                { title: 'Due' },
                { title: 'State' },
              ]}
              rows={data.recent_invoices.map((inv) => ({
                cells: [
                  inv.number,
                  <Link key="t" to={`/platform/tenants/${inv.tenant_id}`}>
                    {inv.company_name}
                  </Link>,
                  formatMinor(inv.amount_minor, inv.currency),
                  formatDate(inv.due_at),
                  <StatusBadge key="s" kind="subscriptionInvoice" status={inv.state} size="sm" />,
                ],
              }))}
              emptyState={<EmptyState compact title="No invoices recorded yet" icon="file" />}
            />
          </Card>
        </>
      )}
    </div>
  )
}
