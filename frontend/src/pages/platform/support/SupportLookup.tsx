/**
 * Support → Lookup (platform audit Phase 3c, C-25, PA-22): which tenant holds this?
 *
 * Type an email address, a tracking code, an invoice number or a release-note reference, exactly. The answer is the
 * tenant (or tenants) and the kind of record that matched, never the record itself. Each lookup is in the platform
 * audit log; each admin may make 60 an hour.
 */
import { useState, type FormEvent, type JSX } from 'react'
import { Link } from 'react-router-dom'
import { ApiError } from '../../../api/client'
import { platformApi, type PlatformLookupMatch } from '../../../api/tenantManagement'
import { Banner, Button, Card, Chip, EmptyState, Field, StatusBadge } from '../../../design/components'
import { PageHeader } from '../../../shell/PageHeader'

const RECORD_LABEL: Record<PlatformLookupMatch['record_types'][number], string> = {
  user: 'Sign-in account',
  customer: 'Customer record',
  shipment: 'Shipment',
  invoice: 'Invoice',
  release_note: 'Release note',
}

export function SupportLookup(): JSX.Element {
  const [q, setQ] = useState('')
  const [searching, setSearching] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [result, setResult] = useState<{ q: string; matches: PlatformLookupMatch[] } | null>(null)

  async function search(event: FormEvent): Promise<void> {
    event.preventDefault()
    const value = q.trim()
    if (value.length < 3) return
    setSearching(true)
    setError(null)
    try {
      const found = await platformApi.lookup(value)
      setResult({ q: value, matches: found.matches })
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The lookup failed.')
    } finally {
      setSearching(false)
    }
  }

  return (
    <div>
      <PageHeader title="Lookup" meta="Find the tenant behind an email, tracking code, invoice number or release-note reference." />
      <Card padding="large">
        <form onSubmit={(e) => void search(e)} style={{ display: 'flex', gap: 'var(--space-3)', alignItems: 'flex-end', flexWrap: 'wrap' }}>
          <div style={{ flex: '1 1 320px' }}>
            <Field
              label="Email, tracking code, invoice or release note"
              value={q}
              onChange={(e) => setQ(e.target.value)}
              helper="An exact match. Emails ignore capitals. You see the tenant, not the record."
            />
          </div>
          <Button type="submit" variant="primary" icon="search" loading={searching} disabled={q.trim().length < 3}>
            Look up
          </Button>
        </form>
      </Card>
      <div style={{ height: 'var(--space-4)' }} />
      {error && (
        <Banner variant="error" title="Lookup failed">
          {error}
        </Banner>
      )}
      {result && result.matches.length === 0 && <EmptyState title={`Nothing matches ${result.q}`} icon="search" />}
      {result && result.matches.length > 0 && (
        <ul style={{ listStyle: 'none', margin: 0, padding: 0, display: 'grid', gap: 'var(--space-3)' }} aria-label="Matches">
          {result.matches.map((m) => (
            <li key={m.tenant_id}>
              <Card padding="large">
                <div style={{ display: 'flex', justifyContent: 'space-between', gap: 'var(--space-3)', flexWrap: 'wrap' }}>
                  <span>
                    <Link to={`/platform/tenants/${m.tenant_id}`}>{m.company_name}</Link>{' '}
                    <span style={{ color: 'var(--color-ink-3)', fontSize: 'var(--text-sm)' }}>{m.slug}</span>
                  </span>
                  <StatusBadge kind="tenant" status={m.status} size="sm" />
                </div>
                <div style={{ display: 'flex', gap: 'var(--space-2)', marginTop: 'var(--space-2)', flexWrap: 'wrap' }}>
                  {m.record_types.map((t) => (
                    <Chip key={t}>{RECORD_LABEL[t]}</Chip>
                  ))}
                </div>
              </Card>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}
