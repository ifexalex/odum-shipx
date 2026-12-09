import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { ShipmentStatusBadge } from './ShipmentStatusBadge'

describe('ShipmentStatusBadge (CU-11)', () => {
  it("shows the container's status while the shipment is on its way", () => {
    render(<ShipmentStatusBadge shipment={{ container_status: 'customs_clearance', customer_stage: 'in_transit' }} />)
    expect(screen.getByText('In customs')).toBeInTheDocument()
  })

  it.each([
    ['awaiting_payment', 'Awaiting payment'],
    ['ready_for_pickup', 'Ready for pickup'],
    ['complete', 'Collected'],
  ] as const)("at the warehouse it shows the customer's own stage: %s", (stage, label) => {
    render(<ShipmentStatusBadge shipment={{ container_status: 'at_warehouse', customer_stage: stage }} />)
    expect(screen.getByText(label)).toBeInTheDocument()
    expect(screen.queryByText('At warehouse')).not.toBeInTheDocument()
  })

  it('a released container reads as completed', () => {
    render(<ShipmentStatusBadge shipment={{ container_status: 'fully_released', customer_stage: 'complete' }} />)
    expect(screen.getByText('Completed')).toBeInTheDocument()
  })
})
