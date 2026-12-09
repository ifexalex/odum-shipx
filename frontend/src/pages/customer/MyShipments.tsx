import { useQuery } from '@tanstack/react-query'
import { useMemo, type JSX } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { billingApi, type Billing } from '../../api/billing'
import { liveInvoiceByContainer } from '../../api/billingRules'
import { billingKeys, packingListKeys } from '../../api/keys'
import { packingListApi } from '../../api/packingList'
import { STALE_30S } from '../../lib/queryClient'
import { Banner, Button, Card, EmptyState, Icon, Mono, QuickActionCard, StatCard, Table, StatusBadge, PageSkeleton } from '../../design/components'
import { SectionHead } from '../../shell/SectionHead'
import { useSession } from '../../auth/useSession'
import { useCustomerBillingSummary } from '../../hooks/useBilling'
import { CustomerStepper } from './CustomerStepper'
import { groupShipmentsByContainer, packingListSummaryLabel, stagedGroup } from './containerGroups'
import styles from './MyShipments.module.css'
import { formatCbm, formatDate, formatNgn, formatNgnCompact, plural, todayIso } from '../../lib/format'
import { ACTIVE_STAGES, activeSummary, arrivalLabel, shipmentStage } from './shipmentStage'
import { ShipmentStatusBadge } from './ShipmentStatusBadge'
import { PageHeader } from '../../shell/PageHeader'

function fmtNgn(val: string | number | null | undefined): string {
  return formatNgn(val)
}

// Money is ink; only an amount still owed is red (FD-27). The total cost was amber, with no meaning behind it.
function CustStat({ label, value, color }: { label: string; value: string; color?: string }): JSX.Element {
  return (
    <div>
      <div style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ink-4)', textTransform: 'uppercase', letterSpacing: 'var(--tracking-label)' }}>
        {label}
      </div>
      <div style={{ fontFamily: 'var(--font-display)', fontWeight: 700, fontSize: 'var(--text-xl)', color: color ?? 'var(--color-ink)', marginTop: 'var(--space-0-5)', letterSpacing: 'var(--tracking-tight)' }}>
        {value}
      </div>
    </div>
  )
}

export function MyShipments(): JSX.Element {
  const navigate = useNavigate()
  const { session } = useSession()

  const shipmentParams = { limit: 100 }
  const { data: shipmentPage, isLoading: loading, error: loadError } = useQuery({
    queryKey: packingListKeys.lookup(shipmentParams),
    queryFn: () => packingListApi.list(shipmentParams),
    staleTime: STALE_30S,
  })
  const shipments = shipmentPage?.data ?? []

  const error = loadError
    ? loadError instanceof ApiError
      ? loadError.message
      : 'Could not load your shipments.'
    : null

  // Ground-truth bug found while migrating this page (7.150): the billing half
  // used to call `billingApi.listForCustomer(session.userId)`. That endpoint
  // takes a *customer* id, and the backend compares it against the customer row
  // resolved from the caller's user_id — two different values — so it returned
  // **403 on every call**, verified live. Because the old code fetched it under
  // Promise.allSettled and treated billing as non-fatal, the failure was
  // swallowed: `billing` was always `[]`, which silently meant the outstanding
  // -balance greeting always read ₦0 and the per-shipment billing lookup below
  // never resolved anything. Fixed by using GET /v1/billing, which the backend
  // force-scopes to the caller's own customer_id — the same call the sibling
  // MyShipmentDetail already made correctly.
  //
  // Still non-fatal: the page renders without billing, so this query's error is
  // deliberately not surfaced.
  const { data: billingPage } = useQuery({
    queryKey: billingKeys.lookup({ limit: 100 }),
    queryFn: () => billingApi.list({ limit: 100 }),
    staleTime: STALE_30S,
  })
  const billing: Billing[] = billingPage?.data ?? []
  // What is owed comes from the server over every invoice (CU-03): summing this page counted cancelled, waived and
  // carried-over invoices as owed, and missed any invoice past the first 50. Non-fatal like the list above.
  const { data: billingSummary } = useCustomerBillingSummary()

  // Group packing lists into containers so each physical container appears once (billing, tracking,
  // ETA, release notes and claims are all container-scoped). Packing lists live inside the detail view.
  const containers = useMemo(() => groupShipmentsByContainer(shipments), [shipments])

  // Split containers into active and past
  const { active: activeContainers, past: pastContainers } = useMemo(() => {
    const active = containers.filter((c) => {
      const stage = shipmentStage(stagedGroup(c))
      return stage !== null && ACTIVE_STAGES.has(stage)
    })
    const past = containers.filter((c) => shipmentStage(stagedGroup(c)) === 'complete')
    return { active, past }
  }, [containers])

  // Stats for greeting and KPI strip
  const outstandingTotal = Number(billingSummary?.amount_due_ngn ?? 0)
  const unpaidInvoiceCount = billingSummary?.open_invoice_count ?? 0
  const totalCartons = useMemo(
    () => containers.reduce((sum, c) => sum + c.totalCartons, 0),
    [containers],
  )

  // Billing lookup by container_id — 1:1 with container cards now that shipments are grouped by container.
  const billingByContainer = useMemo(() => liveInvoiceByContainer(billing), [billing])

  const name = session?.name?.split(' ')[0] ?? 'there'
  const today = todayIso()

  if (loading) {
    return <PageSkeleton kind="list" label="Loading your shipments" />
  }

  return (
    <div className={styles.page}>
      {error && (
        <div className={styles.banner}>
          <Banner variant="error">{error}</Banner>
        </div>
      )}

      <PageHeader
        title="My shipments"
        meta={[
          `Hello ${name}`,
          // By stage, not "5 on the way" counting ones already waiting at the warehouse (FD-27).
          activeSummary(activeContainers.map(stagedGroup)),
          `${pastContainers.length} completed`,
          outstandingTotal > 0 && `${fmtNgn(outstandingTotal)} outstanding`,
        ]}
      />

      {/* Executive KPI overview — gives customers instant clarity at a glance */}
      {containers.length > 0 && (
        <div className={styles.statsRow}>
          <StatCard
            label="Active shipments"
            value={activeContainers.length}
            icon="ship"
            sublabel={activeContainers.length > 0 ? 'currently moving' : 'none in transit'}
          />
          <StatCard
            label="Completed"
            value={pastContainers.length}
            icon="check"
            sublabel="delivered shipments"
          />
          <StatCard
            label="Total cartons"
            value={totalCartons}
            icon="package"
            sublabel="across all shipments"
          />
          <StatCard
            label="Balance due"
            value={outstandingTotal > 0 ? formatNgnCompact(outstandingTotal) : '₦0'}
            icon="coin"
            accentColor={outstandingTotal > 0 ? 'var(--color-error)' : undefined}
            sublabel={outstandingTotal > 0 ? 'click to review billing' : 'all paid up'}
            onSelect={outstandingTotal > 0 ? () => navigate('/my-billing') : undefined}
          />
        </div>
      )}

      {/* Action-needed callout when there is an unpaid balance */}
      {outstandingTotal > 0 && (
        <div className={styles.actionBar}>
          <div className={styles.actionLeft}>
            <div className={styles.actionIcon}>
              <Icon name="coin" size={18} stroke={2} />
            </div>
            <div>
              <div className={styles.actionTitle}>
                Balance due: {fmtNgn(outstandingTotal)}
              </div>
              <div className={styles.actionSub}>
                You have {plural(unpaidInvoiceCount, 'invoice')} with a remaining balance. Review your breakdown or settle online.
              </div>
            </div>
          </div>
          <Button
            variant="primary"
            size="sm"
            trailingIcon="arrowright"
            onClick={() => navigate('/my-billing')}
          >
            Review &amp; pay
          </Button>
        </div>
      )}

      {/* Active shipments — one card per active container, with packing lists summarized */}
      {activeContainers.length > 0 && (
        <>
          <SectionHead
            title={activeContainers.length === 1 ? 'Active shipment' : `Active shipments (${activeContainers.length})`}
            sub={activeContainers.length === 1 ? 'In transit and getting closer' : 'Every container currently on its way'}
          />
          <div className={styles.sectionSpacer} />
          <div className={styles.activeList}>
            {activeContainers.map((group) => {
              const b = group.containerId ? billingByContainer.get(group.containerId) : undefined
              const arrival = arrivalLabel(group.containerStatus, group.containerEta, today)
              const owed = b ? Number(b.amount_due_ngn ?? 0) : 0
              const primaryLabel =
                group.containerNumber ?? group.packingLists[0]?.reference ?? group.key
              const plSummary = packingListSummaryLabel(group.packingLists)
              return (
                // The whole card opens the container (FD-27): the container label is a link stretched over the card,
                // so there is one link per card for a screen reader and no separate button.
                <div key={group.key} className={styles.activeCard}>
                  <Card padding="none" style={{ overflow: 'hidden' }}>
                  <div className={styles.activeCardHeader}>
                    {/* Left — icon + container reference + packing list summary */}
                    <div className={styles.activeCardLeft}>
                      <div className={styles.shipIcon}>
                        <Icon name="ship" size={26} stroke={2} />
                      </div>
                      <div>
                        <div className={styles.activeCardRef}>
                          <Link to={group.href} className={styles.cardLink}>
                            <Mono color="var(--color-ink)" style={{ fontSize: 'var(--text-lg)', fontWeight: 700 }}>
                              {primaryLabel}
                            </Mono>
                          </Link>
                          {group.containerStatus && (
                            <ShipmentStatusBadge shipment={stagedGroup(group)} />
                          )}
                          {group.packingLists.some((pl) => pl.status === 'pending_approval') && (
                            <StatusBadge kind="packingList" status="pending_approval" audience="customer" />
                          )}
                          {group.packingLists.some((pl) => pl.status === 'pending_approval') && (
                            <StatusBadge kind="packingList" status="pending_approval" audience="customer" />
                          )}
                        </div>
                        <div className={styles.activeCardMeta}>
                          {plSummary}
                          {group.vesselName && (
                            <> · {group.vesselName}{group.voyageNumber && ` · Voy ${group.voyageNumber}`}</>
                          )}
                        </div>
                      </div>
                    </div>
                    {/* Right — arrival: expected, delayed or arrived, by the container's real stage */}
                    {arrival && (
                      <div className={styles.activeCardEta}>
                        {arrival.label === 'Expected arrival' ? (
                          <>
                            <div className={styles.etaLabel}>{arrival.label}</div>
                            <div className={styles.etaDate}>{arrival.detail}</div>
                          </>
                        ) : (
                          <>
                            <div className={styles.etaDate}>{arrival.label}</div>
                            {arrival.detail && <div className={styles.etaSub}>{arrival.detail}</div>}
                          </>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Stepper */}
                  <div className={styles.stepperWrap}>
                    <CustomerStepper containerStatus={group.containerStatus ?? null} collected={shipmentStage(stagedGroup(group)) === 'complete'} />
                  </div>

                  {/* Stats row */}
                  <div className={styles.activeCardFooter}>
                    <div className={styles.footerStats}>
                      <CustStat label="Cartons" value={String(group.totalCartons)} />
                      <CustStat label="CBM" value={formatCbm(group.totalCbm)} />
                      <CustStat label="Total cost" value={b && b.payment_status !== 'cancelled' ? fmtNgn(b.total_due_ngn) : '—'} />
                      <CustStat
                        label="Outstanding"
                        value={owed > 0 ? fmtNgn(owed) : '—'}
                        color={owed > 0 ? 'var(--color-error)' : undefined}
                      />
                    </div>
                    <Icon name="chevright" size={20} color="var(--color-ink-4)" />
                  </div>
                  </Card>
                </div>
              )
            })}
          </div>
        </>
      )}

      {/* Past shipments table — one row per completed container (no repeated invoice totals) */}
      {pastContainers.length > 0 && (
        <Card padding="none">
          <div className={styles.cardHeader}>
            <SectionHead
              title="Past shipments"
              sub={`Your previous ${plural(pastContainers.length, 'delivery', 'deliveries')}`}
            />
          </div>
          <Table
            columns={[
              { title: 'Container', type: 'reference' },
              { title: 'Packing lists', type: 'reference' },
              { title: 'Status', type: 'status' },
              { title: 'Cartons', type: 'number' },
              { title: 'Booked', type: 'date' },
              { title: 'Payment', type: 'status' },
              { title: 'Amount paid (₦)', type: 'money' },
            ]}
            rows={pastContainers.map((group) => {
              const b = group.containerId ? billingByContainer.get(group.containerId) : undefined
              const plCell =
                group.packingLists.length === 1
                  ? (group.packingLists[0]?.reference ?? group.packingLists[0]?.id.slice(0, 8) ?? '—')
                  : `${group.packingLists.length} lists`
              return {
                onOpen: () => navigate(group.href),
                cells: [
                  <Mono key="ctn">{group.containerNumber ?? '—'}</Mono>,
                  <Mono key="pl">{plCell}</Mono>,
                  <ShipmentStatusBadge key="status" shipment={stagedGroup(group)} />,
                  <Mono key="cartons">{group.totalCartons}</Mono>,
                  <span key="date" style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                    {formatDate(group.bookedAt)}
                  </span>,
                  b ? (
                    <StatusBadge key="pay" kind="invoice" status={b.payment_status} audience="customer" />
                  ) : (
                    <span key="pay" style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-4)' }}>—</span>
                  ),
                  <Mono key="paid">{b ? fmtNgn(b.total_paid_ngn) : '—'}</Mono>,
                ],
              }
            })}
          />
        </Card>
      )}

      {/* Empty state */}
      {containers.length === 0 && !loading && (
        <Card padding="default">
          <EmptyState
            icon="ship"
            title="No shipments yet"
            body="Your cargo appears here once our team has prepared your packing list."
          />
        </Card>
      )}

      {/* Quick actions — clean shortcuts to common customer tasks */}
      <div className={styles.quickSection}>
        <SectionHead title="Quick actions" />
        <div className={styles.quickGrid}>
          <QuickActionCard
            icon="coin"
            title="Invoices & payments"
            sub={outstandingTotal > 0 ? `${fmtNgn(outstandingTotal)} remaining across your invoices` : 'View receipts and download invoice PDFs'}
            cta="Open billing"
            onAction={() => navigate('/my-billing')}
          />
          <QuickActionCard
            icon="warn"
            title="Report damaged cargo"
            sub="File a damage claim within 7 days of delivery"
            cta="File a claim"
            onAction={() => navigate('/my-claims/new')}
          />
          <QuickActionCard
            icon="bell"
            title="Account & notifications"
            sub="Update your phone, WhatsApp, and alert language"
            cta="Manage account"
            onAction={() => navigate('/account')}
          />
        </div>
      </div>
    </div>
  )
}
