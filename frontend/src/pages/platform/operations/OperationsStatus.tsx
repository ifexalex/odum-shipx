/**
 * Operations → Status (platform audit Phase 3a, C-18): is ShipX working right now?
 *
 * One call, GET /v1/platform/ops/status, re-read every minute. ShipX's own checks (a database round trip, a cache
 * ping, scheduled jobs that failed or are late) are always there; the cloud's numbers for the API, database, cache and
 * queues appear when this deployment configures a metrics reader (none locally). Each check shows its value and a
 * state, and the page leads with the worst. Below: the provider that sends each channel, with a link to test it.
 */
import { type JSX } from 'react'
import { Link } from 'react-router-dom'
import { ApiError } from '../../../api/client'
import type { CheckStatus, OpsStatus, StatusCheck } from '../../../api/platformOps'
import { Badge, Banner, Card, PageSkeleton, StatusBadge, type BannerVariant } from '../../../design/components'
import { useOpsStatus } from '../../../hooks/usePlatformOps'
import { formatCount, formatDateTime, formatNumber } from '../../../lib/format'
import { PageHeader } from '../../../shell/PageHeader'
import { SectionHead } from '../../../shell/SectionHead'
import styles from '../admin.module.css'

/** The page's lead banner for the worst check: what it means, in a sentence. */
function overallBanner(status: CheckStatus): { variant: BannerVariant; title: string; body: string } {
  switch (status) {
    case 'ok':
      return { variant: 'success', title: 'All checks OK', body: 'Nothing needs attention.' }
    case 'warning':
      return { variant: 'warning', title: 'Something needs a look', body: 'At least one check is past its warning level.' }
    case 'critical':
      return { variant: 'error', title: 'Something is wrong', body: 'At least one check is past its alert level.' }
    default:
      return { variant: 'info', title: 'No data yet', body: 'None of the checks returned a value.' }
  }
}

function formatValue(check: StatusCheck): string {
  if (check.value === null) return '—'
  if (check.unit === '%') return `${formatNumber(check.value, 2)}%`
  if (check.unit === 'ms') return `${formatNumber(check.value, 0)} ms`
  return formatCount(check.value)
}

function CloudNotice({ cloud }: { cloud: OpsStatus['cloud'] }): JSX.Element | null {
  if (!cloud.configured) {
    return (
      <Banner variant="info" title="No cloud metrics here">
        This environment reads no cloud metrics (it is local or a test stack), so only ShipX&apos;s own checks are shown.
      </Banner>
    )
  }
  if (!cloud.available) {
    return (
      <Banner variant="warning" title="Cloud metrics unavailable">
        The {cloud.provider === 'azure' ? 'Azure Monitor' : 'CloudWatch'} read failed just now. ShipX&apos;s own checks are
        still current; the page tries again every minute.
      </Banner>
    )
  }
  return null
}

export function OperationsStatus(): JSX.Element {
  const query = useOpsStatus()
  if (query.isLoading) return <PageSkeleton kind="detail" label="Loading system status" />
  if (query.error || !query.data) {
    const message = query.error instanceof ApiError ? query.error.message : 'Could not load the status.'
    return (
      <div>
        <PageHeader title="System status" />
        <Banner variant="error" title="Couldn't load">
          {message}
        </Banner>
      </div>
    )
  }
  const status = query.data
  const overall = overallBanner(status.overall)

  return (
    <div>
      <PageHeader
        title="System status"
        meta={[`Updated ${formatDateTime(status.generated_at)}`, `cloud figures cover the last ${status.window_minutes} minutes`]}
      />
      <div style={{ display: 'grid', gap: 'var(--space-3)', marginBottom: 'var(--space-4)' }}>
        <Banner variant={overall.variant} title={overall.title}>
          {overall.body}
        </Banner>
        <CloudNotice cloud={status.cloud} />
      </div>

      <div style={{ display: 'grid', gap: 'var(--space-4)', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))' }}>
        {status.groups.map((group) => (
          <Card key={group.key} padding="none">
            <div className={styles.cardHeader}>
              <SectionHead title={group.label} />
            </div>
            <ul style={{ listStyle: 'none', margin: 0, padding: 0 }} aria-label={group.label}>
              {group.checks.map((check, i) => (
                <li
                  key={check.key}
                  style={{
                    borderTop: i > 0 ? '1px solid var(--color-line-soft)' : 'none',
                    padding: 'var(--space-3) var(--space-5)',
                    display: 'grid',
                    gridTemplateColumns: '1fr auto auto',
                    gap: 'var(--space-3)',
                    alignItems: 'center',
                  }}
                >
                  <span style={{ fontSize: 'var(--text-sm)' }}>
                    {check.label}
                    {check.detail && (
                      <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>{check.detail}</span>
                    )}
                  </span>
                  <span style={{ fontVariantNumeric: 'tabular-nums', fontSize: 'var(--text-sm)' }}>{formatValue(check)}</span>
                  <StatusBadge kind="opsCheck" status={check.status} size="sm" />
                </li>
              ))}
            </ul>
          </Card>
        ))}

        <Card padding="none">
          <div className={styles.cardHeader}>
            <SectionHead title="Messaging providers" sub="Keys come from the deployment's environment" />
          </div>
          <ul style={{ listStyle: 'none', margin: 0, padding: 0 }} aria-label="Messaging providers">
            {status.providers.map((p, i) => (
              <li
                key={p.channel}
                style={{ borderTop: i > 0 ? '1px solid var(--color-line-soft)' : 'none', padding: 'var(--space-3) var(--space-5)' }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', gap: 'var(--space-3)', fontSize: 'var(--text-sm)' }}>
                  <span>
                    {p.channel === 'sms' ? 'SMS' : p.channel === 'whatsapp' ? 'WhatsApp' : 'Email'}: {p.provider}
                  </span>
                  <Badge variant={p.configured ? (p.warning ? 'warning' : 'success') : 'error'} size="sm">
                    {p.configured ? (p.warning ? 'Check settings' : 'Configured') : 'Not configured'}
                  </Badge>
                </div>
                {p.warning && <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>{p.warning}</div>}
              </li>
            ))}
          </ul>
          <div style={{ padding: 'var(--space-3) var(--space-5)', fontSize: 'var(--text-xs)', borderTop: '1px solid var(--color-line-soft)' }}>
            <Link to="/platform/settings/notifications">Send a test message</Link>
          </div>
        </Card>
      </div>
    </div>
  )
}
