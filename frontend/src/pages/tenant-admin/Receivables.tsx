/**
 * Tenant Admin & Nigeria Staff — Receivables & Ageing (/admin/receivables, Phase 2, TC-06).
 *
 * Leads with ageing buckets (0–30, 31–60, 61–90, over 90 days) whose totals equal the sum of
 * open invoices, followed by the per-customer debtor table with credit due dates, exposure
 * warnings, direct statement links, and formula-safe Excel/CSV export.
 */
import { useQuery } from '@tanstack/react-query'
import { useMemo, useState, type JSX } from 'react'
import { useNavigate } from 'react-router-dom'
import { billingApi } from '../../api/billing'
import { ApiError } from '../../api/client'
import { billingKeys } from '../../api/keys'
import {
  Action,
  Badge,
  Banner,
  Button,
  Chip,
  EmptyState,
  Mono,
  SearchField,
  StatCard,
  Table,
} from '../../design/components'
import { toast } from '../../design/toast'
import { useQuota } from '../../hooks/useQuota'
import { formatDate, formatNgn, formatNgnCompact } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { FeatureGate } from '../../shell/FeatureGate'
import { FilterBar } from '../../shell/FilterBar'
import { ListPage } from '../../shell/ListPage'
import { PageHeader } from '../../shell/PageHeader'

type DebtorFilter = 'all' | 'on_credit' | 'past_due_credit' | 'over_limit'

export function Receivables(): JSX.Element {
  const navigate = useNavigate()
  const { hasFeature } = useQuota()
  const canUseReceivables = hasFeature('receivables_ageing')
  const [filter, setFilter] = useState<DebtorFilter>('all')
  const [search, setSearch] = useState('')
  const [exporting, setExporting] = useState(false)

  const { data, isLoading, error } = useQuery({
    queryKey: billingKeys.receivables(),
    queryFn: () => billingApi.receivables(),
    staleTime: STALE_30S,
    enabled: canUseReceivables,
  })

  const filteredDebtors = useMemo(() => {
    const list = data?.debtors ?? []
    const q = search.trim().toLowerCase()
    return list.filter((d) => {
      if (filter === 'on_credit' && d.goods_on_credit_count === 0) return false
      if (filter === 'past_due_credit' && !d.past_due_credit) return false
      if (filter === 'over_limit' && !d.over_limit) return false
      if (q && !d.customer_name.toLowerCase().includes(q) && !(d.customer_phone ?? '').toLowerCase().includes(q)) {
        return false
      }
      return true
    })
  }, [data, filter, search])

  async function handleExport(fmt: 'xlsx' | 'csv'): Promise<void> {
    setExporting(true)
    try {
      await billingApi.exportReceivables(fmt)
      toast.success('Receivables exported', fmt.toUpperCase())
    } catch (err) {
      toast.error('Export failed', err instanceof ApiError ? err.message : 'Could not export receivables.')
    } finally {
      setExporting(false)
    }
  }

  const buckets = data?.buckets ?? []

  if (!canUseReceivables) {
    return (
      <div>
        <PageHeader
          title="Receivables"
          meta="Ageing buckets and customers with open balances or goods released on credit."
        />
        <FeatureGate
          feature="receivables_ageing"
          requiredTier="business"
          title="Receivables Ageing & Debtor Control"
          description="Track 0–30, 31–60, 61–90, and 90+ day overdue balances, spot customers exceeding their credit limit, and export debtor reports to Excel or CSV."
          benefits={[
            'Live ageing buckets reconciled to open invoices',
            'Per-customer credit exposure and past-due credit filters',
            'One-click Excel and CSV ageing exports',
          ]}
        >
          {null}
        </FeatureGate>
      </div>
    )
  }

  return (
    <ListPage
      header={
        <PageHeader
          title="Receivables"
          meta={
            data
              ? `${formatNgn(Number(data.total_outstanding_ngn))} owed across ${data.total_invoices} open invoices from ${data.total_debtors} customers.`
              : 'Ageing buckets and customers with open balances or goods released on credit.'
          }
          actions={
            <div style={{ display: 'flex', gap: 'var(--space-2)' }}>
              <Action variant="secondary" size="sm" loading={exporting} onClick={() => void handleExport('csv')}>
                Export CSV
              </Action>
              <Action variant="primary" size="sm" loading={exporting} onClick={() => void handleExport('xlsx')}>
                Export Excel
              </Action>
            </div>
          }
        />
      }
      notices={
        <>
          {error && (
            <Banner variant="error">
              {error instanceof ApiError ? error.message : 'Could not load receivables.'}
            </Banner>
          )}
        </>
      }
      stats={
        buckets.length > 0 ? (
          <>
            {buckets.map((b) => (
              <StatCard
                key={b.key}
                label={b.label}
                value={formatNgnCompact(b.amount_ngn)}
                icon={b.key === '90_plus' ? 'warn' : 'coin'}
                sublabel={`${b.invoice_count} ${b.invoice_count === 1 ? 'invoice' : 'invoices'}`}
                accentColor={b.key === '90_plus' && Number(b.amount_ngn) > 0 ? 'var(--color-error)' : undefined}
              />
            ))}
          </>
        ) : undefined
      }
      filters={
        <FilterBar
          label="Filter debtors"
          search={
            <SearchField
              label="Search debtors"
              placeholder="Search customer name or phone…"
              value={search}
              onChange={setSearch}
            />
          }
          status={
            <>
              <Chip active={filter === 'all'} onClick={() => setFilter('all')}>
                All ({data?.debtors.length ?? 0})
              </Chip>
              <Chip active={filter === 'on_credit'} onClick={() => setFilter('on_credit')}>
                Goods on credit
              </Chip>
              <Chip active={filter === 'past_due_credit'} onClick={() => setFilter('past_due_credit')}>
                Past due credit
              </Chip>
              <Chip active={filter === 'over_limit'} onClick={() => setFilter('over_limit')}>
                Over credit limit
              </Chip>
            </>
          }
        />
      }
    >
      <Table
        columns={[
          { title: 'Customer' },
          { title: 'Total owed', type: 'number', width: '140px' },
          { title: 'Oldest invoice', width: '150px' },
          { title: 'Goods on credit', width: '170px' },
          { title: 'Last payment', width: '130px' },
          { title: '', type: 'action', width: '210px' },
        ]}
        rows={filteredDebtors.map((d) => ({
          onOpen: () => navigate(`/admin/customers/${d.customer_id}?tab=statement`),
          cells: [
            <div key="cust">
              <div style={{ fontWeight: 600, fontSize: 'var(--text-sm)', display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}>
                <span>{d.customer_name}</span>
                {d.over_limit && <Badge variant="error">Over limit</Badge>}
              </div>
              {d.customer_phone && (
                <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-4)' }}>
                  <Mono>{d.customer_phone}</Mono>
                </div>
              )}
            </div>,
            <div key="owed">
              <div style={{ fontWeight: 700, fontSize: 'var(--text-sm)' }}>{formatNgn(Number(d.total_owed_ngn))}</div>
              <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-4)' }}>
                {d.invoice_count} {d.invoice_count === 1 ? 'invoice' : 'invoices'}
              </div>
            </div>,
            <div key="oldest" style={{ fontSize: 'var(--text-xs)' }}>
              <div>{d.oldest_invoice_date ? formatDate(d.oldest_invoice_date) : '—'}</div>
              <div style={{ color: d.oldest_days_overdue > 60 ? 'var(--color-error)' : 'var(--color-ink-4)' }}>
                {d.oldest_days_overdue} days old
              </div>
            </div>,
            <div key="credit" style={{ fontSize: 'var(--text-xs)' }}>
              {d.goods_on_credit_count > 0 ? (
                <>
                  <div>
                    {d.goods_on_credit_count} active · {formatNgn(Number(d.credit_carryover_ngn))}
                  </div>
                  {d.earliest_credit_due_date && (
                    <div style={{ color: d.past_due_credit ? 'var(--color-error)' : 'var(--color-ink-4)' }}>
                      Due {formatDate(d.earliest_credit_due_date)}
                      {d.past_due_credit ? ' (overdue)' : ''}
                    </div>
                  )}
                </>
              ) : (
                <span style={{ color: 'var(--color-ink-4)' }}>None</span>
              )}
            </div>,
            <span key="pay" style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
              {d.last_payment_at ? formatDate(d.last_payment_at) : 'No payments'}
            </span>,
            <div
              key="actions"
              style={{ display: 'flex', gap: 'var(--space-2)', justifyContent: 'flex-end' }}
              onClick={(e) => e.stopPropagation()}
            >
              <Button
                variant="secondary"
                size="sm"
                onClick={() => navigate(`/admin/customers/${d.customer_id}?tab=statement`)}
              >
                Statement
              </Button>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => navigate(`/billing?q=${encodeURIComponent(d.customer_name)}`)}
              >
                Invoices
              </Button>
            </div>,
          ],
        }))}
        loading={isLoading}
        emptyState={
          !isLoading && filteredDebtors.length === 0 ? (
            <EmptyState
              compact
              title="No open receivables"
              body="Customers with unpaid invoices or goods out on credit will appear here."
            />
          ) : undefined
        }
      />
    </ListPage>
  )
}
