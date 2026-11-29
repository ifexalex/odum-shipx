/**
 * Tenant 360 Users & access tab (platform audit Phases 2b and 2c, C-10, C-24): the tenant's staff, and the support
 * path for a locked-out tenant admin.
 *
 * For a tenant admin, support can resend the invite, send a password reset or sign them out of every device. The
 * tenant's own admins look after the rest of their staff, so these actions appear on admin rows only. Each asks for a
 * reason and a fresh re-authentication (the API client shows that prompt). Transferring admin rights needs a second
 * platform admin (decision D4), so it usually waits for approval.
 */
import { useQueryClient } from '@tanstack/react-query'
import { useState, type JSX } from 'react'
import { ApiError } from '../../../api/client'
import { platformTenantKeys } from '../../../api/keys'
import { describeOutcome } from '../../../api/platformSecurity'
import {
  platformApi,
  type Tenant,
  type TenantAdminRecoveryAction,
  type TenantUser,
} from '../../../api/tenantManagement'
import {
  Badge,
  Banner,
  Button,
  Card,
  CheckboxField,
  EmptyState,
  Field,
  LinesSkeleton,
  MenuButton,
  Modal,
  Select,
  StatusBadge,
  Table,
  UserCell,
} from '../../../design/components'
import { toast } from '../../../design/toast'
import { useCanPlatform } from '../../../hooks/usePlatformSecurity'
import { usePlatformTenantUsers } from '../../../hooks/usePlatformTenants'
import { formatDateTime } from '../../../lib/format'
import { SectionHead } from '../../../shell/SectionHead'
import styles from '../admin.module.css'

const ADMIN = 'tenant_admin'

function message(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback
}

function rolesOf(user: TenantUser): string[] {
  return user.roles?.length ? user.roles : [user.role]
}

function isAdmin(user: TenantUser): boolean {
  return rolesOf(user).includes(ADMIN)
}

function isStaff(user: TenantUser): boolean {
  return rolesOf(user).some((r) => r !== 'customer')
}

function roleLabel(role: string): string {
  return role.replace(/_/g, ' ')
}

// ---------------------------------------------------------------------------
// Resend invite, reset password, sign out everywhere
// ---------------------------------------------------------------------------

// One API call per action, so each is its own explicit gateway route.
const RECOVERY_CALLS: Record<TenantAdminRecoveryAction, (id: string, userId: string, reason: string) => Promise<unknown>> = {
  'resend-invite': (id, userId, reason) => platformApi.resendTenantAdminInvite(id, userId, reason),
  'reset-password': (id, userId, reason) => platformApi.resetTenantAdminPassword(id, userId, reason),
  'sign-out': (id, userId, reason) => platformApi.signOutTenantAdmin(id, userId, reason),
}

const RECOVERY: Record<TenantAdminRecoveryAction, { title: string; button: string; explain: string; done: string }> = {
  'resend-invite': {
    title: 'Resend invite',
    button: 'Resend invite',
    explain: 'Sends the invitation email again, with a new temporary password. Use it when the first one expired or was lost.',
    done: 'Invite sent again',
  },
  'reset-password': {
    title: 'Send password reset',
    button: 'Send reset email',
    explain: 'Emails a link to choose a new password. Their current password keeps working until they use it.',
    done: 'Password reset sent',
  },
  'sign-out': {
    title: 'Sign out everywhere',
    button: 'Sign out everywhere',
    explain: 'Ends every session on every device at once, for a lost or stolen device. They can sign in again straight away.',
    done: 'Signed out everywhere',
  },
}

function RecoveryModal({
  tenantId,
  user,
  action,
  onClose,
}: {
  tenantId: string
  user: TenantUser
  action: TenantAdminRecoveryAction
  onClose: () => void
}): JSX.Element {
  const [reason, setReason] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const copy = RECOVERY[action]

  async function submit(): Promise<void> {
    setSubmitting(true)
    setError(null)
    try {
      await RECOVERY_CALLS[action](tenantId, user.id, reason.trim())
      toast.success(copy.done, user.full_name)
      onClose()
    } catch (err) {
      setError(message(err, 'That did not work. Try again.'))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal open onClose={onClose} title={`${copy.title}: ${user.full_name}`} size="sm">
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && <Banner variant="error">{error}</Banner>}
        <p style={{ margin: 0, fontSize: 'var(--text-sm)' }}>{copy.explain}</p>
        <Field
          label="Reason"
          name="recovery_reason"
          required
          multiline
          helper="A ticket number or who asked. It goes on the platform audit log; the tenant's log shows that support acted."
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
        <div className={styles.modalActions}>
          <Button variant="ghost" onClick={onClose} disabled={submitting}>Cancel</Button>
          <Button loading={submitting} disabled={!reason.trim()} onClick={() => void submit()}>
            {copy.button}
          </Button>
        </div>
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------------------
// Transfer admin rights
// ---------------------------------------------------------------------------

function TransferAdminModal({
  tenant,
  users,
  onClose,
}: {
  tenant: Pick<Tenant, 'id' | 'slug' | 'company_name'>
  users: TenantUser[]
  onClose: () => void
}): JSX.Element {
  const qc = useQueryClient()
  const candidates = users.filter((u) => u.status === 'active' && isStaff(u) && !isAdmin(u))
  const admins = users.filter(isAdmin)
  const [toUserId, setToUserId] = useState('')
  const [fromUserId, setFromUserId] = useState('')
  const [deactivate, setDeactivate] = useState(false)
  const [reason, setReason] = useState('')
  const [confirmSlug, setConfirmSlug] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const previous = admins.find((a) => a.id === fromUserId)
  // With no other staff role the account could do nothing once admin is removed, so it must be deactivated.
  const mustDeactivate = !!previous && !rolesOf(previous).some((r) => r !== ADMIN && r !== 'customer')
  const willDeactivate = mustDeactivate || (!!previous && deactivate)
  const slugConfirmed = confirmSlug.trim().toLowerCase() === tenant.slug.toLowerCase()
  const canSubmit = !!toUserId && !!reason.trim() && slugConfirmed

  async function submit(): Promise<void> {
    setSubmitting(true)
    setError(null)
    try {
      const outcome = await platformApi.transferTenantAdmin(tenant.id, {
        to_user_id: toUserId,
        ...(previous ? { from_user_id: previous.id, deactivate_previous: willDeactivate } : {}),
        reason: reason.trim(),
        confirm: confirmSlug.trim(),
      })
      if (outcome.outcome === 'executed' && outcome.result) {
        toast.success('Admin rights transferred', outcome.result.new_admin.full_name)
        void qc.invalidateQueries({ queryKey: platformTenantKeys.users(tenant.id) })
      } else {
        toast.success('Sent for approval', describeOutcome(outcome))
      }
      onClose()
    } catch (err) {
      setError(message(err, 'The transfer could not be requested.'))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal open onClose={onClose} title={`Transfer admin rights: ${tenant.company_name}`} size="md">
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && <Banner variant="error">{error}</Banner>}
        <Select
          label="New admin"
          value={toUserId}
          onChange={(e) => setToUserId(e.target.value)}
          placeholder="Choose a staff member"
          options={candidates.map((u) => ({ value: u.id, label: `${u.full_name} (${rolesOf(u).map(roleLabel).join(', ')})` }))}
          empty={{ message: 'Every active staff member is already an admin. Invite the new admin as staff first.' }}
        />
        <Select
          label="Take admin rights from"
          optional
          value={fromUserId}
          onChange={(e) => {
            setFromUserId(e.target.value)
            setDeactivate(false)
          }}
          options={[
            { value: '', label: 'Nobody: add an admin and keep the others' },
            ...admins.map((a) => ({ value: a.id, label: a.status === 'active' ? a.full_name : `${a.full_name} (deactivated)` })),
          ]}
        />
        {previous && (
          <CheckboxField
            label={`Also deactivate ${previous.full_name}'s account`}
            hint={
              mustDeactivate
                ? 'Required: they have no other staff role, so the account could do nothing without admin rights.'
                : 'Leave it off to keep them as staff with their other roles.'
            }
            checked={willDeactivate}
            disabled={mustDeactivate}
            onChange={setDeactivate}
          />
        )}
        <Field label="Reason" name="transfer_reason" required multiline value={reason} onChange={(e) => setReason(e.target.value)} />
        <Field
          label={`Type ${tenant.slug} to confirm`}
          name="transfer_confirm"
          required
          autoComplete="off"
          value={confirmSlug}
          onChange={(e) => setConfirmSlug(e.target.value)}
        />
        <p style={{ margin: 0, fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
          Another platform admin must approve this before it runs. The new admin gets the rights first, then the previous
          admin loses them. Both are signed out so their next sign-in carries the change.
        </p>
        <div className={styles.modalActions}>
          <Button variant="ghost" onClick={onClose} disabled={submitting}>Cancel</Button>
          <Button loading={submitting} disabled={!canSubmit} onClick={() => void submit()}>
            Request transfer
          </Button>
        </div>
      </div>
    </Modal>
  )
}

// ---------------------------------------------------------------------------
// The tab
// ---------------------------------------------------------------------------

export function UsersTab({ tenant }: { tenant: Pick<Tenant, 'id' | 'slug' | 'company_name' | 'status'> }): JSX.Element {
  const { data: users = [], isLoading, error: loadError } = usePlatformTenantUsers(tenant.id)
  const canSupport = useCanPlatform('support')
  const canLifecycle = useCanPlatform('tenant_lifecycle')
  const [recovery, setRecovery] = useState<{ user: TenantUser; action: TenantAdminRecoveryAction } | null>(null)
  const [transferring, setTransferring] = useState(false)
  const open = tenant.status !== 'offboarded'

  if (loadError) return <Banner variant="error" title="Error">{message(loadError, 'Could not load users.')}</Banner>

  const staff = users.filter(isStaff)
  const showActions = canSupport && open
  return (
    <>
      <Card padding="none">
        <div style={{ padding: 'var(--space-4) var(--space-4) 0' }}>
          <SectionHead
            title="Staff"
            sub="Support can help a locked-out admin from here. The tenant's admins manage everyone else."
            action={
              canLifecycle && open ? (
                <Button variant="secondary" size="sm" disabled={isLoading} onClick={() => setTransferring(true)}>
                  Transfer admin rights
                </Button>
              ) : undefined
            }
          />
        </div>
        <Table
          columns={[
            { title: 'User' },
            { title: 'Roles' },
            { title: 'Status', type: 'status' },
            { title: 'Last sign-in', type: 'date' },
            ...(showActions ? [{ title: 'Actions', type: 'action' as const }] : []),
          ]}
          rows={staff.map((u) => ({
            cells: [
              <UserCell key="u" name={u.full_name} email={u.email} />,
              <span key="r" style={{ display: 'inline-flex', gap: 'var(--space-1)', flexWrap: 'wrap' }}>
                {rolesOf(u).map((r) => (
                  <Badge key={r} variant={r === ADMIN ? 'primary' : 'info'}>{roleLabel(r)}</Badge>
                ))}
              </span>,
              <StatusBadge key="s" kind="staffUser" status={u.status} />,
              <span key="l">{u.last_sign_in_at ? formatDateTime(u.last_sign_in_at) : 'Never'}</span>,
              ...(showActions
                ? [
                    isAdmin(u) ? (
                      <MenuButton
                        key="a"
                        label={`Recovery actions for ${u.full_name}`}
                        items={(Object.keys(RECOVERY) as TenantAdminRecoveryAction[]).map((action) => ({
                          label: RECOVERY[action].title,
                          mutates: true,
                          // An invite or reset email only reaches an active account (the API refuses the rest).
                          disabled: action !== 'sign-out' && u.status !== 'active',
                          onSelect: () => setRecovery({ user: u, action }),
                        }))}
                      />
                    ) : (
                      <span key="a" />
                    ),
                  ]
                : []),
            ],
          }))}
          emptyState={isLoading ? <LinesSkeleton label="Loading users" /> : <EmptyState compact title="No staff users" />}
        />
      </Card>
      {recovery && (
        <RecoveryModal tenantId={tenant.id} user={recovery.user} action={recovery.action} onClose={() => setRecovery(null)} />
      )}
      {transferring && <TransferAdminModal tenant={tenant} users={staff} onClose={() => setTransferring(false)} />}
    </>
  )
}
