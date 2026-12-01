/**
 * Operations → Delivery (platform audit Phase 3a, C-19): are tenants' messages getting through?
 *
 * GET /v1/platform/ops/notifications?days= gives sent, failed and suppressed counts by channel, provider and tenant,
 * the commonest failure reasons (contact details removed) and a daily series. The counts come from a daily table the
 * hourly usage job fills, never from tenants' message logs, so they lag by up to an hour. Spend is estimated only when
 * a cost per message is set under Settings → General.
 */
import { useState, type JSX } from 'react'
import { Link } from 'react-router-dom'
import { ApiError } from '../../../api/client'
import type { DeliveryWindow } from '../../../api/platformOps'
import { Banner, Card, Chip, EmptyState, PageSkeleton, StatCard, Table } from '../../../design/components'
import { useOpsDelivery } from '../../../hooks/usePlatformOps'
import { formatCount, formatDateTime, formatNumber, formatUsd } from '../../../lib/format'
import { PageHeader } from '../../../shell/PageHeader'
import { SectionHead } from '../../../shell/SectionHead'
import { TrendChart } from '../../../shell/TrendChart'
import styles from '../admin.module.css'

const WINDOWS: DeliveryWindow[] = [1, 7, 30, 90]
const CHANNEL: Record<string, string> = { sms: 'SMS', whatsapp: 'WhatsApp', email: 'Email' }

function rate(value: number | null): string {
  return value === null ? '—' : `${formatNumber(value, 1)}%`
}

export function OperationsDelivery(): JSX.Element {
  const [days, setDays] = useState<DeliveryWindow>(7)
  const query = useOpsDelivery(days)
  const data = query.data
  const error = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load delivery.') : null
  const costsSet = (data?.channels ?? []).some((c) => c.unit_cost_usd !== null)

  return (
    <div>
      <PageHeader
        title="Delivery"
        meta={[
          'Notifications sent for every tenant, by channel and provider',
          data?.computed_at ? `counts refreshed ${formatDateTime(data.computed_at)}` : null,
        ]}
      />
      <div style={{ display: 'flex', gap: 'var(--space-2)', marginBottom: 'var(--space-4)' }} role="group" aria-label="Period">
        {WINDOWS.map((w) => (
          <Chip key={w} active={days === w} onClick={() => setDays(w)}>
            {w === 1 ? 'Today' : `${w} days`}
          </Chip>
        ))}
      </div>
      {error && (
        <Banner variant="error" title="Couldn't load">
          {error}
        </Banner>
      )}
      {query.isLoading && <PageSkeleton kind="list" label="Loading delivery" />}
      {data && (
        <>
          {data.channels.length === 0 ? (
            <Banner variant="info" title="No messages in this period">
              Nothing was sent, or the hourly count has not run yet.
            </Banner>
          ) : (
            <div
              style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 'var(--space-3)', marginBottom: 'var(--space-4)' }}
            >
              {data.channels.map((c) => (
                <StatCard
                  key={c.channel}
                  label={CHANNEL[c.channel] ?? c.channel}
                  value={formatCount(c.sent)}
                  suffix="sent"
                  sublabel={[
                    `${formatCount(c.failed)} failed (${rate(c.failure_rate)})`,
                    c.suppressed ? `${formatCount(c.suppressed)} held back` : null,
                    c.estimated_cost_usd !== null ? `≈ ${formatUsd(c.estimated_cost_usd)}` : null,
                  ]
                    .filter(Boolean)
                    .join(' · ')}
                />
              ))}
            </div>
          )}
          {!costsSet && data.channels.length > 0 && (
            <p style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)', marginTop: 0 }}>
              Set a cost per message under <Link to="/platform/settings">Settings → General</Link> to estimate spend.
            </p>
          )}

          <div style={{ display: 'grid', gap: 'var(--space-4)', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', marginBottom: 'var(--space-4)' }}>
            <Card padding="large">
              <TrendChart title="Sent per day" points={data.daily.map((p) => ({ date: p.date, value: p.sent }))} />
            </Card>
            <Card padding="large">
              <TrendChart title="Failed per day" points={data.daily.map((p) => ({ date: p.date, value: p.failed }))} />
            </Card>
          </div>

          <Card padding="none">
            <div className={styles.cardHeader}>
              <SectionHead title="Tenants" sub="The 20 with the most failures, then the most messages" />
            </div>
            <Table
              columns={[
                { title: 'Tenant' },
                { title: 'Sent', align: 'right' },
                { title: 'Failed', align: 'right' },
                { title: 'Failure rate', align: 'right' },
                { title: 'Held back', align: 'right' },
              ]}
              rows={data.tenants.map((t) => ({
                cells: [
                  <Link key="t" to={`/platform/tenants/${t.tenant_id}`}>
                    {t.company_name}
                  </Link>,
                  formatCount(t.sent),
                  formatCount(t.failed),
                  rate(t.failure_rate),
                  formatCount(t.suppressed),
                ],
              }))}
              emptyState={<EmptyState compact title="No tenant sent a message in this period" icon="mail" />}
            />
          </Card>

          <div style={{ display: 'grid', gap: 'var(--space-4)', gridTemplateColumns: 'repeat(auto-fit, minmax(320px, 1fr))', marginTop: 'var(--space-4)' }}>
            <Card padding="none">
              <div className={styles.cardHeader}>
                <SectionHead title="Providers" />
              </div>
              <Table
                dense
                columns={[{ title: 'Channel' }, { title: 'Provider' }, { title: 'Sent', align: 'right' }, { title: 'Failed', align: 'right' }]}
                rows={data.providers.map((p) => ({
                  cells: [CHANNEL[p.channel] ?? p.channel, p.provider ?? 'Not reached', formatCount(p.sent), formatCount(p.failed)],
                }))}
                emptyState={<EmptyState compact title="No messages in this period" icon="mail" />}
              />
            </Card>
            <Card padding="none">
              <div className={styles.cardHeader}>
                <SectionHead title="Commonest failures" sub="Contact details are removed" />
              </div>
              <Table
                dense
                columns={[{ title: 'Channel' }, { title: 'Reason' }, { title: 'Count', align: 'right' }]}
                rows={data.reasons.map((r) => ({ cells: [CHANNEL[r.channel] ?? r.channel, r.reason, formatCount(r.count)] }))}
                emptyState={<EmptyState compact title="No failures in this period" icon="check" />}
              />
            </Card>
          </div>
        </>
      )}
    </div>
  )
}
