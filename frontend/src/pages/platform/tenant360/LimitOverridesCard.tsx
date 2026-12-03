/**
 * Tenant 360 → Usage & limits → Limit overrides (platform audit Phase 4c, C-15).
 *
 * The overrides in force for this tenant, each with its value, reason, expiry and author, and the history below them.
 * **Add override** sets one limit until a date, for a reason (a second one for the same limit replaces the first);
 * **Remove** ends one now, with a reason. An override stops counting when it expires and is recorded as lapsed by
 * itself. This replaced the old form that set limits for ever with no reason (`quota-override`).
 */
import { useState, type JSX } from 'react'
import { ApiError } from '../../../api/client'
import { platformControlsApi, type LimitDimension, type LimitOverride } from '../../../api/platformControls'
import { Banner, Button, Card, DateField, EmptyState, Field, Modal, Select, StatusBadge, Table } from '../../../design/components'
import { toast } from '../../../design/toast'
import { useTenantOverrides } from '../../../hooks/usePlatformControls'
import { useCanPlatform } from '../../../hooks/usePlatformSecurity'
import { formatCount, formatDate, isoDateOffset } from '../../../lib/format'
import { SectionHead } from '../../../shell/SectionHead'
import styles from '../admin.module.css'

const DIMENSIONS: { value: LimitDimension; label: string }[] = [
  { value: 'users', label: 'Staff seats' },
  { value: 'containers_per_month', label: 'Containers a month' },
  { value: 'storage_gb', label: 'Storage (GB)' },
  { value: 'warehouses', label: 'Warehouses' },
  { value: 'messages_per_month', label: 'Messages a month' },
]
const UNLIMITED = 999999

function valueText(o: Pick<LimitOverride, 'dimension' | 'value'>): string {
  if (o.value >= UNLIMITED) return 'Unlimited'
  return o.dimension === 'storage_gb' ? `${o.value} GB` : formatCount(o.value)
}

function AddOverrideModal({ tenantId, onClose }: { tenantId: string; onClose: () => void }): JSX.Element {
  const [dimension, setDimension] = useState<LimitDimension>('users')
  const [value, setValue] = useState('')
  const [reason, setReason] = useState('')
  const [until, setUntil] = useState(isoDateOffset(30))
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const number = Number(value)
  const valid =
    value.trim() !== '' && Number.isFinite(number) && number >= 0 && (dimension === 'storage_gb' || Number.isInteger(number))
  const ready = valid && reason.trim() !== '' && Boolean(until)

  async function save(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      await platformControlsApi.addOverride(tenantId, {
        dimension,
        value: number,
        reason: reason.trim(),
        expires_at: `${until}T23:59:00Z`,
      })
      toast.success('Override set', `Until ${formatDate(until)}, then the plan's limit applies again.`)
      onClose()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The override was not set.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title="Add a limit override"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" loading={saving} disabled={!ready} onClick={() => void save()}>
            Set override
          </Button>
        </>
      }
    >
      <p style={{ marginTop: 0, fontSize: 'var(--text-sm)' }}>
        Replaces the plan&apos;s limit for this tenant until the date you choose. An override already set for the same limit is
        replaced.
      </p>
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Not set">
            {error}
          </Banner>
        </div>
      )}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 'var(--space-3)' }}>
        <Select label="Limit" value={dimension} onChange={(e) => setDimension(e.target.value as LimitDimension)} options={DIMENSIONS} />
        <Field
          label="New limit"
          type="number"
          min={0}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          helper={`${UNLIMITED} = unlimited`}
          error={value.trim() !== '' && !valid ? 'A whole number, 0 or more' : undefined}
        />
        <DateField label="Until" value={until} onChange={(e) => setUntil(e.target.value)} helper="Ends at the end of the day, UTC" />
      </div>
      <Field label="Reason" maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
    </Modal>
  )
}

function RemoveOverrideModal({ tenantId, override, onClose }: { tenantId: string; override: LimitOverride; onClose: () => void }): JSX.Element {
  const [reason, setReason] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function remove(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      await platformControlsApi.removeOverride(tenantId, override.id, reason.trim())
      toast.success('Override removed', `${override.dimension_label} is back to the plan's limit.`)
      onClose()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The override was not removed.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={`Remove the ${override.dimension_label.toLowerCase()} override?`}
      size="sm"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Keep it
          </Button>
          <Button variant="danger" loading={saving} disabled={!reason.trim()} onClick={() => void remove()}>
            Remove override
          </Button>
        </>
      }
    >
      <p style={{ marginTop: 0, fontSize: 'var(--text-sm)' }}>
        The tenant goes back to its plan&apos;s limit now. You can add a new override at any time.
      </p>
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Not removed">
            {error}
          </Banner>
        </div>
      )}
      <Field label="Reason" maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} />
    </Modal>
  )
}

export function LimitOverridesCard({ tenantId, offboarded }: { tenantId: string; offboarded: boolean }): JSX.Element {
  const query = useTenantOverrides(tenantId)
  const canEdit = useCanPlatform('plans')
  const [adding, setAdding] = useState(false)
  const [removing, setRemoving] = useState<LimitOverride | null>(null)
  const overrides = query.data?.overrides ?? []
  const loadError = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load the overrides.') : null

  return (
    <Card padding="none">
      <div className={styles.cardHeader}>
        <SectionHead
          title="Limit overrides"
          sub="Each one has a reason and an end date, and lapses by itself"
          action={
            canEdit && !offboarded ? (
              <Button size="sm" variant="primary" icon="plus" onClick={() => setAdding(true)}>
                Add override
              </Button>
            ) : undefined
          }
        />
      </div>
      {loadError && (
        <div style={{ padding: 'var(--space-3) var(--space-5)' }}>
          <Banner variant="error" title="Couldn't load">
            {loadError}
          </Banner>
        </div>
      )}
      <Table
        columns={[
          { title: 'Limit' },
          { title: 'Override', align: 'right' },
          { title: 'Reason' },
          { title: 'Until' },
          { title: 'State' },
          { title: 'Actions', align: 'right' },
        ]}
        rows={overrides.map((o) => ({
          cells: [
            o.dimension_label,
            valueText(o),
            <span key="r" title={o.reason}>
              {o.reason}
              <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                {o.created_by_name ?? 'ShipX'} · {formatDate(o.created_at)}
              </span>
            </span>,
            formatDate(o.expires_at),
            <StatusBadge key="s" kind="limitOverride" status={o.status} size="sm" />,
            canEdit && o.status === 'active' ? (
              <Button key="a" size="sm" variant="danger" onClick={() => setRemoving(o)}>
                Remove
              </Button>
            ) : (
              ''
            ),
          ],
        }))}
        emptyState={<EmptyState compact title="No overrides: the plan's limits apply" icon="pie" />}
      />
      {adding && <AddOverrideModal tenantId={tenantId} onClose={() => setAdding(false)} />}
      {removing && <RemoveOverrideModal tenantId={tenantId} override={removing} onClose={() => setRemoving(null)} />}
    </Card>
  )
}
