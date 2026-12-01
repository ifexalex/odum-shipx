/**
 * Operations → Maintenance (platform audit Phase 3b, C-21, decisions D4 and D9): scheduled pauses of ShipX.
 *
 * A window is read-only (reads keep working, changes wait) or full (every tenant user gets the maintenance screen), and
 * starts and ends by its times. Scheduling one needs re-authentication and a second admin's approval; tenant admins get
 * an in-app and email notice the chosen number of hours before. A window can be cancelled before it starts or ended
 * early. The emergency switch (Settings → General) stays for the unplanned case.
 */
import { useState, type JSX } from 'react'
import { ApiError } from '../../../api/client'
import { platformCommsApi, type MaintenanceMode, type MaintenanceWindow } from '../../../api/platformOps'
import { describeOutcome } from '../../../api/platformSecurity'
import { Banner, Button, ConfirmDialog, EmptyState, Field, Modal, PageSkeleton, Select, StatusBadge, Table } from '../../../design/components'
import { toast } from '../../../design/toast'
import { usePlatformMaintenanceWindows } from '../../../hooks/usePlatformOps'
import { useCanPlatform } from '../../../hooks/usePlatformSecurity'
import { formatDateTime } from '../../../lib/format'
import { PageHeader } from '../../../shell/PageHeader'
import { SectionHead } from '../../../shell/SectionHead'

const MODE_LABEL: Record<MaintenanceMode, string> = { read_only: 'Read-only', full: 'Full stop' }

/** A `datetime-local` value (the admin's own time) as an ISO instant. */
function toIso(local: string): string {
  return new Date(local).toISOString()
}

function ScheduleModal({ onClose }: { onClose: () => void }): JSX.Element {
  const [starts, setStarts] = useState('')
  const [ends, setEnds] = useState('')
  const [mode, setMode] = useState<MaintenanceMode>('read_only')
  const [message, setMessage] = useState('')
  const [noticeHours, setNoticeHours] = useState('24')
  const [confirm, setConfirm] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const ready = Boolean(starts && ends && message.trim() && confirm.trim() === 'maintenance')

  async function submit(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      const outcome = await platformCommsApi.scheduleWindow({
        starts_at: toIso(starts),
        ends_at: toIso(ends),
        mode,
        message: message.trim(),
        notice_hours: Number(noticeHours) || 0,
        confirm: confirm.trim(),
      })
      toast.success(outcome.outcome === 'executed' ? 'Window scheduled' : 'Sent for approval', describeOutcome(outcome))
      onClose()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The window was not scheduled.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title="Schedule maintenance"
      size="lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="danger" loading={saving} disabled={!ready} onClick={() => void submit()}>
            Request window
          </Button>
        </>
      }
    >
      <p style={{ marginTop: 0, fontSize: 'var(--text-sm)' }}>
        Times are in your own time zone. A second platform admin must approve the window; it then starts and ends on its own.
      </p>
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Not scheduled">
            {error}
          </Banner>
        </div>
      )}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 'var(--space-3)' }}>
        <Field label="Starts" type="datetime-local" value={starts} onChange={(e) => setStarts(e.target.value)} />
        <Field label="Ends" type="datetime-local" value={ends} onChange={(e) => setEnds(e.target.value)} helper="At most 72 hours." />
      </div>
      <Select
        label="Mode"
        value={mode}
        onChange={(e) => setMode(e.target.value as MaintenanceMode)}
        options={[
          { value: 'read_only', label: 'Read-only: everyone can view; nothing can be created or changed' },
          { value: 'full', label: 'Full stop: tenant users and customers see the maintenance screen' },
        ]}
      />
      <Field
        label="Message for users"
        multiline
        rows={3}
        maxLength={500}
        value={message}
        onChange={(e) => setMessage(e.target.value)}
        helper="Shown in the apps during the window and in the advance notice."
      />
      <Field
        label="Notify tenant admins this many hours before"
        type="number"
        value={noticeHours}
        onChange={(e) => setNoticeHours(e.target.value)}
        helper="0 to 168. 0 sends no notice."
      />
      <Field label="Type maintenance to confirm" value={confirm} onChange={(e) => setConfirm(e.target.value)} />
    </Modal>
  )
}

type Pending = { window: MaintenanceWindow; action: 'cancel' | 'end' }

function windowRows(windows: MaintenanceWindow[], canEdit: boolean, onAction: (p: Pending) => void) {
  return windows.map((w) => ({
    cells: [
      <span key="t">
        {formatDateTime(w.starts_at)} to {formatDateTime(w.ends_at)}
        <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>{w.message}</span>
      </span>,
      MODE_LABEL[w.mode],
      <StatusBadge key="s" kind="maintenanceWindow" status={w.state} size="sm" />,
      w.notice_hours === 0 ? 'None' : w.notice_sent_at ? `Sent ${formatDateTime(w.notice_sent_at)}` : `${w.notice_hours} h before`,
      w.created_by_name ?? '—',
      canEdit && w.state === 'upcoming' ? (
        <Button key="a" size="sm" variant="secondary" onClick={() => onAction({ window: w, action: 'cancel' })}>
          Cancel
        </Button>
      ) : canEdit && w.state === 'in_progress' ? (
        <Button key="a" size="sm" variant="secondary" onClick={() => onAction({ window: w, action: 'end' })}>
          End now
        </Button>
      ) : (
        ''
      ),
    ],
  }))
}

const COLUMNS = [
  { title: 'When' },
  { title: 'Mode' },
  { title: 'State' },
  { title: 'Notice' },
  { title: 'Scheduled by' },
  { title: 'Actions', align: 'right' as const },
]

export function OperationsMaintenance(): JSX.Element {
  const query = usePlatformMaintenanceWindows()
  const canEdit = useCanPlatform('settings')
  const [scheduling, setScheduling] = useState(false)
  const [pending, setPending] = useState<Pending | null>(null)
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  if (query.isLoading) return <PageSkeleton kind="list" label="Loading maintenance windows" />
  const error = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load the windows.') : null

  async function confirmAction(): Promise<void> {
    if (!pending) return
    setBusy(true)
    setActionError(null)
    try {
      if (pending.action === 'cancel') await platformCommsApi.cancelWindow(pending.window.id)
      else await platformCommsApi.endWindow(pending.window.id)
      toast.success(pending.action === 'cancel' ? 'Window cancelled' : 'Window ended')
      setPending(null)
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : 'That did not go through.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      <PageHeader
        title="Maintenance"
        meta="Scheduled pauses of ShipX. Each starts and ends by itself; tenant admins are told in advance."
        primary={
          canEdit ? (
            <Button variant="primary" icon="plus" onClick={() => setScheduling(true)}>
              Schedule maintenance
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
      <SectionHead title="Current and upcoming" />
      <Table
        columns={COLUMNS}
        rows={windowRows(query.data?.windows ?? [], canEdit, setPending)}
        emptyState={<EmptyState compact title="No maintenance scheduled" icon="clock" />}
      />
      <div style={{ height: 'var(--space-5)' }} />
      <SectionHead title="Recent" sub="The last 20 finished or cancelled windows" />
      <Table
        dense
        columns={COLUMNS}
        rows={windowRows(query.data?.past ?? [], false, setPending)}
        emptyState={<EmptyState compact title="No past windows" icon="clock" />}
      />
      {scheduling && <ScheduleModal onClose={() => setScheduling(false)} />}
      <ConfirmDialog
        open={pending !== null}
        title={pending?.action === 'cancel' ? 'Cancel this window?' : 'End this window now?'}
        confirmLabel={pending?.action === 'cancel' ? 'Cancel window' : 'End now'}
        cancelLabel="Keep it"
        undo={pending?.action === 'cancel' ? 'You can schedule a new window at any time.' : false}
        busy={busy}
        error={actionError}
        onConfirm={() => void confirmAction()}
        onCancel={() => setPending(null)}
      >
        {pending?.action === 'cancel'
          ? 'The window will not run, and its notice to tenant admins is withdrawn.'
          : 'ShipX goes back to normal for every tenant within a few seconds.'}
      </ConfirmDialog>
    </div>
  )
}
