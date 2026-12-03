import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { releaseNotesApi } from '../../api/releaseNotes'
import { MyReleaseNotes } from './MyReleaseNotes'

vi.mock('../../api/releaseNotes', () => ({
  releaseNotesApi: {
    list: vi.fn(),
  },
}))

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <MyReleaseNotes />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('MyReleaseNotes', () => {
  it('lists customer release notes with reference and container', async () => {
    vi.mocked(releaseNotesApi.list).mockResolvedValue({
      data: [
        {
          id: 'rn-1',
          reference_number: 'ACM-RN-20261202-0001',
          container_number: 'MSCU9900123',
          carton_tags: ['ACM-MSCU9900123-001'],
          carton_count: 55,
          total_cartons_for_customer: 55,
          status: 'active',
          payment_status: 'paid',
          authorized_at: '2026-12-02T10:00:00Z',
          is_on_credit: false,
          credit_granted_by_name: null,
          receipt_number: null,
          physical_document_number: null,
          packing_list_invoice_numbers: [],
          amount_paid_ngn: '382367.79',
          balance_ngn: '0.00',
          total_ngn: '382367.79',
          debt_due_date: null,
        } as never,
      ],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 1 } },
    })

    renderPage()
    expect(await screen.findByText('ACM-RN-20261202-0001')).toBeInTheDocument()
    expect(screen.getByText('MSCU9900123')).toBeInTheDocument()
  })

  it('shows empty state when customer has no release notes', async () => {
    vi.mocked(releaseNotesApi.list).mockResolvedValue({
      data: [],
      meta: { pagination: { next_cursor: null, has_more: false, total_count: 0 } },
    })

    renderPage()
    expect(await screen.findByText('No release notes yet')).toBeInTheDocument()
  })
})
