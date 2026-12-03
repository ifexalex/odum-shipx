/**
 * Tenant Admin — Team Security Settings (/admin/config/security, Phase 3, TC-13, D6).
 *
 * Configures multi-factor authentication requirements (required for admins by default per D6,
 * optional for other staff roles) and idle session timeout, alongside live MFA enrolment coverage.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type JSX } from 'react'
import { ApiError } from '../../api/client'
import { configKeys } from '../../api/keys'
import { configApi, type TenantSecuritySettings } from '../../api/tenantManagement'
import { Action, Banner, Card, Field, PageSkeleton, StatCard, ToggleSwitch } from '../../design/components'
import { toast } from '../../design/toast'
import { useSeedOnce } from '../../hooks/useSeedOnce'
import { useQuota } from '../../hooks/useQuota'
import { STALE_30S } from '../../lib/queryClient'
import { FeatureGate } from '../../shell/FeatureGate'
import { PageHeader } from '../../shell/PageHeader'
import { SectionHead } from '../../shell/SectionHead'

const DEFAULT_FORM: TenantSecuritySettings = {
  require_mfa_admins: true,
  require_mfa_staff: false,
  session_timeout_minutes: 480,
}

export function SecurityConfig(): JSX.Element {
  const qc = useQueryClient()
  const { hasFeature } = useQuota()
  const canUseSecurity = hasFeature('enforced_mfa')
  const [form, setForm] = useState<TenantSecuritySettings>(DEFAULT_FORM)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const query = useQuery({
    queryKey: configKeys.security(),
    queryFn: () => configApi.getSecurity(),
    staleTime: STALE_30S,
    enabled: canUseSecurity,
  })

  useSeedOnce(query, (data) => {
    setForm({
      require_mfa_admins: data.require_mfa_admins,
      require_mfa_staff: data.require_mfa_staff,
      session_timeout_minutes: data.session_timeout_minutes,
    })
  })

  async function handleSave(): Promise<void> {
    const timeout = Number(form.session_timeout_minutes)
    if (!Number.isFinite(timeout) || timeout < 15 || timeout > 1440) {
      setError('Session timeout must be between 15 and 1,440 minutes.')
      return
    }
    setSaving(true)
    setError(null)
    try {
      const updated = await configApi.updateSecurity({
        require_mfa_admins: form.require_mfa_admins,
        require_mfa_staff: form.require_mfa_staff,
        session_timeout_minutes: Math.round(timeout),
      })
      qc.setQueryData(configKeys.security(), updated)
      toast.success('Security settings saved')
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not save security settings.')
    } finally {
      setSaving(false)
    }
  }

  if (!canUseSecurity) {
    return (
      <div>
        <PageHeader
          title="Security"
          meta="Require multi-factor authentication for your team and set session lifetimes."
        />
        <FeatureGate
          feature="enforced_mfa"
          requiredTier="enterprise"
          title="Enforced MFA & Session Governance"
          description="Protect high-volume operations against credential sharing and unauthorized releases with mandatory MFA policies and configurable idle session timeouts."
          benefits={[
            'Enforce authenticator MFA for tenant admins and all staff',
            'Track live MFA enrolment coverage across your team',
            'Configure idle session timeouts (15 to 1,440 minutes)',
          ]}
        >
          {null}
        </FeatureGate>
      </div>
    )
  }

  if (query.isPending && !query.data) {
    return <PageSkeleton kind="form" label="Loading security settings" />
  }

  const coverage = query.data?.coverage

  return (
    <div>
      <PageHeader
        title="Security"
        meta="Require multi-factor authentication for your team and set session lifetimes."
      />

      {error && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="error">{error}</Banner>
        </div>
      )}

      {query.error && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="error">
            {query.error instanceof ApiError ? query.error.message : 'Could not load security settings.'}
          </Banner>
        </div>
      )}

      {coverage && (
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))',
            gap: 'var(--space-3)',
            marginBottom: 'var(--space-4)',
          }}
        >
          <StatCard
            label="Admins with MFA"
            value={`${coverage.admins_with_mfa} / ${coverage.admins_total}`}
            icon="shield"
            sublabel={form.require_mfa_admins ? 'Required for admins' : 'Optional'}
          />
          <StatCard
            label="Other staff with MFA"
            value={`${coverage.staff_with_mfa} / ${coverage.staff_total}`}
            icon="users"
            sublabel={form.require_mfa_staff ? 'Required for staff' : 'Optional'}
          />
        </div>
      )}

      <Card padding="large" style={{ marginBottom: 'var(--space-4)' }}>
        <SectionHead
          title="Multi-factor authentication"
          sub="Require an authenticator code at sign-in. Staff without MFA are prompted to enrol at their next sign-in."
        />

        <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 'var(--space-4)' }}>
            <div>
              <div style={{ fontWeight: 600, fontSize: 'var(--text-sm)', color: 'var(--color-ink)' }}>
                Require MFA for tenant admins
              </div>
              <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                Recommended — admins control pricing, credit approvals, staff roles, and data exports.
              </div>
            </div>
            <ToggleSwitch
              label="Require MFA for tenant admins"
              checked={form.require_mfa_admins}
              onChange={(checked) => setForm((prev) => ({ ...prev, require_mfa_admins: checked }))}
            />
          </div>

          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 'var(--space-4)',
              paddingTop: 'var(--space-3)',
              borderTop: '1px solid var(--color-line-soft)',
            }}
          >
            <div>
              <div style={{ fontWeight: 600, fontSize: 'var(--text-sm)', color: 'var(--color-ink)' }}>
                Require MFA for all other staff
              </div>
              <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                Applies to China office, Nigeria office, and warehouse staff. Customers are not affected.
              </div>
            </div>
            <ToggleSwitch
              label="Require MFA for all other staff"
              checked={form.require_mfa_staff}
              onChange={(checked) => setForm((prev) => ({ ...prev, require_mfa_staff: checked }))}
            />
          </div>
        </div>
      </Card>

      <Card padding="large" style={{ marginBottom: 'var(--space-4)' }}>
        <SectionHead
          title="Session lifetime"
          sub="Maximum idle duration before a staff member must sign in again."
        />
        <div style={{ maxWidth: '280px' }}>
          <Field
            label="Session timeout (minutes)"
            name="session_timeout_minutes"
            type="number"
            min={15}
            max={1440}
            value={String(form.session_timeout_minutes)}
            onChange={(e) =>
              setForm((prev) => ({
                ...prev,
                session_timeout_minutes: Number(e.target.value) || 0,
              }))
            }
            helper="Between 15 minutes and 1,440 minutes (24 hours)."
          />
        </div>
      </Card>

      <div style={{ display: 'flex', justifyContent: 'flex-end' }}>
        <Action variant="primary" loading={saving} onClick={() => void handleSave()}>
          Save security settings
        </Action>
      </div>
    </div>
  )
}
