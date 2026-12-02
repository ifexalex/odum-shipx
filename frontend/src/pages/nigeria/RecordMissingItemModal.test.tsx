import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { missingItemsApi } from '../../api/claims'
import { manifestApi } from '../../api/manifest'
import { customersApi } from '../../api/tenantManagement'
import { packingListApi } from '../../api/packingList'
import { RecordMissingItemModal } from './RecordMissingItemModal'

vi.mock('../../api/claims', () => ({
  missingItemsApi: { create: vi.fn() },
}))
vi.mock('../../api/manifest', () => ({
  manifestApi: { list: vi.fn() },
}))
vi.mock('../../api/tenantManagement', () => ({
  customersApi: { list: vi.fn() },
}))
vi.mock('../../api/packingList', () => ({
  packingListApi: { list: vi.fn() },
}))

describe('RecordMissingItemModal', () => {
  it('submits a missing item report against a manifest', async () => {
    vi.mocked(manifestApi.list).mockResolvedValue({
      data: [{ id: 'man-1', container_id: 'ctn-1', container_number: 'MSCU9900124', verification_status: 'verified' }] as never,
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 1 } },
    })
    vi.mocked(customersApi.list).mockResolvedValue({
      data: [{ id: 'cust-1', name: 'Ngozi Adeyemi' }] as never,
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 1 } },
    })
    vi.mocked(packingListApi.list).mockResolvedValue({ data: [], meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } } })
    vi.mocked(missingItemsApi.create).mockResolvedValue({
      id: 'mi-1',
      manifest_id: 'man-1',
      customer_id: 'cust-1',
      customer_name: 'Ngozi Adeyemi',
      container_number: 'MSCU9900124',
      carton_tags: ['TAG-009'],
      description: 'Short by 1 carton at warehouse',
      status: 'reported',
      created_at: '2026-12-02T10:00:00Z',
    })

    const onSuccess = vi.fn()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <RecordMissingItemModal onCancel={vi.fn()} onSuccess={onSuccess} />
      </QueryClientProvider>,
    )

    const manifestSelect = await screen.findByLabelText(/manifest/i)
    await waitFor(() => expect(screen.getByRole('option', { name: /MSCU9900124/i })).toBeInTheDocument())
    await userEvent.selectOptions(manifestSelect, 'man-1')

    const customerSelect = screen.getByLabelText(/customer/i)
    await waitFor(() => expect(screen.getByRole('option', { name: 'Ngozi Adeyemi' })).toBeInTheDocument())
    await userEvent.selectOptions(customerSelect, 'cust-1')

    await userEvent.type(screen.getByLabelText(/carton tags/i), 'TAG-009')
    await userEvent.type(screen.getByLabelText(/shortage description/i), 'Short by 1 carton at warehouse')
    await userEvent.click(screen.getByRole('button', { name: /report missing item/i }))

    await waitFor(() => expect(missingItemsApi.create).toHaveBeenCalled())
    expect(onSuccess).toHaveBeenCalled()
  })
})
