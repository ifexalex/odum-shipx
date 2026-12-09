import { describe, expect, it } from 'vitest'
import { ACTIVE_STAGES, activeSummary, arrivalLabel, shipmentStage, showsCustomerStage } from './shipmentStage'

const TODAY = '2026-11-21'

describe('shipment stage by container status, for a row without a customer stage (FD-27)', () => {
  it.each([
    ['loading', 'in_transit'],
    ['sealed', 'in_transit'],
    ['in_transit', 'in_transit'],
    ['arrived', 'in_transit'],
    ['customs_clearance', 'in_transit'],
    ['cleared', 'in_transit'],
    ['at_warehouse', 'ready_for_pickup'],
    ['fully_released', 'complete'],
    ['cancelled', 'complete'],
  ])('%s is %s', (status, stage) => {
    expect(shipmentStage({ container_status: status })).toBe(stage)
  })
})

// CU-11: the container's status said "ready for pickup" to every customer at the warehouse, paid or not, and kept a
// customer who had collected on the active list until everyone had.
describe("the customer's own stage wins (CU-11)", () => {
  it('an unpaid customer at the warehouse is awaiting payment, and the badge says so', () => {
    const shipment = { container_status: 'at_warehouse', customer_stage: 'awaiting_payment' as const }
    expect(shipmentStage(shipment)).toBe('awaiting_payment')
    expect(showsCustomerStage(shipment)).toBe(true)
  })

  it('a customer who collected is complete while the container is still at the warehouse', () => {
    const shipment = { container_status: 'at_warehouse', customer_stage: 'complete' as const }
    expect(shipmentStage(shipment)).toBe('complete')
    expect(ACTIVE_STAGES.has('complete')).toBe(false)
    expect(showsCustomerStage(shipment)).toBe(true)
  })

  it('on the way, and once the container is released, the container status is shown', () => {
    expect(showsCustomerStage({ container_status: 'in_transit', customer_stage: 'in_transit' })).toBe(false)
    expect(showsCustomerStage({ container_status: 'fully_released', customer_stage: 'complete' })).toBe(false)
  })

  it('counts the active shipments by stage', () => {
    expect(
      activeSummary([
        { container_status: 'in_transit', customer_stage: 'in_transit' },
        { container_status: 'sealed', customer_stage: 'in_transit' },
        { container_status: 'at_warehouse', customer_stage: 'awaiting_payment' },
        { container_status: 'at_warehouse', customer_stage: 'ready_for_pickup' },
        { container_status: 'at_warehouse', customer_stage: 'ready_for_pickup' },
      ]),
    ).toBe('2 in transit, 1 awaiting payment, 2 ready for pickup')
    expect(activeSummary([{ container_status: 'fully_released', customer_stage: 'complete' }])).toBeNull()
  })
})

describe('arrival label by container status (FD-27)', () => {
  it.each(['loading', 'sealed', 'in_transit'])('%s with a future date: Expected arrival', (status) => {
    expect(arrivalLabel(status, '2026-12-09', TODAY)?.label).toBe('Expected arrival')
  })

  it.each(['loading', 'sealed', 'in_transit'])('%s with a past date: Delayed, not a stale expectation', (status) => {
    const label = arrivalLabel(status, '2026-09-09', TODAY)
    expect(label?.label).toBe('Delayed')
    expect(label?.detail).toMatch(/^Was expected /)
  })

  it.each(['arrived', 'customs_clearance', 'cleared', 'at_warehouse', 'fully_released'])(
    '%s: Arrived, with no expected date',
    (status) => {
      expect(arrivalLabel(status, '2026-09-09', TODAY)).toEqual({ label: 'Arrived', detail: null })
    },
  )

  it('shows nothing before a date is known', () => {
    expect(arrivalLabel('loading', null, TODAY)).toBeNull()
  })
})
