/**
 * Tenant Admin — Business Policies (/admin/config/policies, Phase 1, TC-01, D4).
 *
 * Lets the tenant admin configure the business rules previously frozen at tenant creation:
 *   - Storage fees (enabled, grace period days, daily fee per carton)
 *   - Refund & claim staff approval limit (USD)
 *   - Default customer credit limit & payment terms (NGN / days)
 *   - CBM dispute auto-escalation (enabled, days)
 *   - Storage pickup reminders (the first reminder's day; the final one is always the last free day, CU-18)
 *   - Damage claim window, in days after the customer collects (journey audit CU-13, JD-5)
 *   - Release note validity, in days or following the grace period (journey audit NS-04)
 *
 * Every save takes an effective date (defaulting to tomorrow UTC) and records an
 * append-only history row so historical storage fees are never repriced.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type JSX } from 'react'
import { ApiError } from '../../api/client'
import { configKeys } from '../../api/keys'
import {
  configApi,
  type PolicyHistoryEntry,
  type PolicyKey,
  type TenantPoliciesResponse,
} from '../../api/tenantManagement'
import {
  Action,
  Badge,
  Banner,
  Card,
  CheckboxField,
  DateField,
  EmptyState,
  Field,
  PageSkeleton,
  Table,
} from '../../design/components'
import { toast } from '../../design/toast'
import { useQuota } from '../../hooks/useQuota'
import { formatDate, formatDateTime, formatNgn, plural } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { FeatureGate } from '../../shell/FeatureGate'
import { PageHeader } from '../../shell/PageHeader'
import { SectionHead } from '../../shell/SectionHead'
import styles from './admin.module.css'

const POLICY_LABELS: Record<PolicyKey, string> = {
  storage_fee: 'Storage fees',
  refund_threshold_usd: 'Refund & claim approval limit',
  credit_defaults: 'Default customer credit',
  dispute_escalation: 'Dispute auto-escalation',
  reminder_days: 'Storage pickup reminders',
  claims: 'Damage claim window',
  release_note: 'Release note validity',
  cbm_dispute: 'CBM disputes after payment',
}

function summarizePolicyValue(key: PolicyKey, val: Record<string, unknown> | null): string {
  if (!val) return '—'
  if (key === 'storage_fee') {
    if (!val.enabled) return 'Disabled'
    return `${formatNgn(Number(val.daily_fee_per_carton_ngn ?? 0))}/carton/day after ${val.grace_period_days ?? 14}d grace`
  }
  if (key === 'refund_threshold_usd') {
    return `$${val.staff_limit ?? 50} USD staff limit`
  }
  if (key === 'credit_defaults') {
    return `${formatNgn(Number(val.default_credit_limit_ngn ?? 0))} limit · ${val.default_credit_terms_days ?? 14}d terms`
  }
  if (key === 'dispute_escalation') {
    if (!val.enabled) return 'Disabled'
    return `Auto-escalate after ${val.auto_escalate_days ?? 5}d`
  }
  if (key === 'reminder_days') {
    return `Day ${val.storage_first_reminder ?? 7}, then the last free day`
  }
  if (key === 'claims') {
    return `${val.window_days ?? 7} days after collection`
  }
  if (key === 'release_note') {
    return val.validity_days == null ? 'Matches the free storage period' : `${String(val.validity_days)} days`
  }
  if (key === 'cbm_dispute') {
    return `${String(val.paid_window_days ?? 14)} days after the invoice`
  }
  return JSON.stringify(val)
}

interface PolicyCardShellProps {
  policyKey: PolicyKey
  title: string
  description: string
  scheduled?: PolicyHistoryEntry
  defaultEffectiveDate: string
  saving: boolean
  onSave: (effectiveDate: string) => void
  children: JSX.Element
}

function PolicyCardShell({
  policyKey,
  title,
  description,
  scheduled,
  defaultEffectiveDate,
  saving,
  onSave,
  children,
}: PolicyCardShellProps): JSX.Element {
  const [effectiveDate, setEffectiveDate] = useState(defaultEffectiveDate)

  return (
    <Card padding="default">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 'var(--space-3)' }}>
        <div>
          <SectionHead title={title} />
          <p style={{ margin: 'var(--space-1) 0 0', fontSize: 'var(--text-sm)', color: 'var(--color-ink-3)' }}>
            {description}
          </p>
        </div>
        {scheduled && (
          <Badge variant="info">
            Scheduled for {formatDate(scheduled.effective_date)}
          </Badge>
        )}
      </div>

      {scheduled && (
        <div style={{ marginTop: 'var(--space-3)' }}>
          <Banner variant="info" title={`Upcoming change (${formatDate(scheduled.effective_date)})`}>
            {summarizePolicyValue(policyKey, scheduled.new_value)} — set by {scheduled.changed_by_name ?? 'Admin'}.
          </Banner>
        </div>
      )}

      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)', marginTop: 'var(--space-4)' }}>
        {children}
      </div>

      <div
        style={{
          display: 'flex',
          alignItems: 'flex-end',
          justifyContent: 'space-between',
          gap: 'var(--space-3)',
          marginTop: 'var(--space-4)',
          paddingTop: 'var(--space-3)',
          borderTop: '1px solid var(--color-line-soft)',
          flexWrap: 'wrap',
        }}
      >
        <div style={{ minWidth: 210 }}>
          <DateField
            label="Takes effect on"
            name={`${policyKey}_effective_date`}
            value={effectiveDate}
            onChange={(e) => setEffectiveDate(e.target.value)}
            helper="Defaults to tomorrow so past charges are never repriced."
          />
        </div>
        <Action variant="primary" loading={saving} onClick={() => onSave(effectiveDate)}>
          Save {title.toLowerCase()}
        </Action>
      </div>
    </Card>
  )
}

export function PoliciesConfig(): JSX.Element {
  const qc = useQueryClient()
  const { hasFeature } = useQuota()
  const canUsePolicies = hasFeature('automated_storage_fees')
  const { data, isLoading, error } = useQuery({
    queryKey: configKeys.policies(),
    queryFn: () => configApi.getPolicies(),
    staleTime: STALE_30S,
    enabled: canUsePolicies,
  })

  if (!canUsePolicies) {
    return (
      <div>
        <PageHeader title="Policies" meta="Storage fees, approval limits, default credit terms, escalation and reminders." />
        <FeatureGate
          feature="automated_storage_fees"
          requiredTier="business"
          title="Automated Storage Fees & Business Policies"
          description="Recover unbilled warehouse overstays automatically with effective-dated daily storage fees, customer credit defaults, pickup reminders, and SLA auto-escalation."
          benefits={[
            'Automated daily storage-fee accrual past your free grace period',
            'Automated WhatsApp/SMS pickup reminders before storage fees begin',
            'Configurable staff approval limits, credit defaults, and dispute escalation',
          ]}
        >
          {null}
        </FeatureGate>
      </div>
    )
  }

  if (isLoading) {
    return (
      <div>
        <PageHeader title="Policies" meta="Storage fees, approval limits, default credit terms, escalation and reminders." />
        <PageSkeleton kind="form" label="Loading policies" />
      </div>
    )
  }

  if (error || !data) {
    return (
      <div>
        <PageHeader title="Policies" meta="Storage fees, approval limits, default credit terms, escalation and reminders." />
        <Banner variant="error">{error instanceof ApiError ? error.message : 'Could not load tenant policies.'}</Banner>
      </div>
    )
  }

  return (
    <PoliciesConfigForm
      key={data.history[0]?.id ?? 'initial'}
      initial={data}
      onUpdated={(updated) => qc.setQueryData(configKeys.policies(), updated)}
    />
  )
}

function PoliciesConfigForm({
  initial,
  onUpdated,
}: {
  initial: TenantPoliciesResponse
  onUpdated: (updated: TenantPoliciesResponse) => void
}): JSX.Element {
  const [savingKey, setSavingKey] = useState<PolicyKey | null>(null)
  const [saveError, setSaveError] = useState<string | null>(null)

  // Storage fee
  const [sfEnabled, setSfEnabled] = useState(initial.policies.storage_fee.enabled)
  const [sfGrace, setSfGrace] = useState(String(initial.policies.storage_fee.grace_period_days))
  const [sfDaily, setSfDaily] = useState(String(initial.policies.storage_fee.daily_fee_per_carton_ngn))

  // Refund & claim staff threshold
  const [refundLimitUsd, setRefundLimitUsd] = useState(String(initial.policies.refund_threshold_usd.staff_limit))

  // Default credit terms
  const [creditLimitNgn, setCreditLimitNgn] = useState(String(initial.policies.credit_defaults.default_credit_limit_ngn))
  const [creditTermsDays, setCreditTermsDays] = useState(String(initial.policies.credit_defaults.default_credit_terms_days))

  // Dispute escalation
  const [dispEnabled, setDispEnabled] = useState(initial.policies.dispute_escalation.enabled)
  const [dispDays, setDispDays] = useState(String(initial.policies.dispute_escalation.auto_escalate_days))

  // Reminder days (the final reminder follows the grace period)
  const [remFirst, setRemFirst] = useState(String(initial.policies.reminder_days.storage_first_reminder))

  // Damage claim window
  const [claimWindow, setClaimWindow] = useState(String(initial.policies.claims.window_days))

  // Release note validity ('' follows the grace period)
  const [noteValidity, setNoteValidity] = useState(
    initial.policies.release_note.validity_days == null ? '' : String(initial.policies.release_note.validity_days),
  )
  const graceDays = initial.policies.storage_fee.grace_period_days

  // How long a paid invoice can still be disputed (JD-8)
  const [disputeWindow, setDisputeWindow] = useState(String(initial.policies.cbm_dispute.paid_window_days))

  async function savePolicy(
    key: PolicyKey,
    value: Record<string, unknown>,
    effectiveDate: string,
  ): Promise<void> {
    setSavingKey(key)
    setSaveError(null)
    try {
      const updated = await configApi.updatePolicy({
        policy_key: key,
        value,
        effective_date: effectiveDate || undefined,
      })
      onUpdated(updated)
      toast.success(`${POLICY_LABELS[key]} saved`, `Effective ${formatDate(effectiveDate || updated.default_effective_date)}`)
    } catch (err) {
      setSaveError(err instanceof ApiError ? err.message : 'Could not save policy.')
    } finally {
      setSavingKey(null)
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-5)' }}>
      <PageHeader
        title="Policies"
        meta="Business rules governing customer fees, staff approval limits, credit defaults, and reminders. Every change is audited with an effective date."
      />

      {saveError && <Banner variant="error">{saveError}</Banner>}

      <PolicyCardShell
        policyKey="storage_fee"
        title="Storage fees"
        description="Daily fee accrued per unreleased carton once the free storage grace period expires."
        scheduled={initial.scheduled.storage_fee}
        defaultEffectiveDate={initial.default_effective_date}
        saving={savingKey === 'storage_fee'}
        onSave={(eff) =>
          void savePolicy(
            'storage_fee',
            {
              enabled: sfEnabled,
              grace_period_days: Number(sfGrace),
              daily_fee_per_carton_ngn: Number(sfDaily),
            },
            eff,
          )
        }
      >
        <>
          <CheckboxField
            label="Charge daily storage fees after grace period"
            checked={sfEnabled}
            onChange={setSfEnabled}
          />
          <div className={styles.profileGrid}>
            <Field
              label="Free grace period (days)"
              name="storage_grace_days"
              type="number"
              value={sfGrace}
              onChange={(e) => setSfGrace(e.target.value)}
            />
            <Field
              label="Daily fee per carton (NGN)"
              name="storage_daily_ngn"
              type="number"
              value={sfDaily}
              onChange={(e) => setSfDaily(e.target.value)}
            />
          </div>
        </>
      </PolicyCardShell>

      <PolicyCardShell
        policyKey="refund_threshold_usd"
        title="Refund & claim approval limit"
        description="Maximum USD equivalent Nigeria office staff can approve on refunds or damage claims before escalating to a tenant admin."
        scheduled={initial.scheduled.refund_threshold_usd}
        defaultEffectiveDate={initial.default_effective_date}
        saving={savingKey === 'refund_threshold_usd'}
        onSave={(eff) =>
          void savePolicy('refund_threshold_usd', { staff_limit: Number(refundLimitUsd) }, eff)
        }
      >
        <Field
          label="Staff approval limit (USD)"
          name="refund_staff_limit_usd"
          type="number"
          value={refundLimitUsd}
          onChange={(e) => setRefundLimitUsd(e.target.value)}
          helper="Items above this amount appear in the Approvals inbox."
        />
      </PolicyCardShell>

      <PolicyCardShell
        policyKey="credit_defaults"
        title="Default customer credit"
        description="Fallback credit ceiling and payment window for customers without custom credit terms on their profile."
        scheduled={initial.scheduled.credit_defaults}
        defaultEffectiveDate={initial.default_effective_date}
        saving={savingKey === 'credit_defaults'}
        onSave={(eff) =>
          void savePolicy(
            'credit_defaults',
            {
              default_credit_limit_ngn: Number(creditLimitNgn),
              default_credit_terms_days: Number(creditTermsDays),
            },
            eff,
          )
        }
      >
        <div className={styles.profileGrid}>
          <Field
            label="Default credit limit (NGN)"
            name="default_credit_limit_ngn"
            type="number"
            value={creditLimitNgn}
            onChange={(e) => setCreditLimitNgn(e.target.value)}
            helper="Set to 0 to flag every credit release unless a customer has a custom limit."
          />
          <Field
            label="Default payment terms (days)"
            name="default_credit_terms_days"
            type="number"
            value={creditTermsDays}
            onChange={(e) => setCreditTermsDays(e.target.value)}
          />
        </div>
      </PolicyCardShell>

      <PolicyCardShell
        policyKey="dispute_escalation"
        title="Dispute auto-escalation"
        description="Automatically escalate unactioned CBM disputes to China office staff and tenant admins."
        scheduled={initial.scheduled.dispute_escalation}
        defaultEffectiveDate={initial.default_effective_date}
        saving={savingKey === 'dispute_escalation'}
        onSave={(eff) =>
          void savePolicy(
            'dispute_escalation',
            { enabled: dispEnabled, auto_escalate_days: Number(dispDays) },
            eff,
          )
        }
      >
        <>
          <CheckboxField
            label="Enable automatic dispute escalation"
            checked={dispEnabled}
            onChange={setDispEnabled}
          />
          <Field
            label="Auto-escalate after (days)"
            name="dispute_auto_escalate_days"
            type="number"
            value={dispDays}
            onChange={(e) => setDispDays(e.target.value)}
          />
        </>
      </PolicyCardShell>

      <PolicyCardShell
        policyKey="reminder_days"
        title="Storage pickup reminders"
        description="Customers are reminded to collect before storage fees start. The final reminder always goes on the last free day, the day before fees begin."
        scheduled={initial.scheduled.reminder_days}
        defaultEffectiveDate={initial.default_effective_date}
        saving={savingKey === 'reminder_days'}
        onSave={(eff) => void savePolicy('reminder_days', { storage_first_reminder: Number(remFirst) }, eff)}
      >
        <Field
          label="First reminder (day)"
          name="storage_first_reminder"
          type="number"
          value={remFirst}
          onChange={(e) => setRemFirst(e.target.value)}
          helper={`With ${plural(graceDays, 'free day')}, the final reminder goes on day ${graceDays}. A first reminder on or after that day moves to halfway through.`}
        />
      </PolicyCardShell>

      <PolicyCardShell
        policyKey="claims"
        title="Damage claim window"
        description="How long customers have to report damage after they collect their goods. Staff can still accept a later claim if they record a reason."
        scheduled={initial.scheduled.claims}
        defaultEffectiveDate={initial.default_effective_date}
        saving={savingKey === 'claims'}
        onSave={(eff) => void savePolicy('claims', { window_days: Number(claimWindow) }, eff)}
      >
        <Field
          label="Days after collection"
          name="claim_window_days"
          type="number"
          value={claimWindow}
          onChange={(e) => setClaimWindow(e.target.value)}
          helper="Customers see this number on their shipments."
        />
      </PolicyCardShell>

      <PolicyCardShell
        policyKey="release_note"
        title="Release note validity"
        description="How long a release note can be used at the warehouse before it has to be reissued."
        scheduled={initial.scheduled.release_note}
        defaultEffectiveDate={initial.default_effective_date}
        saving={savingKey === 'release_note'}
        onSave={(eff) =>
          void savePolicy('release_note', { validity_days: noteValidity.trim() === '' ? null : Number(noteValidity) }, eff)
        }
      >
        <Field
          label="Valid for (days)"
          name="release_note_validity_days"
          type="number"
          optional
          value={noteValidity}
          onChange={(e) => setNoteValidity(e.target.value)}
          helper={`Leave empty to match the free storage period (${plural(graceDays, 'day')}).`}
        />
      </PolicyCardShell>

      <PolicyCardShell
        policyKey="cbm_dispute"
        title="CBM disputes after payment"
        description="Customers can dispute the CBM on an unpaid invoice at any time. Once they have paid, they can still dispute it for this many days after the invoice date; a correction comes back to them as a refund or account credit."
        scheduled={initial.scheduled.cbm_dispute}
        defaultEffectiveDate={initial.default_effective_date}
        saving={savingKey === 'cbm_dispute'}
        onSave={(eff) => void savePolicy('cbm_dispute', { paid_window_days: Number(disputeWindow) }, eff)}
      >
        <Field
          label="Days after the invoice date"
          name="cbm_dispute_paid_window_days"
          type="number"
          value={disputeWindow}
          onChange={(e) => setDisputeWindow(e.target.value)}
          helper="Customers see the last day on a paid invoice."
        />
      </PolicyCardShell>

      <Card padding="default">
        <SectionHead title="Policy change history" />
        <div style={{ marginTop: 'var(--space-3)' }}>
          <Table
            columns={[
              { title: 'Policy' },
              { title: 'Previous' },
              { title: 'New value' },
              { title: 'Effective' },
              { title: 'Changed by' },
            ]}
            rows={initial.history.map((entry) => ({
              cells: [
                <strong key="p">{POLICY_LABELS[entry.policy_key] ?? entry.policy_key}</strong>,
                <span key="old" style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                  {summarizePolicyValue(entry.policy_key, entry.old_value)}
                </span>,
                <span key="new" style={{ fontSize: 'var(--text-xs)' }}>
                  {summarizePolicyValue(entry.policy_key, entry.new_value)}
                </span>,
                <span key="eff" style={{ fontSize: 'var(--text-xs)' }}>
                  {formatDate(entry.effective_date)}
                </span>,
                <div key="by" style={{ fontSize: 'var(--text-xs)' }}>
                  <div>{entry.changed_by_name ?? 'Admin'}</div>
                  <div style={{ color: 'var(--color-ink-4)' }}>{formatDateTime(entry.created_at)}</div>
                </div>,
              ],
            }))}
            emptyState={<EmptyState compact title="No policy changes recorded yet" />}
          />
        </div>
      </Card>
    </div>
  )
}
