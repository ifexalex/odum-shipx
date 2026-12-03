/** Data requests (platform audit Phase 5b, C-33): every kind in one list, counts that filter, subjects by id only. */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformDataRequestsApi } from '../../../api/platformDataRequests'
import { withQuery } from '../../../test/queryWrapper'
import { DataRequests } from './DataRequests'

vi.mock('../../../api/platformDataRequests', () => ({ platformDataRequestsApi: { list: vi.fn() } }))

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(platformDataRequestsApi.list).mockResolvedValue({
    requests: [
      {
        kind: 'customer_erasure', tenant_id: 't1', tenant_name: 'Acme Freight', subject_id: 'c0ffee00-1111-2222-3333-444455556666',
        requested_at: '2026-11-30T10:00:00Z', completed_at: '2026-11-30T10:00:00Z', due_at: null, status: 'completed',
        actor_ref: 'u1', actor_role: 'tenant_admin',
      },
      {
        kind: 'tenant_deletion', tenant_id: 't2', tenant_name: 'Gone Ltd', subject_id: 't2', requested_at: '2026-10-01T00:00:00Z',
        completed_at: null, due_at: '2026-12-30T00:00:00Z', status: 'scheduled', actor_ref: null, actor_role: null,
      },
    ],
    counts: { customer_export: 0, customer_erasure: 1, tenant_export: 0, tenant_deletion: 1 },
    limit: 500,
  })
})

describe('DataRequests', () => {
  it('lists every kind with its tenant, subject id and state', async () => {
    render(withQuery(<MemoryRouter><DataRequests /></MemoryRouter>))
    expect(await screen.findByRole('link', { name: 'Acme Freight' })).toHaveAttribute('href', '/platform/tenants/t1')
    expect(screen.getByText('Customer c0ffee00…')).toBeInTheDocument()
    expect(screen.getByText(/^Due /)).toBeInTheDocument()
    expect(screen.getByText('tenant admin')).toBeInTheDocument()
  })

  it('filters by kind from its count', async () => {
    render(withQuery(<MemoryRouter><DataRequests /></MemoryRouter>))
    await screen.findByRole('link', { name: 'Acme Freight' })
    await userEvent.click(screen.getByRole('button', { name: /Customer erasure/ }))
    await waitFor(() => expect(platformDataRequestsApi.list).toHaveBeenLastCalledWith({ kind: 'customer_erasure' }))
  })
})
