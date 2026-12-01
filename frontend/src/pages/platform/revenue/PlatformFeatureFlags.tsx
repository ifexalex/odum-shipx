/**
 * Plans → Feature flags (platform audit Phase 4c, C-16, PA-19): release features gradually.
 *
 * Each flag has a global default and an optional value per plan; a tenant can also have its own value, set on its
 * Usage & limits tab. The most specific wins: the tenant's, then its plan's, then the default. **New flag** creates
 * one (its key is what the code checks, `shared/feature_flags.is_enabled` or `useFeatureFlag`); **Edit** changes the
 * default and plan values; **Delete** removes a flag no code reads any more, with every tenant's value for it.
 */
import { useState, type JSX } from 'react'
import { ApiError } from '../../../api/client'
import { platformControlsApi, type FeatureFlag, type PlanValues } from '../../../api/platformControls'
import type { SubscriptionTier } from '../../../api/tenantManagement'
import { Badge, Banner, Button, ConfirmDialog, EmptyState, Field, Modal, PageSkeleton, Select, Table } from '../../../design/components'
import { toast } from '../../../design/toast'
import { useFeatureFlags } from '../../../hooks/usePlatformControls'
import { useCanPlatform } from '../../../hooks/usePlatformSecurity'
import { formatDate } from '../../../lib/format'
import { ListPage } from '../../../shell/ListPage'
import { PageHeader } from '../../../shell/PageHeader'

const TIERS: { tier: SubscriptionTier; label: string }[] = [
  { tier: 'starter', label: 'Starter' },
  { tier: 'business', label: 'Business' },
  { tier: 'enterprise', label: 'Enterprise' },
]
const KEY_PATTERN = /^[a-z][a-z0-9_]{2,59}$/

type PlanChoice = 'default' | 'on' | 'off'

function choiceOf(values: PlanValues, tier: SubscriptionTier): PlanChoice {
  const value = values[tier]
  return value === undefined ? 'default' : value ? 'on' : 'off'
}

function valuesFrom(choices: Record<SubscriptionTier, PlanChoice>): PlanValues {
  const result: PlanValues = {}
  for (const { tier } of TIERS) {
    if (choices[tier] !== 'default') result[tier] = choices[tier] === 'on'
  }
  return result
}

function FlagModal({ flag, onClose }: { flag: FeatureFlag | null; onClose: () => void }): JSX.Element {
  const editing = flag !== null
  const [key, setKey] = useState(flag?.key ?? '')
  const [description, setDescription] = useState(flag?.description ?? '')
  const [defaultOn, setDefaultOn] = useState(flag?.default_enabled ?? false)
  const [choices, setChoices] = useState<Record<SubscriptionTier, PlanChoice>>({
    starter: choiceOf(flag?.plan_values ?? {}, 'starter'),
    business: choiceOf(flag?.plan_values ?? {}, 'business'),
    enterprise: choiceOf(flag?.plan_values ?? {}, 'enterprise'),
  })
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const keyValid = KEY_PATTERN.test(key)
  const ready = (editing || keyValid) && description.trim() !== ''

  async function save(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      const body = { description: description.trim(), default_enabled: defaultOn, plan_values: valuesFrom(choices) }
      if (editing) {
        await platformControlsApi.updateFlag(flag.key, body)
        toast.success(`${flag.key} saved`)
      } else {
        await platformControlsApi.createFlag({ key, ...body })
        toast.success(`${key} created`)
      }
      onClose()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The flag was not saved.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={editing ? `Edit ${flag.key}` : 'New feature flag'}
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" loading={saving} disabled={!ready} onClick={() => void save()}>
            {editing ? 'Save flag' : 'Create flag'}
          </Button>
        </>
      }
    >
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Not saved">
            {error}
          </Banner>
        </div>
      )}
      {!editing && (
        <Field
          label="Key"
          value={key}
          onChange={(e) => setKey(e.target.value.trim())}
          helper="What the code checks: lower case, digits and underscores, 3 to 60 characters"
          error={key && !keyValid ? 'Lower case letters, digits and underscores, starting with a letter' : undefined}
        />
      )}
      <Field label="What it turns on" maxLength={300} value={description} onChange={(e) => setDescription(e.target.value)} />
      <Select
        label="Default for every tenant"
        value={defaultOn ? 'on' : 'off'}
        onChange={(e) => setDefaultOn(e.target.value === 'on')}
        options={[
          { value: 'off', label: 'Off' },
          { value: 'on', label: 'On' },
        ]}
      />
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 'var(--space-3)' }}>
        {TIERS.map(({ tier, label }) => (
          <Select
            key={tier}
            label={label}
            value={choices[tier]}
            onChange={(e) => setChoices((c) => ({ ...c, [tier]: e.target.value as PlanChoice }))}
            options={[
              { value: 'default', label: 'Use the default' },
              { value: 'on', label: 'On' },
              { value: 'off', label: 'Off' },
            ]}
          />
        ))}
      </div>
    </Modal>
  )
}

function planText(flag: FeatureFlag): string {
  const set = TIERS.filter(({ tier }) => flag.plan_values[tier] !== undefined)
  if (!set.length) return 'All plans use the default'
  return set.map(({ tier, label }) => `${label} ${flag.plan_values[tier] ? 'on' : 'off'}`).join(' · ')
}

export function PlatformFeatureFlags(): JSX.Element {
  const query = useFeatureFlags()
  const canEdit = useCanPlatform('plans')
  const [editing, setEditing] = useState<FeatureFlag | null | undefined>(undefined)
  const [deleting, setDeleting] = useState<FeatureFlag | null>(null)
  const [busy, setBusy] = useState(false)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  if (query.isLoading) return <PageSkeleton kind="list" label="Loading feature flags" />
  const error = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load the flags.') : null
  const flags = query.data ?? []

  async function remove(): Promise<void> {
    if (!deleting) return
    setBusy(true)
    setDeleteError(null)
    try {
      await platformControlsApi.deleteFlag(deleting.key)
      toast.success(`${deleting.key} deleted`)
      setDeleting(null)
    } catch (err) {
      setDeleteError(err instanceof ApiError ? err.message : 'The flag was not deleted.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <ListPage
      header={
        <PageHeader
          title="Feature flags"
          meta="Turn features on globally, per plan or per tenant. A tenant's own setting wins, then its plan's, then the default."
          primary={
            canEdit ? (
              <Button variant="primary" icon="plus" onClick={() => setEditing(null)}>
                New flag
              </Button>
            ) : undefined
          }
        />
      }
      notices={error ? <Banner variant="error">{error}</Banner> : undefined}
    >
      <Table
        columns={[
          { title: 'Flag' },
          { title: 'Default' },
          { title: 'Plans' },
          { title: 'Tenants set', align: 'right' },
          { title: 'Changed' },
          { title: 'Actions', align: 'right' },
        ]}
        rows={flags.map((f) => ({
          cells: [
            <span key="k">
              <code>{f.key}</code>
              <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>{f.description}</span>
            </span>,
            <Badge key="d" variant={f.default_enabled ? 'success' : 'neutral'} size="sm" dot={false}>
              {f.default_enabled ? 'On' : 'Off'}
            </Badge>,
            planText(f),
            `${f.tenants_on} on · ${f.tenants_off} off`,
            `${formatDate(f.updated_at)}${f.updated_by_name ? ` · ${f.updated_by_name}` : ''}`,
            canEdit ? (
              <span key="a" style={{ display: 'inline-flex', gap: 'var(--space-2)' }}>
                <Button size="sm" variant="secondary" icon="edit" onClick={() => setEditing(f)}>
                  Edit
                </Button>
                <Button size="sm" variant="danger" onClick={() => setDeleting(f)}>
                  Delete
                </Button>
              </span>
            ) : (
              ''
            ),
          ],
        }))}
        emptyState={<EmptyState compact title="No feature flags yet" icon="star" />}
      />
      {editing !== undefined && <FlagModal flag={editing} onClose={() => setEditing(undefined)} />}
      <ConfirmDialog
        open={deleting !== null}
        title={`Delete ${deleting?.key ?? 'this flag'}?`}
        confirmLabel="Delete flag"
        undo={false}
        typeToConfirm={deleting?.key}
        busy={busy}
        error={deleteError}
        onConfirm={() => void remove()}
        onCancel={() => setDeleting(null)}
      >
        Code that still checks it will see it off for every tenant. The {deleting ? deleting.tenants_on + deleting.tenants_off : 0}{' '}
        tenant settings for it are deleted too.
      </ConfirmDialog>
    </ListPage>
  )
}
