import { describe, expect, it } from 'vitest'
import type { PackingList } from '../../api/packingList'
import { groupShipmentsByContainer, packingListSummaryLabel, stagedGroup } from './containerGroups'

function pl(overrides: Partial<PackingList> = {}): PackingList {
  return {
    id: 'pl-1',
    tenant_id: 't1',
    reference: 'PL-001',
    container_id: 'cont-1',
    container_number: 'MSCU1234567',
    container_status: 'in_transit',
    container_eta: '2026-12-20',
    vessel_name: 'MSC Diana',
    voyage_number: '402E',
    customer_id: 'c1',
    status: 'approved',
    items: [],
    total_cbm: '1.250',
    total_weight_kg: '40.0',
    carton_count: 3,
    created_by: null,
    approved_by: null,
    approved_at: null,
    rejected_by: null,
    rejected_at: null,
    approval_comments: null,
    created_at: '2026-12-01T10:00:00Z',
    updated_at: '2026-12-01T10:00:00Z',
    ...overrides,
  }
}

describe('groupShipmentsByContainer', () => {
  it('merges packing lists sharing a container_id and sums cartons and CBM', () => {
    const groups = groupShipmentsByContainer([
      pl({ id: 'pl-2', reference: 'PL-002', carton_count: 4, total_cbm: '2.500', created_at: '2026-12-03T10:00:00Z' }),
      pl({ id: 'pl-1', reference: 'PL-001', carton_count: 3, total_cbm: '1.250', created_at: '2026-12-01T10:00:00Z' }),
      pl({ id: 'pl-3', reference: 'PL-003', container_id: 'cont-2', container_number: 'CMAU7654321', carton_count: 1, total_cbm: '0.500' }),
    ])

    expect(groups).toHaveLength(2)
    expect(groups[0]).toMatchObject({
      key: 'cont-1',
      containerId: 'cont-1',
      containerNumber: 'MSCU1234567',
      totalCartons: 7,
      totalCbm: 3.75,
      bookedAt: '2026-12-01T10:00:00Z',
      latestAt: '2026-12-03T10:00:00Z',
      href: '/my-shipments/cont-1',
    })
    expect(groups[0]!.packingLists.map((p) => p.id)).toEqual(['pl-2', 'pl-1'])
    expect(groups[1]!.href).toBe('/my-shipments/cont-2')
  })

  it('falls back to individual packing list entry when container_id is empty', () => {
    const groups = groupShipmentsByContainer([
      pl({ id: 'pl-orphan', reference: 'PL-999', container_id: '', container_number: null }),
    ])
    expect(groups).toHaveLength(1)
    expect(groups[0]).toMatchObject({
      key: 'pl:pl-orphan',
      containerId: null,
      href: '/my-shipments/pl-orphan',
    })
  })
})

describe('packingListSummaryLabel', () => {
  it('formats 1, 2–3, and 4+ packing lists cleanly', () => {
    expect(packingListSummaryLabel([pl({ reference: 'PL-001' })])).toBe('Packing list PL-001')
    expect(
      packingListSummaryLabel([pl({ reference: 'PL-001' }), pl({ id: 'pl-2', reference: 'PL-002' })]),
    ).toBe('2 packing lists (PL-001, PL-002)')
    expect(
      packingListSummaryLabel([
        pl({ id: '1', reference: 'PL-001' }),
        pl({ id: '2', reference: 'PL-002' }),
        pl({ id: '3', reference: 'PL-003' }),
        pl({ id: '4', reference: 'PL-004' }),
      ]),
    ).toBe('4 packing lists (PL-001, PL-002 +2 more)')
  })
})

describe('container stage (CU-11)', () => {
  it("takes the least advanced of the customer's lists, so a part-collected container is not complete", () => {
    const group = groupShipmentsByContainer([
      pl({ id: 'a', container_status: 'at_warehouse', customer_stage: 'complete' }),
      pl({ id: 'b', container_status: 'at_warehouse', customer_stage: 'ready_for_pickup' }),
    ])[0]!
    expect(group.customerStage).toBe('ready_for_pickup')
    expect(stagedGroup(group)).toEqual({ container_status: 'at_warehouse', customer_stage: 'ready_for_pickup' })
  })

  it('is null when the API sent no stage, so the container status decides', () => {
    const group = groupShipmentsByContainer([pl({ id: 'a' }), pl({ id: 'b' })])[0]!
    expect(group.customerStage).toBeNull()
  })
})

