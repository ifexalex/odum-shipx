/**
 * Where a customer's shipment is, in the customer's words (FD-27): which count it belongs to on "My shipments" and
 * how its arrival date is labelled. The stage is the customer's own (CU-11): the API's `customer_stage` reads their
 * release note and pickups, so at the warehouse an unpaid customer is "awaiting payment", not "ready for pickup", and
 * a customer who collected is complete while others on the container have not. The container's status is only the
 * fallback for a row without one.
 */
import type { CustomerStage, PackingList } from '../../api/packingList'
import { formatDate, todayIso } from '../../lib/format'

/** Still on its way to the warehouse: loading in China, at sea, or at the Nigerian port and customs. */
const IN_TRANSIT = new Set(['loading', 'sealed', 'in_transit', 'arrived', 'customs_clearance', 'cleared'])
/** Container statuses once the container has reached Nigeria. */
const ARRIVED = new Set(['arrived', 'customs_clearance', 'cleared', 'at_warehouse', 'fully_released'])

export type ShipmentStage = CustomerStage

/** The stages that keep a shipment on the active list. */
export const ACTIVE_STAGES: ReadonlySet<ShipmentStage> = new Set(['in_transit', 'awaiting_payment', 'ready_for_pickup'])

type StagedShipment = Pick<PackingList, 'container_status' | 'customer_stage'>

/** The stage a container status alone puts a shipment in, for a row the API sent no `customer_stage` for. */
function stageFromContainer(containerStatus: string | null | undefined): ShipmentStage | null {
  if (!containerStatus) return null
  if (containerStatus === 'at_warehouse') return 'ready_for_pickup'
  if (IN_TRANSIT.has(containerStatus)) return 'in_transit'
  if (containerStatus === 'fully_released' || containerStatus === 'cancelled') return 'complete'
  return null
}

/** The customer's stage for a shipment, or null for one that is neither active nor complete. */
export function shipmentStage(shipment: StagedShipment): ShipmentStage | null {
  return shipment.customer_stage ?? stageFromContainer(shipment.container_status)
}

/**
 * Whether the badge should show the customer's own stage rather than the container's status: once the container is at
 * the warehouse (only the customer's records say whether they can collect), and once they have collected.
 */
export function showsCustomerStage(shipment: StagedShipment): boolean {
  const stage = shipmentStage(shipment)
  return stage === 'awaiting_payment' || stage === 'ready_for_pickup' || (stage === 'complete' && shipment.container_status === 'at_warehouse')
}

/** "3 in transit, 1 awaiting payment, 2 ready for pickup": the active shipments by stage, leaving out a stage with none. */
export function activeSummary(shipments: readonly StagedShipment[]): string | null {
  const count = (stage: ShipmentStage) => shipments.filter((s) => shipmentStage(s) === stage).length
  const parts = [
    count('in_transit') > 0 && `${count('in_transit')} in transit`,
    count('awaiting_payment') > 0 && `${count('awaiting_payment')} awaiting payment`,
    count('ready_for_pickup') > 0 && `${count('ready_for_pickup')} ready for pickup`,
  ].filter(Boolean)
  return parts.length > 0 ? parts.join(', ') : null
}

export interface ArrivalLabel {
  /** "Arrived", "Delayed" or "Expected arrival". */
  label: string
  /** The date line under it, if there is one to show. */
  detail: string | null
}

/**
 * How the arrival is labelled on a shipment card. Once the container has reached Nigeria it says "Arrived" (the
 * packing list carries only the expected date, so no date is claimed for it). Before then, an expected date already
 * past says "Delayed", in neutral text, rather than presenting a date two months gone as the plan.
 *
 * @param today The local date as YYYY-MM-DD; a parameter so tests can fix it.
 */
export function arrivalLabel(
  containerStatus: string | null | undefined,
  eta: string | null | undefined,
  today: string,
): ArrivalLabel | null {
  if (containerStatus && ARRIVED.has(containerStatus)) return { label: 'Arrived', detail: null }
  if (!eta) return null
  if (todayIso(new Date(eta)) < today) return { label: 'Delayed', detail: `Was expected ${formatDate(eta)}` }
  return { label: 'Expected arrival', detail: formatDate(eta) }
}
