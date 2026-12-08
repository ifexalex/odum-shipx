/**
 * Exit lands on the tenant's Tenant 360 in the real route tree (impersonation audit IM-13), found by the e2e on
 * 2026-12-08: under StrictMode with lazy routes, the role guard's redirect to the platform home landed after
 * SupportSessionExit's navigation. The provider now notes the return path as the session ends and the guard uses it.
 */
import { act, fireEvent, render, screen } from '@testing-library/react'
import { lazy, StrictMode, Suspense, useState, type JSX } from 'react'
import { createMemoryRouter, Route, RouterProvider, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { RoleGuard } from '../auth/RoleGuard'
import { SessionContext, type SessionContextValue } from '../auth/SessionContext'
import { noteSupportSessionExit, supportSessionExitPath } from '../auth/supportSessionExit'
import type { Session } from '../auth/types'
import { SupportSessionExit } from './SupportSessionExit'

const SUPPORT = { tenantId: 'tenant-A', readOnly: true, role: 'tenant_admin', roles: ['tenant_admin'] } as unknown as Session
const PLATFORM = { tenantId: 'PLATFORM', readOnly: false, role: 'platform_admin', roles: ['platform_admin'] } as unknown as Session

const TenantDashboard = lazy(async () => ({ default: () => <p>Tenant dashboard</p> }))
const Tenant360 = lazy(async () => {
  await new Promise((resolve) => setTimeout(resolve, 20))
  return { default: () => <p>Tenant 360</p> }
})

function Tree(): JSX.Element {
  return (
    <Routes>
      <Route
        path="/dashboard"
        element={
          <RoleGuard allow={['tenant_admin']}>
            <Suspense fallback={null}>
              <TenantDashboard />
            </Suspense>
          </RoleGuard>
        }
      />
      <Route path="/platform/dashboard" element={<RoleGuard allow={['platform_admin']}><p>Platform home</p></RoleGuard>} />
      <Route
        path="/platform/tenants/:id"
        element={
          <RoleGuard allow={['platform_admin']}>
            <Suspense fallback={null}>
              <Tenant360 />
            </Suspense>
          </RoleGuard>
        }
      />
    </Routes>
  )
}

function Providers(): JSX.Element {
  const [session, setSession] = useState<Session>(SUPPORT)
  // What both session providers do on exit: note the way back, then restore the platform admin.
  function endSession(): void {
    noteSupportSessionExit(SUPPORT.tenantId)
    setSession(PLATFORM)
  }
  return (
    <SessionContext.Provider value={{ session, status: 'authenticated' } as SessionContextValue}>
      <button type="button" onClick={endSession}>
        End session
      </button>
      <Tree />
      <SupportSessionExit />
    </SessionContext.Provider>
  )
}

function renderApp() {
  const router = createMemoryRouter([{ path: '*', element: <Providers /> }], { initialEntries: ['/dashboard'] })
  render(
    <StrictMode>
      <RouterProvider router={router} />
    </StrictMode>,
  )
  return router
}

describe('leaving a support session', () => {
  afterEach(() => {
    vi.useRealTimers()
  })

  it('lands on the tenant’s Tenant 360, not the platform home the role guard would pick', async () => {
    const router = renderApp()
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'End session' }))
    })
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 100))
    })
    expect(router.state.location.pathname).toBe('/platform/tenants/tenant-A')
  })

  it('the way back lapses after a few seconds, so later redirects go home as usual', () => {
    vi.useFakeTimers()
    noteSupportSessionExit('tenant-B')
    expect(supportSessionExitPath()).toBe('/platform/tenants/tenant-B')
    vi.advanceTimersByTime(5_001)
    expect(supportSessionExitPath()).toBeNull()
  })
})
