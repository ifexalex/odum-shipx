import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { SessionContext, type SessionContextValue } from '../auth/SessionContext'
import type { Session } from '../auth/types'
import { ImpersonationBanner } from './ImpersonationBanner'

function renderBanner(session: Session | null, exitImpersonation = vi.fn()) {
  const value: SessionContextValue = {
    status: session ? 'authenticated' : 'unauthenticated',
    session,
    login: vi.fn(),
    logout: vi.fn(),
    refreshNow: vi.fn(),
    startImpersonation: vi.fn(),
    exitImpersonation,
    setActiveRole: vi.fn(),
  }
  return {
    exitImpersonation,
    ...render(
      <SessionContext.Provider value={value}>
        <ImpersonationBanner />
      </SessionContext.Provider>,
    ),
  }
}

describe('ImpersonationBanner', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-11-28T00:00:00Z'))
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('does not auto-exit on initial render when impersonation has remaining time', () => {
    const session: Session = {
      userId: 'admin-1',
      email: 'admin@acme.test',
      name: 'Tenant Admin',
      tenantId: 'tenant-1',
      tenantName: 'Acme Cargo',
      role: 'tenant_admin',
      roles: ['tenant_admin'],
      isPlatformAdmin: false,
      readOnly: true,
      impersonatedBy: 'platform@shipx.test',
      sessionId: 'sess-123',
      tokenType: 'impersonation',
      expiresAt: Date.now() + 30 * 60 * 1000,
    }
    const { exitImpersonation } = renderBanner(session)

    expect(exitImpersonation).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent('Acme Cargo')
    expect(screen.getByRole('alert')).toHaveTextContent('Ends in 30:00')
  })

  it('calls exitImpersonation when the user clicks Exit impersonation', () => {
    const session: Session = {
      userId: 'admin-1',
      email: 'admin@acme.test',
      name: 'Tenant Admin',
      tenantId: 'tenant-1',
      tenantName: 'Acme Cargo',
      role: 'tenant_admin',
      roles: ['tenant_admin'],
      isPlatformAdmin: false,
      readOnly: true,
      impersonatedBy: 'platform@shipx.test',
      sessionId: 'sess-123',
      tokenType: 'impersonation',
      expiresAt: Date.now() + 5 * 60 * 1000,
    }
    const { exitImpersonation } = renderBanner(session)

    fireEvent.click(screen.getByRole('button', { name: /exit impersonation/i }))
    expect(exitImpersonation).toHaveBeenCalledTimes(1)
  })

  // Impersonation audit IM-13: the provider owns expiry. When the banner also exited on its own clock, the second
  // exit found no saved admin session and signed the admin out.
  it('never exits on its own when the countdown reaches zero', () => {
    const session: Session = {
      userId: 'admin-1',
      email: 'admin@acme.test',
      name: 'Tenant Admin',
      tenantId: 'tenant-1',
      tenantName: 'Acme Cargo',
      role: 'tenant_admin',
      roles: ['tenant_admin'],
      isPlatformAdmin: false,
      readOnly: true,
      impersonatedBy: 'platform@shipx.test',
      sessionId: 'sess-123',
      tokenType: 'impersonation',
      expiresAt: Date.now() + 2000,
    }
    const { exitImpersonation } = renderBanner(session)

    act(() => {
      vi.advanceTimersByTime(2500)
    })
    expect(exitImpersonation).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent('Ends in 00:00')
  })

  it('names the tenant, the admin it reads as and who started it, never the starter id', () => {
    const session: Session = {
      userId: 'admin-1',
      name: null,
      tenantId: 'tenant-1',
      tenantName: 'Acme Cargo',
      startedByName: 'Ada Nwachukwu',
      targetUserName: 'Bola Ade',
      role: 'tenant_admin',
      roles: ['tenant_admin'],
      isPlatformAdmin: false,
      readOnly: true,
      impersonatedBy: '00000000-0000-0000-0000-00000000000a',
      sessionId: 'sess-123',
      tokenType: 'impersonation',
      expiresAt: Date.now() + 60_000,
    }
    renderBanner(session)

    const banner = screen.getByRole('alert')
    expect(banner).toHaveTextContent('Viewing Acme Cargo as Bola Ade (Tenant Admin)')
    expect(banner).toHaveTextContent('Started by Ada Nwachukwu')
    expect(banner).not.toHaveTextContent('00000000-0000-0000-0000-00000000000a')
  })
})
