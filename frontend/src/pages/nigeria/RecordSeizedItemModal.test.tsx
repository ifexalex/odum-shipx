import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { seizedItemsApi } from '../../api/claims'
import { containersApi } from '../../api/tracking'
import { customersApi } from '../../api/tenantManagement'
import { packingListApi } from '../../api/packingList'
import { RecordSeizedItemModal } from './RecordSeizedItemModal'

vi.mock('../../api/claims', () => ({
  seizedItemsApi: { create: vi.fn() },
}))
vi.mock('../../api/tracking', () => ({
  containersApi: { list: vi.fn() },
}))
vi.mock('../../api/tenantManagement', () => ({
  customersApi: { list: vi.fn() },
}))
vi.mock('../../api/packingList', () => ({
  packingListApi: { list: vi.fn() },
}))

describe('RecordSeizedItemModal', () => {
  it('submits a seized item with prefilled container and customer tags', async () => {
    vi.mocked(containersApi.list).mockResolvedValue({ data: [], meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } } })
    vi.mocked(customersApi.list).mockResolvedValue({
      data: [{ id: 'cust-1', name: 'Ngozi Adeyemi' }] as never,
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 1 } },
    })
    vi.mocked(packingListApi.list).mockResolvedValue({ data: [], meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } } })
    vi.mocked(seizedItemsApi.create).mockResolvedValue({
      id: 'sz-1',
      container_id: 'ctn-1',
      container_number: 'MSCU9900123',
      customer_id: 'cust-1',
      customer_name: 'Ngozi Adeyemi',
      carton_tags: ['TAG-001'],
      reason: 'Customs hold',
      status: 'seized',
      created_at: '2026-12-02T10:00:00Z',
    })

    const onSuccess = vi.fn()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <RecordSeizedItemModal
          containerId="ctn-1"
          containerNumber="MSCU9900123"
          packingLists={[]}
          onCancel={vi.fn()}
          onSuccess={onSuccess}
        />
      </QueryClientProvider>,
    )

    const customerSelect = await screen.findByLabelText(/customer/i)
    await waitFor(() => expect(screen.getByRole('option', { name: 'Ngozi Adeyemi' })).toBeInTheDocument())
    await userEvent.selectOptions(customerSelect, 'cust-1')
    await userEvent.type(screen.getByLabelText(/carton tags/i), 'TAG-001')
    await userEvent.type(screen.getByLabelText(/seizure reason/i), 'Customs hold')
    await userEvent.click(screen.getByRole('button', { name: /record seized item/i }))

    await waitFor(() => expect(seizedItemsApi.create).toHaveBeenCalled())
    expect(onSuccess).toHaveBeenCalled()
  })
})
