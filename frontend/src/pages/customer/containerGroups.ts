import type { CustomerStage, PackingList } from '../../api/packingList'
import { plural } from '../../lib/format'

export interface CustomerContainerShipment {
  /** Stable grouping key: `container_id` when assigned, otherwise `pl:<id>`. */
  key: string
  containerId: string | null
  containerNumber: string | null
  containerStatus: string | null
  containerEta: string | null
  containerShipDate: string | null
  vesselName: string | null
  voyageNumber: string | null
  /** All of the customer's packing lists in this container (preserving API newest-first order). */
  packingLists: PackingList[]
  /** Sum of cartons across every packing list in this container. */
  totalCartons: number
  /** Sum of CBM across every packing list in this container. */
  totalCbm: number
  /** Earliest booking timestamp among the container's packing lists. */
  bookedAt: string
  /** Latest created_at among the container's packing lists. */
  latestAt: string
  /** Route path to the container detail view (falls back to packing list id if unassigned). */
  href: string
  /**
   * The customer's own stage for this container (CU-11), the least advanced of its packing lists' `customer_stage`:
   * the container is not "collected" while one of their lists is still waiting. Null when the API sent none.
   */
  customerStage: CustomerStage | null
}

const STAGE_ORDER: readonly CustomerStage[] = ['in_transit', 'awaiting_payment', 'ready_for_pickup', 'complete']

function lessAdvanced(a: CustomerStage | null, b: CustomerStage | null | undefined): CustomerStage | null {
  if (!b) return a
  if (!a) return b
  return STAGE_ORDER.indexOf(b) < STAGE_ORDER.indexOf(a) ? b : a
}

/** A container group in the shape the stage helpers in `shipmentStage.ts` read. */
export function stagedGroup(group: CustomerContainerShipment): Pick<PackingList, 'container_status' | 'customer_stage'> {
  return { container_status: group.containerStatus, customer_stage: group.customerStage }
}

/**
 * Group a customer's packing lists by container so each physical container appears once on
 * My Shipments, with its constituent packing lists nested inside the container detail view.
 *
 * Everything downstream in ShipX (billing, container tracking/ETA, release notes, and damage
 * claims) is already scoped per `(customer, container)`, so grouping here eliminates duplicate
 * shipment cards, inflated KPI counts, and repeated invoice totals.
 */
export function groupShipmentsByContainer(
  packingLists: readonly PackingList[],
): CustomerContainerShipment[] {
  const byKey = new Map<string, CustomerContainerShipment>()
  const order: CustomerContainerShipment[] = []

  for (const pl of packingLists) {
    const containerId = pl.container_id || null
    const key = containerId ?? `pl:${pl.id}`
    const cartons = Number(pl.carton_count ?? 0)
    const cbm = Number(pl.total_cbm ?? 0)
    const existing = byKey.get(key)

    if (!existing) {
      const group: CustomerContainerShipment = {
        key,
        containerId,
        containerNumber: pl.container_number ?? null,
        containerStatus: pl.container_status ?? null,
        containerEta: pl.estimated_arrival_date ?? pl.container_eta ?? null,
        containerShipDate: pl.ship_date ?? pl.container_ship_date ?? null,
        vesselName: pl.vessel_name ?? null,
        voyageNumber: pl.voyage_number ?? null,
        packingLists: [pl],
        totalCartons: Number.isFinite(cartons) ? cartons : 0,
        totalCbm: Number.isFinite(cbm) ? cbm : 0,
        bookedAt: pl.created_at,
        latestAt: pl.created_at,
        href: containerId ? `/my-shipments/${containerId}` : `/my-shipments/${pl.id}`,
        customerStage: pl.customer_stage ?? null,
      }
      byKey.set(key, group)
      order.push(group)
      continue
    }

    existing.packingLists.push(pl)
    existing.customerStage = lessAdvanced(existing.customerStage, pl.customer_stage)
    if (Number.isFinite(cartons)) existing.totalCartons += cartons
    if (Number.isFinite(cbm)) existing.totalCbm += cbm
    if (!existing.containerNumber && pl.container_number) existing.containerNumber = pl.container_number
    if (!existing.containerStatus && pl.container_status) existing.containerStatus = pl.container_status
    if (!existing.containerEta && (pl.estimated_arrival_date ?? pl.container_eta)) {
      existing.containerEta = pl.estimated_arrival_date ?? pl.container_eta ?? null
    }
    if (!existing.containerShipDate && (pl.ship_date ?? pl.container_ship_date)) {
      existing.containerShipDate = pl.ship_date ?? pl.container_ship_date ?? null
    }
    if (!existing.vesselName && pl.vessel_name) existing.vesselName = pl.vessel_name
    if (!existing.voyageNumber && pl.voyage_number) existing.voyageNumber = pl.voyage_number
    if (pl.created_at && existing.bookedAt && pl.created_at < existing.bookedAt) {
      existing.bookedAt = pl.created_at
    }
    if (pl.created_at && existing.latestAt && pl.created_at > existing.latestAt) {
      existing.latestAt = pl.created_at
    }
  }

  return order
}

/** Compact customer-facing summary of the packing lists inside a container card. */
export function packingListSummaryLabel(packingLists: readonly PackingList[]): string {
  const refs = packingLists.map((pl) => pl.reference ?? pl.id.slice(0, 8))
  if (refs.length === 0) return ''
  if (refs.length === 1) return `Packing list ${refs[0]}`
  if (refs.length <= 3) return `${plural(refs.length, 'packing list')} (${refs.join(', ')})`
  return `${plural(refs.length, 'packing list')} (${refs.slice(0, 2).join(', ')} +${refs.length - 2} more)`
}
