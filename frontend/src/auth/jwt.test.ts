import { afterEach, describe, expect, it, vi } from 'vitest'
import { buildSession, decodeJwt, normalizeEntraClaims, sessionFromIdToken } from './jwt'

function fakeJwt(claims: Record<string, unknown>): string {
  const base64url = (input: string): string =>
    btoa(input).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
  const header = base64url(JSON.stringify({ alg: 'none' }))
  const payload = base64url(JSON.stringify(claims))
  return `${header}.${payload}.signature`
}

describe('decodeJwt', () => {
  it('decodes the payload segment', () => {
    const token = fakeJwt({ sub: 'user-1', foo: 'bar' })
    expect(decodeJwt(token)).toEqual({ sub: 'user-1', foo: 'bar' })
  })

  it('throws on a malformed token', () => {
    expect(() => decodeJwt('not-a-jwt')).toThrow()
  })
})

describe('buildSession', () => {
  it('tells a signed-in account with no ShipX company what to do, in words a person can act on', () => {
    expect(() => buildSession({ sub: 'u1' })).toThrow(/isn't linked to a ShipX company/)
    expect(() => buildSession({ 'custom:tenant_id': 't1' })).toThrow(/missing required claims/)
  })

  const tenantId = 'aaaa-bbbb'

  it('parses a tenant user from comma-separated groups', () => {
    const session = buildSession({
      sub: 'user-1',
      'custom:tenant_id': tenantId,
      'cognito:groups': `${tenantId}:nigeria_office_staff`,
      exp: 1700000000,
    })
    expect(session.role).toBe('nigeria_office_staff')
    expect(session.tenantId).toBe(tenantId)
    expect(session.isPlatformAdmin).toBe(false)
    expect(session.expiresAt).toBe(1700000000_000)
    expect(session.tokenType).toBe('cognito')
  })

  it('parses groups passed as an unquoted bracketed string', () => {
    const session = buildSession({
      sub: 'user-1',
      'custom:tenant_id': tenantId,
      'cognito:groups': `[${tenantId}:tenant_admin]`,
    })
    expect(session.role).toBe('tenant_admin')
  })

  it('parses groups passed as a real JSON array', () => {
    const session = buildSession({
      sub: 'user-1',
      'custom:tenant_id': tenantId,
      'cognito:groups': [`${tenantId}:china_office_staff`],
    })
    expect(session.role).toBe('china_office_staff')
  })

  it('recognizes the platform_admin group with no tenant prefix', () => {
    const session = buildSession({
      sub: 'admin-1',
      'custom:tenant_id': 'PLATFORM',
      'cognito:groups': 'platform_admin',
    })
    expect(session.role).toBe('platform_admin')
    expect(session.isPlatformAdmin).toBe(true)
  })

  it('falls back to customer when no group matches the tenant', () => {
    const session = buildSession({
      sub: 'user-1',
      'custom:tenant_id': tenantId,
      'cognito:groups': 'some-other-tenant:tenant_admin',
    })
    expect(session.role).toBe('customer')
  })

  it('ignores impersonation claims: a support session is never read from a token (impersonation audit Phase 3)', () => {
    const session = buildSession({
      sub: 'some-user',
      'custom:tenant_id': tenantId,
      'cognito:groups': `${tenantId}:tenant_admin`,
      impersonated_by: 'platform-admin-1',
      session_id: 'sess-1',
      read_only: 'true',
    })
    expect(session.readOnly).toBe(false)
    expect(session.tokenType).toBe('cognito')
    expect(session.impersonatedBy).toBeNull()
    expect(session.sessionId).toBeNull()
  })

  it('parses bare tenant_id + role claims (no groups)', () => {
    const session = buildSession({
      sub: 'target-admin-1',
      tenant_id: tenantId,
      role: 'tenant_admin',
      exp: Math.floor(Date.now() / 1000) + 1800,
    })
    expect(session.tenantId).toBe(tenantId)
    expect(session.role).toBe('tenant_admin')
    expect(session.readOnly).toBe(false)
  })

  it('throws when required claims are missing', () => {
    expect(() => buildSession({ 'custom:tenant_id': tenantId })).toThrow()
    expect(() => buildSession({ sub: 'user-1' })).toThrow()
  })

  it('collects every matching group into roles, not just the first (multi-role staff support)', () => {
    const session = buildSession({
      sub: 'user-1',
      'custom:tenant_id': tenantId,
      'cognito:groups': `${tenantId}:nigeria_office_staff,${tenantId}:warehouse_attendant`,
    })
    expect(session.roles.sort()).toEqual(['nigeria_office_staff', 'warehouse_attendant'])
  })

  it('uses custom:role for the primary/active role among multiple assigned roles', () => {
    const session = buildSession({
      sub: 'user-1',
      'custom:tenant_id': tenantId,
      'custom:role': 'warehouse_attendant',
      'cognito:groups': `${tenantId}:nigeria_office_staff,${tenantId}:warehouse_attendant`,
    })
    expect(session.role).toBe('warehouse_attendant')
    expect(session.roles.sort()).toEqual(['nigeria_office_staff', 'warehouse_attendant'])
  })

  it('falls back to a deterministic role when custom:role is absent', () => {
    const session = buildSession({
      sub: 'user-1',
      'custom:tenant_id': tenantId,
      'cognito:groups': `${tenantId}:nigeria_office_staff,${tenantId}:warehouse_attendant`,
    })
    // Alphabetically first — 'nigeria_office_staff' < 'warehouse_attendant'.
    expect(session.role).toBe('nigeria_office_staff')
  })

  it('falls back when custom:role names a role the user no longer holds', () => {
    const session = buildSession({
      sub: 'user-1',
      'custom:tenant_id': tenantId,
      'custom:role': 'tenant_admin',
      'cognito:groups': `${tenantId}:nigeria_office_staff,${tenantId}:warehouse_attendant`,
    })
    expect(session.role).toBe('nigeria_office_staff')
  })

  it('single-role sessions get a roles array containing just that role', () => {
    const session = buildSession({
      sub: 'user-1',
      'custom:tenant_id': tenantId,
      'cognito:groups': `${tenantId}:tenant_admin`,
    })
    expect(session.roles).toEqual(['tenant_admin'])
  })

  it('parses accounting_staff and finance_manager roles without falling back to customer', () => {
    const acct = buildSession({
      sub: 'acct-1',
      'custom:tenant_id': tenantId,
      'cognito:groups': `${tenantId}:accounting_staff`,
    })
    expect(acct.role).toBe('accounting_staff')
    expect(acct.roles).toEqual(['accounting_staff'])

    const fm = buildSession({
      sub: 'fm-1',
      'custom:tenant_id': tenantId,
      'cognito:groups': `${tenantId}:finance_manager`,
    })
    expect(fm.role).toBe('finance_manager')
    expect(fm.roles).toEqual(['finance_manager'])
  })
})

describe('sessionFromIdToken', () => {
  it('decodes a JWT end-to-end into a Session', () => {
    const token = fakeJwt({
      sub: 'user-1',
      'custom:tenant_id': 'aaaa-bbbb',
      'cognito:groups': 'aaaa-bbbb:customer',
      exp: 1700000000,
    })
    expect(sessionFromIdToken(token).role).toBe('customer')
  })
})

describe('buildSession — Entra claim shape', () => {
  const tenantId = 'aaaa-bbbb'

  it('reads oid / tenant_id / groups / role from an Entra token', () => {
    const session = buildSession({
      oid: 'entra-obj-1',
      tenant_id: tenantId,
      groups: [`${tenantId}:tenant_admin`, `${tenantId}:china_office_staff`],
      role: 'tenant_admin',
      exp: 1700000000,
    })
    expect(session.userId).toBe('entra-obj-1')
    expect(session.tenantId).toBe(tenantId)
    expect(session.roles.sort()).toEqual(['china_office_staff', 'tenant_admin'])
    expect(session.role).toBe('tenant_admin')
  })

  it('handles a comma-separated Entra groups string', () => {
    const session = buildSession({
      oid: 'entra-obj-2',
      tenant_id: tenantId,
      groups: `${tenantId}:customer`,
      exp: 1700000000,
    })
    expect(session.roles).toEqual(['customer'])
  })
})

// Real CIAM tokens carry group directory OBJECT IDS (GUIDs) in `groups`, not
// canonical names, and omit a tenant_id claim for platform admins. These assert
// the EntraClaimsMapper parity ported into jwt.ts.
describe('normalizeEntraClaims', () => {
  const PLATFORM_ADMIN_GID = '7eec8dba-c70f-4043-b84d-5c3a82b86c37'

  it('maps the platform_admin group GUID to the canonical name and derives tenant_id=PLATFORM', () => {
    const { tenantId, groups } = normalizeEntraClaims(
      { oid: 'o1', groups: [PLATFORM_ADMIN_GID] },
      { [PLATFORM_ADMIN_GID]: 'platform_admin' },
    )
    expect(tenantId).toBe('PLATFORM')
    expect(groups).toEqual(['platform_admin'])
  })

  it('synthesizes a canonical group from the role + tenant_id claims when groups carries only GUIDs', () => {
    const { tenantId, groups } = normalizeEntraClaims(
      { oid: 'o2', tenant_id: 'aaaa-bbbb', role: 'tenant_admin', groups: ['some-unmapped-guid'] },
      {},
    )
    expect(tenantId).toBe('aaaa-bbbb')
    expect(groups).toEqual(['aaaa-bbbb:tenant_admin'])
  })

  it('drops unmapped GUIDs and yields no tenant when nothing identifies the user', () => {
    const { tenantId, groups } = normalizeEntraClaims({ oid: 'o3', groups: ['unknown-guid'] }, {})
    expect(tenantId).toBe('')
    expect(groups).toEqual([])
  })
})

describe('buildSession — Entra provider (CIAM GUID token)', () => {
  afterEach(() => vi.unstubAllEnvs())

  it('builds a platform-admin session from oid + group GUID with no tenant_id/role claim', () => {
    vi.stubEnv('VITE_AUTH_PROVIDER', 'entra')
    vi.stubEnv('VITE_ENTRA_PLATFORM_ADMIN_GROUP_ID', '7eec8dba-c70f-4043-b84d-5c3a82b86c37')
    const session = buildSession({
      oid: 'entra-admin-1',
      groups: ['7eec8dba-c70f-4043-b84d-5c3a82b86c37'],
      exp: 1700000000,
    })
    expect(session.userId).toBe('entra-admin-1')
    expect(session.tenantId).toBe('PLATFORM')
    expect(session.role).toBe('platform_admin')
    expect(session.isPlatformAdmin).toBe(true)
  })

  it('builds a tenant-user session from the DB-injected tenant_id + role claims', () => {
    vi.stubEnv('VITE_AUTH_PROVIDER', 'entra')
    const session = buildSession({
      oid: 'entra-user-1',
      tenant_id: 'aaaa-bbbb',
      role: 'nigeria_office_staff',
      groups: ['irrelevant-directory-guid'],
      exp: 1700000000,
    })
    expect(session.tenantId).toBe('aaaa-bbbb')
    expect(session.roles).toEqual(['nigeria_office_staff'])
    expect(session.role).toBe('nigeria_office_staff')
  })
})

// Entra External ID does not emit the claims provider's tenant_id/role into the
// token, so the backend resolves them from tenant_user (by the oid that IS in
// the token) and returns them alongside it.
describe('buildSession — backend-resolved context', () => {
  afterEach(() => vi.unstubAllEnvs())

  it('uses the server tenant/role when the token carries no tenant claim', () => {
    vi.stubEnv('VITE_AUTH_PROVIDER', 'entra')
    const session = buildSession(
      { oid: 'entra-oid-9', groups: ['an-unmapped-directory-guid'], exp: 1700000000 },
      { tenantId: 'tenant-abc', role: 'nigeria_office_staff' },
    )
    expect(session.tenantId).toBe('tenant-abc')
    expect(session.userId).toBe('entra-oid-9')
    expect(session.role).toBe('nigeria_office_staff')
    expect(session.roles).toEqual(['nigeria_office_staff'])
  })

  it('prefers a tenant_id already in the token over the server value', () => {
    vi.stubEnv('VITE_AUTH_PROVIDER', 'entra')
    const session = buildSession(
      { oid: 'o1', tenant_id: 'from-token', role: 'tenant_admin', exp: 1700000000 },
      { tenantId: 'from-server', role: 'customer' },
    )
    expect(session.tenantId).toBe('from-token')
    expect(session.role).toBe('tenant_admin')
  })

  it('still throws when neither the token nor the server supplies a tenant', () => {
    vi.stubEnv('VITE_AUTH_PROVIDER', 'entra')
    expect(() => buildSession({ oid: 'o1', exp: 1700000000 }, {})).toThrow()
  })

  it('maps a server platform_admin role to the prefixless group', () => {
    vi.stubEnv('VITE_AUTH_PROVIDER', 'entra')
    const session = buildSession({ oid: 'pa', exp: 1700000000 }, { tenantId: 'PLATFORM', role: 'platform_admin' })
    expect(session.isPlatformAdmin).toBe(true)
    expect(session.role).toBe('platform_admin')
  })
})
