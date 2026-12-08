import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { completeInteractiveLogin, signIn, signOut } from './authClient'
import { establishServerSession, revokeServerSession, silentRefresh } from './sessionApi'
import { useSession } from './SessionContext'
import { SessionProvider } from './SessionProvider'
import { getAuthHeaders, getSupportSessionId } from './tokenStore'
import type { SupportSessionStart } from './types'

vi.mock('./authClient', () => ({
  signIn: vi.fn(),
  signOut: vi.fn(),
  completeInteractiveLogin: vi.fn(),
}))

// The Cognito refresh token never lives in JS memory past the single
// establishServerSession() call at login — silentRefresh() (backed by the
// httpOnly cookie services/auth/handler.py sets) is the only refresh path
// SessionProvider has left; see tokenStore.ts's comment on why there's no
// refreshToken field to mock a value into here.
vi.mock('./sessionApi', () => ({
  establishServerSession: vi.fn(),
  silentRefresh: vi.fn(),
  revokeServerSession: vi.fn(),
}))

function fakeJwt(claims: Record<string, unknown>, expiresInSeconds: number): string {
  const base64url = (input: string): string =>
    btoa(input).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
  const exp = Math.floor(Date.now() / 1000) + expiresInSeconds
  const header = base64url(JSON.stringify({ alg: 'none' }))
  const payload = base64url(JSON.stringify({ ...claims, exp }))
  return `${header}.${payload}.signature`
}

const ADMIN_CLAIMS = { sub: 'admin-1', 'custom:tenant_id': 't1', 'cognito:groups': 't1:tenant_admin' }

function supportStart(expiresInSeconds: number): SupportSessionStart {
  return {
    sessionId: 'sess-1',
    tenantId: 'tenant-A',
    expiresAt: new Date(Date.now() + expiresInSeconds * 1000).toISOString(),
    tenantName: 'Acme',
  }
}

// Every mount fires the silent-restore effect — settle it (default: no cookie,
// so it resolves to 'unauthenticated', matching a fresh test environment)
// before the test proceeds, the same way a real app waits past SessionLoading.
async function renderSession() {
  const rendered = renderHook(() => useSession(), { wrapper: SessionProvider })
  await act(async () => {})
  return rendered
}

describe('SessionProvider', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(silentRefresh).mockResolvedValue(null)
    vi.mocked(establishServerSession).mockResolvedValue(undefined)
    vi.mocked(revokeServerSession).mockResolvedValue(undefined)
  })

  afterEach(() => {
    vi.useRealTimers()
  })

  it('starts in "loading" status while the mount-time silent restore is in flight', () => {
    // Deliberately not awaited — this is the synchronous instant right after
    // mount, before any effect has had a chance to run its microtask. Unmount
    // immediately so that microtask (still in flight) finds its effect
    // already cleaned up and never calls setState outside of act().
    const { result, unmount } = renderHook(() => useSession(), { wrapper: SessionProvider })
    expect(result.current.status).toBe('loading')
    unmount()
  })

  it('restores an authenticated session on mount from the httpOnly refresh cookie, with no login() call', async () => {
    const idToken = fakeJwt(ADMIN_CLAIMS, 3600)
    vi.mocked(silentRefresh).mockResolvedValue({ idToken, expiresIn: 3600 })

    const { result } = await renderSession()

    expect(result.current.status).toBe('authenticated')
    expect(result.current.session?.tenantId).toBe('t1')
    expect(getAuthHeaders()).toEqual({ Authorization: `Bearer ${idToken}` })
    expect(signIn).not.toHaveBeenCalled()
  })

  // Found live 2026-12-07: a cookie for an account no ShipX company knows made every page spin until site data was
  // cleared — the session could not be built, the throw escaped the mount-time restore and the status stayed 'loading'.
  it('drops a restored session it cannot use: signs out, clears the cookie, never hangs in "loading"', async () => {
    vi.mocked(silentRefresh).mockResolvedValue({ idToken: fakeJwt({ sub: 'orphan-1' }, 3600), expiresIn: 3600 })

    const { result } = await renderSession()

    expect(result.current.status).toBe('unauthenticated')
    expect(result.current.session).toBeNull()
    expect(revokeServerSession).toHaveBeenCalledOnce()
    expect(getAuthHeaders()).toEqual({})
  })

  it('clears the cookie the sign-in callback set when the account has no ShipX company', async () => {
    vi.mocked(completeInteractiveLogin).mockResolvedValue({
      idToken: fakeJwt({ sub: 'orphan-1' }, 3600), accessToken: 'a', refreshToken: '', tenantId: null, role: null, roles: null,
    })
    const { result } = await renderSession()

    let error: unknown
    await act(async () => {
      await result.current.completeLogin!('code', 'state').catch((err: unknown) => { error = err })
    })

    expect((error as Error).message).toMatch(/isn't linked to a ShipX company/)
    expect(result.current.status).toBe('unauthenticated')
    expect(revokeServerSession).toHaveBeenCalledOnce()
  })

  it('settles to "unauthenticated" on mount when there is no valid session cookie to restore', async () => {
    const { result } = await renderSession()
    expect(result.current.status).toBe('unauthenticated')
    expect(result.current.session).toBeNull()
  })

  it('logs in, exposes the parsed session, and sets the auth header', async () => {
    const idToken = fakeJwt(ADMIN_CLAIMS, 3600)
    vi.mocked(signIn).mockResolvedValue({ idToken, accessToken: 'a', refreshToken: 'r' })

    const { result } = await renderSession()
    expect(result.current.status).toBe('unauthenticated')

    await act(async () => {
      await result.current.login('admin@acme.com', 'pw')
    })

    expect(result.current.status).toBe('authenticated')
    expect(result.current.session?.role).toBe('tenant_admin')
    expect(result.current.session?.tenantId).toBe('t1')
    expect(getAuthHeaders()).toEqual({ Authorization: `Bearer ${idToken}` })
    // The refresh token is handed to the backend to persist as an httpOnly
    // cookie — and never touches any variable this test (or the app) could
    // read back out afterward.
    expect(establishServerSession).toHaveBeenCalledWith('r', 'tenant')
  })

  it('still completes login when persisting the server session fails (current-tab session is not held hostage)', async () => {
    const idToken = fakeJwt(ADMIN_CLAIMS, 3600)
    vi.mocked(signIn).mockResolvedValue({ idToken, accessToken: 'a', refreshToken: 'r' })
    vi.mocked(establishServerSession).mockRejectedValue(new Error('network blip'))
    const { result } = await renderSession()

    await act(async () => {
      await result.current.login('admin@acme.com', 'pw')
    })

    expect(result.current.status).toBe('authenticated')
  })

  it('keeps status unauthenticated and rethrows on a failed login', async () => {
    vi.mocked(signIn).mockRejectedValue(new Error('Incorrect username or password.'))
    const { result } = await renderSession()

    await act(async () => {
      await expect(result.current.login('admin@acme.com', 'wrong')).rejects.toThrow(
        'Incorrect username or password.',
      )
    })

    expect(result.current.status).toBe('unauthenticated')
    expect(result.current.session).toBeNull()
  })

  it('logs out, clears the auth header, and revokes the server-side session', async () => {
    const idToken = fakeJwt(ADMIN_CLAIMS, 3600)
    vi.mocked(signIn).mockResolvedValue({ idToken, accessToken: 'a', refreshToken: 'r' })
    const { result } = await renderSession()
    await act(async () => {
      await result.current.login('admin@acme.com', 'pw')
    })

    await act(async () => {
      result.current.logout()
    })

    expect(signOut).toHaveBeenCalledOnce()
    expect(revokeServerSession).toHaveBeenCalledOnce()
    expect(result.current.status).toBe('unauthenticated')
    expect(result.current.session).toBeNull()
    expect(getAuthHeaders()).toEqual({})
  })

  it('silently refreshes the session ahead of expiry via the httpOnly cookie', async () => {
    vi.useFakeTimers()
    const idToken = fakeJwt(ADMIN_CLAIMS, 1000)
    vi.mocked(signIn).mockResolvedValue({ idToken, accessToken: 'a', refreshToken: 'r1' })
    const { result } = await renderSession()
    await act(async () => {
      await result.current.login('admin@acme.com', 'pw')
    })

    const refreshedToken = fakeJwt(ADMIN_CLAIMS, 1000)
    vi.mocked(silentRefresh).mockResolvedValue({ idToken: refreshedToken, expiresIn: 1000 })

    // Refresh fires at 80% of the 1000s lifetime = 800s.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(800_000)
    })

    expect(silentRefresh).toHaveBeenCalled()
    expect(getAuthHeaders()).toEqual({ Authorization: `Bearer ${refreshedToken}` })
  })

  it('logs the session out when the scheduled refresh finds the cookie gone (expired/revoked)', async () => {
    vi.useFakeTimers()
    const idToken = fakeJwt(ADMIN_CLAIMS, 1000)
    vi.mocked(signIn).mockResolvedValue({ idToken, accessToken: 'a', refreshToken: 'r1' })
    const { result } = await renderSession()
    await act(async () => {
      await result.current.login('admin@acme.com', 'pw')
    })

    vi.mocked(silentRefresh).mockResolvedValue(null)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(800_000)
    })

    expect(result.current.status).toBe('unauthenticated')
    expect(result.current.session).toBeNull()
    expect(getAuthHeaders()).toEqual({})
  })

  it('keeps the admin token active during a support session and names the session in X-Support-Session', async () => {
    vi.useFakeTimers()
    const idToken = fakeJwt(ADMIN_CLAIMS, 3600)
    vi.mocked(signIn).mockResolvedValue({ idToken, accessToken: 'a', refreshToken: 'r1' })
    const { result } = await renderSession()
    await act(async () => {
      await result.current.login('admin@acme.com', 'pw')
    })

    act(() => {
      result.current.startImpersonation(supportStart(1800))
    })

    expect(result.current.session?.readOnly).toBe(true)
    expect(result.current.session?.tenantId).toBe('tenant-A')
    expect(result.current.session?.role).toBe('tenant_admin')
    expect(result.current.session?.impersonatedBy).toBe('admin-1')
    expect(getAuthHeaders()).toEqual({ Authorization: `Bearer ${idToken}` })
    expect(getSupportSessionId()).toBe('sess-1')
  })

  it('keeps refreshing the admin token during a support session, and the refresh keeps showing the tenant', async () => {
    vi.useFakeTimers()
    const idToken = fakeJwt(ADMIN_CLAIMS, 1000)
    vi.mocked(signIn).mockResolvedValue({ idToken, accessToken: 'a', refreshToken: 'r1' })
    const { result } = await renderSession()
    await act(async () => {
      await result.current.login('admin@acme.com', 'pw')
    })
    act(() => {
      result.current.startImpersonation(supportStart(1800))
    })

    const refreshedToken = fakeJwt(ADMIN_CLAIMS, 3600)
    vi.mocked(silentRefresh).mockResolvedValue({ idToken: refreshedToken, expiresIn: 3600 })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(800_000)
    })

    expect(silentRefresh).toHaveBeenCalled()
    expect(getAuthHeaders()).toEqual({ Authorization: `Bearer ${refreshedToken}` })
    expect(result.current.session?.tenantId).toBe('tenant-A')
    expect(result.current.session?.readOnly).toBe(true)
    expect(getSupportSessionId()).toBe('sess-1')
  })

  it('restores the platform admin session on manual exit, with no leaked tenant state', async () => {
    const idToken = fakeJwt(ADMIN_CLAIMS, 3600)
    vi.mocked(signIn).mockResolvedValue({ idToken, accessToken: 'a', refreshToken: 'r1' })
    const { result } = await renderSession()
    await act(async () => {
      await result.current.login('admin@acme.com', 'pw')
    })

    act(() => {
      result.current.startImpersonation(supportStart(1800))
    })
    expect(result.current.session?.tenantId).toBe('tenant-A')

    act(() => {
      result.current.exitImpersonation()
    })

    expect(result.current.session?.tenantId).toBe('t1')
    expect(result.current.session?.role).toBe('tenant_admin')
    expect(result.current.session?.readOnly).toBe(false)
    expect(getAuthHeaders()).toEqual({ Authorization: `Bearer ${idToken}` })
    expect(getSupportSessionId()).toBeNull()
  })

  it('auto-exits and notifies on the support session hard expiry', async () => {
    vi.useFakeTimers()
    const idToken = fakeJwt(ADMIN_CLAIMS, 3600)
    vi.mocked(signIn).mockResolvedValue({ idToken, accessToken: 'a', refreshToken: 'r1' })
    const onImpersonationExpire = vi.fn()
    const rendered = renderHook(() => useSession(), {
      wrapper: ({ children }) => (
        <SessionProvider onImpersonationExpire={onImpersonationExpire}>{children}</SessionProvider>
      ),
    })
    await act(async () => {})
    const { result } = rendered
    await act(async () => {
      await result.current.login('admin@acme.com', 'pw')
    })

    act(() => {
      result.current.startImpersonation(supportStart(5))
    })

    await act(async () => {
      await vi.advanceTimersByTimeAsync(5_000)
    })

    expect(onImpersonationExpire).toHaveBeenCalledOnce()
    expect(result.current.session?.tenantId).toBe('t1')
    expect(getSupportSessionId()).toBeNull()
  })

  it('fires onSessionChange on every transition for query-cache invalidation (Task 09)', async () => {
    const idToken = fakeJwt(ADMIN_CLAIMS, 3600)
    vi.mocked(signIn).mockResolvedValue({ idToken, accessToken: 'a', refreshToken: 'r1' })
    const onSessionChange = vi.fn()
    const rendered = renderHook(() => useSession(), {
      wrapper: ({ children }) => <SessionProvider onSessionChange={onSessionChange}>{children}</SessionProvider>,
    })
    await act(async () => {})
    const { result } = rendered

    await act(async () => {
      await result.current.login('admin@acme.com', 'pw')
    })
    expect(onSessionChange).toHaveBeenCalledWith(expect.objectContaining({ tenantId: 't1' }))

    act(() => {
      result.current.logout()
    })
    expect(onSessionChange).toHaveBeenLastCalledWith(null)
  })

  it('setActiveRole switches the active/display role client-side with no request and no token change', async () => {
    const MULTI_ROLE_CLAIMS = {
      sub: 'user-1',
      'custom:tenant_id': 't1',
      'cognito:groups': 't1:nigeria_office_staff,t1:warehouse_attendant',
    }
    const idToken = fakeJwt(MULTI_ROLE_CLAIMS, 3600)
    vi.mocked(signIn).mockResolvedValue({ idToken, accessToken: 'a', refreshToken: 'r' })
    const { result } = await renderSession()
    await act(async () => {
      await result.current.login('multi@acme.com', 'pw')
    })
    expect(result.current.session?.role).toBe('nigeria_office_staff')
    // Mount's silent-restore already called this once — clear it so the
    // assertion below is specifically about setActiveRole, not the mount effect.
    vi.mocked(silentRefresh).mockClear()

    act(() => {
      result.current.setActiveRole('warehouse_attendant')
    })

    expect(result.current.session?.role).toBe('warehouse_attendant')
    expect(result.current.session?.roles.sort()).toEqual(['nigeria_office_staff', 'warehouse_attendant'])
    // No new token, no request — same idToken still active.
    expect(getAuthHeaders()).toEqual({ Authorization: `Bearer ${idToken}` })
    expect(silentRefresh).not.toHaveBeenCalled()
  })

  it('setActiveRole is a no-op when the role is not one of the user’s assigned roles', async () => {
    const idToken = fakeJwt(ADMIN_CLAIMS, 3600)
    vi.mocked(signIn).mockResolvedValue({ idToken, accessToken: 'a', refreshToken: 'r' })
    const { result } = await renderSession()
    await act(async () => {
      await result.current.login('admin@acme.com', 'pw')
    })

    act(() => {
      result.current.setActiveRole('warehouse_attendant')
    })

    expect(result.current.session?.role).toBe('tenant_admin')
  })
})
