/**
 * Deeper tenant report tabs with previous-period deltas (TC-18) and
 * scheduled weekly/monthly report digest modal (TC-19).
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type JSX } from 'react'
import { ApiError } from '../../api/client'
import { configKeys } from '../../api/keys'
import {
  configApi,
  type DeeperReportKind,
  type DeeperReportMetric,
  type ScheduledReportKind,
} from '../../api/tenantManagement'
import {
  Action,
  Banner,
  Button,
  Card,
  EmptyState,
  ErrorState,
  Modal,
  Mono,
  PageSkeleton,
  Select,
  StatCard,
  Table,
  ToggleSwitch,
} from '../../design/components'
import { toast } from '../../design/toast'
import { useQuota } from '../../hooks/useQuota'
import { formatDateTime, formatNgn, formatNgnCompact } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { FeatureGate } from '../../shell/FeatureGate'
import { SectionHead } from '../../shell/SectionHead'

function formatMetricValue(m: DeeperReportMetric): string {
  if (m.unit === 'ngn') return formatNgnCompact(m.current)
  if (m.unit === 'pct') return `${m.current.toFixed(1)}%`
  if (m.unit === 'hours') return `${m.current.toFixed(1)}h`
  return String(m.current)
}

function formatDeltaSublabel(m: DeeperReportMetric): string {
  const prevStr =
    m.unit === 'ngn'
      ? formatNgnCompact(m.previous)
      : m.unit === 'pct'
        ? `${m.previous.toFixed(1)}%`
        : m.unit === 'hours'
          ? `${m.previous.toFixed(1)}h`
          : String(m.previous)
  if (m.delta_pct === null) return `Prev: ${prevStr}`
  const sign = m.delta > 0 ? '+' : ''
  return `${sign}${m.delta_pct}% vs prev (${prevStr})`
}

interface DeeperReportPanelProps {
  kind: DeeperReportKind
  createdAfter?: string
  createdBefore?: string
}

export function DeeperReportPanel({
  kind,
  createdAfter,
  createdBefore,
}: DeeperReportPanelProps): JSX.Element {
  const { hasFeature } = useQuota()
  const canUseReports = hasFeature('deeper_reports')
  const query = useQuery({
    queryKey: configKeys.deeperReport(kind, { createdAfter, createdBefore }),
    queryFn: () =>
      configApi.getDeeperReport(kind, {
        created_after: createdAfter || undefined,
        created_before: createdBefore || undefined,
      }),
    staleTime: STALE_30S,
    enabled: canUseReports,
  })

  if (!canUseReports) {
    return (
      <FeatureGate
        feature="deeper_reports"
        requiredTier="business"
        title="Executive Analytics & Deeper Reports"
        description="Unlock period-over-period comparisons for receivables, SLA turnaround, team activity, claims & refunds, and accrued storage fees."
        benefits={[
          '5 deeper operational & financial report tabs with period deltas',
          'Weekly and monthly scheduled email digests for leadership',
          'Full customer and container breakdowns',
        ]}
      >
        {null}
      </FeatureGate>
    )
  }

  if (query.isPending) {
    return <PageSkeleton kind="list" label="Loading report" />
  }

  if (query.error || !query.data) {
    return (
      <ErrorState
        title="Couldn't load this report"
        error={query.error}
        onRetry={() => void query.refetch()}
      />
    )
  }

  const report = query.data

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-5)' }}>
      <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
        Comparing <Mono>{report.period.start}</Mono> – <Mono>{report.period.end}</Mono> against previous period{' '}
        <Mono>{report.previous_period.start}</Mono> – <Mono>{report.previous_period.end}</Mono>.
      </div>

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
          gap: 'var(--space-3)',
        }}
      >
        {report.metrics.map((m) => (
          <StatCard
            key={m.key}
            label={m.label}
            value={formatMetricValue(m)}
            icon={m.unit === 'ngn' ? 'coin' : 'chart'}
            sublabel={formatDeltaSublabel(m)}
          />
        ))}
      </div>

      <Card padding="none">
        <div style={{ padding: 'var(--space-4)' }}>
          <SectionHead title="Breakdown" sub={`${report.rows.length} rows in period`} />
        </div>
        {kind === 'receivables' && (
          <Table
            columns={[
              { title: 'Customer' },
              { title: 'Open invoices', type: 'number', width: '130px' },
              { title: 'Outstanding (₦)', type: 'money', width: '160px' },
            ]}
            rows={report.rows.map((r) => ({
              cells: [
                <span key="n">{String(r.customer_name ?? '—')}</span>,
                <Mono key="c">{String(r.invoice_count ?? 0)}</Mono>,
                <Mono key="o">{formatNgn(Number(r.open_ngn ?? 0))}</Mono>,
              ],
            }))}
            emptyState={<EmptyState compact title="No open receivables" />}
          />
        )}
        {kind === 'sla' && (
          <Table
            columns={[
              { title: 'Customer' },
              { title: 'Status', width: '150px' },
              { title: 'Elapsed hours', type: 'number', width: '140px' },
              { title: 'Filed', width: '160px' },
            ]}
            rows={report.rows.map((r) => ({
              cells: [
                <span key="n">{String(r.customer_name ?? '—')}</span>,
                <Mono key="s">{String(r.status ?? '—').replace(/_/g, ' ')}</Mono>,
                <Mono key="h">{`${Number(r.elapsed_hours ?? 0).toFixed(1)}h`}</Mono>,
                <span key="d" style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                  {r.created_at ? formatDateTime(String(r.created_at)) : '—'}
                </span>,
              ],
            }))}
            emptyState={<EmptyState compact title="No CBM disputes in this period" />}
          />
        )}
        {kind === 'team' && (
          <Table
            columns={[
              { title: 'Staff member' },
              { title: 'Role', width: '180px' },
              { title: 'Actions logged', type: 'number', width: '140px' },
              { title: 'Last action', width: '170px' },
            ]}
            rows={report.rows.map((r) => ({
              cells: [
                <span key="n">{String(r.full_name ?? '—')}</span>,
                <span key="r" style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                  {String(r.role ?? '—').replace(/_/g, ' ')}
                </span>,
                <Mono key="a">{String(r.actions_count ?? 0)}</Mono>,
                <span key="l" style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                  {r.last_action_at ? formatDateTime(String(r.last_action_at)) : 'No actions'}
                </span>,
              ],
            }))}
            emptyState={<EmptyState compact title="No staff activity in this period" />}
          />
        )}
        {kind === 'claims_refunds' && (
          <Table
            columns={[
              { title: 'Refund type' },
              { title: 'Requests', type: 'number', width: '130px' },
              { title: 'Total (₦)', type: 'money', width: '160px' },
            ]}
            rows={report.rows.map((r) => ({
              cells: [
                <span key="c">{String(r.category ?? '—').replace(/_/g, ' ')}</span>,
                <Mono key="n">{String(r.count ?? 0)}</Mono>,
                <Mono key="t">{formatNgn(Number(r.total_ngn ?? 0))}</Mono>,
              ],
            }))}
            emptyState={<EmptyState compact title="No refund requests in this period" />}
          />
        )}
        {kind === 'storage_fees' && (
          <Table
            columns={[
              { title: 'Customer' },
              { title: 'Days charged', type: 'number', width: '130px' },
              { title: 'Net billed (₦)', type: 'money', width: '150px' },
              { title: 'Waived (₦)', type: 'money', width: '150px' },
            ]}
            rows={report.rows.map((r) => ({
              cells: [
                <span key="n">{String(r.customer_name ?? '—')}</span>,
                <Mono key="d">{String(r.days_charged ?? 0)}</Mono>,
                <Mono key="net">{formatNgn(Number(r.net_ngn ?? 0))}</Mono>,
                <Mono key="w">{formatNgn(Number(r.waived_ngn ?? 0))}</Mono>,
              ],
            }))}
            emptyState={<EmptyState compact title="No storage fees accrued in this period" />}
          />
        )}
      </Card>
    </div>
  )
}

interface ScheduledReportsModalProps {
  onClose: () => void
}

const REPORT_KIND_OPTIONS: Array<{ value: ScheduledReportKind; label: string }> = [
  { value: 'summary', label: 'Executive summary (receivables & collections)' },
  { value: 'receivables', label: 'Receivables & debtors' },
  { value: 'sla', label: 'Service levels (SLA)' },
  { value: 'team', label: 'Team activity' },
  { value: 'claims_refunds', label: 'Claims & refunds' },
  { value: 'storage_fees', label: 'Storage fees' },
]

export function ScheduledReportsModal({ onClose }: ScheduledReportsModalProps): JSX.Element {
  const qc = useQueryClient()
  const [reportKind, setReportKind] = useState<ScheduledReportKind>('summary')
  const [frequency, setFrequency] = useState<'weekly' | 'monthly'>('weekly')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const schedulesQ = useQuery({
    queryKey: configKeys.scheduledReports(),
    queryFn: () => configApi.listScheduledReports(),
    staleTime: STALE_30S,
  })

  async function handleAdd(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      await configApi.createScheduledReport({ report_kind: reportKind, frequency, enabled: true })
      void qc.invalidateQueries({ queryKey: configKeys.scheduledReports() })
      toast.success('Scheduled report created', `${frequency} ${reportKind.replace(/_/g, ' ')} digest`)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not create schedule.')
    } finally {
      setSaving(false)
    }
  }

  async function handleToggle(id: string, enabled: boolean): Promise<void> {
    try {
      await configApi.updateScheduledReport(id, { enabled })
      void qc.invalidateQueries({ queryKey: configKeys.scheduledReports() })
    } catch (err) {
      toast.error('Update failed', err instanceof ApiError ? err.message : 'Could not update schedule.')
    }
  }

  async function handleDelete(id: string): Promise<void> {
    try {
      await configApi.deleteScheduledReport(id)
      void qc.invalidateQueries({ queryKey: configKeys.scheduledReports() })
      toast.success('Schedule removed')
    } catch (err) {
      toast.error('Delete failed', err instanceof ApiError ? err.message : 'Could not remove schedule.')
    }
  }

  const schedules = schedulesQ.data ?? []

  return (
    <Modal open onClose={onClose} title="Scheduled report emails" size="md">
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        <p style={{ margin: 0, fontSize: 'var(--text-sm)', color: 'var(--color-ink-3)' }}>
          Automatically email key figures and period-over-period changes to all active tenant admins.
        </p>

        {error && <Banner variant="error">{error}</Banner>}

        <div style={{ display: 'grid', gridTemplateColumns: '2fr 1fr auto', gap: 'var(--space-2)', alignItems: 'end' }}>
          <Select
            label="Report"
            name="report_kind"
            value={reportKind}
            onChange={(e) => setReportKind(e.target.value as ScheduledReportKind)}
            options={REPORT_KIND_OPTIONS}
          />
          <Select
            label="Frequency"
            name="frequency"
            value={frequency}
            onChange={(e) => setFrequency(e.target.value as 'weekly' | 'monthly')}
            options={[
              { value: 'weekly', label: 'Weekly' },
              { value: 'monthly', label: 'Monthly' },
            ]}
          />
          <Action variant="primary" loading={saving} onClick={() => void handleAdd()}>
            Add
          </Action>
        </div>

        {schedulesQ.isPending ? (
          <PageSkeleton kind="list" label="Loading schedules" />
        ) : schedules.length === 0 ? (
          <EmptyState compact title="No scheduled emails yet" body="Add a weekly digest above to keep admins informed." />
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-2)' }}>
            {schedules.map((s) => (
              <div
                key={s.id}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  gap: 'var(--space-3)',
                  padding: 'var(--space-3)',
                  border: '1px solid var(--color-line-soft)',
                  borderRadius: 'var(--radius-md)',
                }}
              >
                <div>
                  <div style={{ fontWeight: 600, fontSize: 'var(--text-sm)', color: 'var(--color-ink)' }}>
                    {s.report_kind.replace(/_/g, ' ')} · {s.frequency}
                  </div>
                  <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                    {s.last_sent_at ? `Last sent ${formatDateTime(s.last_sent_at)}` : 'Not sent yet'}
                  </div>
                </div>
                <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}>
                  <ToggleSwitch
                    label={`Enable ${s.report_kind} digest`}
                    checked={s.enabled}
                    onChange={(on) => void handleToggle(s.id, on)}
                  />
                  <Button variant="danger-ghost" size="sm" onClick={() => void handleDelete(s.id)}>
                    Delete
                  </Button>
                </div>
              </div>
            ))}
          </div>
        )}

        <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
          <Button variant="ghost" onClick={onClose}>
            Done
          </Button>
        </div>
      </div>
    </Modal>
  )
}
