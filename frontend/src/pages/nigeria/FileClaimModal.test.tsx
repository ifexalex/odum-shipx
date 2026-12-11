import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { claimsApi } from '../../api/claims'
import { ApiError } from '../../api/client'
import { packingListApi } from '../../api/packingList'
import { containersApi } from '../../api/tracking'
import { FileClaimModal } from './FileClaimModal'

vi.mock('../../api/claims', () => ({ claimsApi: { file: vi.fn() } }))
vi.mock('../../api/tracking', () => ({ containersApi: { list: vi.fn() } }))
vi.mock('../../api/packingList', () => ({ packingListApi: { list: vi.fn() } }))

const PAGE = { pagination: { next_cursor: null, has_more: false, total_count: 1 } }

function lateError(): ApiError {
  return new ApiError(
    {
      type: 'about:blank',
      title: 'x',
      status: 422,
      detail: 'The claim window for this shipment closed on 1 December 2026. Add a reason to accept the claim late.',
      error_code: 'BUSINESS_RULE_VIOLATION',
      rule_id: 'LATE_REASON_REQUIRED',
    },
    null,
  )
}

function renderModal(onSuccess = vi.fn()) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <FileClaimModal onCancel={vi.fn()} onSuccess={onSuccess} />
    </QueryClientProvider>,
  )
  return onSuccess
}

async function fillIn(): Promise<void> {
  await waitFor(() => expect(screen.getByRole('option', { name: 'MSCU1234567' })).toBeInTheDocument())
  await userEvent.selectOptions(screen.getByLabelText(/container/i), 'ctn-1')
  await waitFor(() => expect(screen.getByRole('option', { name: 'Ada Obi' })).toBeInTheDocument())
  await userEvent.selectOptions(screen.getByLabelText(/customer/i), 'cust-1')
  await userEvent.click(screen.getByRole('button', { name: 'TAG-1' }))
  await userEvent.type(screen.getByLabelText(/what is damaged/i), 'Crushed carton')
}

describe('FileClaimModal (journey audit CU-13, JD-5)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(containersApi.list).mockResolvedValue({
      data: [{ id: 'ctn-1', container_number: 'MSCU1234567', status: 'at_warehouse' }] as never,
      meta: PAGE,
    })
    vi.mocked(packingListApi.list).mockResolvedValue({
      data: [
        { id: 'pl-1', customer_id: 'cust-1', customer_name: 'Ada Obi', status: 'approved', items: [{ carton_tag: 'TAG-1' }] },
        { id: 'pl-2', customer_id: 'cust-2', customer_name: 'Draft Only', status: 'draft', items: [] },
      ] as never,
      meta: PAGE,
    })
  })

  it('offers only arrived containers and customers with goods on them', async () => {
    renderModal()

    await waitFor(() => expect(containersApi.list).toHaveBeenCalled())
    const params = vi.mocked(containersApi.list).mock.calls[0]![0]!
    expect(params.status!.split(',')).toEqual(['arrived', 'customs_clearance', 'cleared', 'at_warehouse', 'fully_released'])
    await waitFor(() => expect(screen.getByRole('option', { name: 'MSCU1234567' })).toBeInTheDocument())
    await userEvent.selectOptions(screen.getByLabelText(/container/i), 'ctn-1')
    await waitFor(() => expect(screen.getByRole('option', { name: 'Ada Obi' })).toBeInTheDocument())
    expect(screen.queryByRole('option', { name: 'Draft Only' })).not.toBeInTheDocument()
  })

  it('files an on-time claim for the customer', async () => {
    vi.mocked(claimsApi.file).mockResolvedValue({ id: 'claim-1', reference: 'DC-1' } as never)
    const onSuccess = renderModal()

    await fillIn()
    await userEvent.click(screen.getByRole('button', { name: 'File claim' }))

    await waitFor(() => expect(onSuccess).toHaveBeenCalled())
    expect(vi.mocked(claimsApi.file).mock.calls[0]![0]).toEqual({
      container_id: 'ctn-1',
      customer_id: 'cust-1',
      description: 'Crushed carton',
      cartons_affected: ['TAG-1'],
    })
    expect(screen.queryByLabelText(/reason for accepting it late/i)).not.toBeInTheDocument()
  })

  it('after the window asks for a reason, then files with it under a new key', async () => {
    vi.mocked(claimsApi.file).mockRejectedValueOnce(lateError()).mockResolvedValueOnce({ id: 'claim-2' } as never)
    const onSuccess = renderModal()

    await fillIn()
    await userEvent.click(screen.getByRole('button', { name: 'File claim' }))

    expect(await screen.findByText(/closed on 1 December 2026/i)).toBeInTheDocument()
    const accept = screen.getByRole('button', { name: 'Accept late claim' })
    expect(accept).toBeDisabled()
    await userEvent.type(screen.getByLabelText(/reason for accepting it late/i), 'Customer was abroad')
    await userEvent.click(accept)

    await waitFor(() => expect(onSuccess).toHaveBeenCalled())
    const [first, second] = vi.mocked(claimsApi.file).mock.calls
    expect(second![0]).toMatchObject({ late_reason: 'Customer was abroad' })
    expect(first![0]).not.toHaveProperty('late_reason')
    expect(second![1]).not.toBe(first![1])
  })

  it('shows other refusals as an error', async () => {
    vi.mocked(claimsApi.file).mockRejectedValue(
      new ApiError(
        {
          type: 'about:blank',
          title: 'x',
          status: 422,
          detail: 'This customer has no goods on that container.',
          error_code: 'BUSINESS_RULE_VIOLATION',
          rule_id: 'CUSTOMER_NOT_ON_CONTAINER',
        },
        null,
      ),
    )
    renderModal()

    await fillIn()
    await userEvent.click(screen.getByRole('button', { name: 'File claim' }))

    expect(await screen.findByText('This customer has no goods on that container.')).toBeInTheDocument()
    expect(screen.queryByLabelText(/reason for accepting it late/i)).not.toBeInTheDocument()
  })
})
