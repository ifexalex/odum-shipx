/**
 * After a support session ends, by the banner's Exit button or by its 30-minute expiry, take the platform admin back to
 * that tenant's Tenant 360 (impersonation audit IM-13). Until 2026-12-07 the admin was left on the tenant page they had
 * been viewing, now under their own platform session.
 *
 * Mounted once, inside the router and outside the layouts: the banner itself unmounts with the session, so it cannot
 * see the session end. A sign-out (no session at all) goes to the sign-in page as usual.
 */
import { useEffect, useRef } from 'react'
import { useNavigate } from 'react-router-dom'
import { useSession } from '../auth/useSession'
import type { Session } from '../auth/types'

export function SupportSessionExit(): null {
  const { session } = useSession()
  const navigate = useNavigate()
  const previous = useRef<Session | null>(session)

  useEffect(() => {
    const before = previous.current
    previous.current = session
    if (before?.readOnly && session && !session.readOnly) {
      navigate(`/platform/tenants/${before.tenantId}`, { replace: true })
    }
  }, [session, navigate])

  return null
}
