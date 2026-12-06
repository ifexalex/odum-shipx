/**
 * 2.5 — Platform Settings (Section 2 of the prototype, platform-screens.jsx:1090).
 *
 * Three sub-pages on one component, selected by route:
 *  /platform/settings               → General (email-from, max tenants, default tier, maintenance)
 *  /platform/settings/notifications → Providers (stored provider keys + a real test send)
 *  /platform/settings/plans         → Plans & Limits (per-tier limit editor; each save is a new plan version, Phase 4a)
 *
 * Sending reads its keys from the deployment's environment (Africa's Talking, Meta, SES or Azure Communication
 * Services); the keys stored on the Providers page are not used to send yet, and the page says so. "Send test"
 * (platform audit Phase 3a, C-20) sends a real message through the provider that delivers the channel, to a number or
 * address the admin types, and shows what the provider answered.
 */
import { useQueryClient } from '@tanstack/react-query'
import { useState, type JSX } from 'react'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { platformSettingsKeys } from '../../api/keys'
import { describeOutcome, isProtectedOutcome } from '../../api/platformSecurity'
import {
  platformSettingsApi,
  type GatewayKind,
  type GatewayTestResult,
  type PlanLimits,
  type PlanPricing,
  type PlatformPlansResponse,
  type PlatformSettingsMap,
  type SubscriptionTier,
} from '../../api/tenantManagement'
import { useOpsProviders } from '../../hooks/usePlatformOps'
import { usePlatformGateways, usePlatformGeneralSettings, usePlatformPlans } from '../../hooks/usePlatformSettings'
import { useSeedOnce } from '../../hooks/useSeedOnce'
import { Banner, Button, Card, Check, ConfirmDialog, Field, Modal, ToggleSwitch, PageSkeleton } from '../../design/components'
import { PageHeader } from '../../shell/PageHeader'
import { SectionHead } from '../../shell/SectionHead'
import { Tabs } from '../../shell/Tabs'
import { toast } from '../../design/toast'
import { formatNgn, formatUsd } from '../../lib/format'

// ---------------------------------------------------------------------------
// General
// ---------------------------------------------------------------------------

type CostChannel = 'sms' | 'whatsapp' | 'email'
const COST_CHANNELS: { key: CostChannel; label: string }[] = [
  { key: 'sms', label: 'Per SMS' },
  { key: 'whatsapp', label: 'Per WhatsApp message' },
  { key: 'email', label: 'Per email' },
]

function GeneralSettings(): JSX.Element {
  const qc = useQueryClient()
  const query = usePlatformGeneralSettings()
  const settings = query.isFetchedAfterMount ? (query.data ?? null) : null
  const [platformName, setPlatformName] = useState('')
  const [supportEmail, setSupportEmail] = useState('')
  const [emailFrom, setEmailFrom] = useState('')
  const [maxTenants, setMaxTenants] = useState('')
  const [trialDays, setTrialDays] = useState('')
  const [maintenance, setMaintenance] = useState(false)
  const [unitCosts, setUnitCosts] = useState<Record<CostChannel, string>>({ sms: '', whatsapp: '', email: '' })
  const [confirmMaintenance, setConfirmMaintenance] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)

  useSeedOnce(query, (s) => {
    setPlatformName(String(s.platform_name ?? ''))
    setSupportEmail(String(s.support_email ?? ''))
    setEmailFrom(String(s.platform_email_from ?? ''))
    setMaxTenants(String(s.max_tenants ?? ''))
    setTrialDays(s.default_trial_days == null ? '' : String(s.default_trial_days))
    setMaintenance(Boolean(s.maintenance_mode))
    const costs = s.notification_unit_costs ?? {}
    setUnitCosts({
      sms: costs.sms == null ? '' : String(costs.sms),
      whatsapp: costs.whatsapp == null ? '' : String(costs.whatsapp),
      email: costs.email == null ? '' : String(costs.email),
    })
  })

  const loadError = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load settings.') : null
  const error = saveError ?? loadError

  async function commitSave(): Promise<void> {
    setSaving(true)
    setSaveError(null)
    try {
      // The server refuses an empty text setting, so a blank field is left as it is rather than sent.
      const text: Partial<PlatformSettingsMap> = {}
      if (platformName.trim()) text.platform_name = platformName.trim()
      if (supportEmail.trim()) text.support_email = supportEmail.trim()
      if (emailFrom.trim()) text.platform_email_from = emailFrom.trim()
      // Turning maintenance on needs a second admin (decision D4) and is sent on its own, after the other fields.
      const enabling = maintenance && !settings?.maintenance_mode
      const updated = await platformSettingsApi.update({
        ...text,
        max_tenants: Number(maxTenants) || 0,
        ...(trialDays.trim() !== '' ? { default_trial_days: Number(trialDays) } : {}),
        // A blank cost means "no estimate" (null), not zero.
        notification_unit_costs: Object.fromEntries(
          COST_CHANNELS.map((c) => [c.key, unitCosts[c.key].trim() === '' ? null : Number(unitCosts[c.key])]),
        ),
        ...(enabling ? {} : { maintenance_mode: maintenance }),
      })
      qc.setQueryData(platformSettingsKeys.general(), updated)
      setConfirmMaintenance(false)
      if (enabling) {
        const outcome = await platformSettingsApi.enableMaintenance('maintenance')
        if (outcome.outcome === 'executed') toast.success('Maintenance mode is on', describeOutcome(outcome))
        else {
          setMaintenance(false)
          toast.success('Settings saved; maintenance sent for approval', describeOutcome(outcome))
        }
      } else {
        toast.success('Platform settings saved')
      }
    } catch (err) {
      setSaveError(err instanceof ApiError ? err.message : 'Could not save settings.')
    } finally {
      setSaving(false)
    }
  }

  function handleSaveClick(): void {
    const enablingMaintenance = maintenance && !settings?.maintenance_mode
    if (enablingMaintenance) {
      setConfirmMaintenance(true)
      return
    }
    void commitSave()
  }

  if (!settings && !error) return <PageSkeleton kind="detail" label="Loading settings" />

  return (
    <Card padding="large">
      {error && <div style={{ marginBottom: 'var(--space-4)' }}><Banner variant="error" title="Error">{error}</Banner></div>}

      <SectionHead title="General" sub="Platform-wide identity and safety switches" />
      <div style={{ height: 16 }} />
      <Field
        label="Platform name"
        name="platform_name"
        value={platformName}
        onChange={(e) => setPlatformName(e.target.value)}
        helper="The product name on platform emails and pages."
      />
      <Field
        label="Support email"
        name="support_email"
        icon="mail"
        value={supportEmail}
        onChange={(e) => setSupportEmail(e.target.value)}
        helper="Where tenants are told to write for help."
      />
      <Field
        label="Notification from-address"
        name="platform_email_from"
        icon="mail"
        value={emailFrom}
        onChange={(e) => setEmailFrom(e.target.value)}
        helper="Sender address on platform-originated emails."
      />
      <Field
        label="Max tenants"
        name="max_tenants"
        type="number"
        value={maxTenants}
        onChange={(e) => setMaxTenants(e.target.value)}
        helper="Hard cap on tenant onboarding."
      />
      <Field
        label="Default trial days"
        name="default_trial_days"
        type="number"
        value={trialDays}
        onChange={(e) => setTrialDays(e.target.value)}
        helper="0 to 365. Stored for the trial status planned in Phase 4; nothing reads it yet."
      />

      <div style={{ padding: 'var(--space-4) 0', borderTop: '1px solid var(--color-line-soft)' }}>
        <div style={{ fontWeight: 700, fontSize: 'var(--text-md)' }}>Cost per message</div>
        <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)', marginBottom: 'var(--space-3)' }}>
          US dollars, from your provider contracts. Operations → Delivery multiplies sent messages by these to estimate spend.
          Leave one blank for no estimate.
        </div>
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 'var(--space-3)' }}>
          {COST_CHANNELS.map((c) => (
            <Field
              key={c.key}
              label={c.label}
              name={`unit_cost_${c.key}`}
              type="number"
              prefix="$"
              value={unitCosts[c.key]}
              onChange={(e) => setUnitCosts((prev) => ({ ...prev, [c.key]: e.target.value }))}
            />
          ))}
        </div>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', padding: 'var(--space-4) 0', borderTop: '1px solid var(--color-line-soft)' }}>
        <div>
          <div style={{ fontWeight: 700, fontSize: 'var(--text-md)', color: maintenance ? 'var(--color-error)' : 'var(--color-ink)' }}>Maintenance mode</div>
          <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
            Takes ShipX offline for every tenant: each signed-in tenant user and customer gets a maintenance screen until you turn it off. Platform admins keep working.
          </div>
        </div>
        <ToggleSwitch label="Maintenance mode" checked={maintenance} onChange={setMaintenance} />
      </div>

      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 'var(--space-3)', paddingTop: 'var(--space-4)', borderTop: '1px solid var(--color-line-soft)' }}>
        <Button variant="primary" icon="check" loading={saving} onClick={handleSaveClick}>
          Save settings
        </Button>
      </div>

      <ConfirmDialog
        open={confirmMaintenance}
        title="Enable maintenance mode?"
        confirmLabel="Enable maintenance mode"
        undo="You can turn maintenance mode off again from this page at any time."
        typeToConfirm="maintenance"
        busy={saving}
        error={saveError}
        onConfirm={() => void commitSave()}
        onCancel={() => setConfirmMaintenance(false)}
      >
        Every tenant goes offline at once. All tenant staff and customers, including those signed in now, get a maintenance screen instead of the app until you turn this off. Platform admins keep working. Another platform admin must approve it first; if there is no one else, it starts now and the owners are emailed.
      </ConfirmDialog>
    </Card>
  )
}

// ---------------------------------------------------------------------------
// Providers
// ---------------------------------------------------------------------------

interface ProviderSpec {
  kind: GatewayKind
  title: string
  provider: string
  fields: { key: string; label: string; secret?: boolean; placeholder: string }[]
}

const PROVIDERS: ProviderSpec[] = [
  {
    kind: 'sms',
    title: 'SMS',
    provider: 'Termii',
    fields: [
      { key: 'api_key', label: 'API key', secret: true, placeholder: 'TL•••••••••••' },
      { key: 'sender_id', label: 'Sender ID', placeholder: 'ShipX' },
    ],
  },
  {
    kind: 'whatsapp',
    title: 'WhatsApp',
    provider: 'Meta Cloud API',
    fields: [
      { key: 'access_token', label: 'Access token', secret: true, placeholder: 'EAAG•••••••••' },
      { key: 'phone_number_id', label: 'Phone number ID', placeholder: '10945••••••' },
    ],
  },
  {
    kind: 'email',
    title: 'Email',
    provider: 'Postmark',
    fields: [
      { key: 'server_token', label: 'Server token', secret: true, placeholder: 'pm-•••••••••' },
      { key: 'from_email', label: 'From address', placeholder: 'notifications@shipx.co' },
    ],
  },
]

function ProviderCard({ spec, initial }: { spec: ProviderSpec; initial: Record<string, unknown> }): JSX.Element {
  const initialMap = Object.fromEntries(spec.fields.map((f) => [f.key, String(initial[f.key] ?? '')]))
  const [values, setValues] = useState<Record<string, string>>(initialMap)
  const [saving, setSaving] = useState(false)
  const [testOpen, setTestOpen] = useState(false)
  const [result, setResult] = useState<{ kind: 'success' | 'error'; msg: string } | null>(null)

  async function handleSave(): Promise<void> {
    setSaving(true)
    setResult(null)
    try {
      const saved = await platformSettingsApi.updateGateway(spec.kind, values)
      if (isProtectedOutcome(saved) && saved.outcome !== 'executed') {
        // A new secret key needs a second admin (decision D4): nothing changed yet.
        toast.success('Sent for approval', describeOutcome(saved))
        setResult({ kind: 'success', msg: describeOutcome(saved) })
      } else {
        toast.success('Gateway settings saved')
        setResult({ kind: 'success', msg: 'Configuration saved.' })
      }
    } catch (err) {
      setResult({ kind: 'error', msg: err instanceof ApiError ? err.message : 'Save failed.' })
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card padding="large">
      <SectionHead title={spec.title} sub={`Provider: ${spec.provider}`} />
      <div style={{ height: 12 }} />
      {result && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant={result.kind} title={result.kind === 'success' ? 'OK' : 'Problem'}>{result.msg}</Banner>
        </div>
      )}
      {spec.fields.map((f) => (
        <Field
          key={f.key}
          label={f.label}
          name={`${spec.kind}_${f.key}`}
          type={f.secret ? 'password' : 'text'}
          placeholder={f.placeholder}
          value={values[f.key] ?? ''}
          onChange={(e) => setValues((prev) => ({ ...prev, [f.key]: e.target.value }))}
          helper={f.secret ? 'Stored value shows as **** — leave as-is to keep it.' : undefined}
        />
      ))}
      <div style={{ display: 'flex', justifyContent: 'flex-end', alignItems: 'center', gap: 'var(--space-2)', flexWrap: 'wrap' }}>
        <Button variant="secondary" size="sm" icon="mail" disabled={saving} onClick={() => setTestOpen(true)}>
          Send test
        </Button>
        <Button variant="primary" size="sm" icon="check" loading={saving} onClick={() => void handleSave()}>
          Save
        </Button>
      </div>
      {testOpen && <GatewayTestModal kind={spec.kind} title={spec.title} onClose={() => setTestOpen(false)} />}
    </Card>
  )
}

const DESTINATION: Record<GatewayKind, { label: string; helper: string }> = {
  sms: { label: 'Phone number', helper: 'A number you can check, e.g. 0816 976 0253. Never a customer’s.' },
  whatsapp: { label: 'WhatsApp number', helper: 'Receives Meta’s hello_world template. Never a customer’s.' },
  email: { label: 'Email address', helper: 'An inbox you can check. Never a customer’s.' },
}

function GatewayTestModal({ kind, title, onClose }: { kind: GatewayKind; title: string; onClose: () => void }): JSX.Element {
  const [destination, setDestination] = useState('')
  const [sending, setSending] = useState(false)
  const [result, setResult] = useState<GatewayTestResult | null>(null)
  const [error, setError] = useState<string | null>(null)

  async function send(): Promise<void> {
    setSending(true)
    setError(null)
    setResult(null)
    try {
      setResult(await platformSettingsApi.testGateway(kind, destination.trim()))
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The test could not be sent.')
    } finally {
      setSending(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={`Test ${title}`}
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Close
          </Button>
          <Button variant="primary" icon="mail" loading={sending} disabled={!destination.trim()} onClick={() => void send()}>
            Send test
          </Button>
        </>
      }
    >
      <p style={{ marginTop: 0, fontSize: 'var(--text-sm)' }}>
        Sends one real message through the provider this deployment uses for this channel, with its own keys. Each test is
        in the audit log; you can send 10 an hour.
      </p>
      {result && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant={result.success ? 'success' : 'error'} title={result.success ? 'Sent' : 'Not sent'}>
            {result.success
              ? `${result.provider} accepted the message for ${result.destination}${result.message_id ? ` (id ${result.message_id})` : ''}.`
              : result.error}
          </Banner>
        </div>
      )}
      {error && (
        <div style={{ marginBottom: 'var(--space-3)' }}>
          <Banner variant="error" title="Problem">
            {error}
          </Banner>
        </div>
      )}
      <Field
        label={DESTINATION[kind].label}
        name={`${kind}_test_destination`}
        type={kind === 'email' ? 'email' : 'tel'}
        value={destination}
        onChange={(e) => setDestination(e.target.value)}
        helper={DESTINATION[kind].helper}
      />
    </Modal>
  )
}

function SendingProviders(): JSX.Element | null {
  const providers = useOpsProviders()
  if (!providers.data) return null
  return (
    <Banner variant="info" title="What actually sends">
      Messages go out through{' '}
      {providers.data
        .map((p) => `${p.provider} for ${p.channel === 'sms' ? 'SMS' : p.channel === 'whatsapp' ? 'WhatsApp' : 'email'}${p.configured ? '' : ' (not configured)'}`)
        .join(', ')}
      , with keys set in the deployment&apos;s environment. The keys below are stored for a later release and are not
      used to send yet. &ldquo;Send test&rdquo; uses the providers that send.
    </Banner>
  )
}

function ProviderSettings(): JSX.Element {
  const query = usePlatformGateways()
  // Each card copies its provider's config into its own form when it mounts, so wait for the fresh read.
  const configs = query.isFetchedAfterMount ? (query.data ?? null) : null
  const error = query.error
    ? query.error instanceof ApiError
      ? query.error.message
      : 'Could not load provider settings.'
    : null

  if (error) return <Banner variant="error" title="Error">{error}</Banner>
  if (!configs) return <PageSkeleton kind="detail" label="Loading providers" />

  return (
    <div style={{ display: 'grid', gap: 'var(--space-4)' }}>
      <SendingProviders />
      {PROVIDERS.map((spec) => (
        <ProviderCard key={spec.kind} spec={spec} initial={(configs[spec.kind] ?? {}) as Record<string, unknown>} />
      ))}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Plans & Limits
// ---------------------------------------------------------------------------

const TIERS: SubscriptionTier[] = ['starter', 'business', 'enterprise']
const UNLIMITED_SENTINEL = 999999

function LimitField({
  label,
  name,
  value,
  unlimited,
  onChangeValue,
  onToggleUnlimited,
}: {
  label: string
  name: string
  value: string
  unlimited: boolean
  onChangeValue: (v: string) => void
  onToggleUnlimited: (next: boolean) => void
}): JSX.Element {
  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-2)' }}>
      <Field
        label={label}
        name={name}
        type="number"
        value={unlimited ? '' : value}
        placeholder={unlimited ? 'Unlimited' : undefined}
        disabled={unlimited}
        onChange={(e) => onChangeValue(e.target.value)}
      />
      <Check
        label="Unlimited"
        checked={unlimited}
        onChange={onToggleUnlimited}
      />
    </div>
  )
}

function PlanEditor({
  tier,
  limits,
  pricing,
  onSaved,
}: {
  tier: SubscriptionTier
  limits: PlanLimits
  pricing?: PlanPricing
  onSaved: (res: PlatformPlansResponse) => void
}): JSX.Element {
  const [users, setUsers] = useState(limits.users >= UNLIMITED_SENTINEL ? '100' : String(limits.users))
  const [usersUnlimited, setUsersUnlimited] = useState(limits.users >= UNLIMITED_SENTINEL)
  const [containers, setContainers] = useState(limits.containers_per_month >= UNLIMITED_SENTINEL ? '100' : String(limits.containers_per_month))
  const [containersUnlimited, setContainersUnlimited] = useState(limits.containers_per_month >= UNLIMITED_SENTINEL)
  const [storage, setStorage] = useState(limits.storage_gb >= UNLIMITED_SENTINEL ? '100' : String(limits.storage_gb))
  const [storageUnlimited, setStorageUnlimited] = useState(limits.storage_gb >= UNLIMITED_SENTINEL)
  const whVal = limits.warehouses ?? 2
  const [warehouses, setWarehouses] = useState(whVal >= UNLIMITED_SENTINEL ? '10' : String(whVal))
  const [warehousesUnlimited, setWarehousesUnlimited] = useState(whVal >= UNLIMITED_SENTINEL)
  const msgVal = limits.messages_per_month ?? 1500
  const [messages, setMessages] = useState(msgVal >= UNLIMITED_SENTINEL ? '50000' : String(msgVal))
  const [messagesUnlimited, setMessagesUnlimited] = useState(msgVal >= UNLIMITED_SENTINEL)
  const [description, setDescription] = useState(pricing?.description ?? '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  async function handleSave(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      const payload: Partial<PlanLimits> & { description?: string } = {
        users: usersUnlimited ? UNLIMITED_SENTINEL : Number(users),
        containers_per_month: containersUnlimited ? UNLIMITED_SENTINEL : Number(containers),
        storage_gb: storageUnlimited ? UNLIMITED_SENTINEL : Number(storage),
        ...(limits.warehouses !== undefined
          ? { warehouses: warehousesUnlimited ? UNLIMITED_SENTINEL : Number(warehouses) }
          : {}),
        ...(limits.messages_per_month !== undefined
          ? { messages_per_month: messagesUnlimited ? UNLIMITED_SENTINEL : Number(messages) }
          : {}),
        ...(description.trim() !== '' && description.trim() !== pricing?.description ? { description: description.trim() } : {}),
      }
      const result = await platformSettingsApi.updatePlan(tier, payload)
      toast.success(pricing ? 'Plan updated' : 'Plan limits saved')
      onSaved(result)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not update plan.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card padding="default">
      <SectionHead title={tier[0]!.toUpperCase() + tier.slice(1)} sub="Limits apply to every tenant on this tier unless overridden" />
      {error && <div style={{ margin: 'var(--space-2) 0' }}><Banner variant="error" title="Save failed">{error}</Banner></div>}
      {pricing && (
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 'var(--space-4)', marginTop: 'var(--space-3)' }}>
          <div data-testid={`${tier}-price`}>
            <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>Price{pricing.version ? ` (version ${pricing.version})` : ''}</div>
            <div style={{ fontWeight: 600 }}>
              {pricing.monthly_price_ngn != null ? `${formatNgn(pricing.monthly_price_ngn)} · ` : ''}
              {pricing.monthly_price_usd != null ? formatUsd(pricing.monthly_price_usd) : ''} a month
            </div>
            <Link to="/platform/plans" style={{ fontSize: 'var(--text-xs)' }}>
              Change the price (needs a second admin)
            </Link>
          </div>
          <Field
            label="Plan description"
            name={`${tier}_description`}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
        </div>
      )}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(160px, 1fr))', gap: 'var(--space-4)', marginTop: 'var(--space-3)' }}>
        <LimitField
          label="Users"
          name={`${tier}_users`}
          value={users}
          unlimited={usersUnlimited}
          onChangeValue={setUsers}
          onToggleUnlimited={setUsersUnlimited}
        />
        <LimitField
          label="Containers / month"
          name={`${tier}_containers`}
          value={containers}
          unlimited={containersUnlimited}
          onChangeValue={setContainers}
          onToggleUnlimited={setContainersUnlimited}
        />
        <LimitField
          label="Storage (GB)"
          name={`${tier}_storage`}
          value={storage}
          unlimited={storageUnlimited}
          onChangeValue={setStorage}
          onToggleUnlimited={setStorageUnlimited}
        />
        {limits.warehouses !== undefined && (
          <LimitField
            label="Warehouses"
            name={`${tier}_warehouses`}
            value={warehouses}
            unlimited={warehousesUnlimited}
            onChangeValue={setWarehouses}
            onToggleUnlimited={setWarehousesUnlimited}
          />
        )}
        {limits.messages_per_month !== undefined && (
          <LimitField
            label="Messages / month"
            name={`${tier}_messages`}
            value={messages}
            unlimited={messagesUnlimited}
            onChangeValue={setMessages}
            onToggleUnlimited={setMessagesUnlimited}
          />
        )}
      </div>
      <div style={{ display: 'flex', justifyContent: 'flex-end', marginTop: 'var(--space-3)' }}>
        <Button variant="primary" size="sm" icon="check" loading={saving} onClick={() => void handleSave()}>
          {pricing ? `Save ${tier} plan` : `Save ${tier} limits`}
        </Button>
      </div>
    </Card>
  )
}

function PlanSettings(): JSX.Element {
  const qc = useQueryClient()
  const query = usePlatformPlans()
  const plans = query.isFetchedAfterMount ? (query.data?.plans ?? null) : null
  const pricing = query.isFetchedAfterMount ? query.data?.pricing : undefined
  const error = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load plans.') : null
  // A save returns every tier's limits & pricing: show them at once (the write also invalidates the query).
  const setPlans = (updated: PlatformPlansResponse): void => {
    qc.setQueryData(platformSettingsKeys.plans(), updated)
  }

  if (error) return <Banner variant="error" title="Error">{error}</Banner>
  if (!plans) return <PageSkeleton kind="detail" label="Loading plans" />

  return (
    <div style={{ display: 'grid', gap: 'var(--space-4)' }}>
      <Banner variant="info" title="How limits resolve">
        Saving a tier here makes a new version of its plan with these limits; tenants on the current version move with it.
        Each tenant then gets its version&apos;s limits, then any quota override on its Usage tab. Prices (USD, with the
        naira price beside it), features and earlier versions are on the <Link to="/platform/plans">Plans</Link> page: a
        price change there needs a second admin. Check <strong>Unlimited</strong> on any
        dimension to lift its cap.
      </Banner>
      {TIERS.map((tier) => (
        <PlanEditor key={tier} tier={tier} limits={plans[tier]!} pricing={pricing?.[tier]} onSaved={setPlans} />
      ))}
    </div>
  )
}

// ---------------------------------------------------------------------------
// Page shell with sub-nav
// ---------------------------------------------------------------------------

const SUB_PAGES = [
  { key: '/platform/settings', label: 'General' },
  { key: '/platform/settings/notifications', label: 'Notification providers' },
  { key: '/platform/settings/plans', label: 'Plans & limits' },
]

export function PlatformSettings(): JSX.Element {
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const active = SUB_PAGES.find((p) => p.key === pathname)?.key ?? '/platform/settings'

  return (
    <div>
      <PageHeader
        title="Platform settings"
        meta="Global configuration for the ShipX platform — identity, providers, and plan limits."
      />
      <Tabs items={SUB_PAGES} active={active} onChange={(key) => navigate(key)} />
      {active === '/platform/settings' && <GeneralSettings />}
      {active === '/platform/settings/notifications' && <ProviderSettings />}
      {active === '/platform/settings/plans' && <PlanSettings />}
    </div>
  )
}
