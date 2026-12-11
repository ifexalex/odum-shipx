/**
 * 10.2 — Customer Container Shipment Detail.
 *
 * Shows a single container (status, tracking stepper, release note, consolidated billing, and
 * damage-claim prompt) with every packing list the customer has in that container nested inside
 * (carton items + per-packing-list bilingual documents).
 *
 * Route resolution (`/my-shipments/:code`):
 * - Primary: `:code` is a `container_id` → `GET /v1/packing-lists?container_id=:code` (customer-own
 *   enforced server-side) lists every packing list in the container, and each packing list's cartons
 *   are hydrated via `GET /v1/packing-lists/{id}`.
 * - Legacy / Global Search fallback: if `:code` is a `packing_list.id`, falls back to
 *   `GET /v1/packing-lists/:code`, resolves its `container_id`, loads any sibling packing lists in
 *   the same container, and pre-expands that packing list.
 */
import { useQueries, useQuery } from '@tanstack/react-query'
import { useMemo, useState, type JSX } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { billingApi, paymentClaimApi, type Billing } from '../../api/billing'
import { liveInvoiceByContainer } from '../../api/billingRules'
import { billingKeys, packingListKeys } from '../../api/keys'
import { packingListApi, type PackingList, type PackingListItem } from '../../api/packingList'
import { useClaimPolicy } from '../../hooks/useClaims'
import { STALE_30S } from '../../lib/queryClient'
import {
  Banner,
  Button,
  Card,
  EmptyState,
  Icon,
  Kvp,
  LinesSkeleton,
  Mono,
  PageSkeleton,
  Pressable,
  StatusBadge,
} from '../../design/components'
import { SectionHead } from '../../shell/SectionHead'
import { CustomerStepper } from './CustomerStepper'
import { ReleaseNoteCard } from './ReleaseNoteCard'
import { MissingItemsCard } from './MissingItemsCard'
import styles from './customer.module.css'
import { formatCbm, formatDate, formatKg, formatNgn, plural, todayIso } from '../../lib/format'
import { claimWindowCopy } from './claimWindow'
import { arrivalLabel, shipmentStage, showsCustomerStage, type ShipmentStage } from './shipmentStage'
import { ShipmentStatusBadge } from './ShipmentStatusBadge'
import { groupShipmentsByContainer, stagedGroup } from './containerGroups'
import { useBreadcrumbLabel } from '../../shell/breadcrumbs'
import { PageHeader } from '../../shell/PageHeader'
import { DetailPage } from '../../shell/DetailPage'
import { ShipmentDocumentsCard } from '../shared/ShipmentDocumentsCard'

// Customer-friendly "where is it now" hint per container status.
const STATUS_HINT: Record<string, string> = {
  loading: 'Your cartons are being received and packed at the China warehouse.',
  sealed: 'The container is sealed and awaiting vessel departure.',
  in_transit: "Your container is at sea. We'll notify you the moment it docks in Lagos.",
  arrived: 'The container has arrived in Nigeria and is queued for customs.',
  customs_clearance: 'Your container is going through customs clearance.',
  cleared: 'Customs cleared — the container is on its way to the warehouse.',
  at_warehouse: 'Your cargo is at the warehouse. Settle any outstanding balance to receive your release note.',
  fully_released: 'This shipment is complete. Thanks for shipping with us!',
}

interface ResolvedContainerShipment {
  packingLists: PackingList[]
  focusedPlId: string | null
  preloadedById: Record<string, PackingList>
}

// Once the container is at the warehouse the hint follows the customer's own stage (CU-11): only their release note
// says whether they can collect.
const STAGE_HINT: Partial<Record<ShipmentStage, string>> = {
  awaiting_payment: STATUS_HINT.at_warehouse,
  ready_for_pickup: 'Your cargo is ready for pickup. Bring your release note and pickup code to the warehouse.',
  complete: 'You have collected this shipment. Thanks for shipping with us!',
}

function fmtNgn(value: number): string {
  return formatNgn(value)
}

function CartonRows({ items }: { items: readonly PackingListItem[] }): JSX.Element {
  if (items.length === 0) {
    return <EmptyState compact title="No cartons recorded yet" />
  }
  return (
    <ul className={styles.cartonList} aria-label="Cartons">
      {items.map((item) => {
        const kg = item.weight_actual_kg ?? item.weight_dispatch_kg
        return (
          <li key={item.id} className={styles.cartonRow}>
            <span className={styles.cartonTag}>
              <Mono>{item.carton_tag ?? item.tracking_code ?? '—'}</Mono>
            </span>
            <span className={styles.cartonDesc}>{item.description}</span>
            <span className={styles.cartonMetrics}>
              {[kg ? `${formatKg(kg)} kg` : null, item.cbm ? `${formatCbm(item.cbm)} CBM` : null]
                .filter(Boolean)
                .join(' · ') || '—'}
            </span>
          </li>
        )
      })}
    </ul>
  )
}

async function resolveContainerShipment(
  code: string,
  requestedListId: string | null,
): Promise<ResolvedContainerShipment> {
  // 1. Primary path: `:code` is a container_id — fetch all of the customer's packing lists in it.
  if (typeof packingListApi.list === 'function') {
    try {
      const byContainer = await packingListApi.list({ container_id: code, limit: 100 })
      if (byContainer?.data && byContainer.data.length > 0) {
        return {
          packingLists: byContainer.data,
          focusedPlId: requestedListId,
          preloadedById: {},
        }
      }
    } catch {
      // Fall through: `:code` may be a packing list id (e.g. from search or a legacy bookmark).
    }
  }

  // 2. Fallback path: `:code` is a packing_list.id — load it, then gather any sibling lists in the container.
  const pl = await packingListApi.get(code)
  const preloadedById: Record<string, PackingList> = { [pl.id]: pl }

  if (pl.container_id && typeof packingListApi.list === 'function') {
    try {
      const siblings = await packingListApi.list({ container_id: pl.container_id, limit: 100 })
      if (siblings?.data && siblings.data.length > 0) {
        const hasSelf = siblings.data.some((row) => row.id === pl.id)
        return {
          packingLists: hasSelf ? siblings.data : [pl, ...siblings.data],
          focusedPlId: requestedListId ?? pl.id,
          preloadedById,
        }
      }
    } catch {
      // Non-fatal: still render the single packing list we resolved.
    }
  }

  return {
    packingLists: [pl],
    focusedPlId: requestedListId ?? pl.id,
    preloadedById,
  }
}

export function MyShipmentDetail(): JSX.Element {
  const { code } = useParams<{ code: string }>()
  const [searchParams] = useSearchParams()
  const navigate = useNavigate()
  const { data: claimPolicy } = useClaimPolicy()
  const requestedListId = searchParams.get('list')

  const {
    data: resolved = null,
    isLoading: loading,
    error: loadError,
  } = useQuery({
    queryKey: packingListKeys.lookup({ container_view: code ?? '', list: requestedListId }),
    queryFn: () => resolveContainerShipment(code!, requestedListId),
    enabled: !!code,
    staleTime: STALE_30S,
  })

  const summaryLists = useMemo(() => resolved?.packingLists ?? [], [resolved])

  // Hydrate full detail (including `items[]`) for each packing list in the container.
  const detailQueries = useQueries({
    queries: summaryLists.map((summary) => {
      const preloaded = resolved?.preloadedById[summary.id]
      const hasItems = Boolean(preloaded) || Array.isArray(summary.items)
      return {
        queryKey: packingListKeys.detail(summary.id),
        queryFn: () => packingListApi.get(summary.id),
        enabled: !hasItems && typeof packingListApi.get === 'function',
        initialData: preloaded ?? (Array.isArray(summary.items) ? summary : undefined),
        staleTime: STALE_30S,
      }
    }),
  })

  const packingLists = useMemo(
    () =>
      summaryLists.map((summary, idx) => {
        const hydrated = detailQueries[idx]?.data
        return hydrated ? { ...summary, ...hydrated } : summary
      }),
    [summaryLists, detailQueries],
  )

  const primaryPl = packingLists[0] ?? null
  const containerId = primaryPl?.container_id ?? null
  const containerNumber =
    packingLists.find((pl) => pl.container_number)?.container_number ?? null

  // Names this container in the breadcrumb once loaded (FD-46).
  useBreadcrumbLabel(containerNumber ?? primaryPl?.reference ?? code)

  // Expanded state for multi-packing-list accordions (keyed by container code so switching resets cleanly).
  const [expandedOverride, setExpandedOverride] = useState<{
    scope: string
    ids: string[]
  } | null>(null)
  const scopeKey = `${code ?? ''}:${resolved?.focusedPlId ?? ''}`
  const defaultExpandedId =
    (resolved?.focusedPlId && packingLists.some((pl) => pl.id === resolved.focusedPlId)
      ? resolved.focusedPlId
      : primaryPl?.id) ?? null

  const expandedIds = useMemo(() => {
    if (expandedOverride && expandedOverride.scope === scopeKey) {
      return new Set(expandedOverride.ids)
    }
    return new Set(defaultExpandedId ? [defaultExpandedId] : [])
  }, [expandedOverride, scopeKey, defaultExpandedId])

  function togglePackingList(plId: string): void {
    const next = new Set(expandedIds)
    if (next.has(plId)) next.delete(plId)
    else next.add(plId)
    setExpandedOverride({ scope: scopeKey, ids: Array.from(next) })
  }

  function toggleAllPackingLists(): void {
    const allOpen = packingLists.length > 0 && packingLists.every((pl) => expandedIds.has(pl.id))
    setExpandedOverride({
      scope: scopeKey,
      ids: allOpen ? [] : packingLists.map((pl) => pl.id),
    })
  }

  const error = loadError
    ? loadError instanceof ApiError
      ? loadError.message
      : 'Could not load this shipment.'
    : null

  // Billing is non-fatal — the page renders without it, so this query's error is deliberately not surfaced.
  const { data: billingPage, isError: billingError } = useQuery({
    queryKey: billingKeys.lookup({ limit: 100 }),
    queryFn: () => billingApi.list({ limit: 100 }),
    staleTime: STALE_30S,
  })
  const billing: Billing[] | null = billingPage?.data ?? (billingError ? [] : null)

  // The live (newest non-cancelled, else newest cancelled) billing record for this container.
  const shipmentBilling = useMemo(() => {
    if (!containerId || !billing) return null
    return liveInvoiceByContainer(billing).get(containerId) ?? null
  }, [containerId, billing])

  const { data: paymentClaims = [] } = useQuery({
    queryKey: [...billingKeys.detail(shipmentBilling?.id ?? ''), 'payment-claims'],
    queryFn: () => paymentClaimApi.listForBilling(shipmentBilling!.id),
    enabled: !!shipmentBilling,
    staleTime: STALE_30S,
  })
  const pendingClaim = paymentClaims.find((c) => c.status === 'pending') ?? null

  if (loading) return <PageSkeleton kind="detail" label="Loading your shipment" />

  if (error || !primaryPl) {
    return (
      <div className={styles.page}>
        <PageHeader title="Shipment" />
        <Banner variant="error">{error ?? 'Shipment not found.'}</Banner>
      </div>
    )
  }

  const status =
    packingLists.find((pl) => pl.container_status)?.container_status ?? 'loading'
  const totalCartons = packingLists.reduce((sum, pl) => sum + Number(pl.carton_count ?? 0), 0)
  const totalCbm = packingLists.reduce((sum, pl) => sum + Number(pl.total_cbm ?? 0), 0)
  const outstanding = shipmentBilling ? Number(shipmentBilling.amount_due_ngn ?? 0) : 0
  const shipDate =
    packingLists.find((pl) => pl.ship_date ?? pl.container_ship_date)?.ship_date ??
    packingLists.find((pl) => pl.container_ship_date)?.container_ship_date ??
    null
  const etaDate =
    packingLists.find((pl) => pl.estimated_arrival_date ?? pl.container_eta)
      ?.estimated_arrival_date ??
    packingLists.find((pl) => pl.container_eta)?.container_eta ??
    null
  const arrival = arrivalLabel(status, etaDate, todayIso())
  // The customer's own stage across their lists in this container (CU-11).
  const group = groupShipmentsByContainer(packingLists)[0]
  const staged = group ? stagedGroup(group) : { container_status: status, customer_stage: null }
  const stage = shipmentStage(staged)
  const hint = stage && showsCustomerStage(staged) ? STAGE_HINT[stage] : STATUS_HINT[status]
  const isMultiList = packingLists.length > 1
  const allExpanded = isMultiList && packingLists.every((pl) => expandedIds.has(pl.id))

  const pageTitle = containerNumber
    ? `Container ${containerNumber}`
    : primaryPl.reference
      ? `Shipment ${primaryPl.reference}`
      : 'Shipment'

  return (
    <DetailPage
      header={
        <PageHeader
          title={pageTitle}
          status={
            <>
              <ShipmentStatusBadge shipment={staged} />
              {!isMultiList && primaryPl.status === 'pending_approval' && (
                <StatusBadge kind="packingList" status="pending_approval" audience="customer" />
              )}
            </>
          }
          meta={[
            isMultiList
              ? plural(packingLists.length, 'packing list')
              : primaryPl.reference
                ? (
                    <>
                      Packing list <Mono color="var(--color-ink)">{primaryPl.reference}</Mono>
                    </>
                  )
                : null,
            plural(totalCartons, 'carton'),
            `${formatCbm(totalCbm)} CBM`,
            shipDate && `Shipped ${formatDate(shipDate)}`,
            arrival && (arrival.detail ? `${arrival.label}: ${arrival.detail}` : arrival.label),
          ]}
        />
      }
    >
      {containerId && <ReleaseNoteCard containerId={containerId} />}
      {containerId && <MissingItemsCard containerId={containerId} />}

      {!isMultiList && <ShipmentDocumentsCard packingList={primaryPl} canShareWhatsApp={false} />}

      {/* Tracking */}
      <Card padding="large">
        <SectionHead title="Tracking" sub="Where your container is right now" />
        <div style={{ height: 20 }} />
        <CustomerStepper containerStatus={status} collected={stage === 'complete'} />
        {hint && (
          <div className={styles.statusHint}>
            <Icon name="ship" size={18} color="var(--color-primary)" />
            <div className={styles.statusHintText}>{hint}</div>
          </div>
        )}
      </Card>

      <div className={styles.detailGrid}>
        {/* Packing lists & cartons */}
        {!isMultiList ? (
          <Card padding="none">
            <div className={styles.cardHeader}>
              <SectionHead
                title="My cartons"
                sub={`${plural(totalCartons, 'carton')} · ${formatCbm(totalCbm)} CBM total`}
              />
            </div>
            {detailQueries[0]?.isLoading && !Array.isArray(primaryPl.items) ? (
              <div style={{ padding: 'var(--space-4) var(--space-5)' }}>
                <LinesSkeleton label="Loading cartons" />
              </div>
            ) : (
              <CartonRows items={primaryPl.items ?? []} />
            )}
          </Card>
        ) : (
          <Card padding="default">
            <SectionHead
              title={`Packing lists (${packingLists.length})`}
              sub={`${plural(totalCartons, 'carton')} · ${formatCbm(totalCbm)} CBM across this container`}
              action={
                <Pressable className={styles.plToggleAll} onClick={toggleAllPackingLists}>
                  {allExpanded ? 'Collapse all' : 'Expand all'}
                </Pressable>
              }
            />
            <div style={{ height: 12 }} />
            <div className={styles.plGroupList}>
              {packingLists.map((pl, idx) => {
                const isOpen = expandedIds.has(pl.id)
                const isDetailLoading =
                  Boolean(detailQueries[idx]?.isLoading) && !Array.isArray(pl.items)
                const plLabel = pl.reference ?? pl.id.slice(0, 8)
                const metaParts = [
                  pl.supplier_name ? `Supplier: ${pl.supplier_name}` : null,
                  pl.created_at ? `Booked ${formatDate(pl.created_at)}` : null,
                ].filter(Boolean)
                return (
                  <div key={pl.id} className={styles.plAccordion}>
                    <Pressable
                      className={styles.plAccordionHeader}
                      aria-expanded={isOpen}
                      onClick={() => togglePackingList(pl.id)}
                    >
                      <span className={styles.plAccordionLeft}>
                        <span className={styles.plAccordionTitleRow}>
                          <Mono color="var(--color-ink)" style={{ fontWeight: 700 }}>
                            {plLabel}
                          </Mono>
                          {pl.status === 'pending_approval' && (
                            <StatusBadge kind="packingList" status="pending_approval" audience="customer" />
                          )}
                        </span>
                        {metaParts.length > 0 && (
                          <span className={styles.plAccordionMeta}>{metaParts.join(' · ')}</span>
                        )}
                      </span>
                      <span className={styles.plAccordionRight}>
                        <span>
                          {plural(pl.carton_count ?? 0, 'carton')} · {formatCbm(pl.total_cbm ?? 0)} CBM
                        </span>
                        <span
                          className={[styles.plChevron, isOpen ? styles.plChevronOpen : '']
                            .filter(Boolean)
                            .join(' ')}
                        >
                          <Icon name="chevright" size={16} color="var(--color-ink-4)" />
                        </span>
                      </span>
                    </Pressable>
                    {isOpen && (
                      <div className={styles.plAccordionBody}>
                        {isDetailLoading ? (
                          <div style={{ padding: 'var(--space-4) var(--space-5)' }}>
                            <LinesSkeleton label={`Loading cartons for ${plLabel}`} />
                          </div>
                        ) : (
                          <CartonRows items={pl.items ?? []} />
                        )}
                        <div className={styles.plDocsWrap}>
                          <ShipmentDocumentsCard packingList={pl} canShareWhatsApp={false} />
                        </div>
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          </Card>
        )}

        {/* Billing summary */}
        <Card padding="default">
          <SectionHead
            title="Billing"
            action={
              shipmentBilling ? (
                <Link
                  to={`/my-billing/${shipmentBilling.id}`}
                  state={{ billing: shipmentBilling }}
                  className={styles.viewFullLink}
                >
                  View full invoice <Icon name="arrowright" size={12} />
                </Link>
              ) : undefined
            }
          />
          <div style={{ height: 8 }} />
          {billing === null && <LinesSkeleton label="Loading billing" />}
          {billing !== null && !shipmentBilling && (
            <p className={styles.billingNote}>
              No bill yet for this shipment — billing is generated when the container arrives and is
              measured.
            </p>
          )}
          {shipmentBilling && (
            <>
              <Kvp
                label="Shipping cost"
                value={<Mono>{fmtNgn(Number(shipmentBilling.subtotal_ngn))}</Mono>}
              />
              {shipmentBilling.misc_fees.map((fee, i) => (
                <Kvp
                  key={i}
                  label={fee.description}
                  value={<Mono>{fmtNgn(Number(fee.amount_ngn))}</Mono>}
                />
              ))}
              {Number(shipmentBilling.storage_fees_ngn) > 0 && (
                <Kvp
                  label="Storage fees"
                  value={<Mono>{fmtNgn(Number(shipmentBilling.storage_fees_ngn))}</Mono>}
                />
              )}
              <Kvp
                label="Total"
                value={<Mono>{fmtNgn(Number(shipmentBilling.total_due_ngn))}</Mono>}
              />
              <Kvp
                label="Paid"
                value={<Mono>{fmtNgn(Number(shipmentBilling.total_paid_ngn))}</Mono>}
              />
              <Kvp
                label="Outstanding"
                value={
                  <Mono color={outstanding > 0 ? 'var(--color-error)' : undefined}>
                    {fmtNgn(outstanding)}
                  </Mono>
                }
                divider={false}
              />
              {outstanding > 0 && pendingClaim && (
                <div className={styles.payCtaWrap}>
                  <Banner variant="warning" title="Payment submitted — awaiting confirmation">
                    You told us you sent {formatNgn(pendingClaim.amount_ngn)}. Staff will confirm it
                    shortly.
                  </Banner>
                </div>
              )}
              {shipmentBilling.carried_over_to && (
                <div className={styles.payCtaWrap}>
                  <Banner variant="info" title="Balance moved">
                    What you owed here was added to{' '}
                    <Link to={`/my-billing/${shipmentBilling.carried_over_to.billing_id}`}>
                      {shipmentBilling.carried_over_to.invoice_number
                        ? `invoice ${shipmentBilling.carried_over_to.invoice_number}`
                        : 'a newer invoice'}
                    </Link>
                    . Pay it there.
                  </Banner>
                </div>
              )}
              {outstanding > 0 && !pendingClaim && !shipmentBilling.carried_over_to && (
                <div className={styles.payCtaWrap}>
                  <Button
                    variant="accent"
                    full
                    icon="coin"
                    onClick={() =>
                      navigate(`/my-billing/${shipmentBilling.id}`, {
                        state: { billing: shipmentBilling },
                      })
                    }
                  >
                    Pay outstanding
                  </Button>
                </div>
              )}
            </>
          )}
        </Card>
      </div>

      {/* File a claim */}
      <div className={styles.claimPrompt}>
        <div className={styles.claimPromptIcon}>
          <Icon name="warn" size={18} stroke={2.2} />
        </div>
        <div style={{ flex: 1 }}>
          <div className={styles.claimPromptTitle}>Notice damage when your cargo arrives?</div>
          <div className={styles.claimPromptSub}>
            {claimWindowCopy(claimPolicy?.window_days)}. We inspect and respond quickly.
          </div>
        </div>
        <Button
          variant="secondary"
          size="sm"
          icon="plus"
          onClick={() => navigate(`/my-claims/new?shipment_id=${encodeURIComponent(primaryPl.id)}`)}
        >
          File a claim
        </Button>
      </div>
    </DetailPage>
  )
}
