/**
 * 2.3 — Create Tenant (Section 2 of the prototype, platform-screens.jsx:336).
 *
 * Full-page onboarding: company details + initial admin + plan radio cards,
 * then a success screen. Replaces the old modal, whose flat request body
 * didn't match the backend contract (nested initial_admin) and 422'd.
 *
 * Platform audit Phase 4b (C-04, D8): the tenant can start on a trial. The box is ticked, with the length filled in,
 * when Platform Settings has a default trial length; the trial ends on its date unless it is converted to paid.
 *
 * The admin's email is typed twice and checked for a mistyped provider (found live 2026-12-06: an admin created as
 * `…@gmaila.com` never got the set-password email and could not sign in, and the address cannot be edited afterwards).
 */
import { useMemo, useState, type JSX } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { platformApi, type OnboardingRequest, type PlanLimits, type SubscriptionTier, type Tenant } from '../../api/tenantManagement'
import { usePlatformGeneralSettings, usePlatformPlans } from '../../hooks/usePlatformSettings'
import { Banner, Button, Card, CheckboxField, Field, Icon, Mono, PhoneField, Pressable } from '../../design/components'
import { PageHeader } from '../../shell/PageHeader'
import { UnsavedChangesGuard } from '../../shell/UnsavedChangesGuard'
import { SectionHead } from '../../shell/SectionHead'
import { sameEmail, suggestEmail } from '../../lib/emailTypos'
import { formatCount } from '../../lib/format'
import { toast } from '../../design/toast'

/**
 * When provisioning is launched from a company onboarding lead, OnboardingRequests
 * navigates here with the lead in router state so the form arrives pre-filled and
 * the resulting tenant is linked back to (and closes) that lead.
 */
interface ProvisionFromLead {
  lead?: OnboardingRequest
}

const DEFAULT_PLANS: { tier: SubscriptionTier; name: string; limits: PlanLimits }[] = [
  { tier: 'starter', name: 'Starter', limits: { users: 5, containers_per_month: 5, storage_gb: 5, warehouses: 2, messages_per_month: 1500 } },
  { tier: 'business', name: 'Business', limits: { users: 20, containers_per_month: 15, storage_gb: 25, warehouses: 5, messages_per_month: 6000 } },
  { tier: 'enterprise', name: 'Enterprise', limits: { users: 100, containers_per_month: 40, storage_gb: 100, warehouses: 999999, messages_per_month: 18000 } },
]

function formatPlanFeatures(limits: PlanLimits): string[] {
  return [
    limits.users >= 999999 ? 'Unlimited staff users' : `${limits.users} staff users`,
    limits.containers_per_month >= 999999 ? 'Unlimited containers / month' : `${limits.containers_per_month} containers / month`,
    limits.storage_gb >= 999999 ? 'Unlimited storage' : `${limits.storage_gb} GB storage`,
    ...(limits.warehouses !== undefined
      ? [limits.warehouses >= 999999 ? 'Unlimited warehouses' : `${limits.warehouses} warehouses`]
      : []),
    ...(limits.messages_per_month !== undefined
      ? [limits.messages_per_month >= 999999 ? 'Unlimited WA/SMS messages' : `${formatCount(limits.messages_per_month)} WA/SMS messages / month`]
      : []),
  ]
}

/** "Did you mean …?" under an email field, with one click to take the suggestion. */
function EmailSuggestion({ email, onAccept }: { email: string; onAccept: (email: string) => void }): JSX.Element | undefined {
  const suggestion = suggestEmail(email)
  if (!suggestion) return undefined
  return (
    <span>
      Did you mean <strong>{suggestion}</strong>?{' '}
      <Pressable
        onClick={() => onAccept(suggestion)}
        style={{ color: 'var(--color-primary)', textDecoration: 'underline', cursor: 'pointer', font: 'inherit' }}
      >
        Use it
      </Pressable>
    </span>
  )
}

function PlanRadio({ name, features, selected, onSelect }: { name: string; features: string[]; selected: boolean; onSelect: () => void }): JSX.Element {
  return (
    <Pressable
      onClick={onSelect}
      style={{
        textAlign: 'left', cursor: 'pointer', flex: 1, minWidth: 180,
        border: `${selected ? 2 : 1}px solid ${selected ? 'var(--color-primary)' : 'var(--color-line-soft)'}`,
        borderRadius: 'var(--radius-lg)', padding: 'var(--space-4)',
        background: selected ? 'var(--color-primary-tint)' : 'var(--color-surface)',
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)', marginBottom: 'var(--space-2)' }}>
        <span style={{
          width: 18, height: 18, borderRadius: '50%',
          border: `${selected ? 5 : 1.5}px solid ${selected ? 'var(--color-primary)' : 'var(--color-line)'}`,
          background: 'var(--color-surface)', flexShrink: 0,
        }} />
        <span style={{ fontFamily: 'var(--font-display)', fontWeight: 700, fontSize: 'var(--text-lg)' }}>{name}</span>
      </div>
      <ul style={{ margin: 0, paddingLeft: 'var(--space-5)', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)', lineHeight: 'var(--leading-body)' }}>
        {features.map((f) => <li key={f}>{f}</li>)}
      </ul>
    </Pressable>
  )
}

export function CreateTenantPage(): JSX.Element {
  const navigate = useNavigate()
  const lead = (useLocation().state as ProvisionFromLead | null)?.lead
  const plansQuery = usePlatformPlans()
  const planCards = useMemo(() => {
    const live = plansQuery.data?.plans
    return DEFAULT_PLANS.map((p) => ({
      tier: p.tier,
      name: p.name,
      features: formatPlanFeatures(live?.[p.tier] ?? p.limits),
    }))
  }, [plansQuery.data])
  const [companyName, setCompanyName] = useState(lead?.company_name ?? '')
  const [contactEmail, setContactEmail] = useState(lead?.contact_email ?? '')
  const [contactPhone, setContactPhone] = useState(lead?.contact_phone ?? '')
  const [adminName, setAdminName] = useState(lead?.contact_name ?? '')
  const [adminEmail, setAdminEmail] = useState(lead?.contact_email ?? '')
  const [adminEmailConfirm, setAdminEmailConfirm] = useState('')
  const adminEmailsMatch = sameEmail(adminEmail, adminEmailConfirm)
  const [tier, setTier] = useState<SubscriptionTier>('starter')
  // Trial (Phase 4b): until the admin chooses, follow the platform's default trial length (0 or unset: no trial).
  const defaultTrialDays = usePlatformGeneralSettings().data?.default_trial_days ?? 0
  const [trialChoice, setTrialChoice] = useState<boolean | null>(null)
  const [trialDaysInput, setTrialDaysInput] = useState<string | null>(null)
  const trial = trialChoice ?? defaultTrialDays > 0
  const trialDaysText = trialDaysInput ?? String(defaultTrialDays > 0 ? defaultTrialDays : 14)
  const trialDays = Number(trialDaysText)
  const trialValid = !trial || (Number.isInteger(trialDays) && trialDays >= 1 && trialDays <= 365)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [created, setCreated] = useState<Tenant | null>(null)

  const canSubmit =
    companyName.trim().length > 0 &&
    contactEmail.trim().length > 3 &&
    adminName.trim().length > 0 &&
    adminEmail.trim().length > 3 &&
    adminEmailsMatch &&
    trialValid &&
    !submitting

  // Typed but not yet created (FD-54): anything that differs from the form as it opened (blank, or the lead's details).
  const unsaved =
    !created &&
    !submitting &&
    (companyName !== (lead?.company_name ?? '') ||
      contactEmail !== (lead?.contact_email ?? '') ||
      contactPhone !== (lead?.contact_phone ?? '') ||
      adminName !== (lead?.contact_name ?? '') ||
      adminEmail !== (lead?.contact_email ?? '') ||
      adminEmailConfirm !== '' ||
      tier !== 'starter')

  async function handleSubmit(): Promise<void> {
    setSubmitting(true)
    setError(null)
    try {
      const result = await platformApi.createTenant({
        company_name: companyName,
        primary_contact_email: contactEmail,
        ...(contactPhone.trim() ? { primary_contact_phone: contactPhone } : {}),
        subscription_tier: tier,
        initial_admin: { email: adminEmail.trim(), full_name: adminName },
        ...(lead ? { onboarding_request_id: lead.id } : {}),
        ...(trial ? { trial_days: trialDays } : {}),
      })
      toast.success('Tenant created')
      setCreated(result.tenant)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not create the tenant.')
    } finally {
      setSubmitting(false)
    }
  }

  if (created) {
    return (
      <div style={{ maxWidth: 560, margin: '0 auto', textAlign: 'center', paddingTop: 'var(--space-12)' }}>
        <div style={{ width: 84, height: 84, borderRadius: '50%', background: 'var(--color-success-soft)', display: 'flex', alignItems: 'center', justifyContent: 'center', margin: '0 auto var(--space-6)' }}>
          <Icon name="check" size={42} color="var(--color-success)" stroke={2.5} />
        </div>
        <h2 style={{ fontFamily: 'var(--font-display)', fontWeight: 700, fontSize: 'var(--text-2xl)', margin: '0 0 var(--space-2)' }}>
          {created.company_name} is live.
        </h2>
        <p style={{ fontSize: 'var(--text-md)', color: 'var(--color-ink-3)', margin: '0 0 var(--space-6)' }}>
          Tenant <Mono>{created.slug}</Mono> created on the <strong style={{ textTransform: 'capitalize' }}>{created.subscription_tier}</strong> plan
          {trial ? `, as a ${trialDays}-day trial` : ''}.
        </p>
        <Banner variant="info" title="Admin invite sent">
          <strong>{adminEmail.trim()}</strong> has been emailed a link to set their password (valid for 48 hours). If it
          doesn&apos;t arrive, they can use &ldquo;Forgot password?&rdquo; on the sign-in page with that address, then
          invite the rest of the team.
        </Banner>
        <div style={{ display: 'flex', gap: 'var(--space-3)', justifyContent: 'center', marginTop: 'var(--space-6)' }}>
          <Button variant="secondary" onClick={() => navigate(`/platform/tenants/${created.id}`)}>
            Open tenant
          </Button>
          <Button variant="primary" onClick={() => navigate('/platform/tenants')}>
            Back to tenants
          </Button>
        </div>
      </div>
    )
  }

  return (
    <div style={{ maxWidth: 760, margin: '0 auto' }}>
      <UnsavedChangesGuard when={unsaved} />
      <PageHeader
        title="Onboard a new tenant"
        meta="Creates the tenant account, emails the first admin a link to set their password, and applies default configuration."
      />

      {lead && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="info" title="Provisioning from an onboarding request">
            Pre-filled from <strong>{lead.company_name}</strong>&apos;s request. Creating this tenant marks the
            request as <strong>provisioned</strong>. Review the details and the admin&apos;s name before creating.
          </Banner>
        </div>
      )}

      {error && <div style={{ marginBottom: 'var(--space-4)' }}><Banner variant="error" title="Could not create tenant">{error}</Banner></div>}

      <Card padding="large" style={{ marginBottom: 'var(--space-4)' }}>
        <SectionHead title="Company" />
        <div style={{ height: 12 }} />
        <Field label="Company name" name="company_name" required placeholder="Acme Logistics Ltd" value={companyName} onChange={(e) => setCompanyName(e.target.value)} />
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 'var(--space-4)' }}>
          <Field
            label="Primary contact email"
            name="contact_email"
            icon="mail"
            required
            placeholder="ops@acme.com"
            value={contactEmail}
            onChange={(e) => setContactEmail(e.target.value)}
            helper={<EmailSuggestion email={contactEmail} onAccept={setContactEmail} />}
          />
          <PhoneField label="Contact phone" name="contact_phone" optional value={contactPhone} onChange={setContactPhone} />
        </div>
      </Card>

      <Card padding="large" style={{ marginBottom: 'var(--space-4)' }}>
        <SectionHead
          title="Initial admin"
          sub="Gets an email to set their password, and full tenant-admin access. The address can't be changed later, so check it."
        />
        <div style={{ height: 12 }} />
        <Field label="Full name" name="admin_name" required placeholder="Amara Okafor" value={adminName} onChange={(e) => setAdminName(e.target.value)} />
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 'var(--space-4)' }}>
          <Field
            label="Email"
            name="admin_email"
            type="email"
            icon="mail"
            required
            placeholder="amara@acme.com"
            value={adminEmail}
            onChange={(e) => setAdminEmail(e.target.value)}
            helper={<EmailSuggestion email={adminEmail} onAccept={setAdminEmail} />}
          />
          <Field
            label="Confirm email"
            name="admin_email_confirm"
            type="email"
            icon="mail"
            required
            autoComplete="off"
            placeholder="Type the admin's email again"
            value={adminEmailConfirm}
            onChange={(e) => setAdminEmailConfirm(e.target.value)}
            error={adminEmailConfirm.trim() && !adminEmailsMatch ? "Doesn't match the email above" : undefined}
          />
        </div>
      </Card>

      <Card padding="large">
        <SectionHead title="Plan" sub="Limits can be overridden later from Platform Settings → Plans, or per-tenant" />
        <div style={{ height: 12 }} />
        <div style={{ display: 'flex', gap: 'var(--space-3)', flexWrap: 'wrap' }}>
          {planCards.map((p) => (
            <PlanRadio key={p.tier} name={p.name} features={p.features} selected={tier === p.tier} onSelect={() => setTier(p.tier)} />
          ))}
        </div>
        <div style={{ height: 16 }} />
        <CheckboxField
          label="Start with a free trial"
          hint="The tenant is told 7 days and 1 day before it ends. Unless you convert it to paid from its Subscription tab, it is suspended when the trial ends; its data is kept."
          checked={trial}
          onChange={setTrialChoice}
        />
        {trial && (
          <div style={{ maxWidth: 220, marginTop: 'var(--space-3)' }}>
            <Field
              label="Trial length (days)"
              name="trial_days"
              type="number"
              min={1}
              max={365}
              value={trialDaysText}
              onChange={(e) => setTrialDaysInput(e.target.value)}
              error={trialValid ? undefined : 'Between 1 and 365 days'}
            />
          </div>
        )}
      </Card>

      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 'var(--space-3)', marginTop: 'var(--space-5)' }}>
        <Button variant="ghost" onClick={() => navigate('/platform/tenants')} disabled={submitting}>Cancel</Button>
        <Button variant="primary" icon="plus" loading={submitting} disabled={!canSubmit} onClick={() => void handleSubmit()}>
          Create tenant
        </Button>
      </div>
    </div>
  )
}
