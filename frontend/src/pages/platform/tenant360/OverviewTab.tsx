/**
 * Tenant 360 Overview tab (platform audit Phase 2b, C-10): what a platform admin needs first about one tenant.
 *
 * The health score with the factors that lowered it, 90 days of usage, the open issues, the suspension history and a
 * lifecycle timeline. Everything but the charts comes from the one summary call the page header also uses.
 */
import type { JSX } from 'react'
import type { TenantSummary, TenantTimelineEntry } from '../../../api/tenantManagement'
import { Badge, Card, EmptyState, Icon, Kvp, LinesSkeleton, StatusBadge, type BadgeVariant } from '../../../design/components'
import { usePlatformTenantMetric, usePlatformTenantSuspensions } from '../../../hooks/usePlatformTenants'
import { formatCount, formatDate, formatDateTime } from '../../../lib/format'
import { SectionHead } from '../../../shell/SectionHead'
import { TrendChart } from '../../../shell/TrendChart'

const USAGE_DAYS = 90

const SEVERITY_BADGE: Record<TenantSummary['open_issues'][number]['severity'], BadgeVariant> = {
  error: 'error',
  warning: 'warning',
  info: 'info',
}

/** Timeline wording for each lifecycle action (tenant360.LIFECYCLE_ACTIONS). */
const TIMELINE_LABELS: Record<string, string> = {
  TENANT_CREATED: 'Tenant created',
  TENANT_UPDATED: 'Details or plan changed',
  TENANT_SUSPENSION_SCHEDULED: 'Suspension scheduled',
  TENANT_SUSPENSION_CANCELLED: 'Scheduled suspension cancelled',
  TENANT_SUSPENDED: 'Suspended',
  TENANT_ACTIVATED: 'Suspension lifted',
  TENANT_OFFBOARDED: 'Offboarded',
  TENANT_REACTIVATED: 'Reactivated',
  QUOTA_OVERRIDE_SET: 'Plan limits overridden',
  QUOTA_OVERRIDE_CLEARED: 'Plan limit override cleared',
  TRIAL_EXTENDED: 'Trial extended',
  TRIAL_EXPIRED: 'Trial ended',
  TRIAL_CONVERTED: 'Trial converted to paid',
  NON_PAYMENT_SUSPENSION_PROPOSED: 'Suspension for non-payment proposed',
}

const CATEGORY_LABELS: Record<string, string> = {
  non_payment: 'Non-payment',
  abuse: 'Abuse or misuse',
  security: 'Security',
  tenant_request: 'Requested by the tenant',
  other: 'Other',
  trial_ended: 'Trial ended',
}

function timelineText(entry: TenantTimelineEntry): string {
  const label = TIMELINE_LABELS[entry.action] ?? entry.action.replace(/_/g, ' ').toLowerCase()
  const parts = [label]
  if (entry.category) parts.push(CATEGORY_LABELS[entry.category] ?? entry.category)
  if (entry.action === 'TENANT_SUSPENSION_SCHEDULED' && entry.effective_at) parts.push(`for ${formatDate(entry.effective_at)}`)
  return parts.join(' · ')
}

function HealthCard({ health }: { health: TenantSummary['health'] }): JSX.Element {
  return (
    <Card padding="default">
      <SectionHead
        title="Health"
        sub={health?.computed_at ? `Scored ${formatDateTime(health.computed_at)}` : 'Scored every hour from usage and limits'}
      />
      {!health ? (
        <p style={{ margin: 'var(--space-3) 0 0', fontSize: 'var(--text-sm)', color: 'var(--color-ink-3)' }}>
          Not scored yet. The hourly usage job scores every tenant.
        </p>
      ) : (
        <>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 'var(--space-3)', marginTop: 'var(--space-3)' }}>
            <span style={{ fontSize: 'var(--text-3xl)', fontWeight: 700, fontVariantNumeric: 'tabular-nums' }}>{health.score}</span>
            <StatusBadge kind="tenantHealth" status={health.band} />
          </div>
          {health.factors.length === 0 ? (
            <p style={{ margin: 'var(--space-2) 0 0', fontSize: 'var(--text-sm)', color: 'var(--color-ink-3)' }}>
              Nothing is lowering the score.
            </p>
          ) : (
            <ul aria-label="What lowered the score" style={{ listStyle: 'none', margin: 'var(--space-3) 0 0', padding: 0 }}>
              {health.factors.map((f) => (
                <li
                  key={f.key}
                  style={{ display: 'flex', gap: 'var(--space-3)', padding: 'var(--space-2) 0', borderTop: '1px solid var(--color-line-soft)' }}
                >
                  <span style={{ minWidth: 36, fontWeight: 600, fontVariantNumeric: 'tabular-nums', color: 'var(--color-ink-2)' }}>
                    {f.impact}
                  </span>
                  <span style={{ fontSize: 'var(--text-sm)' }}>
                    <strong>{f.label}</strong>
                    <span style={{ display: 'block', color: 'var(--color-ink-3)' }}>{f.detail}</span>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </Card>
  )
}

function UsageCard({ tenantId, usage }: { tenantId: string; usage: TenantSummary['usage'] }): JSX.Element {
  const apiCalls = usePlatformTenantMetric(tenantId, 'api_calls', USAGE_DAYS)
  const containers = usePlatformTenantMetric(tenantId, 'containers_created', USAGE_DAYS)
  const seats = usage.seat_limit ? `${formatCount(usage.staff_seats)} of ${formatCount(usage.seat_limit)}` : formatCount(usage.staff_seats)
  return (
    <Card padding="default">
      <SectionHead
        title={`Last ${USAGE_DAYS} days`}
        sub={usage.last_activity_at ? `Last active ${formatDateTime(usage.last_activity_at)}` : 'No activity recorded yet'}
      />
      <div style={{ display: 'flex', gap: 'var(--space-5)', flexWrap: 'wrap', margin: 'var(--space-3) 0', fontSize: 'var(--text-sm)' }}>
        <span>Staff seats: <strong>{seats}</strong></span>
        <span>Containers this month: <strong>{formatCount(usage.containers_this_month)}</strong></span>
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 'var(--space-4)' }}>
        {apiCalls.data ? <TrendChart title="API calls" points={apiCalls.data.points} /> : <LinesSkeleton label="Loading API calls" />}
        {containers.data ? (
          <TrendChart title="Containers created" points={containers.data.points} />
        ) : (
          <LinesSkeleton label="Loading containers" />
        )}
      </div>
    </Card>
  )
}

function IssuesCard({ issues }: { issues: TenantSummary['open_issues'] }): JSX.Element {
  return (
    <Card padding="default">
      <SectionHead title="Open issues" sub={issues.length ? `${issues.length} need a look` : 'Nothing needs a platform admin'} />
      {issues.length === 0 ? (
        <div style={{ display: 'flex', gap: 'var(--space-2)', alignItems: 'center', marginTop: 'var(--space-3)', fontSize: 'var(--text-sm)', color: 'var(--color-ink-3)' }}>
          <Icon name="check" size={16} /> No open issues.
        </div>
      ) : (
        <ul style={{ listStyle: 'none', margin: 'var(--space-3) 0 0', padding: 0, display: 'grid', gap: 'var(--space-2)' }}>
          {issues.map((issue) => (
            <li key={issue.kind} style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)', fontSize: 'var(--text-sm)' }}>
              <Badge variant={SEVERITY_BADGE[issue.severity]} size="sm">
                {issue.severity === 'error' ? 'Act now' : issue.severity === 'warning' ? 'Soon' : 'Note'}
              </Badge>
              <span>
                {issue.label}
                {issue.at && <span style={{ color: 'var(--color-ink-3)' }}> · {formatDateTime(issue.at)}</span>}
              </span>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}

function SuspensionHistory({ tenantId }: { tenantId: string }): JSX.Element | null {
  const { data: history = [], isLoading } = usePlatformTenantSuspensions(tenantId)
  if (isLoading) return <LinesSkeleton label="Loading suspensions" />
  if (history.length === 0) return null
  return (
    <Card padding="default">
      <SectionHead title="Suspensions" sub={`${history.length} on record`} />
      <ul style={{ listStyle: 'none', margin: 'var(--space-3) 0 0', padding: 0 }}>
        {history.map((s) => (
          <li key={s.id} style={{ padding: 'var(--space-2) 0', borderTop: '1px solid var(--color-line-soft)', fontSize: 'var(--text-sm)' }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)', flexWrap: 'wrap' }}>
              <StatusBadge kind="tenantSuspension" status={s.status} />
              <strong>{s.category_label}</strong>
              <span style={{ color: 'var(--color-ink-3)' }}>
                {s.status === 'scheduled' ? `starts ${formatDateTime(s.effective_at)}` : formatDateTime(s.started_at ?? s.effective_at)}
                {s.ended_at && ` → ${formatDateTime(s.ended_at)}`}
                {s.requested_by_name && ` · by ${s.requested_by_name}`}
              </span>
            </div>
            <p style={{ margin: 'var(--space-1) 0 0', color: 'var(--color-ink-2)', whiteSpace: 'pre-wrap' }}>{s.reason}</p>
          </li>
        ))}
      </ul>
    </Card>
  )
}

function TimelineCard({ timeline }: { timeline: TenantSummary['timeline'] }): JSX.Element {
  return (
    <Card padding="default">
      <SectionHead title="Lifecycle" sub="Created, plan changes, suspensions and offboarding" />
      {timeline.length === 0 ? (
        <EmptyState compact title="No lifecycle events recorded" />
      ) : (
        <ol style={{ listStyle: 'none', margin: 'var(--space-3) 0 0', padding: 0 }}>
          {timeline.map((t) => (
            <li key={t.id} style={{ display: 'flex', justifyContent: 'space-between', gap: 'var(--space-3)', padding: 'var(--space-2) 0', borderTop: '1px solid var(--color-line-soft)', fontSize: 'var(--text-sm)' }}>
              <span>
                {timelineText(t)}
                {t.actor_name && <span style={{ color: 'var(--color-ink-3)' }}> · {t.actor_name}</span>}
              </span>
              <span style={{ color: 'var(--color-ink-3)', whiteSpace: 'nowrap' }}>{formatDateTime(t.at)}</span>
            </li>
          ))}
        </ol>
      )}
    </Card>
  )
}

export function OverviewTab({ summary }: { summary: TenantSummary }): JSX.Element {
  const { tenant, primary_contact: contact } = summary
  return (
    <div style={{ display: 'grid', gap: 'var(--space-4)' }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 'var(--space-4)' }}>
        <HealthCard health={summary.health} />
        <IssuesCard issues={summary.open_issues} />
      </div>
      <UsageCard tenantId={tenant.id} usage={summary.usage} />
      <SuspensionHistory tenantId={tenant.id} />
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(300px, 1fr))', gap: 'var(--space-4)' }}>
        <Card padding="default">
          <SectionHead title="Tenant details" />
          <div style={{ height: 8 }} />
          <Kvp label="Status" value={<StatusBadge kind="tenant" status={tenant.status} />} />
          <Kvp label="Plan" value={<span style={{ textTransform: 'capitalize' }}>{tenant.subscription_tier}</span>} />
          <Kvp
            label="Primary contact"
            value={
              contact
                ? [contact.name, contact.email, contact.phone].filter(Boolean).join(' · ')
                : <span style={{ color: 'var(--color-ink-4)' }}>None recorded</span>
            }
          />
          <Kvp label="Created" value={formatDate(tenant.created_at)} />
          {tenant.offboarded_at && <Kvp label="Offboarded" value={formatDate(tenant.offboarded_at)} />}
          {tenant.reactivated_at && <Kvp label="Reactivated" value={formatDate(tenant.reactivated_at)} />}
          <Kvp
            label="Tenant ID"
            value={<span style={{ fontFamily: 'var(--font-mono)', fontSize: 'var(--text-sm)' }}>{tenant.id}</span>}
            divider={false}
          />
        </Card>
        <TimelineCard timeline={summary.timeline} />
      </div>
    </div>
  )
}
