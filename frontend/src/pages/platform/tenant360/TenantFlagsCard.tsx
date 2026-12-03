/**
 * Tenant 360 → Usage & limits → Feature flags (platform audit Phase 4c, C-16).
 *
 * Every flag with its value for this tenant and where it comes from (this tenant's own setting, its plan, or the
 * global default). **Turn on** / **Turn off** sets this tenant's own value, with a reason; **Use plan setting** drops it
 * so the tenant follows its plan and the default again. Flags are created on Plans → Feature flags.
 */
import { useState, type JSX } from 'react'
import { ApiError } from '../../../api/client'
import { platformControlsApi, type TenantFlag } from '../../../api/platformControls'
import { Badge, Banner, Button, Card, EmptyState, Field, Modal, StatusBadge, Table } from '../../../design/components'
import { toast } from '../../../design/toast'
import { useTenantFlags } from '../../../hooks/usePlatformControls'
import { useCanPlatform } from '../../../hooks/usePlatformSecurity'
import { SectionHead } from '../../../shell/SectionHead'
import styles from '../admin.module.css'

function SetFlagModal({ tenantId, flag, onClose }: { tenantId: string; flag: TenantFlag; onClose: () => void }): JSX.Element {
  const turnOn = !flag.enabled
  const [reason, setReason] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function save(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      await platformControlsApi.setTenantFlag(tenantId, flag.key, { enabled: turnOn, reason: reason.trim() })
      toast.success(`${flag.key} turned ${turnOn ? 'on' : 'off'} for this tenant`)
      onClose()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The flag was not changed.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={`Turn ${flag.key} ${turnOn ? 'on' : 'off'} for this tenant?`}
      size="sm"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" loading={saving} disabled={!reason.trim()} onClick={() => void save()}>
            Turn {turnOn ? 'on' : 'off'}
          </Button>
        </>
      }
    >
      <p style={{ marginTop: 0, fontSize: 'var(--text-sm)' }}>
        {flag.description} This tenant keeps the setting whatever its plan and the default say, until you choose{' '}
        <strong>Use plan setting</strong>.
      </p>
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Not changed">
            {error}
          </Banner>
        </div>
      )}
      <Field label="Reason" maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
    </Modal>
  )
}

export function TenantFlagsCard({ tenantId }: { tenantId: string }): JSX.Element {
  const query = useTenantFlags(tenantId)
  const canEdit = useCanPlatform('plans')
  const [setting, setSetting] = useState<TenantFlag | null>(null)
  const [clearing, setClearing] = useState<string | null>(null)
  const flags = query.data ?? []
  const loadError = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load the flags.') : null

  async function clear(key: string): Promise<void> {
    setClearing(key)
    try {
      await platformControlsApi.clearTenantFlag(tenantId, key)
      toast.success(`${key} now follows the plan setting`)
    } catch (err) {
      toast.error('Not changed', err instanceof ApiError ? err.message : 'Try again.')
    } finally {
      setClearing(null)
    }
  }

  return (
    <Card padding="none">
      <div className={styles.cardHeader}>
        <SectionHead title="Feature flags" sub="On or off for this tenant, and why" />
      </div>
      {loadError && (
        <div style={{ padding: 'var(--space-3) var(--space-5)' }}>
          <Banner variant="error" title="Couldn't load">
            {loadError}
          </Banner>
        </div>
      )}
      <Table
        columns={[{ title: 'Flag' }, { title: 'Here' }, { title: 'Set by' }, { title: 'Actions', align: 'right' }]}
        rows={flags.map((f) => ({
          cells: [
            <span key="k">
              <code>{f.key}</code>
              <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>{f.description}</span>
            </span>,
            <Badge key="v" variant={f.enabled ? 'success' : 'neutral'} size="sm" dot={false}>
              {f.enabled ? 'On' : 'Off'}
            </Badge>,
            <span key="s">
              <StatusBadge kind="flagSource" status={f.source} size="sm" />
              {f.source === 'tenant' && f.reason && (
                <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                  {f.reason}
                  {f.set_by_name ? ` · ${f.set_by_name}` : ''}
                </span>
              )}
            </span>,
            canEdit ? (
              <span key="a" style={{ display: 'inline-flex', gap: 'var(--space-2)' }}>
                {f.source === 'tenant' && (
                  <Button size="sm" variant="secondary" loading={clearing === f.key} onClick={() => void clear(f.key)}>
                    Use plan setting
                  </Button>
                )}
                <Button size="sm" variant="secondary" onClick={() => setSetting(f)}>
                  Turn {f.enabled ? 'off' : 'on'}
                </Button>
              </span>
            ) : (
              ''
            ),
          ],
        }))}
        emptyState={<EmptyState compact title="No feature flags yet" icon="star" />}
      />
      {setting && <SetFlagModal tenantId={tenantId} flag={setting} onClose={() => setSetting(null)} />}
    </Card>
  )
}
