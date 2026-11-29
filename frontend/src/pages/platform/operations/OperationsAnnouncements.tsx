/**
 * Operations → Announcements (platform audit Phase 3b, C-22, PA-16): notices from ShipX to tenant admins.
 *
 * An announcement goes to the admins of every tenant, of the tenants on chosen plans, or of chosen tenants. It shows in
 * their app from its start until it expires or is withdrawn, and can be emailed once. The list shows who it reaches
 * (tenants and admins) and how many read it, never who. Maintenance notices appear here too, posted by the window.
 */
import { useState, type JSX } from 'react'
import { ApiError } from '../../../api/client'
import {
  platformCommsApi,
  type AnnouncementAudience,
  type AnnouncementSeverity,
  type PlatformAnnouncement,
} from '../../../api/platformOps'
import {
  Banner,
  Button,
  Check,
  Chip,
  Combobox,
  ConfirmDialog,
  EmptyState,
  Field,
  Modal,
  PageSkeleton,
  Select,
  StatusBadge,
  Table,
} from '../../../design/components'
import { toast } from '../../../design/toast'
import { usePlatformAnnouncements } from '../../../hooks/usePlatformOps'
import { useCanPlatform } from '../../../hooks/usePlatformSecurity'
import { usePlatformTenantList } from '../../../hooks/usePlatformTenants'
import { formatCount, formatDateTime } from '../../../lib/format'
import { PageHeader } from '../../../shell/PageHeader'

const PLANS = ['starter', 'business', 'enterprise'] as const

function audienceText(a: PlatformAnnouncement): string {
  if (a.audience === 'all') return 'Every tenant'
  if (a.audience === 'plans') return `Plans: ${a.plans.join(', ')}`
  return `${formatCount(a.tenant_ids.length)} chosen tenant${a.tenant_ids.length === 1 ? '' : 's'}`
}

function CreateModal({ onClose }: { onClose: () => void }): JSX.Element {
  const tenants = usePlatformTenantList()
  const [title, setTitle] = useState('')
  const [body, setBody] = useState('')
  const [severity, setSeverity] = useState<AnnouncementSeverity>('info')
  const [audience, setAudience] = useState<AnnouncementAudience>('all')
  const [plans, setPlans] = useState<string[]>([])
  const [chosen, setChosen] = useState<string[]>([])
  const [sendEmail, setSendEmail] = useState(false)
  const [expires, setExpires] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const tenantList = tenants.data ?? []
  const nameOf = (id: string): string => tenantList.find((t) => t.id === id)?.company_name ?? id
  const targetsChosen = audience === 'all' || (audience === 'plans' ? plans.length > 0 : chosen.length > 0)
  const ready = Boolean(title.trim() && body.trim() && targetsChosen)

  async function submit(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      await platformCommsApi.createAnnouncement({
        title: title.trim(),
        body: body.trim(),
        severity,
        audience,
        ...(audience === 'plans' ? { plans } : {}),
        ...(audience === 'tenants' ? { tenant_ids: chosen } : {}),
        send_email: sendEmail,
        ...(expires ? { expires_at: new Date(expires).toISOString() } : {}),
      })
      toast.success('Announcement published', sendEmail ? 'Emails go out within 15 minutes.' : undefined)
      onClose()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The announcement was not published.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title="New announcement"
      size="lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" loading={saving} disabled={!ready} onClick={() => void submit()}>
            Publish
          </Button>
        </>
      }
    >
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Not published">
            {error}
          </Banner>
        </div>
      )}
      <Field label="Title" maxLength={120} value={title} onChange={(e) => setTitle(e.target.value)} />
      <Field label="Message" multiline rows={4} maxLength={2000} value={body} onChange={(e) => setBody(e.target.value)} />
      <Select
        label="Importance"
        value={severity}
        onChange={(e) => setSeverity(e.target.value as AnnouncementSeverity)}
        options={[
          { value: 'info', label: 'Information' },
          { value: 'warning', label: 'Warning' },
          { value: 'critical', label: 'Critical' },
        ]}
      />
      <Select
        label="Who it goes to"
        value={audience}
        onChange={(e) => setAudience(e.target.value as AnnouncementAudience)}
        options={[
          { value: 'all', label: 'Admins of every tenant' },
          { value: 'plans', label: 'Admins of tenants on some plans' },
          { value: 'tenants', label: 'Admins of chosen tenants' },
        ]}
      />
      {audience === 'plans' && (
        <div style={{ display: 'flex', gap: 'var(--space-4)', marginBottom: 'var(--space-3)' }} role="group" aria-label="Plans">
          {PLANS.map((plan) => (
            <label key={plan} style={{ display: 'inline-flex', gap: 'var(--space-2)', alignItems: 'center', fontSize: 'var(--text-sm)' }}>
              <Check
                label={`Plan ${plan}`}
                checked={plans.includes(plan)}
                onChange={(on) => setPlans((prev) => (on ? [...prev, plan] : prev.filter((p) => p !== plan)))}
              />
              {plan.charAt(0).toUpperCase() + plan.slice(1)}
            </label>
          ))}
        </div>
      )}
      {audience === 'tenants' && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Combobox
            ariaLabel="Add a tenant"
            placeholder="Add a tenant"
            value={null}
            options={tenantList.filter((t) => !chosen.includes(t.id)).map((t) => ({ value: t.id, label: t.company_name }))}
            onChange={(id) => setChosen((prev) => [...prev, id])}
          />
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-2)', marginTop: 'var(--space-2)' }}>
            {chosen.map((id) => (
              <Chip key={id} dismissible onDismiss={() => setChosen((prev) => prev.filter((c) => c !== id))}>
                {nameOf(id)}
              </Chip>
            ))}
          </div>
        </div>
      )}
      <Field
        label="Expires"
        type="datetime-local"
        optional
        value={expires}
        onChange={(e) => setExpires(e.target.value)}
        helper="In your own time zone. Leave blank to keep it until withdrawn."
      />
      <label style={{ display: 'inline-flex', gap: 'var(--space-2)', alignItems: 'center', fontSize: 'var(--text-sm)' }}>
        <Check label="Also email it" checked={sendEmail} onChange={setSendEmail} />
        Also email it to each admin (once, within 15 minutes)
      </label>
    </Modal>
  )
}

export function OperationsAnnouncements(): JSX.Element {
  const query = usePlatformAnnouncements()
  const canEdit = useCanPlatform('settings')
  const [creating, setCreating] = useState(false)
  const [withdrawing, setWithdrawing] = useState<PlatformAnnouncement | null>(null)
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  if (query.isLoading) return <PageSkeleton kind="list" label="Loading announcements" />
  const error = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load announcements.') : null

  async function withdraw(): Promise<void> {
    if (!withdrawing) return
    setBusy(true)
    setActionError(null)
    try {
      await platformCommsApi.withdrawAnnouncement(withdrawing.id)
      toast.success('Announcement withdrawn')
      setWithdrawing(null)
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : 'That did not go through.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      <PageHeader
        title="Announcements"
        meta="Notices from ShipX to tenant admins, in their app and by email."
        primary={
          canEdit ? (
            <Button variant="primary" icon="plus" onClick={() => setCreating(true)}>
              New announcement
            </Button>
          ) : undefined
        }
      />
      {error && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="error" title="Couldn't load">
            {error}
          </Banner>
        </div>
      )}
      <Table
        columns={[
          { title: 'Announcement' },
          { title: 'State' },
          { title: 'Audience' },
          { title: 'Reach', align: 'right' },
          { title: 'Read', align: 'right' },
          { title: 'Email' },
          { title: 'Actions', align: 'right' },
        ]}
        rows={(query.data ?? []).map((a) => ({
          cells: [
            <span key="t">
              {a.title}
              <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                {a.maintenance_window_id ? 'Maintenance notice · ' : ''}
                {formatDateTime(a.starts_at)}
                {a.expires_at ? ` to ${formatDateTime(a.expires_at)}` : ''}
              </span>
            </span>,
            <StatusBadge key="s" kind="platformAnnouncement" status={a.state} size="sm" />,
            audienceText(a),
            `${formatCount(a.admins_targeted)} admins · ${formatCount(a.tenants_targeted)} tenants`,
            `${formatCount(a.reads)} · ${formatCount(a.tenants_read)} tenants`,
            !a.send_email ? 'No' : a.emailed_at ? `${formatCount(a.emailed_count ?? 0)} sent` : 'Queued',
            canEdit && (a.state === 'live' || a.state === 'scheduled') ? (
              <Button key="w" size="sm" variant="danger" onClick={() => setWithdrawing(a)}>
                Withdraw
              </Button>
            ) : (
              ''
            ),
          ],
        }))}
        emptyState={<EmptyState compact title="No announcements yet" icon="mail" />}
      />
      {creating && <CreateModal onClose={() => setCreating(false)} />}
      <ConfirmDialog
        open={withdrawing !== null}
        title={`Withdraw "${withdrawing?.title ?? ''}"?`}
        confirmLabel="Withdraw"
        cancelLabel="Keep it"
        undo={false}
        busy={busy}
        error={actionError}
        onConfirm={() => void withdraw()}
        onCancel={() => setWithdrawing(null)}
      >
        It disappears from tenant admins&apos; apps at once. Emails already sent stay sent.
      </ConfirmDialog>
    </div>
  )
}
