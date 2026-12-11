import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { claimsApi, type CustomerItem } from '../../api/claims'
import { MissingItemsCard } from './MissingItemsCard'

vi.mock('../../api/claims', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/claims')>()
  return { ...original, claimsApi: { ...original.claimsApi, listMine: vi.fn() } }
})

const MISSING: CustomerItem = {
  id: 'm1',
  kind: 'missing',
  container_id: 'cont1',
  container_number: 'MSCU1234567',
  carton_tags: ['A12', 'A13'],
  description: '2 cartons not offloaded',
  status: 'found_and_shipping',
  reported_at: '2026-12-01T09:00:00Z',
  updated_at: '2026-12-03T09:00:00Z',
  refund: null,
}
const SEIZED: CustomerItem = {
  ...MISSING,
  id: 's1',
  kind: 'seized',
  carton_tags: ['B1'],
  description: 'Customs: undeclared batteries',
  status: 'permanently_lost',
  refund: { id: 'r1', amount_ngn: '25000', status: 'pending_review' },
}

function renderCard(containerId: string | null = 'cont1') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <MissingItemsCard containerId={containerId} />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('MissingItemsCard (journey audit CU-17)', () => {
  beforeEach(() => vi.clearAllMocks())

  it('lists each item with the customer status, cartons, reason and compensation link', async () => {
    vi.mocked(claimsApi.listMine).mockResolvedValue([MISSING, SEIZED])
    renderCard()

    expect(await screen.findByRole('heading', { name: 'Missing or seized cartons' })).toBeInTheDocument()
    expect(claimsApi.listMine).toHaveBeenCalledWith('cont1')
    expect(screen.getByText('Found, on its way')).toBeInTheDocument()
    expect(screen.getByText('Could not be recovered')).toBeInTheDocument()
    expect(screen.getByText('A12, A13')).toBeInTheDocument()
    expect(screen.getByText('Customs: undeclared batteries')).toBeInTheDocument()
    expect(screen.getByText('₦25,000')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'See the refund' })).toHaveAttribute('href', '/my-refunds/r1')
  })

  it('renders nothing when there are none', async () => {
    vi.mocked(claimsApi.listMine).mockResolvedValue([])
    const { container } = renderCard()
    await vi.waitFor(() => expect(claimsApi.listMine).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })

  it('does not ask without a container', () => {
    const { container } = renderCard(null)
    expect(claimsApi.listMine).not.toHaveBeenCalled()
    expect(container).toBeEmptyDOMElement()
  })

  it('says so when the check fails, instead of looking like nothing is missing', async () => {
    vi.mocked(claimsApi.listMine).mockRejectedValue(new Error('boom'))
    renderCard()
    expect(await screen.findByText("Couldn't check for missing or seized cartons")).toBeInTheDocument()
  })
})
