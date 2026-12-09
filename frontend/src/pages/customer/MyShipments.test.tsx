/**
 * Regression guard for the 2026-09-06 fix: MyShipments used to render only
 * `activeShipments[0]` as a single "Active shipment" feature card, silently
 * dropping every other shipment a customer had in transit. Found live testing
 * an account with 3 simultaneously active shipments — only the first showed.
 */
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { withQuery } from '../../test/queryWrapper'
import { billingApi } from '../../api/billing'
import { claimsApi } from '../../api/claims'
import { packingListApi } from '../../api/packingList'
import { useSession } from '../../auth/useSession'
import { MyShipments } from './MyShipments'

vi.mock('../../api/packingList', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/packingList')>()
  return { ...original, packingListApi: { ...original.packingListApi, list: vi.fn() } }
})
vi.mock('../../api/billing', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/billing')>()
  return { ...original, billingApi: { ...original.billingApi, list: vi.fn(), listForCustomer: vi.fn(), summary: vi.fn() } }
})
vi.mock('../../auth/useSession')
vi.mock('../../api/claims', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/claims')>()
  return { ...original, claimsApi: { ...original.claimsApi, policy: vi.fn() } }
})

function shipment(id: string, reference: string, status: string) {
  return {
    id,
    reference,
    customer_id: 'c1',
    container_id: `cont-${id}`,
    container_number: `CONT-${id}`,
    container_status: status,
    status: 'approved',
    carton_count: 2,
    total_cbm: '0.051',
    created_at: '2026-09-01T11:42:00Z',
  }
}

function renderPage() {
  return render(
    withQuery(
      <MemoryRouter>
        <MyShipments />
      </MemoryRouter>,
    ),
  )
}

describe('MyShipments — all active shipments render, not just the latest', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(useSession).mockReturnValue({
      session: { userId: 'c1', name: 'Ify Ugwuoke' },
    } as never)
    vi.mocked(billingApi.list).mockResolvedValue({
      data: [],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 0 } },
    } as never)
    vi.mocked(billingApi.summary).mockResolvedValue({
      invoice_count: 0,
      open_invoice_count: 0,
      total_billed_ngn: '0',
      total_paid_ngn: '0',
      amount_due_ngn: '0',
    })
  })

  // Regression guard for the 7.150 find: the billing half called
  // billingApi.listForCustomer(session.userId), but that endpoint takes a
  // *customer* id and the backend compares it against the customer row resolved
  // from the caller's user_id — so it returned 403 on every call (verified live
  // against the local stack). Promise.allSettled swallowed it and billing was
  // always [], so the outstanding-balance greeting silently always read zero.
  it('reads billing from the force-scoped list endpoint, never by user id', async () => {
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [shipment('pl1', 'PL-001', 'sealed')],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as never)
    vi.mocked(billingApi.list).mockResolvedValue({
      data: [{ container_id: 'cont-pl1', outstanding_ngn: '50656', amount_due_ngn: '50656' }],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as never)
    vi.mocked(billingApi.summary).mockResolvedValue({
      invoice_count: 1,
      open_invoice_count: 1,
      total_billed_ngn: '50656',
      total_paid_ngn: '0',
      amount_due_ngn: '50656',
    })

    renderPage()

    // The outstanding total reaches the header, which it never could while
    // the request 403'd.
    expect(await screen.findByText(/₦[\d,]+ outstanding/)).toBeInTheDocument()
    expect(billingApi.list).toHaveBeenCalled()
    expect(billingApi.listForCustomer).not.toHaveBeenCalled()
  })

  // JD-6 A: a packing list waiting for approval reaches the customer, labelled "Being checked"; an approved one
  // carries no such label. Drafts and rejected lists never arrive (the API leaves them out).
  it('labels a packing list waiting for approval as being checked', async () => {
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [{ ...shipment('pl1', 'PL-001', 'loading'), status: 'pending_approval' }, shipment('pl2', 'PL-002', 'loading')],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 2 } },
    } as never)

    renderPage()

    expect(await screen.findByText('CONT-pl1')).toBeInTheDocument()
    expect(screen.getAllByText('Being checked')).toHaveLength(1)
  })

  // CU-11: at the warehouse the container said "Ready for pickup" to every customer, paid or not, and a customer who
  // had collected stayed on the active list until everyone on the container had.
  it("shows each customer's own stage once the container is at the warehouse", async () => {
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [
        { ...shipment('pl1', 'PL-001', 'at_warehouse'), customer_stage: 'awaiting_payment' },
        { ...shipment('pl2', 'PL-002', 'at_warehouse'), customer_stage: 'ready_for_pickup' },
        { ...shipment('pl3', 'PL-003', 'at_warehouse'), customer_stage: 'complete' },
      ],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 3 } },
    } as never)

    renderPage()

    expect(await screen.findByText('1 awaiting payment, 1 ready for pickup')).toBeInTheDocument()
    expect(screen.getByText('1 completed')).toBeInTheDocument()
    expect(screen.getAllByText('Awaiting payment').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('Ready for pickup').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('Collected').length).toBeGreaterThanOrEqual(1)
  })

  it('keeps a container active while one of the customer\'s lists in it is not yet collected', async () => {
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [
        { ...shipment('pl1', 'PL-001', 'at_warehouse'), container_id: 'cont-x', container_number: 'MSCU9', customer_stage: 'complete' },
        { ...shipment('pl2', 'PL-002', 'at_warehouse'), container_id: 'cont-x', container_number: 'MSCU9', customer_stage: 'ready_for_pickup' },
      ],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 2 } },
    } as never)

    renderPage()

    expect(await screen.findByText('1 ready for pickup')).toBeInTheDocument()
    expect(screen.getByText('0 completed')).toBeInTheDocument()
  })

  it('renders one card per active container and collapses multiple packing lists in the same container', async () => {
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [
        shipment('pl1', 'PL-001', 'sealed'),
        shipment('pl2', 'PL-002', 'loading'),
        shipment('pl3', 'PL-003', 'in_transit'),
      ],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 3 } },
    } as never)

    renderPage()

    expect(await screen.findByText('Active shipments (3)')).toBeInTheDocument()
    expect(screen.getByText('CONT-pl1')).toBeInTheDocument()
    expect(screen.getByText('CONT-pl2')).toBeInTheDocument()
    expect(screen.getByText('CONT-pl3')).toBeInTheDocument()
    expect(screen.getByText('Packing list PL-001')).toBeInTheDocument()
  })

  it('groups multiple packing lists from the same container into a single card with summed cartons and one invoice', async () => {
    const sharedA = {
      ...shipment('pl1', 'PL-001', 'in_transit'),
      container_id: 'cont-shared',
      container_number: 'MSCU1111111',
      carton_count: 3,
      total_cbm: '1.200',
    }
    const sharedB = {
      ...shipment('pl2', 'PL-002', 'in_transit'),
      container_id: 'cont-shared',
      container_number: 'MSCU1111111',
      carton_count: 5,
      total_cbm: '0.800',
    }
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [sharedA, sharedB],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 2 } },
    } as never)
    vi.mocked(billingApi.list).mockResolvedValue({
      data: [{ container_id: 'cont-shared', total_due_ngn: '150000', outstanding_ngn: '50000', amount_due_ngn: '50000', payment_status: 'partially_paid' }],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as never)

    renderPage()

    expect(await screen.findByText('Active shipment')).toBeInTheDocument()
    expect(screen.queryByText(/Active shipments \(/)).toBeNull()
    const link = screen.getByRole('link', { name: 'MSCU1111111' })
    expect(link).toHaveAttribute('href', '/my-shipments/cont-shared')
    expect(screen.getByText('2 packing lists (PL-001, PL-002)')).toBeInTheDocument()
    // Summed cartons (3 + 5 = 8) and CBM (1.200 + 0.800 = 2.000), single consolidated invoice total
    expect(screen.getAllByText('8').length).toBeGreaterThanOrEqual(1)
    expect(screen.getByText('2.000')).toBeInTheDocument()
    expect(screen.getByText('₦150,000')).toBeInTheDocument()
  })

  it('groups completed packing lists by container in Past shipments without repeating amount paid', async () => {
    const doneA = {
      ...shipment('pl1', 'PL-001', 'fully_released'),
      container_id: 'cont-done',
      container_number: 'CMAU9999999',
      carton_count: 4,
    }
    const doneB = {
      ...shipment('pl2', 'PL-002', 'fully_released'),
      container_id: 'cont-done',
      container_number: 'CMAU9999999',
      carton_count: 6,
    }
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [doneA, doneB],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 2 } },
    } as never)
    vi.mocked(billingApi.list).mockResolvedValue({
      data: [{ container_id: 'cont-done', total_due_ngn: '80000', total_paid_ngn: '80000', amount_due_ngn: '0', payment_status: 'paid' }],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as never)

    renderPage()

    expect(await screen.findByText('Past shipments')).toBeInTheDocument()
    expect(screen.getByText('Your previous 1 delivery')).toBeInTheDocument()
    expect(screen.getByText('CMAU9999999')).toBeInTheDocument()
    expect(screen.getByText('2 lists')).toBeInTheDocument()
    expect(screen.getAllByText('₦80,000')).toHaveLength(1)
  })

  it('uses the singular heading and copy for exactly one active shipment', async () => {
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [shipment('pl1', 'PL-001', 'sealed')],
      meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } },
    } as never)

    renderPage()

    expect(await screen.findByText('Active shipment')).toBeInTheDocument()
    expect(screen.queryByText(/Active shipments \(/)).toBeNull()
  })
})

describe('MyShipments wording and emphasis (FD-27)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(useSession).mockReturnValue({ session: { userId: 'c1', name: 'Ify Ugwuoke' } } as never)
  })

  function withShipments(rows: ReturnType<typeof shipment>[], billing: unknown[] = []) {
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: rows,
      meta: { pagination: { has_more: false, next_cursor: null, total_count: rows.length } },
    } as never)
    vi.mocked(billingApi.list).mockResolvedValue({
      data: billing,
      meta: { pagination: { has_more: false, next_cursor: null, total_count: billing.length } },
    } as never)
  }

  it("states the tenant's claim window, not a fixed 7 days (journey audit CU-13)", async () => {
    vi.mocked(claimsApi.policy).mockResolvedValue({ window_days: 10, starts: 'pickup' })
    withShipments([shipment('pl1', 'PL-001', 'at_warehouse')])

    renderPage()

    expect(await screen.findByText('Report damage within 10 days of collecting your goods')).toBeInTheDocument()
    expect(screen.queryByText(/within 7 days of delivery/)).not.toBeInTheDocument()
  })

  it('counts shipments by stage, not all as on the way', async () => {
    withShipments([
      shipment('pl1', 'PL-001', 'in_transit'),
      shipment('pl2', 'PL-002', 'sealed'),
      shipment('pl3', 'PL-003', 'loading'),
      shipment('pl4', 'PL-004', 'at_warehouse'),
      shipment('pl5', 'PL-005', 'at_warehouse'),
    ])
    renderPage()
    expect(await screen.findByText('3 in transit, 2 ready for pickup')).toBeInTheDocument()
  })

  it('says Delayed, not a past expected date, for a shipment still at sea', async () => {
    withShipments([{ ...shipment('pl1', 'PL-001', 'in_transit'), container_eta: '2026-01-09' } as never])
    renderPage()
    expect(await screen.findByText('Delayed')).toBeInTheDocument()
    expect(screen.queryByText('Expected arrival')).toBeNull()
  })

  it('says Arrived once the container has reached Nigeria', async () => {
    withShipments([{ ...shipment('pl1', 'PL-001', 'at_warehouse'), container_eta: '2026-01-09' } as never])
    renderPage()
    expect(await screen.findByText('Arrived')).toBeInTheDocument()
    expect(screen.queryByText('Expected arrival')).toBeNull()
  })

  it('shows a future expected date as expected', async () => {
    withShipments([{ ...shipment('pl1', 'PL-001', 'in_transit'), container_eta: '2999-01-09' } as never])
    renderPage()
    expect(await screen.findByText('Expected arrival')).toBeInTheDocument()
  })

  it('opens the container from the card, with one link and no separate button', async () => {
    withShipments([shipment('pl1', 'PL-001', 'in_transit')])
    renderPage()
    const link = await screen.findByRole('link', { name: 'CONT-pl1' })
    expect(link).toHaveAttribute('href', '/my-shipments/cont-pl1')
    expect(screen.queryByRole('button', { name: /View details/ })).toBeNull()
  })

  it('sets the total in ink and only an amount owed in red', async () => {
    withShipments([shipment('pl1', 'PL-001', 'in_transit')], [
      { container_id: 'cont-pl1', total_due_ngn: '100000', outstanding_ngn: '40000', amount_due_ngn: '40000' },
    ])
    renderPage()
    const owed = await screen.findByText('₦40,000')
    // jsdom does not resolve custom properties, so read the inline colour as written.
    expect(owed.getAttribute('style')).toContain('var(--color-error)')
    expect(screen.getByText('₦100,000').getAttribute('style')).toContain('var(--color-ink)')
  })

  it('takes what is owed from the server summary: a cancelled invoice on the page is not owed (CU-03)', async () => {
    withShipments([shipment('pl1', 'PL-001', 'in_transit')], [
      { container_id: 'cont-pl1', total_due_ngn: '90000', outstanding_ngn: '90000', amount_due_ngn: '0', payment_status: 'cancelled' },
    ])
    renderPage()
    await screen.findByRole('link', { name: 'CONT-pl1' })
    expect(billingApi.summary).toHaveBeenCalled()
    expect(screen.queryByText(/outstanding/)).not.toBeInTheDocument()
    expect(screen.queryByText('₦90,000')).not.toBeInTheDocument()
  })

  it("shows the container's live invoice, not an older cancelled one (CU-03)", async () => {
    // Newest first, as the API lists them: the reissue, then the invoice it replaced.
    withShipments([shipment('pl1', 'PL-001', 'in_transit')], [
      { container_id: 'cont-pl1', total_due_ngn: '120000', outstanding_ngn: '120000', amount_due_ngn: '120000', payment_status: 'unpaid' },
      { container_id: 'cont-pl1', total_due_ngn: '90000', outstanding_ngn: '90000', amount_due_ngn: '0', payment_status: 'cancelled' },
    ])
    renderPage()
    expect(await screen.findAllByText('₦120,000')).toHaveLength(2) // the cost, and what is owed
    expect(screen.queryByText('₦90,000')).not.toBeInTheDocument()
  })
})
