/**
 * Support → Support sessions (platform audit Phase 3c, C-23, decision D5): every read-only look inside a tenant.
 *
 * The live ones first, from every tenant, each with who opened it, why, the ticket and when it expires; any platform
 * admin can end any of them, and the session's token stops working on its next request. Below, the latest 100 sessions.
 * Starting one is on the tenant's page (Impersonate), which asks for the reason.
 */
import { useState, type JSX } from 'react'
import { Link } from 'react-router-dom'
import { ApiError } from '../../../api/client'
import { platformApi, type PlatformSupportSession } from '../../../api/tenantManagement'
import { Badge, Banner, Button, ConfirmDialog, EmptyState, PageSkeleton, Table } from '../../../design/components'
import { toast } from '../../../design/toast'
import { useSupportSessions } from '../../../hooks/usePlatformSupport'
import { formatDateTime } from '../../../lib/format'
import { PageHeader } from '../../../shell/PageHeader'
import { SectionHead } from '../../../shell/SectionHead'

function reasonCell(s: PlatformSupportSession): JSX.Element {
  return (
    <span>
      {s.reason ?? 'Not recorded'}
      {s.ticket_ref && <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>Ticket {s.ticket_ref}</span>}
    </span>
  )
}

function outcome(s: PlatformSupportSession): string {
  if (s.active) return 'Live'
  if (!s.ended_at) return 'Expired'
  if (s.ended_by_name) return `Ended by ${s.ended_by_name}`
  return s.end_reason === 'manual' ? 'Ended' : (s.end_reason ?? 'Ended').replace(/_/g, ' ')
}

export function SupportSessions(): JSX.Element {
  const live = useSupportSessions(true)
  const recent = useSupportSessions(false)
  const [ending, setEnding] = useState<PlatformSupportSession | null>(null)
  const [busy, setBusy] = useState(false)
  const [endError, setEndError] = useState<string | null>(null)

  if (live.isLoading) return <PageSkeleton kind="list" label="Loading support sessions" />
  const error = live.error ? (live.error instanceof ApiError ? live.error.message : 'Could not load sessions.') : null

  async function end(): Promise<void> {
    if (!ending) return
    setBusy(true)
    setEndError(null)
    try {
      await platformApi.endImpersonation(ending.id)
      toast.success('Session ended', `${ending.admin_name ?? 'The admin'} is out of ${ending.tenant_name}.`)
      setEnding(null)
    } catch (err) {
      setEndError(err instanceof ApiError ? err.message : 'The session was not ended.')
    } finally {
      setBusy(false)
    }
  }

  const tenantCell = (s: PlatformSupportSession): JSX.Element => <Link to={`/platform/tenants/${s.target_tenant_id}`}>{s.tenant_name}</Link>

  return (
    <div>
      <PageHeader
        title="Support sessions"
        meta="Read-only looks inside a tenant. Any platform admin can end a live one; the tenant does not see these."
      />
      {error && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="error" title="Couldn't load">
            {error}
          </Banner>
        </div>
      )}
      <SectionHead title="Live now" />
      <Table
        columns={[{ title: 'Tenant' }, { title: 'Platform admin' }, { title: 'Reason' }, { title: 'Started' }, { title: 'Expires' }, { title: 'Actions', align: 'right' }]}
        rows={(live.data ?? []).map((row) => ({
          cells: [
            tenantCell(row),
            row.admin_name ?? 'Unknown admin',
            reasonCell(row),
            formatDateTime(row.started_at),
            formatDateTime(row.expires_at),
            <Button key="e" size="sm" variant="danger" onClick={() => setEnding(row)}>
              End session
            </Button>,
          ],
        }))}
        emptyState={<EmptyState compact title="Nobody is inside a tenant right now" icon="eye" />}
      />
      <div style={{ height: 'var(--space-5)' }} />
      <SectionHead title="Recent" sub="The latest 100 sessions" />
      <Table
        dense
        loading={recent.isLoading}
        columns={[{ title: 'Tenant' }, { title: 'Platform admin' }, { title: 'Reason' }, { title: 'Started' }, { title: 'Outcome' }]}
        rows={(recent.data ?? []).map((row) => ({
          cells: [
            tenantCell(row),
            row.admin_name ?? 'Unknown admin',
            reasonCell(row),
            formatDateTime(row.started_at),
            <Badge key="o" size="sm" variant={row.active ? 'warning' : 'neutral'}>
              {outcome(row)}
            </Badge>,
          ],
        }))}
        emptyState={<EmptyState compact title="No support sessions yet" icon="eye" />}
      />
      <ConfirmDialog
        open={ending !== null}
        title={`End ${ending?.admin_name ?? 'this admin'}'s session in ${ending?.tenant_name ?? 'the tenant'}?`}
        confirmLabel="End session"
        cancelLabel="Keep it"
        undo="They can start a new session with a reason."
        busy={busy}
        error={endError}
        onConfirm={() => void end()}
        onCancel={() => setEnding(null)}
      >
        Their view of the tenant stops on their next click. The end is recorded in the platform audit log with your name.
      </ConfirmDialog>
    </div>
  )
}
