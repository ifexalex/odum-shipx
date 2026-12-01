/**
 * Overview — the platform console's landing page (platform audit Phase 2a, C-07, C-09): what needs a platform admin
 * today, on one screen.
 *
 * One call, GET /v1/platform/overview, gives the KPI strip, the needs-attention queue and 90 days of trends. Every KPI
 * and queue row links to the filtered list behind it. Below: platform-wide trends, recent platform activity and quick
 * actions. Aggregates only, never a tenant's customer records.
 *
 * Not here yet (later phases): MRR and revenue KPIs, overdue invoices and trials ending (Phase 4). Failed jobs link to
 * Operations → Scheduled jobs (Phase 3a); system status has its own page there.
 */
import { type JSX } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { ApiError } from '../../api/client'
import type { PlatformOverview } from '../../api/tenantManagement'
import { usePlatformOverview, useRecentPlatformActivity } from '../../hooks/usePlatformTenants'
import { Badge, Banner, Button, Card, Icon, PageSkeleton, QuickActionCard, StatCard, type BadgeVariant, type IconName } from '../../design/components'
import { formatCount, formatDateTime } from '../../lib/format'
import { PageHeader } from '../../shell/PageHeader'
import { SectionHead } from '../../shell/SectionHead'
import { TrendChart } from '../../shell/TrendChart'
import styles from './admin.module.css'

function actionVariant(action: string): BadgeVariant {
  if (action.includes('SUSPEND') || action.includes('OFFBOARD') || action.includes('DELETE')) return 'error'
  if (action.includes('CREATE') || action.includes('ACTIVATE')) return 'success'
  if (action.includes('IMPERSONAT')) return 'purple'
  return 'info'
}

function relativeTime(iso: string): string {
  const then = new Date(iso).getTime()
  const mins = Math.round((Date.now() - then) / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins}m ago`
  const hrs = Math.round(mins / 60)
  if (hrs < 24) return `${hrs}h ago`
  return `${Math.round(hrs / 24)}d ago`
}

interface QuickAction {
  icon: IconName
  title: string
  sub: string
  cta: string
  to: string
  accent?: boolean
}

const QUICK_ACTIONS: QuickAction[] = [
  { icon: 'plus', title: 'Onboard new tenant', sub: 'Create a tenant account and provision an admin user', cta: 'Start onboarding', to: '/platform/tenants/new', accent: true },
  { icon: 'log', title: 'View full audit log', sub: 'Cross-tenant audit events with filters and before/after', cta: 'Open audit log', to: '/platform/audit-log' },
  { icon: 'settings', title: 'Platform settings', sub: 'Notification gateways, plans, maintenance', cta: 'Open settings', to: '/platform/settings' },
]

function AttentionQueue({ attention }: { attention: PlatformOverview['attention'] }): JSX.Element {
  const navigate = useNavigate()
  const open = attention.filter((a) => a.count > 0)
  return (
    <Card padding="none">
      <div className={styles.cardHeader}>
        <SectionHead
          title="Needs attention"
          sub={open.length ? `${open.length} of ${attention.length} checks need a look` : 'Every check is clear'}
        />
      </div>
      {open.length === 0 ? (
        <div style={{ padding: 'var(--space-5)', display: 'flex', gap: 'var(--space-2)', alignItems: 'center', fontSize: 'var(--text-sm)', color: 'var(--color-ink-3)' }}>
          <Icon name="check" size={16} /> Nothing needs a platform admin right now.
        </div>
      ) : (
        <ul style={{ listStyle: 'none', margin: 0, padding: 0 }}>
          {open.map((a, i) => (
            <li key={a.rule} style={{ borderTop: i > 0 ? '1px solid var(--color-line-soft)' : 'none', padding: 'var(--space-3) var(--space-5)' }}>
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 'var(--space-3)' }}>
                <span style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)', fontSize: 'var(--text-sm)' }}>
                  <Badge variant="warning" size="sm" dot={false}>
                    {formatCount(a.count)}
                  </Badge>
                  {a.label}
                </span>
                {a.link && (
                  <Button variant="ghost" size="sm" trailingIcon="arrowright" onClick={() => navigate(a.link!)}>
                    Review
                  </Button>
                )}
              </div>
              {a.items && a.items.length > 0 && (
                <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)', marginTop: 'var(--space-1)' }}>
                  {a.items.map((item) => `${item.job.replace(/_/g, ' ')} (${formatDateTime(item.started_at)})`).join(' · ')}
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}

type TrendKey = 'api_calls' | 'containers_created' | 'messages_failed' | 'active_tenants'

export function PlatformDashboard(): JSX.Element {
  const navigate = useNavigate()
  const overview = usePlatformOverview()
  // The activity feed is non-fatal: the Overview renders without it.
  const recent = useRecentPlatformActivity(8)
  const activity = recent.data?.data ?? []

  if (overview.isLoading) return <PageSkeleton kind="list" label="Loading the platform overview" />
  const error = overview.error
    ? overview.error instanceof ApiError
      ? overview.error.message
      : 'Could not load the overview.'
    : null
  const data = overview.data
  const k = data?.kpis
  const trend = (key: TrendKey) => (data?.trends ?? []).map((p) => ({ date: p.date, value: p[key] }))

  return (
    <div>
      <PageHeader
        title="Overview"
        meta="What needs a platform admin today, across every tenant on ShipX."
        actions={
          <Button variant="primary" icon="plus" onClick={() => navigate('/platform/tenants/new')}>
            Onboard tenant
          </Button>
        }
      />

      {error && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="error" title="Couldn't load">
            {error}
          </Banner>
        </div>
      )}

      {k && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))', gap: 'var(--space-3)', marginBottom: 'var(--space-4)' }}>
          <StatCard
            label="Active tenants"
            value={formatCount(k.active_tenants)}
            sublabel={`${formatCount(k.staff_seats)} staff seats`}
            onSelect={() => navigate('/platform/tenants?status=active')}
          />
          <StatCard
            label="At risk"
            value={formatCount(k.at_risk_tenants)}
            sublabel="health under 50"
            onSelect={() => navigate('/platform/tenants?health=at_risk')}
          />
          <StatCard
            label="Suspended"
            value={formatCount(k.suspended_tenants)}
            sublabel={k.suspended_tenants ? 'review status' : 'none suspended'}
            onSelect={() => navigate('/platform/tenants?status=suspended')}
          />
          <StatCard
            label="Open leads"
            value={formatCount(k.open_leads)}
            sublabel="onboarding requests"
            onSelect={() => navigate('/platform/onboarding-requests')}
          />
          <StatCard
            label="Waiting approval"
            value={formatCount(k.open_approvals)}
            sublabel="two-person requests"
            onSelect={() => navigate('/platform/approvals')}
          />
          <StatCard
            label="Failed jobs"
            value={formatCount(k.failed_jobs)}
            sublabel="last run failed"
            onSelect={() => navigate('/platform/operations/jobs')}
          />
        </div>
      )}

      <div className={styles.dashCols}>
        {data && <AttentionQueue attention={data.attention} />}

        <Card padding="none">
          <div className={styles.cardHeader}>
            <SectionHead title="Recent activity" sub="Platform-level events" />
          </div>
          <div>
            {activity.length === 0 && (
              <div style={{ padding: 'var(--space-5)', fontSize: 'var(--text-sm)', color: 'var(--color-ink-4)' }}>No recent activity.</div>
            )}
            {activity.map((e, i) => (
              <div
                key={e.id}
                style={{ display: 'flex', gap: 'var(--space-3)', padding: 'var(--space-3) var(--space-5)', borderTop: i > 0 ? '1px solid var(--color-line-soft)' : 'none' }}
              >
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: 'var(--space-1) var(--space-2)' }}>
                    <div style={{ fontSize: 'var(--text-sm)', color: 'var(--color-ink)', fontWeight: 600 }}>
                      {e.target_tenant_name ?? (e.target_tenant_id ? `${e.target_tenant_id.slice(0, 8)}…` : 'Platform')}
                    </div>
                    <Badge variant={actionVariant(e.action)} size="sm" dot={false}>
                      {e.action.replace(/_/g, ' ')}
                    </Badge>
                  </div>
                  <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-4)', marginTop: 'var(--space-0-5)' }}>
                    {e.actor_name ? `${e.actor_name} · ` : ''}
                    {relativeTime(e.created_at)}
                  </div>
                </div>
              </div>
            ))}
            <div className={styles.cardFooter}>
              <Link to="/platform/audit-log" style={{ color: 'var(--color-primary-text)', fontWeight: 600, fontSize: 'var(--text-xs)', textDecoration: 'none' }}>
                View full audit log <Icon name="arrowright" size={12} />
              </Link>
            </div>
          </div>
        </Card>
      </div>

      {data && (
        <Card padding="large" style={{ marginTop: 'var(--space-4)' }}>
          <SectionHead title="Last 90 days" sub="Across every tenant, one point per day" />
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 'var(--space-5)', marginTop: 'var(--space-4)' }}>
            <TrendChart title="API calls" points={trend('api_calls')} />
            <TrendChart title="Containers created" points={trend('containers_created')} />
            <TrendChart title="Tenants active" points={trend('active_tenants')} summary="average" />
            <TrendChart title="Messages failed" points={trend('messages_failed')} />
          </div>
        </Card>
      )}

      <div style={{ marginTop: 'var(--space-6)' }}>
        <SectionHead title="Quick actions" />
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 'var(--space-4)', marginTop: 'var(--space-3)' }}>
          {QUICK_ACTIONS.map((a) => (
            <QuickActionCard key={a.title} icon={a.icon} title={a.title} sub={a.sub} cta={a.cta} accent={a.accent} onAction={() => navigate(a.to)} />
          ))}
        </div>
      </div>
    </div>
  )
}
