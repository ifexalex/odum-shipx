import { useMemo, useState, type JSX } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError } from '../../api/client'
import type { BillingListParams } from '../../api/billing'
import { useBillingList, useCustomerBillingSummary } from '../../hooks/useBilling'
import { useMyRefunds } from '../../hooks/useRefunds'
import { Banner, Card, Chip, EmptyState, Icon, ListFooter, Mono, StatCard, StatusBadge, LinesSkeleton } from '../../design/components'
import { PageHeader } from '../../shell/PageHeader'
import styles from './customer.module.css'
import { RefundList, RefundWaitingBanner } from './RefundList'
import { formatDate, formatNgn, formatNgnCompact } from '../../lib/format'

type BillingFilter = 'all' | 'unpaid' | 'settled'

export function MyBilling(): JSX.Element {
  const navigate = useNavigate()
  const [filter, setFilter] = useState<BillingFilter>('all')

  // Filter on the server so "Unpaid" and "Settled" stay accurate past the first 50 invoices and never contradict
  // the server summary counts (CU-03). Default "all" sends no extra filter params.
  const listParams = useMemo<BillingListParams>(() => {
    if (filter === 'unpaid') return { open_only: true }
    if (filter === 'settled') return { settled_only: true }
    return {}
  }, [filter])

  // `useBillingList` is the same paginated hook the staff BillingList uses — the
  // backend force-scopes GET /v1/billing to the caller's own customer_id for the
  // customer role, so no client-side filter is needed or trusted here.
  const {
    items: records,
    isLoading: loading,
    error: loadError,
    hasMore,
    loadMore,
    isFetchingMore,
    totalCount,
  } = useBillingList(listParams)

  // The totals come from the server over every invoice (CU-03). Summing the loaded page counted cancelled, waived
  // and carried-over invoices as owed, and missed everything past the first 50.
  const { data: summary, isLoading: summaryLoading, error: summaryError } = useCustomerBillingSummary()
  // Every refund opened for the customer, compensation from claims included (CU-09).
  const { data: refundPage, error: refundError } = useMyRefunds()
  const refunds = refundPage?.data ?? []

  const failure = loadError ?? summaryError
  const error = failure
    ? failure instanceof ApiError
      ? failure.message
      : 'Could not load billing records.'
    : null

  const totalBilled = Number(summary?.total_billed_ngn ?? 0)
  const totalPaid = Number(summary?.total_paid_ngn ?? 0)
  const totalBalance = Number(summary?.amount_due_ngn ?? 0)
  const invoiceCount = summary?.invoice_count ?? 0
  const unpaidCount = summary?.open_invoice_count ?? 0
  const settledCount = summary?.settled_invoice_count ?? Math.max(invoiceCount - unpaidCount, 0)
  const hasAnyInvoices = filter !== 'all' || records.length > 0
  const allChipCount = filter === 'all' ? Math.max(totalCount, records.length) : Math.max(invoiceCount, totalCount)

  return (
    <div className={styles.page}>
      <PageHeader title="My billing" meta="Your payment history and outstanding balances." />

      {error && (
        <div className={styles.banner}>
          <Banner variant="error">{error}</Banner>
        </div>
      )}

      {refunds.some((r) => r.awaiting_customer) && (
        <div className={styles.banner}>
          <RefundWaitingBanner refunds={refunds} />
        </div>
      )}

      {loading && !hasAnyInvoices && <LinesSkeleton label="Loading" />}

      {!loading && !hasAnyInvoices && (
        <Card padding="default">
          <EmptyState icon="coin" title="You're all caught up!" body="No billing records yet." />
        </Card>
      )}

      {hasAnyInvoices && (
        <>
          <div className={styles.statsRow}>
            <StatCard
              label="Total billed"
              value={summaryLoading && !summary ? '—' : formatNgnCompact(totalBilled)}
              icon="file"
              sublabel={summaryLoading && !summary ? 'loading…' : `${invoiceCount} ${invoiceCount === 1 ? 'invoice' : 'invoices'}`}
            />
            <StatCard
              label="Total paid"
              value={summaryLoading && !summary ? '—' : formatNgnCompact(totalPaid)}
              icon="check"
              sublabel="confirmed payments"
            />
            <StatCard
              label="Balance due"
              value={summaryLoading && !summary ? '—' : totalBalance > 0 ? formatNgnCompact(totalBalance) : '₦0'}
              icon="coin"
              accentColor={!summaryLoading && totalBalance > 0 ? 'var(--color-error)' : undefined}
              sublabel={
                summaryLoading && !summary
                  ? 'loading…'
                  : totalBalance > 0
                    ? `${unpaidCount} awaiting payment`
                    : 'all settled'
              }
            />
          </div>

          <div className={styles.filterRow} role="group" aria-label="Filter invoices">
            <Chip active={filter === 'all'} count={allChipCount} onClick={() => setFilter('all')}>
              All
            </Chip>
            <Chip active={filter === 'unpaid'} count={unpaidCount} onClick={() => setFilter('unpaid')}>
              Unpaid
            </Chip>
            <Chip active={filter === 'settled'} count={settledCount} onClick={() => setFilter('settled')}>
              Settled
            </Chip>
          </div>
        </>
      )}

      {loading && hasAnyInvoices && <LinesSkeleton label="Loading" />}

      {!loading && hasAnyInvoices && records.length === 0 && (
        <Card padding="default">
          <EmptyState
            compact
            icon="coin"
            title="No matching invoices"
            body="Try switching the filter above to see your other billing records."
            onClearFilters={() => setFilter('all')}
          />
        </Card>
      )}

      <div className={styles.cardList}>
        {records.map((b) => {
          const due = Number(b.total_due_ngn ?? 0)
          const paid = Number(b.total_paid_ngn ?? 0)
          const outstanding = Number(b.amount_due_ngn ?? 0)
          const cancelled = b.payment_status === 'cancelled'
          const movedTo = b.carried_over_to ?? null
          const paidPct = due > 0 ? Math.min(100, Math.round((paid / due) * 100)) : 100
          const showBar = due > 0 && outstanding > 0 && paid > 0
          return (
            <div
              key={b.id}
              className={styles.card}
              onClick={() => navigate(`/my-billing/${b.id}`, { state: { billing: b } })}
              role="button"
              tabIndex={0}
              onKeyDown={(e) => e.key === 'Enter' && navigate(`/my-billing/${b.id}`, { state: { billing: b } })}
            >
              <div className={styles.cardLeft}>
                <p className={styles.cardTitle}>{b.container_number ?? b.invoice_number ?? 'Invoice'}</p>
                <div className={styles.cardMeta}>
                  {b.invoice_number && b.container_number && <span>Ref <Mono>{b.invoice_number}</Mono></span>}
                  {b.billed_at && <span>Billed {formatDate(b.billed_at)}</span>}
                  {cancelled ? (
                    <span>Cancelled: nothing to pay</span>
                  ) : (
                    <span>Total due: <Mono>{formatNgn(b.total_due_ngn)}</Mono></span>
                  )}
                  <span>Paid: <Mono>{formatNgn(b.total_paid_ngn)}</Mono></span>
                  {movedTo && (
                    <span>
                      Balance moved to <Mono>{movedTo.invoice_number ?? 'a newer invoice'}</Mono>
                    </span>
                  )}
                </div>
                {showBar && (
                  <div className={styles.progressWrap}>
                    <div className={styles.progressHead}>
                      <span>Payment progress</span>
                      <span>{paidPct}% paid</span>
                    </div>
                    <div className={styles.progressTrack}>
                      <div className={styles.progressFill} style={{ width: `${paidPct}%` }} />
                    </div>
                  </div>
                )}
              </div>
              <div className={styles.cardTrailing}>
                <div className={styles.cardRight}>
                  <StatusBadge kind="invoice" status={b.payment_status} audience="customer" />
                  {outstanding > 0 && (
                    <span className={styles.amountSub} style={{ color: 'var(--color-error)' }}>
                      {formatNgn(outstanding)} outstanding
                    </span>
                  )}
                </div>
                <Icon name="chevright" size={16} color="var(--color-ink-4)" />
              </div>
            </div>
          )
        })}
      </div>

      <ListFooter
        shown={records.length}
        total={totalCount}
        hasMore={hasMore}
        loading={isFetchingMore}
        onLoadMore={loadMore}
        noun="billing records"
        nounOne="billing record"
      />

      {refundError && (
        <div className={styles.banner}>
          <Banner variant="warning" title="Could not load refunds">
            {refundError instanceof ApiError ? refundError.message : 'Your refunds could not be loaded right now. Try refreshing.'}
          </Banner>
        </div>
      )}
      <RefundList refunds={refunds} />
    </div>
  )
}
