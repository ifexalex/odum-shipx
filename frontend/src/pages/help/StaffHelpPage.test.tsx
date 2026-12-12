import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { SessionContext, type SessionContextValue } from '../../auth/SessionContext'
import type { UserRole } from '../../auth/types'
import { StaffHelpPage } from './StaffHelpPage'

function renderForRoles(roles: UserRole[]) {
  const sessionValue = {
    status: 'authenticated',
    session: {
      userId: 'u-1',
      tenantId: 't-1',
      role: roles[0],
      roles,
      email: 'staff@acme.test',
      name: 'Staff User',
      isPlatformAdmin: false,
      isImpersonating: false,
    },
    error: null,
    login: vi.fn(),
    logout: vi.fn(),
    setActiveRole: vi.fn(),
  } as unknown as SessionContextValue

  return render(
    <SessionContext.Provider value={sessionValue}>
      <MemoryRouter>
        <StaffHelpPage />
      </MemoryRouter>
    </SessionContext.Provider>,
  )
}

describe('StaffHelpPage (/help)', () => {
  it('gives tenant_admin access to all 5 tenant staff handbooks', async () => {
    const user = userEvent.setup()
    renderForRoles(['tenant_admin'])

    expect(screen.getByRole('tab', { name: 'Tenant Admin' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Finance team' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Nigeria office' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'China office' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Warehouse' })).toBeInTheDocument()

    await user.click(screen.getByRole('tab', { name: 'Finance team' }))
    expect(screen.getByRole('heading', { name: /Finance Team Handbook/i })).toBeInTheDocument()
  })

  it('scopes nigeria_office_staff strictly to Nigeria office handbook (no Finance/Admin tabs)', () => {
    renderForRoles(['nigeria_office_staff'])

    expect(screen.getByRole('heading', { name: /Nigeria Office Staff Handbook/i })).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Finance team' })).not.toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Tenant Admin' })).not.toBeInTheDocument()
  })

  it('gives multi-role staff only the handbooks matching their assigned roles', () => {
    renderForRoles(['nigeria_office_staff', 'warehouse_attendant'])

    expect(screen.getByRole('tab', { name: 'Nigeria office' })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: 'Warehouse' })).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Finance team' })).not.toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: 'Tenant Admin' })).not.toBeInTheDocument()
  })
})
