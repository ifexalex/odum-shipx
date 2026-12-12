import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { SessionContext, type SessionContextValue } from '../../auth/SessionContext'
import * as useConfigModule from '../../hooks/useConfig'
import { CustomerHelpPage } from './CustomerHelpPage'

function renderCustomerHelp(displayName: string | null) {
  vi.spyOn(useConfigModule, 'useBranding').mockReturnValue({
    branding: displayName ? ({ display_name: displayName, white_label: true } as never) : null,
    isLoading: false,
  } as never)

  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const sessionValue = {
    status: 'authenticated',
    session: {
      userId: 'c-1',
      tenantId: 't-1',
      role: 'customer',
      roles: ['customer'],
      email: 'ada@buyer.test',
      name: 'Ada Buyer',
      isPlatformAdmin: false,
      isImpersonating: false,
    },
    error: null,
    login: vi.fn(),
    logout: vi.fn(),
    setActiveRole: vi.fn(),
  } as unknown as SessionContextValue

  return render(
    <QueryClientProvider client={qc}>
      <SessionContext.Provider value={sessionValue}>
        <MemoryRouter>
          <CustomerHelpPage />
        </MemoryRouter>
      </SessionContext.Provider>
    </QueryClientProvider>,
  )
}

describe('CustomerHelpPage (/my-help)', () => {
  it('interpolates the tenant display name for white-labeling and hides ShipX B2B pricing', () => {
    renderCustomerHelp('Kano Express Cargo')

    expect(screen.getByRole('heading', { name: /Kano Express Cargo Customer Portal Guide/i })).toBeInTheDocument()
    expect(screen.queryByText(/\{\{company_name\}\}/)).not.toBeInTheDocument()
    expect(screen.queryByText(/ShipX/i)).not.toBeInTheDocument()
  })

  it('falls back to a neutral phrase when branding has not loaded yet', () => {
    renderCustomerHelp(null)

    expect(screen.getByRole('heading', { name: /your logistics provider Customer Portal Guide/i })).toBeInTheDocument()
    expect(screen.queryByText(/ShipX/i)).not.toBeInTheDocument()
  })
})
