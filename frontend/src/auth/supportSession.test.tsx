/**
 * Impersonation audit IM-13 (Phase 2, 2026-12-07): the browser side of a support session.
 *
 * The banner's names and single expiry owner are covered in shell/ImpersonationBanner.test.tsx. Here: the start
 * carries the names, a reload no longer leaves the server session open, and exit lands on the tenant's Tenant 360.
 */
import { act, render, renderHook, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { platformApi } from '../api/tenantManagement'
import { SupportSessionExit } from '../shell/SupportSessionExit'
import { signIn } from './authClient'
import { establishServerSession, revokeServerSession, silentRefresh } from './sessionApi'
import { SessionContext, useSession, type SessionContextValue } from './SessionContext'
import { SessionProvider } from './SessionProvider'
import { supportSessionView } from './supportSession'
import type { Session, SupportSessionStart } from './types'

vi.mock('./authClient', () => ({ signIn: vi.fn(), signOut: vi.fn(), completeInteractiveLogin: vi.fn() }))
vi.mock('./sessionApi', () => ({ establishServerSession: vi.fn(), silentRefresh: vi.fn(), revokeServerSession: vi.fn() }))
vi.mock('../api/tenantManagement', () => ({ platformApi: { endImpersonation: vi.fn() } }))

const MARKER = 'shipx.supportSession'

function fakeJwt(claims: Record<string, unknown>, expiresInSeconds: number): string {
  const base64url = (input: string): string => btoa(input).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
  const exp = Math.floor(Date.now() / 1000) + expiresInSeconds
  return `${base64url(JSON.stringify({ alg: 'none' }))}.${base64url(JSON.stringify({ ...claims, exp }))}.signature`
}

const PLATFORM_CLAIMS = { sub: 'platform-1', 'custom:tenant_id': 'PLATFORM', 'cognito:groups': 'platform_admin' }
const SUPPORT_START: SupportSessionStart = {
  sessionId: 'sess-1',
  tenantId: 'tenant-A',
  expiresAt: new Date(Date.now() + 1_800_000).toISOString(),
}

async function signedInAsPlatformAdmin() {
  vi.mocked(signIn).mockResolvedValue({ idToken: fakeJwt(PLATFORM_CLAIMS, 3600), accessToken: 'a', refreshToken: 'r' })
  const rendered = renderHook(() => useSession(), { wrapper: SessionProvider })
  await act(async () => {})
  await act(async () => {
    await rendered.result.current.login('ada@shipx.test', 'pw')
  })
  return rendered
}

describe('support session in the browser', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    window.sessionStorage.clear()
    vi.mocked(silentRefresh).mockResolvedValue(null)
    vi.mocked(establishServerSession).mockResolvedValue(undefined)
    vi.mocked(revokeServerSession).mockResolvedValue(undefined)
    vi.mocked(platformApi.endImpersonation).mockResolvedValue({ session_id: 'sess-1' })
  })

  afterEach(() => {
    window.sessionStorage.clear()
  })

  it('keeps the names the start call returned, and notes the open session for this tab', async () => {
    const { result } = await signedInAsPlatformAdmin()
    act(() => {
      result.current.startImpersonation({ ...SUPPORT_START, tenantName: 'Acme Cargo', startedByName: 'Ada Nwachukwu' })
    })
    expect(result.current.session).toMatchObject({
      tenantName: 'Acme Cargo',
      startedByName: 'Ada Nwachukwu',
      readOnly: true,
    })
    expect(JSON.parse(window.sessionStorage.getItem(MARKER) ?? '{}')).toEqual({ sessionId: 'sess-1', tenantId: 'tenant-A' })
  })

  it('exit ends the server session once and forgets the note', async () => {
    const { result } = await signedInAsPlatformAdmin()
    act(() => {
      result.current.startImpersonation(SUPPORT_START)
    })
    act(() => {
      result.current.exitImpersonation()
    })
    expect(platformApi.endImpersonation).toHaveBeenCalledExactlyOnceWith('sess-1')
    expect(window.sessionStorage.getItem(MARKER)).toBeNull()
  })

  it('after a reload, ends the session the tab left open as abandoned', async () => {
    window.sessionStorage.setItem(MARKER, JSON.stringify({ sessionId: 'sess-left', tenantId: 'tenant-A' }))
    vi.mocked(silentRefresh).mockResolvedValue({ idToken: fakeJwt(PLATFORM_CLAIMS, 3600), expiresIn: 3600 })

    renderHook(() => useSession(), { wrapper: SessionProvider })
    await act(async () => {})

    expect(platformApi.endImpersonation).toHaveBeenCalledExactlyOnceWith('sess-left', 'abandoned')
    expect(window.sessionStorage.getItem(MARKER)).toBeNull()
  })

  it('a reload with nothing left open ends nothing', async () => {
    vi.mocked(silentRefresh).mockResolvedValue({ idToken: fakeJwt(PLATFORM_CLAIMS, 3600), expiresIn: 3600 })
    renderHook(() => useSession(), { wrapper: SessionProvider })
    await act(async () => {})
    expect(platformApi.endImpersonation).not.toHaveBeenCalled()
  })
})

describe('supportSessionView', () => {
  const admin = {
    userId: 'platform-1',
    tenantId: 'PLATFORM',
    tenantName: null,
    role: 'platform_admin',
    roles: ['platform_admin'],
    isPlatformAdmin: true,
    impersonatedBy: null,
    startedByName: null,
    sessionId: null,
    readOnly: false,
    expiresAt: 0,
    tokenType: 'cognito',
  } as unknown as Session

  it('shows the tenant as a read-only Tenant Admin, for the admin who started it', () => {
    expect(supportSessionView(admin, { ...SUPPORT_START, tenantName: 'Acme Cargo' })).toMatchObject({
      userId: 'platform-1',
      tenantId: 'tenant-A',
      tenantName: 'Acme Cargo',
      role: 'tenant_admin',
      roles: ['tenant_admin'],
      isPlatformAdmin: false,
      impersonatedBy: 'platform-1',
      sessionId: 'sess-1',
      readOnly: true,
      expiresAt: Date.parse(SUPPORT_START.expiresAt),
    })
  })
})

describe('SupportSessionExit', () => {
  const support = { tenantId: 'tenant-A', readOnly: true } as Session
  const platform = { tenantId: 'PLATFORM', readOnly: false } as Session

  function renderAt(session: Session | null) {
    const value = (s: Session | null) => ({ session: s, status: s ? 'authenticated' : 'unauthenticated' }) as SessionContextValue
    const tree = (s: Session | null) => (
      <SessionContext.Provider value={value(s)}>
        <SupportSessionExit />
        <Routes>
          <Route path="/dashboard" element={<p>Tenant dashboard</p>} />
          <Route path="/platform/tenants/:id" element={<p>Tenant 360</p>} />
          <Route path="/login" element={<p>Sign in</p>} />
        </Routes>
      </SessionContext.Provider>
    )
    const rendered = render(<MemoryRouter initialEntries={['/dashboard']}>{tree(session)}</MemoryRouter>)
    return { rerender: (s: Session | null) => rendered.rerender(<MemoryRouter initialEntries={['/dashboard']}>{tree(s)}</MemoryRouter>) }
  }

  it('lands on the tenant’s Tenant 360 when the session ends', () => {
    const { rerender } = renderAt(support)
    expect(screen.getByText('Tenant dashboard')).toBeInTheDocument()
    rerender(platform)
    expect(screen.getByText('Tenant 360')).toBeInTheDocument()
  })

  it('does nothing on sign-out', () => {
    const { rerender } = renderAt(support)
    rerender(null)
    expect(screen.getByText('Tenant dashboard')).toBeInTheDocument()
  })
})
