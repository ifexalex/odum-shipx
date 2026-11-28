import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { configApi } from '../../api/tenantManagement'
import { SecurityConfig } from './SecurityConfig'

vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    configApi: {
      ...original.configApi,
      getSecurity: vi.fn(),
      updateSecurity: vi.fn(),
    },
  }
})

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <SecurityConfig />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('SecurityConfig', () => {
  it('loads tenant MFA coverage and saves updated security policy', async () => {
    vi.mocked(configApi.getSecurity).mockResolvedValue({
      require_mfa_admins: true,
      require_mfa_staff: false,
      session_timeout_minutes: 480,
      coverage: { admins_total: 2, admins_with_mfa: 2, staff_total: 5, staff_with_mfa: 1 },
    })
    vi.mocked(configApi.updateSecurity).mockResolvedValue({
      require_mfa_admins: true,
      require_mfa_staff: true,
      session_timeout_minutes: 480,
      coverage: { admins_total: 2, admins_with_mfa: 2, staff_total: 5, staff_with_mfa: 1 },
    })

    renderPage()

    expect(await screen.findByText('2 / 2')).toBeInTheDocument()
    expect(screen.getByText('1 / 5')).toBeInTheDocument()

    const staffToggle = screen.getByRole('switch', { name: /Require MFA for all other staff/i })
    await userEvent.click(staffToggle)
    await userEvent.click(screen.getByRole('button', { name: /Save security settings/i }))

    await waitFor(() => {
      expect(configApi.updateSecurity).toHaveBeenCalledWith({
        require_mfa_admins: true,
        require_mfa_staff: true,
        session_timeout_minutes: 480,
      })
    })
  })
})
