import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type JSX } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { configApi, usersApi, type TenantUser, type TenantUserRole } from '../../api/tenantManagement'
import { configKeys, staffKeys } from '../../api/keys'
import { STALE_30S } from '../../lib/queryClient'
import { useSession } from '../../auth/useSession'
import { Action, Banner, Button, Kvp, LocaleCard, type StaffLocale, RoleBadge, StatusBadge, PageSkeleton, ConfirmDialog } from '../../design/components'
import { PageHeader } from '../../shell/PageHeader'
import { ActivityFeed } from '../../shell/ActivityFeed'
import { RoleCheckboxList } from './RoleCheckboxList'
import styles from './admin.module.css'
import { formatDate, formatDateTime } from '../../lib/format'
import { useBreadcrumbLabel } from '../../shell/breadcrumbs'
import { roleLabel } from '../../design/status'
import { toast } from '../../design/toast'
import { Section } from '../../shell/Section'
import { DetailPage } from '../../shell/DetailPage'


const ROLE_OPTIONS: TenantUserRole[] = [
  'tenant_admin',
  'china_office_staff',
  'nigeria_office_staff',
  'accounting_staff',
  'finance_manager',
  'warehouse_attendant',
]

export function StaffUserDetail(): JSX.Element {
  const { id } = useParams<{ id: string }>()
  const { session } = useSession()
  const location = useLocation()
  const navigate = useNavigate()
  const stateUser = (location.state as { user?: TenantUser } | null)?.user ?? null

  const qc = useQueryClient()

  const { data: user = null, isLoading: loading, error: loadError } = useQuery({
    queryKey: staffKeys.detail(id ?? ''),
    queryFn: () => usersApi.get(id!),
    enabled: !!id,
    ...(stateUser ? { initialData: stateUser } : {}),
    staleTime: STALE_30S,
  })
  // Server-served role-to-action map (TC-05) — keeps this screen aligned with backend handler role tuples.
  const { data: permissionsData } = useQuery({
    queryKey: configKeys.permissions(),
    queryFn: () => configApi.getPermissions(),
    staleTime: STALE_30S,
  })
  const { data: sessionsData } = useQuery({
    queryKey: staffKeys.sessions(id ?? ''),
    queryFn: () => usersApi.getSessions(id!),
    enabled: !!id,
    staleTime: STALE_30S,
  })
  // Names this record in the breadcrumb once loaded (FD-46).
  useBreadcrumbLabel(user?.full_name)

  const [editRoles, setEditRoles] = useState<TenantUserRole[] | null>(null)
  const [editPrimaryRole, setEditPrimaryRole] = useState<TenantUserRole | null>(null)
  const [saving, setSaving] = useState(false)
  const [confirmDeactivate, setConfirmDeactivate] = useState(false)
  const [confirmSignOut, setConfirmSignOut] = useState(false)
  const [savingLocale, setSavingLocale] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  const error =
    actionError ??
    (loadError
      ? loadError instanceof ApiError
        ? loadError.message
        : 'Could not load user.'
      : null)

  // The locale select is an *editable* field previously seeded from inside the
  // fetch (`setLocale(result.locale …)`). Deriving it outright would discard a
  // half-made choice whenever the query refetched — the CompanySettings bug
  // class from 7.149. So `localeDraft` holds only a choice the user has
  // actually made, and the server value shows through until then; saving clears
  // the draft so the refetched value takes over again.
  const [localeDraft, setLocaleDraft] = useState<StaffLocale | null>(null)
  const locale: StaffLocale = localeDraft ?? (user?.locale === 'zh' ? 'zh' : 'en')

  const applyUser = (updated: TenantUser): void => {
    qc.setQueryData(staffKeys.detail(id ?? ''), updated)
  }

  async function handleSaveRoles(): Promise<void> {
    if (!user || !editRoles || editRoles.length === 0) return
    setSaving(true)
    setActionError(null)
    try {
      const updated = await usersApi.update(user.id, {
        roles: editRoles,
        primary_role: editPrimaryRole ?? editRoles[0],
      })
      toast.success('Roles updated', updated.full_name)
      applyUser(updated)
      setEditRoles(null)
      setEditPrimaryRole(null)
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : 'Could not update roles.')
    } finally {
      setSaving(false)
    }
  }

  async function handleAction(
    action: 'resend' | 'activate' | 'reset' | 'deactivate' | 'reactivate' | 'sign_out',
  ): Promise<void> {
    if (!user) return
    setSaving(true)
    setActionError(null)
    try {
      if (action === 'resend') {
        await usersApi.resendInvite(user.id)
        toast.success('Invite email resent.')
      } else if (action === 'activate') {
        await usersApi.resendActivation(user.id)
        toast.success('Activation link sent.')
      } else if (action === 'reset') {
        await usersApi.resetPassword(user.id)
        toast.success('Password reset email sent.')
      } else if (action === 'sign_out') {
        await usersApi.signOutEverywhere(user.id)
        void qc.invalidateQueries({ queryKey: staffKeys.sessions(user.id) })
        toast.success('Signed out of all devices.')
      } else if (action === 'reactivate') {
        const updated = await usersApi.reactivate(user.id)
        applyUser({ ...user, ...updated })
        toast.success('User reactivated — they can sign in again.')
      } else {
        await usersApi.deactivate(user.id)
        applyUser({ ...user, status: 'deactivated' })
        toast.success('User deactivated.')
      }
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : 'Action failed.')
    } finally {
      setSaving(false)
    }
  }

  async function handleSaveLocale(): Promise<void> {
    if (!user) return
    setSavingLocale(true)
    setActionError(null)
    try {
      const updated = await usersApi.update(user.id, { locale })
      applyUser(updated)
      setLocaleDraft(null)
      toast.success('Notification language updated.')
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : 'Could not update locale.')
    } finally {
      setSavingLocale(false)
    }
  }

  if (loading && !user) return <PageSkeleton kind="detail" label="Loading the page" />
  if (error && !user)
    return (
      <>
        <PageHeader title="Staff member" />
        <div className={styles.banner}><Banner variant="error">{error}</Banner></div>
      </>
    )
  if (!user) return <></>

  const assignedRoles = user.roles.length > 0 ? user.roles : [user.role]
  const localeDirty = locale !== (user.locale === 'zh' ? 'zh' : 'en')

  return (
    <DetailPage
      header={
        <PageHeader
          title={user.full_name}
          meta={user.email}
          status={
            <>
              <StatusBadge kind="staffUser" status={user.status} />
              <RoleBadge role={user.role} />
            </>
          }
        />
      }
    >
      {session?.readOnly && (
        <div className={styles.banner}>
          <Banner variant="warning" icon="eye" title="Read-only session">
            You're viewing this tenant as their Tenant Admin for support. Data is fully visible, but
            every create, edit, approve, and delete action is disabled. The session ends
            automatically after 30 minutes or when you exit.
          </Banner>
        </div>
      )}
      {error && (
        <div className={styles.banner}>
          <Banner variant="error">{error}</Banner>
        </div>
      )}

      <Section title="Profile">
        <Kvp label="Email" value={user.email} />
        <Kvp
          label="Roles"
          value={
            <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)' }}>
              <div
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 'var(--space-2)',
                  flexWrap: 'wrap',
                }}
              >
                {(user.roles.length > 0 ? user.roles : [user.role]).map((r) => (
                  <span
                    key={r}
                    style={{ display: 'inline-flex', alignItems: 'center', gap: 'var(--space-1)' }}
                  >
                    <RoleBadge role={r} />
                    {r === user.role && (
                      <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                        Primary
                      </span>
                    )}
                  </span>
                ))}
                {editRoles === null && (
                  <Button
                    variant="ghost"
                    size="sm"
                    onClick={() => {
                      setEditRoles(user.roles.length > 0 ? user.roles : [user.role])
                      setEditPrimaryRole(user.role)
                    }}
                  >
                    Change
                  </Button>
                )}
              </div>
              {editRoles !== null && (
                <div>
                  <RoleCheckboxList
                    options={ROLE_OPTIONS}
                    selected={editRoles}
                    primary={editPrimaryRole}
                    onChange={(nextRoles, nextPrimary) => {
                      setEditRoles(nextRoles)
                      setEditPrimaryRole(nextPrimary)
                    }}
                    roleLabel={roleLabel}
                  />
                  <div
                    style={{ display: 'flex', gap: 'var(--space-2)', marginTop: 'var(--space-3)' }}
                  >
                    <Action
                      variant="primary"
                      size="sm"
                      loading={saving}
                      disabled={editRoles.length === 0}
                      onClick={() => void handleSaveRoles()}
                    >
                      Save
                    </Action>
                    <Button
                      variant="ghost"
                      size="sm"
                      onClick={() => {
                        setEditRoles(null)
                        setEditPrimaryRole(null)
                      }}
                    >
                      Cancel
                    </Button>
                  </div>
                </div>
              )}
            </div>
          }
        />
        <Kvp label="Status" value={<StatusBadge kind="staffUser" status={user.status} />} />
        <Kvp
          label="Multi-factor auth"
          value={
            <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}>
              <StatusBadge
                kind="mfaStatus"
                status={(sessionsData?.mfa_enrolled ?? user.mfa_enrolled) ? 'enrolled' : 'not_enrolled'}
              />
              {sessionsData?.mfa_required_for_user && !sessionsData.mfa_enrolled && (
                <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-warning)' }}>
                  Required by company security policy
                </span>
              )}
            </div>
          }
        />
        <Kvp
          label="Last sign-in"
          value={
            sessionsData?.last_sign_in_at ?? user.last_sign_in_at
              ? formatDateTime(sessionsData?.last_sign_in_at ?? user.last_sign_in_at ?? '')
              : 'Never signed in'
          }
        />
        {sessionsData?.last_sign_out_at && (
          <Kvp label="Last forced sign-out" value={formatDateTime(sessionsData.last_sign_out_at)} />
        )}
        <Kvp label="Member since" value={formatDate(user.created_at)} divider={false} />
      </Section>

      <Section
        title="Permissions"
        sub="What this staff member's assigned roles can and cannot do — enforced server-side"
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
          {assignedRoles.map((r) => (
            <div key={r}>
              {assignedRoles.length > 1 && (
                <div style={{ marginBottom: 'var(--space-2)' }}>
                  <RoleBadge role={r} />
                </div>
              )}
              {(permissionsData?.roles[r] ?? []).map((p, i, arr) => (
                <div
                  key={`${r}-${p.key}`}
                  style={{
                    display: 'flex',
                    alignItems: 'center',
                    gap: 'var(--space-3)',
                    padding: 'var(--space-2) 0',
                    borderBottom: i < arr.length - 1 ? '1px dashed var(--color-line-soft)' : 'none',
                  }}
                >
                  <span
                    style={{
                      width: 22,
                      height: 22,
                      borderRadius: 'var(--radius-md)',
                      flexShrink: 0,
                      display: 'inline-flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                      background: p.allowed ? 'var(--color-success-soft)' : 'var(--color-error-soft)',
                      color: p.allowed ? 'var(--color-success)' : 'var(--color-error)',
                      fontSize: 'var(--text-xs)',
                      fontWeight: 700,
                    }}
                  >
                    {p.allowed ? '✓' : '✕'}
                  </span>
                  <span style={{ fontSize: 'var(--text-sm)', color: 'var(--color-ink-2)' }}>
                    {p.label}
                  </span>
                </div>
              ))}
            </div>
          ))}
        </div>
      </Section>

      <Section
        title="Recent activity"
        sub="What this user has done across the tenant"
        action={
          <Button
            variant="ghost"
            size="sm"
            onClick={() =>
              navigate(
                `/admin/activity-log?actor_id=${encodeURIComponent(user.id)}&actor_name=${encodeURIComponent(user.full_name)}`,
              )
            }
          >
            View full activity log
          </Button>
        }
      >
        <ActivityFeed actorId={user.id} limit={10} showActor={false} />
      </Section>

      <Section
        title="Account access"
        sub={
          user.status === 'active'
            ? 'Send a password reset link or deactivate this account.'
            : user.status === 'deactivated'
              ? 'This account is deactivated and cannot sign in.'
              : 'This staff member has not finished setting up their account yet.'
        }
      >
        <div style={{ display: 'flex', gap: 'var(--space-2)', flexWrap: 'wrap' }}>
          {user.status !== 'active' && user.status !== 'deactivated' && (
            <>
              <Button
                variant="secondary"
                size="sm"
                loading={saving}
                onClick={() => void handleAction('resend')}
              >
                Resend invite
              </Button>
              <Button
                variant="secondary"
                size="sm"
                loading={saving}
                onClick={() => void handleAction('activate')}
              >
                Resend activation link
              </Button>
            </>
          )}
          {user.status === 'active' && (
            <>
              <Button
                variant="secondary"
                size="sm"
                loading={saving}
                onClick={() => void handleAction('reset')}
              >
                Reset password
              </Button>
              <Button
                variant="danger-ghost"
                size="sm"
                loading={saving}
                onClick={() => setConfirmSignOut(true)}
              >
                Sign out everywhere
              </Button>
              <Button
                variant="danger-ghost"
                size="sm"
                loading={saving}
                onClick={() => setConfirmDeactivate(true)}
              >
                Deactivate user
              </Button>
            </>
          )}
          {user.status === 'deactivated' && (
            <Button
              variant="primary"
              size="sm"
              loading={saving}
              onClick={() => void handleAction('reactivate')}
            >
              Reactivate user
            </Button>
          )}
        </div>
      </Section>

      <Section title="Notification language">
        <LocaleCard value={locale} onChange={setLocaleDraft} />
        <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 'var(--space-4)' }}>
          <Action
            variant="primary"
            size="sm"
            loading={savingLocale}
            disabled={!localeDirty}
            onClick={() => void handleSaveLocale()}
          >
            Save language
          </Action>
        </div>
      </Section>
      <ConfirmDialog
        open={confirmSignOut}
        title={`Sign ${user.full_name} out of every device?`}
        confirmLabel="Sign out everywhere"
        undo={false}
        busy={saving}
        error={actionError}
        onConfirm={async () => {
          await handleAction('sign_out')
          setConfirmSignOut(false)
        }}
        onCancel={() => setConfirmSignOut(false)}
      >
        All active refresh tokens and sessions for {user.email} will be revoked immediately. They will have to sign in again on every device.
      </ConfirmDialog>
      <ConfirmDialog
        open={confirmDeactivate}
        title={`Deactivate ${user.full_name}?`}
        confirmLabel="Deactivate user"
        undo={false}
        busy={saving}
        error={actionError}
        onConfirm={async () => {
          await handleAction('deactivate')
          setConfirmDeactivate(false)
        }}
        onCancel={() => setConfirmDeactivate(false)}
      >
        They will be signed out immediately and will no longer be able to sign in. Their records and audit history stay intact.
      </ConfirmDialog>
    </DetailPage>
  )
}
