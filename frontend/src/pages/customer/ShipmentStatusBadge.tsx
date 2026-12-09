/**
 * A shipment's status for its customer (CU-11): the container's status while it is on its way, and the customer's own
 * stage ("Awaiting payment", "Ready for pickup", "Collected") once it is at the warehouse or they have collected.
 */
import type { JSX } from 'react'
import type { PackingList } from '../../api/packingList'
import { StatusBadge } from '../../design/components'
import { shipmentStage, showsCustomerStage } from './shipmentStage'

export function ShipmentStatusBadge({
  shipment,
}: {
  shipment: Pick<PackingList, 'container_status' | 'customer_stage'>
}): JSX.Element {
  const stage = shipmentStage(shipment)
  if (stage && showsCustomerStage(shipment)) return <StatusBadge kind="customerStage" status={stage} audience="customer" />
  return <StatusBadge kind="container" status={shipment.container_status ?? 'fully_released'} audience="customer" />
}
