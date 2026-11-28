import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { customersApi, type Customer } from '../../api/tenantManagement'
import { CustomerMergeModal } from './CustomerMergeModal'

vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    customersApi: {
      ...original.customersApi,
      list: vi.fn(),
      merge: vi.fn(),
    },
  }
})

const SOURCE: Customer = {
  id: 'cust-dup',
  tenant_id: 't1',
  name: 'Ibrahim Musa (Dup)',
  phone: '+2348011111111',
  email: 'dup@example.com',
  whatsapp: null,
  address: null,
  user_id: null,
  anonymised_at: null,
  notification_consent: null,
  consent_given_at: null,
  created_at: '2026-10-01T00:00:00Z',
}

const TARGET: Customer = {
  ...SOURCE,
  id: 'cust-main',
  name: 'Ibrahim Musa',
  email: 'main@example.com',
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('CustomerMergeModal', () => {
  it('previews moved counts and confirms duplicate customer merge', async () => {
    vi.mocked(customersApi.list).mockResolvedValue({
      data: [SOURCE, TARGET],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 2 } },
    })
    vi.mocked(customersApi.merge)
      .mockResolvedValueOnce({
        dry_run: true,
        source_customer: { id: SOURCE.id, name: SOURCE.name, phone: SOURCE.phone, email: SOURCE.email },
        target_customer: { id: TARGET.id, name: TARGET.name, phone: TARGET.phone, email: TARGET.email },
        moved_counts: { billing: 2, packing_list: 1 },
        total_moved: 3,
        portal_login_action: 'none',
        backfill_fields: [],
      })
      .mockResolvedValueOnce({
        dry_run: false,
        source_customer_id: SOURCE.id,
        target_customer_id: TARGET.id,
        moved_counts: { billing: 2, packing_list: 1 },
        total_moved: 3,
        portal_login_action: 'none',
        backfill_fields: [],
      })

    const onMerged = vi.fn()
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={qc}>
        <CustomerMergeModal sourceCustomer={SOURCE} onCancel={vi.fn()} onMerged={onMerged} />
      </QueryClientProvider>,
    )

    const select = await screen.findByLabelText(/Merge into/i)
    await waitFor(() => {
      expect(screen.getByText(/Ibrahim Musa · \+2348011111111 · main@example.com/)).toBeInTheDocument()
    })
    await userEvent.selectOptions(select, TARGET.id)
    await userEvent.click(screen.getByRole('button', { name: /Preview merge/i }))

    expect(await screen.findByText('2 records')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /Confirm merge/i }))

    await waitFor(() => {
      expect(customersApi.merge).toHaveBeenLastCalledWith({
        source_customer_id: SOURCE.id,
        target_customer_id: TARGET.id,
        dry_run: false,
      })
      expect(onMerged).toHaveBeenCalledWith(TARGET.id)
    })
  })
})
