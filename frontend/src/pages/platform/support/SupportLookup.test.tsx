/** Support → Lookup (platform audit Phase 3c, C-25): the tenant and the kind of record, nothing more. */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformApi } from '../../../api/tenantManagement'
import { withQuery } from '../../../test/queryWrapper'
import { SupportLookup } from './SupportLookup'

vi.mock('../../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../../api/tenantManagement')>()
  return { ...original, platformApi: { ...original.platformApi, lookup: vi.fn() } }
})

beforeEach(() => vi.clearAllMocks())

function renderPage() {
  return render(withQuery(<MemoryRouter><SupportLookup /></MemoryRouter>))
}

describe('SupportLookup', () => {
  it('shows each tenant that holds the value and what kind of record matched', async () => {
    vi.mocked(platformApi.lookup).mockResolvedValue({
      query_kind: 'email',
      matches: [{ tenant_id: 't1', company_name: 'Acme Logistics', slug: 'acme', status: 'active', record_types: ['customer', 'user'] }],
    })
    renderPage()
    const look = screen.getByRole('button', { name: 'Look up' })
    expect(look).toBeDisabled()
    await userEvent.type(screen.getByLabelText(/Email, tracking code/), 'ada@example.test')
    await userEvent.click(look)
    expect(platformApi.lookup).toHaveBeenCalledWith('ada@example.test')
    expect(await screen.findByRole('link', { name: 'Acme Logistics' })).toHaveAttribute('href', '/platform/tenants/t1')
    expect(screen.getByText('Customer record')).toBeInTheDocument()
    expect(screen.getByText('Sign-in account')).toBeInTheDocument()
  })

  it('says when nothing matches', async () => {
    vi.mocked(platformApi.lookup).mockResolvedValue({ query_kind: 'reference', matches: [] })
    renderPage()
    await userEvent.type(screen.getByLabelText(/Email, tracking code/), 'TRK-NOPE{enter}')
    expect(await screen.findByText('Nothing matches TRK-NOPE')).toBeInTheDocument()
  })
})
