import type { Session, UserRole } from './types'

/**
 * True if ``roles`` includes at least one of ``allowed``.
 * Use this instead of ``session.role === ...`` so multi-role users see every
 * action their assigned roles authorize (matching backend ``ctx.has_role``).
 */
export function hasRole(roles: readonly UserRole[] | null | undefined, ...allowed: UserRole[]): boolean {
  if (!roles || roles.length === 0) return false
  return allowed.some((role) => roles.includes(role))
}

/** Convenience wrapper accepting a ``Session`` (null-safe). */
export function sessionHasRole(session: Session | null | undefined, ...allowed: UserRole[]): boolean {
  return hasRole(session?.roles, ...allowed)
}

/** Finance roles — accounting staff and finance manager. */
export const FINANCE_ROLES: readonly UserRole[] = ['accounting_staff', 'finance_manager']

/** Roles authorized for financial writes and tenant-wide financial reads. */
export const FINANCE_OR_ADMIN_ROLES: readonly UserRole[] = ['tenant_admin', 'finance_manager', 'accounting_staff']

/** Roles with Head of Finance approval authority. */
export const FINANCE_APPROVER_ROLES: readonly UserRole[] = ['tenant_admin', 'finance_manager']

export function isFinanceOrAdminRole(role: UserRole | null | undefined): boolean {
  return role != null && FINANCE_OR_ADMIN_ROLES.includes(role)
}

export function isFinanceApproverRole(role: UserRole | null | undefined): boolean {
  return role != null && FINANCE_APPROVER_ROLES.includes(role)
}
