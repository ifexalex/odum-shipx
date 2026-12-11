/**
 * 10.2 / audit gap A3 — customer container shipment detail:
 * - Primary route `/my-shipments/:containerId` loads every packing list the customer has in that
 *   container, shows shared container tracking / release note / billing once, and nests packing
 *   lists (cartons + per-list documents) cleanly inside.
 * - Single-packing-list containers show "My cartons" directly without extra accordion clicks.
 * - Legacy / search route `/my-shipments/:packingListId` falls back to `packingListApi.get`,
 *   loads any sibling lists in the same container, and pre-expands the target packing list.
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { withQuery } from '../../test/queryWrapper'
import { billingApi } from '../../api/billing'
import { claimsApi } from '../../api/claims'
import { packingListApi } from '../../api/packingList'
import { MyShipmentDetail } from './MyShipmentDetail'

vi.mock('../../api/packingList', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/packingList')>()
  return {
    ...original,
    packingListApi: {
      ...original.packingListApi,
      list: vi.fn(),
      get: vi.fn(),
    },
  }
})
// The shipment's missing and seized cartons (CU-17): none unless a test says so.
vi.mock('../../api/claims', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/claims')>()
  return { ...original, claimsApi: { ...original.claimsApi, listMine: vi.fn(async () => []) } }
})
vi.mock('../../api/billing', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/billing')>()
  return { ...original, billingApi: { ...original.billingApi, list: vi.fn() } }
})

const PL = {
  id: 'pl1',
  reference: 'PL-20260415-001',
  customer_id: 'c1',
  container_id: 'cont1',
  container_number: 'MSCU1234567',
  container_status: 'in_transit',
  status: 'approved',
  carton_count: 2,
  total_cbm: '0.051',
  created_at: '2026-04-10T11:42:00Z',
  items: [
    {
      id: 'i1', packing_list_id: 'pl1', description: 'Electronics (mixed)',
      weight_dispatch_kg: '12.8', weight_actual_kg: null, carton_tag: 'SHX-00001',
      tracking_code: null, cbm: '0.030', length_cm: null, width_cm: null, height_cm: null,
      received_date: null, declared_value_usd: null,
    },
    {
      id: 'i2', packing_list_id: 'pl1', description: 'Clothing (assorted)',
      weight_dispatch_kg: '8.5', weight_actual_kg: null, carton_tag: 'SHX-00002',
      tracking_code: null, cbm: '0.021', length_cm: null, width_cm: null, height_cm: null,
      received_date: null, declared_value_usd: null,
    },
  ],
}

const PL2 = {
  id: 'pl2',
  reference: 'PL-20260416-002',
  customer_id: 'c1',
  container_id: 'cont1',
  container_number: 'MSCU1234567',
  container_status: 'in_transit',
  supplier_name: 'Guangzhou Lighting Co.',
  status: 'approved',
  carton_count: 1,
  total_cbm: '0.120',
  created_at: '2026-04-11T09:15:00Z',
  items: [
    {
      id: 'i3', packing_list_id: 'pl2', description: 'LED floodlights',
      weight_dispatch_kg: '18.0', weight_actual_kg: null, carton_tag: 'SHX-00003',
      tracking_code: null, cbm: '0.120', length_cm: null, width_cm: null, height_cm: null,
      received_date: null, declared_value_usd: null,
    },
  ],
}

const BILLING = {
  id: 'b1', invoice_number: 'BL-1', customer_id: 'c1', customer_name: null,
  container_id: 'cont1', container_number: 'MSCU1234567',
  total_cbm: '0.051', cbm_rate_usd: '45', dollar_rate: '1550',
  subtotal_usd: '47.5', subtotal_ngn: '73656', misc_fees: [], misc_fees_ngn: 23500,
  adjustments_ngn: '0', carryover_ngn: 0, storage_fees_ngn: 0,
  total_due_ngn: '100008', total_paid_ngn: '49352', outstanding_ngn: '50656', amount_due_ngn: '50656',
  payment_status: 'partially_paid', released_with_outstanding: false,
  billed_at: null, payments: [], carryovers: [], _active_disputes: [],
}

function renderPage(initialPath = '/my-shipments/cont1') {
  return render(
    withQuery(
      <MemoryRouter initialEntries={[initialPath]}>
        <Routes>
          <Route path="/my-shipments/:code" element={<MyShipmentDetail />} />
          <Route path="/my-billing/:id" element={<div>Billing detail page</div>} />
          <Route path="/my-claims/new" element={<div>File claim wizard</div>} />
        </Routes>
      </MemoryRouter>,
    ),
  )
}

describe('MyShipmentDetail — container-grouped view', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [{ ...PL, items: undefined }],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as never)
    vi.mocked(packingListApi.get).mockResolvedValue(PL as never)
    vi.mocked(claimsApi.listMine).mockResolvedValue([])
    vi.mocked(billingApi.list).mockResolvedValue({
      data: [BILLING],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as never)
  })

  it('loads a single-packing-list container directly and shows cartons without accordion friction', async () => {
    renderPage('/my-shipments/cont1')
    expect(await screen.findByRole('heading', { name: 'Container MSCU1234567' })).toBeInTheDocument()
    expect(packingListApi.list).toHaveBeenCalledWith({ container_id: 'cont1', limit: 100 })
    expect(packingListApi.get).toHaveBeenCalledWith('pl1')

    expect(screen.getAllByText('In transit').length).toBeGreaterThanOrEqual(1)
    expect(screen.getByText(/container is at sea/i)).toBeInTheDocument()
    expect(screen.getByText('My cartons')).toBeInTheDocument()
    expect(await screen.findByText('SHX-00001')).toBeInTheDocument()
    expect(screen.getByText('Electronics (mixed)')).toBeInTheDocument()
    expect(screen.getByRole('list', { name: 'Cartons' }).querySelectorAll('li')).toHaveLength(2)
    expect(screen.getByText(/0\.030 CBM/)).toBeInTheDocument()
  })

  it('labels a packing list waiting for approval as being checked (JD-6)', async () => {
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [{ ...PL, status: 'pending_approval', items: undefined }],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as never)
    vi.mocked(packingListApi.get).mockResolvedValue({ ...PL, status: 'pending_approval' } as never)
    renderPage('/my-shipments/cont1')
    await screen.findByRole('heading', { name: 'Container MSCU1234567' })
    expect(screen.getByText('Being checked')).toBeInTheDocument()
  })

  it('labels a pending list inside a multi-list container, and only that one', async () => {
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [
        { ...PL, items: undefined },
        { ...PL2, status: 'pending_approval', items: undefined },
      ],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 2 } },
    } as never)
    vi.mocked(packingListApi.get).mockImplementation(async (id) => (id === 'pl2' ? { ...PL2, status: 'pending_approval' } : PL) as never)
    renderPage('/my-shipments/cont1')
    await screen.findByRole('heading', { name: 'Container MSCU1234567' })
    expect(screen.getAllByText('Being checked')).toHaveLength(1)
    expect(screen.queryByText(/pending approval/i)).toBeNull()
  })

  it('shows no "being checked" label on an approved packing list', async () => {
    renderPage('/my-shipments/cont1')
    await screen.findByRole('heading', { name: 'Container MSCU1234567' })
    expect(screen.queryByText('Being checked')).not.toBeInTheDocument()
  })

  it('shows each packing list nested inside a multi-packing-list container with expand/collapse controls', async () => {
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [
        { ...PL, items: undefined },
        { ...PL2, items: undefined },
      ],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 2 } },
    } as never)
    vi.mocked(packingListApi.get).mockImplementation(async (id) => (id === 'pl2' ? PL2 : PL) as never)

    renderPage('/my-shipments/cont1')
    expect(await screen.findByRole('heading', { name: 'Container MSCU1234567' })).toBeInTheDocument()
    expect(screen.getByText('Packing lists (2)')).toBeInTheDocument()
    expect(screen.getByText('3 cartons · 0.171 CBM across this container')).toBeInTheDocument()

    // First packing list starts expanded; second starts collapsed
    expect(await screen.findByText('SHX-00001')).toBeInTheDocument()
    expect(screen.queryByText('SHX-00003')).toBeNull()

    // Expand second packing list to see its cartons and supplier details
    const pl2Toggle = screen.getByRole('button', { name: /PL-20260416-002/ })
    expect(pl2Toggle).toHaveAttribute('aria-expanded', 'false')
    await userEvent.click(pl2Toggle)
    expect(pl2Toggle).toHaveAttribute('aria-expanded', 'true')
    expect(await screen.findByText('SHX-00003')).toBeInTheDocument()
    expect(screen.getByText('LED floodlights')).toBeInTheDocument()
    expect(screen.getByText(/Guangzhou Lighting Co\./)).toBeInTheDocument()

    // Collapse all hides every packing list's cartons
    await userEvent.click(screen.getByRole('button', { name: 'Collapse all' }))
    expect(screen.queryByText('SHX-00001')).toBeNull()
    expect(screen.queryByText('SHX-00003')).toBeNull()
  })

  it('supports legacy packing-list id links (e.g. Global Search) and pre-expands that packing list inside its container', async () => {
    vi.mocked(packingListApi.list).mockImplementation(async (params) => {
      if (params?.container_id === 'cont1') {
        return {
          data: [
            { ...PL, items: undefined },
            { ...PL2, items: undefined },
          ],
          meta: { pagination: { has_more: false, next_cursor: null, total_count: 2 } },
        } as never
      }
      return {
        data: [],
        meta: { pagination: { has_more: false, next_cursor: null, total_count: 0 } },
      } as never
    })
    vi.mocked(packingListApi.get).mockImplementation(async (id) => (id === 'pl2' ? PL2 : PL) as never)

    renderPage('/my-shipments/pl2')
    expect(await screen.findByRole('heading', { name: 'Container MSCU1234567' })).toBeInTheDocument()
    // pl2 was the linked list, so it starts expanded while pl1 starts collapsed
    expect(await screen.findByText('SHX-00003')).toBeInTheDocument()
    expect(screen.queryByText('SHX-00001')).toBeNull()
  })

  it('tells an unpaid customer at the warehouse to pay, not that it is ready (CU-11)', async () => {
    const atWarehouse = { ...PL, container_status: 'at_warehouse', customer_stage: 'awaiting_payment' }
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [{ ...atWarehouse, items: undefined }],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as never)
    vi.mocked(packingListApi.get).mockResolvedValue(atWarehouse as never)
    renderPage('/my-shipments/cont1')
    await screen.findByRole('heading', { name: 'Container MSCU1234567' })
    expect(screen.getAllByText('Awaiting payment').length).toBeGreaterThanOrEqual(1)
    expect(screen.getByText(/Settle any outstanding balance to receive your release note/)).toBeInTheDocument()
  })

  it('shows a customer who collected as done while the container waits for others (CU-11)', async () => {
    const collected = { ...PL, container_status: 'at_warehouse', customer_stage: 'complete' }
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [{ ...collected, items: undefined }],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as never)
    vi.mocked(packingListApi.get).mockResolvedValue(collected as never)
    renderPage('/my-shipments/cont1')
    await screen.findByRole('heading', { name: 'Container MSCU1234567' })
    expect(screen.getAllByText('Collected').length).toBeGreaterThanOrEqual(1)
    expect(screen.getByText(/You have collected this shipment/)).toBeInTheDocument()
  })

  it('shows the billing summary and routes the pay CTA to the billing detail', async () => {
    renderPage('/my-shipments/cont1')
    await screen.findByRole('heading', { name: 'Container MSCU1234567' })

    await waitFor(() => expect(screen.getByText('₦50,656')).toBeInTheDocument())
    expect(screen.getByText('₦100,008')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: /pay outstanding/i }))
    expect(await screen.findByText('Billing detail page')).toBeInTheDocument()
  })

  it('hides the pay CTA when nothing is outstanding', async () => {
    vi.mocked(billingApi.list).mockResolvedValue({
      data: [{ ...BILLING, outstanding_ngn: '0', amount_due_ngn: '0', total_paid_ngn: '100008', payment_status: 'paid' }],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as never)
    renderPage('/my-shipments/cont1')
    await screen.findByRole('heading', { name: 'Container MSCU1234567' })

    await waitFor(() => expect(screen.getAllByText('₦100,008').length).toBeGreaterThanOrEqual(2))
    expect(screen.queryByRole('button', { name: /pay outstanding/i })).toBeNull()
  })

  it('explains when no bill exists yet for the shipment', async () => {
    vi.mocked(billingApi.list).mockResolvedValue({
      data: [],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 0 } },
    } as never)
    renderPage('/my-shipments/cont1')
    await screen.findByRole('heading', { name: 'Container MSCU1234567' })

    expect(await screen.findByText(/no bill yet for this shipment/i)).toBeInTheDocument()
  })

  it('file-a-claim prompt routes to the claim wizard', async () => {
    renderPage('/my-shipments/cont1')
    await screen.findByRole('heading', { name: 'Container MSCU1234567' })

    await userEvent.click(screen.getByRole('button', { name: /file a claim/i }))
    expect(await screen.findByText('File claim wizard')).toBeInTheDocument()
  })

  it('lists the missing or seized cartons on the shipment, with their compensation (journey audit CU-17)', async () => {
    vi.mocked(claimsApi.listMine).mockResolvedValue([
      {
        id: 'm1',
        kind: 'missing',
        container_id: 'cont1',
        container_number: 'MSCU1234567',
        carton_tags: ['SHX-00001'],
        description: 'Not offloaded',
        status: 'confirmed_lost',
        reported_at: '2026-12-01T09:00:00Z',
        updated_at: null,
        refund: { id: 'r7', amount_ngn: '15000', status: 'pending_review' },
      },
    ])
    renderPage('/my-shipments/cont1')

    expect(await screen.findByRole('heading', { name: 'Missing or seized cartons' })).toBeInTheDocument()
    expect(claimsApi.listMine).toHaveBeenCalledWith('cont1')
    expect(screen.getByRole('link', { name: 'See the refund' })).toHaveAttribute('href', '/my-refunds/r7')
  })
})
