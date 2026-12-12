import type { UserRole } from '../auth/types'
import type { ReleaseNote, ReleaseNoteStatus } from './releaseNotes'

const _CREATE_ROLES: UserRole[] = ['nigeria_office_staff', 'accounting_staff', 'finance_manager', 'tenant_admin']
const _SPLIT_ROLES: UserRole[] = ['nigeria_office_staff', 'tenant_admin']
const _PICKUP_CODE_ROLES: UserRole[] = ['nigeria_office_staff', 'tenant_admin']
const _STORAGE_OVERRIDE_ROLES: UserRole[] = ['accounting_staff', 'finance_manager', 'tenant_admin']
const _PICKUP_ROLES: UserRole[] = ['warehouse_attendant']

export function isTerminalReleaseStatus(status: ReleaseNoteStatus): boolean {
  return status === 'picked_up' || status === 'expired' || status === 'cancelled'
}

export function canCreateReleaseNote(role: UserRole): boolean {
  return _CREATE_ROLES.includes(role)
}

export function canRecordPickup(note: ReleaseNote, role: UserRole): boolean {
  return _PICKUP_ROLES.includes(role) && note.status === 'active'
}

export function canSplitNote(note: ReleaseNote, role: UserRole): boolean {
  return _SPLIT_ROLES.includes(role) && note.status === 'active'
}

/** Operations staff and admins can send the customer a new pickup code for an active note. */
export function canSendPickupCode(note: ReleaseNote, role: UserRole): boolean {
  return _PICKUP_CODE_ROLES.includes(role) && note.status === 'active' && note.pickup_code_configured !== false
}

/** Finance or Tenant Admin can let goods go with storage unpaid, while unpaid storage is stopping the pickup (JD-4). */
export function canAllowUnpaidStorage(note: ReleaseNote, role: UserRole): boolean {
  return _STORAGE_OVERRIDE_ROLES.includes(role) && note.status === 'active' && note.pickup_blocked_by_storage === true
}

/** "SMS and email" from the channel names the API reports a code was sent on. */
export function sentViaLabel(channels: string[]): string {
  const names = channels.map((c) => (c === 'sms' ? 'SMS' : c === 'whatsapp' ? 'WhatsApp' : c))
  return names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}` : (names[0] ?? '')
}

export function releaseTypeLabel(note: ReleaseNote): string {
  return note.is_partial_release ? 'Partial release' : 'Full release'
}
