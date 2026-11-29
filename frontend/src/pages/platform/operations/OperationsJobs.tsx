/**
 * Operations → Scheduled jobs (platform audit Phase 3a, C-17): every scheduled job, its last run and whether it is
 * keeping up.
 *
 * GET /v1/platform/ops/jobs lists the jobs from the shared catalogue with their state (OK, failed, late, running,
 * never run), last run, last success and 7-day figures. "History" opens a job's runs, newest first. Data cleanup can
 * be run now: the request needs a reason, re-authentication and a second admin's approval (decision D4); once
 * approved, the run is queued and started in the job's own runner, so it shows as queued, then running.
 */
import { useState, type JSX } from 'react'
import { ApiError } from '../../../api/client'
import type { OpsJob } from '../../../api/platformOps'
import { platformOpsApi } from '../../../api/platformOps'
import { describeOutcome } from '../../../api/platformSecurity'
import { Badge, Banner, Button, EmptyState, Field, Modal, PageSkeleton, StatusBadge, Table } from '../../../design/components'
import { toast } from '../../../design/toast'
import { useOpsJobRuns, useOpsJobs } from '../../../hooks/usePlatformOps'
import { useCanPlatform } from '../../../hooks/usePlatformSecurity'
import { formatCount, formatDateTime, formatNumber } from '../../../lib/format'
import { PageHeader } from '../../../shell/PageHeader'

function duration(seconds: number | null): string {
  if (seconds === null) return '—'
  if (seconds < 60) return `${formatNumber(seconds, 1)} s`
  return `${formatNumber(seconds / 60, 1)} min`
}

function RunsModal({ job, onClose }: { job: OpsJob; onClose: () => void }): JSX.Element {
  const runs = useOpsJobRuns(job.name, true)
  const rows = (runs.data?.pages ?? []).flatMap((page) => page.runs)
  return (
    <Modal open onClose={onClose} title={`${job.label}: run history`} size="xl">
      {runs.error && (
        <Banner variant="error" title="Couldn't load">
          {runs.error instanceof ApiError ? runs.error.message : 'Could not load the runs.'}
        </Banner>
      )}
      <Table
        dense
        loading={runs.isLoading}
        columns={[
          { title: 'Started' },
          { title: 'Result' },
          { title: 'Trigger' },
          { title: 'Duration', align: 'right' },
          { title: 'Items', align: 'right' },
          { title: 'Failures', align: 'right' },
          { title: 'Error' },
        ]}
        rows={rows.map((run) => ({
          cells: [
            formatDateTime(run.started_at),
            <StatusBadge key="s" kind="jobRun" status={run.status} size="sm" />,
            run.trigger === 'manual' ? `Manual${run.requested_by_name ? ` (${run.requested_by_name})` : ''}` : 'Schedule',
            duration(run.duration_seconds),
            formatCount(run.items_processed),
            formatCount(run.failures),
            run.error_summary ?? '',
          ],
        }))}
        emptyState={<EmptyState compact title="No runs recorded yet" icon="clock" />}
      />
      {runs.hasNextPage && (
        <div style={{ marginTop: 'var(--space-3)', textAlign: 'center' }}>
          <Button variant="secondary" size="sm" loading={runs.isFetchingNextPage} onClick={() => void runs.fetchNextPage()}>
            Older runs
          </Button>
        </div>
      )}
    </Modal>
  )
}

function RunNowModal({ job, onClose }: { job: OpsJob; onClose: () => void }): JSX.Element {
  const [reason, setReason] = useState('')
  const [confirm, setConfirm] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const ready = reason.trim().length > 0 && confirm.trim() === job.name

  async function submit(): Promise<void> {
    setSubmitting(true)
    setError(null)
    try {
      const outcome = await platformOpsApi.runJob(job.name, { reason: reason.trim(), confirm: confirm.trim() })
      toast.success(outcome.outcome === 'executed' ? `${job.label} started` : 'Sent for approval', describeOutcome(outcome))
      onClose()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'That did not go through.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={`Run ${job.label.toLowerCase()} now?`}
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="danger" loading={submitting} disabled={!ready} onClick={() => void submit()}>
            Request run
          </Button>
        </>
      }
    >
      <p style={{ marginTop: 0, fontSize: 'var(--text-sm)' }}>
        {job.description} A second platform admin must approve the run. Once approved it starts in the job&apos;s own
        runner, as an extra run alongside its schedule ({job.schedule.toLowerCase()}).
      </p>
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Not sent">
            {error}
          </Banner>
        </div>
      )}
      <Field label="Reason" multiline rows={3} value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} />
      <Field label={`Type ${job.name} to confirm`} value={confirm} onChange={(e) => setConfirm(e.target.value)} />
    </Modal>
  )
}

function runCell(job: OpsJob): JSX.Element | string {
  if (!job.last_run) return '—'
  return (
    <span>
      {formatDateTime(job.last_run.started_at)}
      <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
        {job.last_run.trigger === 'manual' ? 'Manual · ' : ''}
        {duration(job.last_run.duration_seconds)}
        {job.last_run.error_summary ? ` · ${job.last_run.error_summary}` : ''}
      </span>
    </span>
  )
}

export function OperationsJobs(): JSX.Element {
  const query = useOpsJobs()
  const canRun = useCanPlatform('settings')
  const [history, setHistory] = useState<OpsJob | null>(null)
  const [running, setRunning] = useState<OpsJob | null>(null)

  if (query.isLoading) return <PageSkeleton kind="list" label="Loading scheduled jobs" />
  const data = query.data
  const error = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load the jobs.') : null

  function actionFor(job: OpsJob): JSX.Element {
    let run: JSX.Element | null = null
    if (job.rerunnable && canRun) {
      const busy = job.open_run ? (job.open_run.status === 'queued' ? 'Queued' : 'Running') : job.pending_approval_id ? 'Awaiting approval' : null
      run = busy ? (
        <Badge size="sm" variant="info">
          {busy}
        </Badge>
      ) : (
        <Button size="sm" variant="secondary" onClick={() => setRunning(job)}>
          Run now
        </Button>
      )
    }
    return (
      <span style={{ display: 'inline-flex', gap: 'var(--space-2)', alignItems: 'center' }}>
        {run}
        <Button size="sm" variant="ghost" onClick={() => setHistory(job)} aria-label={`Run history for ${job.label}`}>
          History
        </Button>
      </span>
    )
  }

  return (
    <div>
      <PageHeader title="Scheduled jobs" meta="Every scheduled job, its last run and whether it is keeping to its schedule." />
      {error && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="error" title="Couldn't load">
            {error}
          </Banner>
        </div>
      )}
      {data && !data.trigger_available && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="info" title="Runs can't be started here">
            This deployment has no job runner configured for console runs, so jobs run on their schedule only.
          </Banner>
        </div>
      )}
      <Table
        columns={[
          { title: 'Job' },
          { title: 'State' },
          { title: 'Last run' },
          { title: 'Last success' },
          { title: `Last ${data?.stats_days ?? 7} days`, align: 'right' },
          { title: 'Actions', align: 'right' },
        ]}
        rows={(data?.jobs ?? []).map((job) => ({
          cells: [
            <span key="n">
              {job.label}
              <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>{job.schedule}</span>
            </span>,
            <StatusBadge key="s" kind="jobState" status={job.state} size="sm" />,
            runCell(job),
            job.last_success_at ? formatDateTime(job.last_success_at) : '—',
            `${formatCount(job.runs_7d)} runs · ${formatCount(job.failed_7d)} failed`,
            actionFor(job),
          ],
        }))}
      />
      {history && <RunsModal job={history} onClose={() => setHistory(null)} />}
      {running && <RunNowModal job={running} onClose={() => setRunning(null)} />}
    </div>
  )
}
