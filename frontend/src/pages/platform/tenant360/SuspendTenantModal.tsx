/**
 * Structured suspension (platform audit Phase 2b, C-05): a reason category, an internal reason, when it takes effect
 * (now, after a grace period, or on a date up to 90 days ahead) and whether the tenant's admins are told.
 *
 * A future start schedules the suspension: the tenant keeps working until then, and the platform job applies it within
 * 15 minutes of the time. The reason stays internal; notices name the category and the date. The API asks for
 * re-authentication first (the client prompts for it).
 */
import { useState, type JSX } from 'react'
import { ApiError } from '../../../api/client'
import {
  platformApi,
  type SuspensionCategory,
  type Tenant,
  type TenantSuspension,
} from '../../../api/tenantManagement'
import { Banner, Button, CheckboxField, DateField, Field, Modal, RadioGroup, Select } from '../../../design/components'
import { toast } from '../../../design/toast'
import { formatDate, isoDateOffset } from '../../../lib/format'
import styles from '../admin.module.css'

const SUSPENSION_CATEGORIES: { value: SuspensionCategory; label: string }[] = [
  { value: 'non_payment', label: 'Non-payment' },
  { value: 'abuse', label: 'Abuse or misuse' },
  { value: 'security', label: 'Security' },
  { value: 'tenant_request', label: 'Requested by the tenant' },
  { value: 'other', label: 'Other' },
]

type Timing = 'now' | '3' | '7' | '14' | 'date'

const MAX_DAYS = 90
const DAY_MS = 86_400_000

/** When a scheduled date takes effect: 09:00 UTC (10:00 in Lagos), so it never lands in the middle of the night. */
const DATE_START_UTC = 'T09:00:00Z'

function effectiveAt(timing: Timing, date: string, now: number): string | undefined {
  if (timing === 'now') return undefined
  if (timing === 'date') return date ? `${date}${DATE_START_UTC}` : undefined
  return new Date(now + Number(timing) * DAY_MS).toISOString()
}

interface SuspendTenantModalProps {
  tenant: Tenant
  onCancel: () => void
  onDone: (result: { tenant: Tenant; suspension: TenantSuspension }) => void
}

export function SuspendTenantModal({ tenant, onCancel, onDone }: SuspendTenantModalProps): JSX.Element {
  const [category, setCategory] = useState<SuspensionCategory>('non_payment')
  const [reason, setReason] = useState('')
  const [timing, setTiming] = useState<Timing>('now')
  const [date, setDate] = useState('')
  const [notify, setNotify] = useState(true)
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const earliest = isoDateOffset(1)
  // A day short of the limit: 09:00 UTC on day 90 can fall after "90 days from now", which the API refuses.
  const latest = isoDateOffset(MAX_DAYS - 1)
  const dateOk = timing !== 'date' || (date >= earliest && date <= latest)
  const canSubmit = reason.trim().length > 0 && dateOk
  const scheduled = timing !== 'now'

  async function handleSubmit(): Promise<void> {
    setSubmitting(true)
    setError(null)
    try {
      const at = effectiveAt(timing, date, Date.now())
      const result = await platformApi.suspendTenant(tenant.id, {
        category,
        reason: reason.trim(),
        notify_tenant: notify,
        ...(at ? { effective_at: at } : {}),
      })
      if (result.suspension.status === 'scheduled') {
        toast.success('Suspension scheduled', `${tenant.company_name} on ${formatDate(result.suspension.effective_at, 'long')}`)
      } else {
        toast.success('Tenant suspended', tenant.company_name)
      }
      onDone(result)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not suspend the tenant.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal open onClose={onCancel} title={`Suspend ${tenant.company_name}`} size="sm">
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && <Banner variant="error">{error}</Banner>}
        <Select label="Reason category" value={category} onChange={(e) => setCategory(e.target.value as SuspensionCategory)}>
          {SUSPENSION_CATEGORIES.map((c) => (
            <option key={c.value} value={c.value}>
              {c.label}
            </option>
          ))}
        </Select>
        <Field
          label="Reason"
          name="reason"
          required
          multiline
          helper="Internal. The tenant is told the category, never this text."
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
        <RadioGroup<Timing>
          label="Takes effect"
          name="timing"
          value={timing}
          onChange={setTiming}
          options={[
            { value: 'now', label: 'Now', hint: 'Every user is signed out at once.' },
            { value: '3', label: 'In 3 days' },
            { value: '7', label: 'In 7 days' },
            { value: '14', label: 'In 14 days' },
            { value: 'date', label: 'On a date' },
          ]}
        />
        {timing === 'date' && (
          <DateField
            label="Suspension date"
            name="effective_date"
            value={date}
            min={earliest}
            max={latest}
            error={date && !dateOk ? `Pick a date between tomorrow and ${MAX_DAYS} days from now.` : undefined}
            helper="Takes effect at 09:00 UTC (10:00 in Lagos) that day."
            onChange={(e) => setDate(e.target.value)}
          />
        )}
        <CheckboxField
          label="Tell the tenant's admins by email"
          hint={scheduled ? 'They are told the date now, and again when it takes effect.' : 'Leave on unless telling them would cause harm (a security case).'}
          checked={notify}
          onChange={setNotify}
        />
        {scheduled && (
          <Banner variant="info">
            The tenant keeps working until then. You can cancel the suspension from this page before it starts.
          </Banner>
        )}
        <div className={styles.modalActions}>
          <Button variant="ghost" onClick={onCancel} disabled={submitting}>
            Cancel
          </Button>
          <Button variant="danger" loading={submitting} disabled={!canSubmit} onClick={() => void handleSubmit()}>
            {scheduled ? 'Schedule suspension' : 'Suspend now'}
          </Button>
        </div>
      </div>
    </Modal>
  )
}
