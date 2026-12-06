/**
 * Plans → Plans (platform audit Phase 4a, C-12, PA-19; decisions D4 and D10): the plan catalogue.
 *
 * Each tier shows its current version (price in USD with the naira price beside it, cycle, limits, features,
 * subscribers) and its earlier versions. The plan versions are the one source of plan prices (migration 096): the tenant
 * plan page and Settings → Plans read them. "Edit plan" makes a new version: a change to either price, the currency or
 * the cycle waits for a second admin and leaves
 * existing tenants on their version until they are moved; any other change is made at once and carries the current
 * version's tenants with it. "Move tenants" puts every tenant on an older version of a tier onto the current one.
 */
import { useState, type JSX } from 'react'
import { ApiError } from '../../../api/client'
import { platformRevenueApi, type BillingCycle, type PlanVersion } from '../../../api/platformRevenue'
import { describeOutcome, isProtectedOutcome } from '../../../api/platformSecurity'
import type { SubscriptionTier } from '../../../api/tenantManagement'
import { Banner, Button, Card, ConfirmDialog, EmptyState, Field, Modal, PageSkeleton, Select, StatusBadge, Table } from '../../../design/components'
import { toast } from '../../../design/toast'
import { usePlanCatalog } from '../../../hooks/usePlatformRevenue'
import { useCanPlatform } from '../../../hooks/usePlatformSecurity'
import { formatCount, formatDate, formatMinor } from '../../../lib/format'
import { PageHeader } from '../../../shell/PageHeader'
import { SectionHead } from '../../../shell/SectionHead'
import styles from '../admin.module.css'

const UNLIMITED = 999999

function limitText(value: number | undefined, unit = ''): string {
  if (value === undefined) return '—'
  return value >= UNLIMITED ? 'Unlimited' : `${formatCount(value)}${unit}`
}

/** "$52.00 · ₦75,000": the USD list price with the naira price beside it when the version has one. */
function priceText(v: PlanVersion): string {
  const usd = formatMinor(v.price_minor, v.currency)
  return v.price_ngn_minor == null ? usd : `${usd} · ${formatMinor(v.price_ngn_minor, 'NGN')}`
}

function EditPlanModal({ version, onClose }: { version: PlanVersion; onClose: () => void }): JSX.Element {
  const [name, setName] = useState(version.name)
  const [description, setDescription] = useState(version.description)
  const [price, setPrice] = useState((version.price_minor / 100).toFixed(2))
  const [priceNgn, setPriceNgn] = useState(version.price_ngn_minor == null ? '' : String(Math.round(version.price_ngn_minor / 100)))
  const [cycle, setCycle] = useState<BillingCycle>(version.billing_cycle)
  // Paying ahead (migration 102): naira for a quarter and for a year of a monthly version.
  const majorOf = (minor: number | null | undefined): string => (minor == null ? '' : String(Math.round(minor / 100)))
  const [priceQuarter, setPriceQuarter] = useState(majorOf(version.price_ngn_quarterly_minor))
  const [priceYear, setPriceYear] = useState(majorOf(version.price_ngn_annual_minor))
  const [users, setUsers] = useState(String(version.limits.users ?? ''))
  const [containers, setContainers] = useState(String(version.limits.containers_per_month ?? ''))
  const [storage, setStorage] = useState(String(version.limits.storage_gb ?? ''))
  const [features, setFeatures] = useState(version.features.join('\n'))
  const [confirm, setConfirm] = useState('')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const priceMinor = Math.round(Number(price) * 100)
  // Blank keeps the version's naira price (it cannot be cleared here).
  const priceNgnMinor = priceNgn.trim() === '' ? version.price_ngn_minor : Math.round(Number(priceNgn) * 100)
  const quarterMinor = priceQuarter.trim() === '' ? (version.price_ngn_quarterly_minor ?? null) : Math.round(Number(priceQuarter) * 100)
  const yearMinor = priceYear.trim() === '' ? (version.price_ngn_annual_minor ?? null) : Math.round(Number(priceYear) * 100)
  const priceChanges =
    priceMinor !== version.price_minor ||
    priceNgnMinor !== version.price_ngn_minor ||
    quarterMinor !== (version.price_ngn_quarterly_minor ?? null) ||
    yearMinor !== (version.price_ngn_annual_minor ?? null) ||
    cycle !== version.billing_cycle
  const validMinor = (m: number | null): boolean => m == null || (Number.isFinite(m) && m >= 0)
  const validNgn = validMinor(priceNgnMinor) && validMinor(quarterMinor) && validMinor(yearMinor)
  const ready =
    Boolean(name.trim()) && Number.isFinite(priceMinor) && priceMinor >= 0 && validNgn && (!priceChanges || confirm.trim() === version.tier)

  async function save(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      const outcome = await platformRevenueApi.createVersion(version.tier, {
        name: name.trim(),
        description: description.trim(),
        price_minor: priceMinor,
        ...(priceNgnMinor != null ? { price_ngn_minor: priceNgnMinor } : {}),
        ...(quarterMinor != null ? { price_ngn_quarterly_minor: quarterMinor } : {}),
        ...(yearMinor != null ? { price_ngn_annual_minor: yearMinor } : {}),
        billing_cycle: cycle,
        limits: {
          ...(users ? { users: Number(users) } : {}),
          ...(containers ? { containers_per_month: Number(containers) } : {}),
          ...(storage ? { storage_gb: Number(storage) } : {}),
        },
        features: features.split('\n').map((f) => f.trim()).filter(Boolean),
        ...(priceChanges ? { confirm: confirm.trim() } : {}),
      })
      if (isProtectedOutcome(outcome) && outcome.outcome !== 'executed') toast.success('Price change sent for approval', describeOutcome(outcome))
      else toast.success(`${name.trim()}: new version saved`)
      onClose()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The plan was not saved.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={`Edit ${version.name}`}
      size="lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button variant={priceChanges ? 'danger' : 'primary'} loading={saving} disabled={!ready} onClick={() => void save()}>
            {priceChanges ? 'Request price change' : 'Save new version'}
          </Button>
        </>
      }
    >
      {priceChanges && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="warning" title="A price change">
            A second platform admin must approve it. New tenants get the new price; tenants already on {version.name} keep
            version {version.version} and its price until you move them.
          </Banner>
        </div>
      )}
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Not saved">
            {error}
          </Banner>
        </div>
      )}
      <Field label="Name" maxLength={80} value={name} onChange={(e) => setName(e.target.value)} />
      <Field label="Description" multiline rows={2} maxLength={500} value={description} onChange={(e) => setDescription(e.target.value)} />
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 'var(--space-3)' }}>
        <Field label={`Price (${version.currency})`} type="number" prefix="$" value={price} onChange={(e) => setPrice(e.target.value)} />
        <Field
          label="Naira price (NGN)"
          type="number"
          prefix="₦"
          value={priceNgn}
          onChange={(e) => setPriceNgn(e.target.value)}
          helper="Shown to tenants beside the dollar price, for the same cycle."
        />
        {cycle === 'monthly' && (
          <>
            <Field
              label="Quarter paid ahead (NGN)"
              type="number"
              prefix="₦"
              value={priceQuarter}
              onChange={(e) => setPriceQuarter(e.target.value)}
              helper="Three months less 10% by default."
            />
            <Field
              label="Year paid ahead (NGN)"
              type="number"
              prefix="₦"
              value={priceYear}
              onChange={(e) => setPriceYear(e.target.value)}
              helper="Ten months (two free) by default."
            />
          </>
        )}
        <Select
          label="Billing cycle"
          value={cycle}
          onChange={(e) => setCycle(e.target.value as BillingCycle)}
          options={[
            { value: 'monthly', label: 'Monthly' },
            { value: 'annual', label: 'Annual' },
          ]}
        />
      </div>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 'var(--space-3)' }}>
        <Field label="Staff seats" type="number" value={users} onChange={(e) => setUsers(e.target.value)} helper={`${UNLIMITED} = unlimited`} />
        <Field label="Containers a month" type="number" value={containers} onChange={(e) => setContainers(e.target.value)} />
        <Field label="Storage (GB)" type="number" value={storage} onChange={(e) => setStorage(e.target.value)} />
      </div>
      <Field
        label="Features"
        multiline
        rows={3}
        value={features}
        onChange={(e) => setFeatures(e.target.value)}
        helper="One per line. Shown on tenants' Plan page."
      />
      {priceChanges && <Field label={`Type ${version.tier} to confirm`} value={confirm} onChange={(e) => setConfirm(e.target.value)} />}
    </Modal>
  )
}

export function PlatformPlans(): JSX.Element {
  const query = usePlanCatalog()
  const canEdit = useCanPlatform('plans')
  const [editing, setEditing] = useState<PlanVersion | null>(null)
  const [moving, setMoving] = useState<SubscriptionTier | null>(null)
  const [busy, setBusy] = useState(false)
  const [moveError, setMoveError] = useState<string | null>(null)

  if (query.isLoading) return <PageSkeleton kind="list" label="Loading plans" />
  const error = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load plans.') : null

  async function move(): Promise<void> {
    if (!moving) return
    setBusy(true)
    setMoveError(null)
    try {
      const result = await platformRevenueApi.moveSubscribers(moving)
      toast.success(`${formatCount(result.moved)} tenants moved to version ${result.version}`)
      setMoving(null)
    } catch (err) {
      setMoveError(err instanceof ApiError ? err.message : 'The tenants were not moved.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div>
      <PageHeader
        title="Plans"
        meta="Each plan's current version, and the versions tenants are still on. List prices are in US dollars, with the naira price beside them."
      />
      {error && (
        <Banner variant="error" title="Couldn't load">
          {error}
        </Banner>
      )}
      <div style={{ display: 'grid', gap: 'var(--space-4)' }}>
        {(query.data?.tiers ?? []).map(({ tier, active, versions }) => {
          const onOlder = versions.filter((v) => v.status === 'retired').reduce((n, v) => n + v.subscribers, 0)
          return (
            <Card key={tier} padding="none">
              <div className={styles.cardHeader}>
                <SectionHead
                  title={active ? `${active.name} · version ${active.version}` : tier}
                  sub={active ? `${priceText(active)} / ${active.billing_cycle === 'annual' ? 'year' : 'month'} · ${formatCount(active.subscribers)} tenants` : 'No current version'}
                  action={
                    canEdit && active ? (
                      <span style={{ display: 'inline-flex', gap: 'var(--space-2)' }}>
                        {onOlder > 0 && (
                          <Button size="sm" variant="secondary" onClick={() => setMoving(tier)}>
                            Move {formatCount(onOlder)} to current
                          </Button>
                        )}
                        <Button size="sm" variant="primary" icon="edit" onClick={() => setEditing(active)}>
                          Edit plan
                        </Button>
                      </span>
                    ) : undefined
                  }
                />
              </div>
              <Table
                dense
                columns={[
                  { title: 'Version' },
                  { title: 'Price' },
                  { title: 'Seats', align: 'right' },
                  { title: 'Containers / month', align: 'right' },
                  { title: 'Storage', align: 'right' },
                  { title: 'Tenants', align: 'right' },
                  { title: 'Made' },
                ]}
                rows={versions.map((v) => ({
                  cells: [
                    <span key="v" style={{ display: 'inline-flex', gap: 'var(--space-2)', alignItems: 'center' }}>
                      {v.version}
                      <StatusBadge kind="planVersion" status={v.status} size="sm" />
                    </span>,
                    `${priceText(v)} / ${v.billing_cycle === 'annual' ? 'yr' : 'mo'}`,
                    limitText(v.limits.users),
                    limitText(v.limits.containers_per_month),
                    limitText(v.limits.storage_gb, ' GB'),
                    formatCount(v.subscribers),
                    `${formatDate(v.created_at)}${v.created_by_name ? ` · ${v.created_by_name}` : ''}`,
                  ],
                }))}
                emptyState={<EmptyState compact title="No versions" icon="pie" />}
              />
              {active && active.features.length > 0 && (
                <div style={{ padding: 'var(--space-3) var(--space-5)', fontSize: 'var(--text-sm)', borderTop: '1px solid var(--color-line-soft)' }}>
                  {active.features.join(' · ')}
                </div>
              )}
            </Card>
          )
        })}
      </div>
      {editing && <EditPlanModal version={editing} onClose={() => setEditing(null)} />}
      <ConfirmDialog
        open={moving !== null}
        title="Move these tenants to the current version?"
        confirmLabel="Move tenants"
        cancelLabel="Keep them"
        undo={false}
        busy={busy}
        error={moveError}
        onConfirm={() => void move()}
        onCancel={() => setMoving(null)}
      >
        They take the current version&apos;s price, limits and features from now on. Their next invoice should use the new
        price.
      </ConfirmDialog>
    </div>
  )
}
