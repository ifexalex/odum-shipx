import type { JSX, ReactNode } from 'react'
import { Navigate, useLocation } from 'react-router-dom'
import { loginUrlFor } from './returnPath'
import { homePathForRole } from './roleHome'
import { SessionLoading } from './SessionLoading'
import { supportSessionExitPath } from './supportSessionExit'
import { useSession } from './SessionContext'
import type { UserRole } from './types'

export interface RoleGuardProps {
  allow: UserRole[]
  children: ReactNode
  /** Where to send an unauthenticated visitor. Defaults to "/login". */
  unauthenticatedRedirectTo?: string
}

// This is a UX convenience, not a security boundary (CLAUDE.md principle —
// tenant isolation and role enforcement are backend properties). A role
// hitting a route it shouldn't see gets redirected client-side; the *real*
// protection is that the API returns 403 regardless. Treat any mismatch here
// as a frontend nav bug to fix, not a permission system to harden.
//
// Two distinct redirect targets (06_routing_rbac_and_navigation.md AC):
// no session at all -> /login; authenticated but wrong role -> that role's
// own home page (never a blank screen, never the wrong tenant's nav).
export function RoleGuard({ allow, children, unauthenticatedRedirectTo = '/login' }: RoleGuardProps): JSX.Element {
  const { session, status } = useSession()
  const location = useLocation()

  // SessionProvider's mount-time silent-restore (httpOnly refresh-token
  // cookie → fresh ID token) is still in flight — wait for it rather than
  // bouncing to /login, or a page reload would always show the login screen
  // for a moment even when the session is about to come back.
  if (status === 'loading') {
    return <SessionLoading />
  }

  if (status !== 'authenticated' || !session) {
    // A visitor sent to /login keeps the page they asked for, so signing in lands them there (UX-04).
    const to = unauthenticatedRedirectTo === '/login' ? loginUrlFor(location.pathname, location.search) : unauthenticatedRedirectTo
    return <Navigate to={to} replace />
  }

  // Authorization is governed by the user's full role set, not just the
  // currently active/display role — a route allowed for either of a
  // multi-role user's roles must not bounce them just because the *other*
  // role is active for nav/display purposes.
  if (!allow.some((role) => session.roles.includes(role))) {
    // Just after a support session ends, its Tenant 360, so this redirect and shell/SupportSessionExit agree (IM-13).
    return <Navigate to={supportSessionExitPath() ?? homePathForRole(session.role)} replace />
  }

  return <>{children}</>
}
