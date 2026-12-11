/**
 * 10.7 — Customer Account (Section 10 of the prototype).
 *
 * Three tabs:
 *  - Profile: contact info; name/email locked (Cognito Username is immutable),
 *    a new phone/whatsapp number is confirmed by a code texted to it (CU-22);
 *    clearing WhatsApp saves via the self-service PATCH.
 *  - Notifications: channel consent toggles → customer.notification_consent.
 *  - Privacy (GDPR/NDPR): data export download, consent summary, and
 *    Delete-my-account (anonymise; requires typing DELETE).
 *
 * The customer's own record is resolved via GET /v1/customers, which the
 * backend scopes to [own record] for the customer role.
 */
import { useQueryClient } from '@tanstack/react-query'
import { useState, type JSX } from 'react'
import { ApiError } from '../../api/client'
import { customersApi, type ContactChangeField, type ContactChangeRequested, type Customer } from '../../api/tenantManagement'
import { useSession } from '../../auth/useSession'
import { OWN_CUSTOMER_KEY, useOwnCustomer } from '../../hooks/useCustomers'
import { Avatar, Badge, Banner, Button, Card, Field, Icon, PhoneField, ToggleSwitch, RadioGroup, LinesSkeleton } from '../../design/components'
import { PageHeader } from '../../shell/PageHeader'
import { SectionHead } from '../../shell/SectionHead'
import { Tabs } from '../../shell/Tabs'
import styles from './customer.module.css'
import { todayIso, formatDate, plural } from '../../lib/format'
import { toast } from '../../design/toast'

type TabKey = 'Profile' | 'Notifications' | 'Privacy'

const CHANNELS = [
  {
    key: 'sms',
    label: 'SMS',
    icon: 'bell' as const,
    sub: 'Text messages, for optional announcements and offers',
  },
  {
    key: 'whatsapp',
    label: 'WhatsApp',
    icon: 'phone' as const,
    sub: 'Richer formatting · most reliable, for optional announcements and offers',
    recommended: true,
  },
  {
    key: 'email',
    label: 'Email',
    icon: 'mail' as const,
    sub: 'For optional announcements and offers',
  },
] as const

// ---------------------------------------------------------------------------
// Profile tab
// ---------------------------------------------------------------------------

const NUMBER_LABEL: Record<ContactChangeField, string> = { phone: 'phone number', whatsapp: 'WhatsApp number' }

function errorText(err: unknown, fallback: string): string {
  if (!(err instanceof ApiError)) return fallback
  return err.fieldErrors?.find((f) => f.field === 'code')?.message ?? err.message
}

/**
 * Contact info. A new phone or WhatsApp number is confirmed by a code sent by SMS to that number before it is
 * saved, and the old number and the email are told (journey audit CU-22). Clearing WhatsApp saves at once: messages
 * fall back to the phone already on file.
 */
function ProfileTab({ customer, onSaved }: { customer: Customer; onSaved: (c: Customer) => void }): JSX.Element {
  const [phone, setPhone] = useState(customer.phone ?? '')
  const [whatsapp, setWhatsapp] = useState(customer.whatsapp ?? '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [pending, setPending] = useState<ContactChangeRequested | null>(null)
  const [code, setCode] = useState('')
  const [codeError, setCodeError] = useState<string | null>(null)

  const phoneChanged = phone !== (customer.phone ?? '')
  const whatsappChanged = whatsapp !== (customer.whatsapp ?? '')
  const dirty = phoneChanged || whatsappChanged

  function discard(): void {
    setPhone(customer.phone ?? '')
    setWhatsapp(customer.whatsapp ?? '')
    setPending(null)
    setCode('')
    setCodeError(null)
    setError(null)
  }

  async function sendCode(field: ContactChangeField, value: string): Promise<void> {
    const requested = await customersApi.requestContactChange(customer.id, { field, value })
    setPending(requested)
    setCode('')
    setCodeError(null)
  }

  async function handleSave(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      if (whatsappChanged && whatsapp === '') {
        onSaved(await customersApi.update(customer.id, { whatsapp: '' }))
        if (!phoneChanged) toast.success('WhatsApp number removed. Messages go to your phone number.')
      }
      if (phoneChanged && whatsappChanged && whatsapp !== '') {
        setError('Change one number at a time. Confirm your new phone number first, then your WhatsApp number.')
        return
      }
      if (phoneChanged) await sendCode('phone', phone)
      else if (whatsappChanged && whatsapp !== '') await sendCode('whatsapp', whatsapp)
    } catch (err) {
      setError(errorText(err, 'Could not update your profile.'))
    } finally {
      setSaving(false)
    }
  }

  async function handleConfirm(): Promise<void> {
    if (!pending) return
    setSaving(true)
    setCodeError(null)
    try {
      const updated = await customersApi.confirmContactChange(customer.id, code.trim())
      const label = NUMBER_LABEL[pending.field]
      setPending(null)
      setCode('')
      onSaved(updated)
      toast.success(`Your ${label} is updated`)
    } catch (err) {
      setCodeError(errorText(err, 'Could not confirm the code.'))
    } finally {
      setSaving(false)
    }
  }

  async function handleResend(): Promise<void> {
    if (!pending) return
    setSaving(true)
    setCodeError(null)
    try {
      await sendCode(pending.field, pending.field === 'phone' ? phone : whatsapp)
      toast.success('A new code is on its way')
    } catch (err) {
      setCodeError(errorText(err, 'Could not send a new code.'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card padding="none">
      <div className={styles.profileHero}>
        <Avatar size={64} name={customer.name ?? 'Customer'} />
        <div style={{ flex: 1, minWidth: 0 }}>
          <div className={styles.profileName}>{customer.name}</div>
          <div className={styles.profileMeta}>
            {customer.email && <span>{customer.email}</span>}
            {customer.created_at && <span>· Member since {formatDate(customer.created_at)}</span>}
            {customer.shipment_count != null && (
              <Badge variant="primary" size="sm" dot={false}>
                {plural(customer.shipment_count, 'shipment')}
              </Badge>
            )}
          </div>
        </div>
      </div>

      <div className={styles.profileBody}>
        {error && <div style={{ marginBottom: 'var(--space-4)' }}><Banner variant="error" title="Update failed">{error}</Banner></div>}

        <SectionHead
          title="Contact info"
          sub="Name and email are locked once an account is created. A new phone or WhatsApp number is confirmed with a code we text to it."
        />
        <div style={{ height: 12 }} />
        <div className={styles.twoCol}>
          <Field label="Full name" name="name" icon="lock" value={customer.name ?? ''} disabled />
          <Field
            label="Email address"
            name="email"
            icon="mail"
            value={customer.email ?? ''}
            disabled
            helper="Contact support to change your email."
          />
        </div>
        <div className={styles.twoCol}>
          <PhoneField label="Phone number" name="phone" required value={phone} onChange={setPhone} disabled={pending !== null} />
          <PhoneField
            label="WhatsApp number"
            name="whatsapp"
            optional
            value={whatsapp}
            onChange={setWhatsapp}
            disabled={pending !== null}
            helper="Leave blank to use your phone number."
          />
        </div>

        {pending ? (
          <div style={{ marginTop: 'var(--space-2)', paddingTop: 'var(--space-4)', borderTop: '1px solid var(--color-line-soft)' }}>
            <Banner variant="info" title={`Confirm your new ${NUMBER_LABEL[pending.field]}`}>
              We texted a code to {pending.sent_to_masked}. Enter it below. Your {NUMBER_LABEL[pending.field]} changes
              once it is confirmed.
            </Banner>
            <div style={{ maxWidth: 240, marginTop: 'var(--space-3)' }}>
              <Field
                label="Code"
                name="verification_code"
                inputMode="numeric"
                autoComplete="one-time-code"
                value={code}
                error={codeError ?? undefined}
                onChange={(e) => setCode(e.target.value)}
              />
            </div>
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 'var(--space-3)' }}>
              <Button variant="ghost" disabled={saving} onClick={discard}>
                Cancel
              </Button>
              <Button variant="secondary" disabled={saving} onClick={() => void handleResend()}>
                Send a new code
              </Button>
              <Button variant="primary" icon="check" loading={saving} disabled={code.trim().length === 0} onClick={() => void handleConfirm()}>
                Confirm
              </Button>
            </div>
          </div>
        ) : (
          <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 'var(--space-3)', marginTop: 'var(--space-2)', paddingTop: 'var(--space-4)', borderTop: '1px solid var(--color-line-soft)' }}>
            <Button variant="ghost" disabled={!dirty || saving} onClick={discard}>
              Discard
            </Button>
            <Button variant="primary" icon="check" loading={saving} disabled={!dirty} onClick={() => void handleSave()}>
              Update profile
            </Button>
          </div>
        )}
      </div>
    </Card>
  )
}

// ---------------------------------------------------------------------------
// Notifications tab
// ---------------------------------------------------------------------------

function NotificationsTab({ customer, onSaved }: { customer: Customer; onSaved: (c: Customer) => void }): JSX.Element {
  const [consent, setConsent] = useState<string[]>(customer.notification_consent ?? [])
  const [locale, setLocale] = useState<'en' | 'zh'>(customer.locale ?? 'en')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const consentDirty =
    JSON.stringify(consent.toSorted()) !== JSON.stringify((customer.notification_consent ?? []).toSorted())
  const dirty = consentDirty || locale !== (customer.locale ?? 'en')

  function toggle(key: string): void {
    setConsent((prev) => (prev.includes(key) ? prev.filter((c) => c !== key) : [...prev, key]))
  }

  async function handleSave(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      // Send only what changed. Saving notification_consent is what records that the customer made a
      // choice (shared/notification_consent.py), so a customer who only switches language must not be
      // recorded as having chosen the channel list they never touched, empty or not.
      const body: { notification_consent?: string[]; locale?: 'en' | 'zh' } = {}
      if (consentDirty) body.notification_consent = consent
      if (locale !== (customer.locale ?? 'en')) body.locale = locale
      const updated = await customersApi.update(customer.id, body)
      onSaved(updated)
      toast.success('Notification preferences saved')
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not save your preferences.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Card padding="large">
      <SectionHead
        title="How would you like updates?"
        sub="Choose the channels for optional messages such as announcements and offers. Updates about your own shipments, invoices and claims, and emails about your account, are always sent."
      />
      <div style={{ height: 12 }} />

      {error && <div style={{ marginBottom: 'var(--space-4)' }}><Banner variant="error" title="Save failed">{error}</Banner></div>}

      {CHANNELS.map(({ key, label, icon, sub, ...rest }, i) => {
        const enabled = consent.includes(key)
        return (
          <div
            key={key}
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 'var(--space-4)',
              padding: 'var(--space-4) 0',
              borderBottom: i === CHANNELS.length - 1 ? 'none' : '1px solid var(--color-line-soft)',
            }}
          >
            <div
              style={{
                width: 40,
                height: 40,
                borderRadius: 'var(--radius-lg)',
                background: enabled ? 'var(--color-primary-soft)' : 'var(--color-surface-muted)',
                border: enabled ? '1px solid color-mix(in srgb, var(--color-primary) 22%, transparent)' : '1px solid var(--color-line-soft)',
                color: enabled ? 'var(--color-primary-on-soft)' : 'var(--color-ink-4)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                flexShrink: 0,
              }}
            >
              <Icon name={icon} size={16} stroke={2} />
            </div>
            <div style={{ flex: 1, minWidth: 0 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}>
                <span style={{ fontFamily: 'var(--font-display)', fontWeight: 700, fontSize: 'var(--text-md)' }}>{label}</span>
                {'recommended' in rest && (
                  <span style={{ fontSize: 'var(--text-xs)', fontWeight: 700, textTransform: 'uppercase', letterSpacing: 'var(--tracking-label)', color: 'var(--color-primary-on-soft)', background: 'var(--color-primary-soft)', borderRadius: 'var(--radius-full)', padding: 'var(--space-0-5) var(--space-2)' }}>
                    Recommended
                  </span>
                )}
              </div>
              <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)', marginTop: 'var(--space-1)' }}>{sub}</div>
            </div>
            <ToggleSwitch checked={enabled} onChange={() => toggle(key)} label={label} />
          </div>
        )
      })}

      {/* Notification language (P2-1) — selects the EN/ZH template set for SMS/WhatsApp/email */}
      <div style={{ marginTop: 'var(--space-6)', paddingTop: 'var(--space-5)', borderTop: '1px solid var(--color-line-soft)' }}>
        <SectionHead title="Message language" sub="The language we use for SMS, WhatsApp and email updates" />
        <div style={{ marginTop: 'var(--space-3)' }}>
          <RadioGroup
            label="Message language"
            hideLabel
            name="locale"
            layout="cards"
            value={locale}
            onChange={setLocale}
            options={[
              { value: 'en', label: 'English', hint: 'EN — default' },
              { value: 'zh', label: '中文 (简体)', hint: 'ZH — Simplified Chinese' },
            ]}
          />
        </div>
      </div>

      <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 'var(--space-3)', marginTop: 'var(--space-6)', paddingTop: 'var(--space-4)', borderTop: '1px solid var(--color-line-soft)' }}>
        <Button variant="primary" icon="check" loading={saving} disabled={!dirty} onClick={() => void handleSave()}>
          Save preferences
        </Button>
      </div>
    </Card>
  )
}

// ---------------------------------------------------------------------------
// Privacy tab (GDPR / NDPR)
// ---------------------------------------------------------------------------

function PrivacyTab({
  customer,
  onOpenNotifications,
}: {
  customer: Customer
  onOpenNotifications: () => void
}): JSX.Element {
  const { logout } = useSession()
  const [exporting, setExporting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [showDelete, setShowDelete] = useState(false)
  const [confirmText, setConfirmText] = useState('')
  const [deleting, setDeleting] = useState(false)

  async function handleExport(): Promise<void> {
    setExporting(true)
    setError(null)
    try {
      const bundle = await customersApi.export(customer.id)
      const blob = new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `my-data-export-${todayIso()}.json`
      a.click()
      URL.revokeObjectURL(url)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not export your data.')
    } finally {
      setExporting(false)
    }
  }

  async function handleDelete(): Promise<void> {
    setDeleting(true)
    setError(null)
    try {
      await customersApi.anonymise(customer.id)
      // Personal data is gone — end the session immediately.
      logout()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not delete your account.')
      setDeleting(false)
    }
  }

  return (
    <Card padding="large">
      <SectionHead
        title="Your data, your choice"
        sub="Under Nigeria's NDPR and the EU's GDPR, you have full control over your personal data."
      />
      <div style={{ height: 16 }} />

      {error && <div style={{ marginBottom: 'var(--space-4)' }}><Banner variant="error" title="Action failed">{error}</Banner></div>}

      {customer.consent_given_at && (
        <Banner variant="success" title="Consent on file">
          You consented to data processing on <strong>{formatDate(customer.consent_given_at)}</strong>. Lawful
          basis: contract performance (NDPR Art. 2.2). You can withdraw at any time below.
        </Banner>
      )}

      <div className={styles.twoCol} style={{ margin: 'var(--space-6) 0' }}>
        <div className={styles.privacyTile}>
          <div style={{ width: 36, height: 36, borderRadius: 'var(--radius-md)', background: 'var(--color-primary-soft)', color: 'var(--color-primary-on-soft)', display: 'flex', alignItems: 'center', justifyContent: 'center', marginBottom: 'var(--space-3)' }}>
            <Icon name="download" size={16} />
          </div>
          <div style={{ fontFamily: 'var(--font-display)', fontWeight: 700, fontSize: 'var(--text-md)', marginBottom: 'var(--space-1)' }}>Download your data</div>
          <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)', lineHeight: 'var(--leading-body)', marginBottom: 'var(--space-3)' }}>
            Get a JSON export of everything we hold — profile, shipments, billing, claims, consents.
          </div>
          <div className={styles.privacyTileAction}>
            <Button variant="ghost" size="sm" icon="download" loading={exporting} onClick={() => void handleExport()}>
              Request my data export
            </Button>
          </div>
        </div>
        <div className={styles.privacyTile}>
          <div style={{ width: 36, height: 36, borderRadius: 'var(--radius-md)', background: 'var(--color-primary-soft)', color: 'var(--color-primary-on-soft)', display: 'flex', alignItems: 'center', justifyContent: 'center', marginBottom: 'var(--space-3)' }}>
            <Icon name="settings" size={16} />
          </div>
          <div style={{ fontFamily: 'var(--font-display)', fontWeight: 700, fontSize: 'var(--text-md)', marginBottom: 'var(--space-1)' }}>Update consent preferences</div>
          <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)', lineHeight: 'var(--leading-body)', marginBottom: 'var(--space-3)' }}>
            Change which channels you&apos;ve consented to on the Notifications tab. Transactional messages always go through.
          </div>
          <div className={styles.privacyTileAction}>
            <Button variant="ghost" size="sm" trailingIcon="arrowright" onClick={onOpenNotifications}>
              Open notification preferences
            </Button>
          </div>
        </div>
      </div>

      {/* Danger zone */}
      <div style={{ background: 'color-mix(in srgb, var(--color-error) 4%, var(--color-surface))', border: '1px solid color-mix(in srgb, var(--color-error) 20%, transparent)', borderLeft: '4px solid var(--color-error)', borderRadius: 'var(--radius-lg)', padding: 'var(--space-5)' }}>
        <div style={{ display: 'flex', alignItems: 'flex-start', gap: 'var(--space-4)' }}>
          <div style={{ width: 40, height: 40, borderRadius: 'var(--radius-lg)', background: 'var(--color-error-soft)', color: 'var(--color-error)', display: 'flex', alignItems: 'center', justifyContent: 'center', flexShrink: 0 }}>
            <Icon name="suspend" size={18} stroke={2.2} />
          </div>
          <div style={{ flex: 1 }}>
            <div style={{ fontFamily: 'var(--font-display)', fontWeight: 700, fontSize: 'var(--text-lg)', color: 'var(--color-error)' }}>Delete my account</div>
            <p style={{ fontSize: 'var(--text-sm)', color: 'var(--color-ink-2)', margin: 'var(--space-2) 0 var(--space-3)', lineHeight: 'var(--leading-body)' }}>
              Permanently erase your personal data — name, phone, email and address. Your{' '}
              <strong>billing and shipment records are kept</strong> as required by law, but they will no longer be
              linked to you. <strong>This cannot be undone.</strong> You can delete your account once your goods are
              collected, your invoices are paid, and any damage claims or refunds are closed.
            </p>
            {!showDelete ? (
              <Button variant="danger-ghost" icon="suspend" onClick={() => setShowDelete(true)}>
                Delete my account
              </Button>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)' }}>
                <Field
                  label='Type "DELETE" to confirm'
                  name="confirm_delete"
                  placeholder="DELETE"
                  value={confirmText}
                  onChange={(e) => setConfirmText(e.target.value)}
                />
                <div style={{ display: 'flex', gap: 'var(--space-2)' }}>
                  <Button variant="ghost" size="sm" onClick={() => { setShowDelete(false); setConfirmText('') }} disabled={deleting}>
                    Cancel
                  </Button>
                  <Button variant="danger" size="sm" loading={deleting} disabled={confirmText !== 'DELETE'} onClick={() => void handleDelete()}>
                    Permanently delete my data
                  </Button>
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
    </Card>
  )
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export function Account(): JSX.Element {
  const { session } = useSession()
  const [tab, setTab] = useState<TabKey>('Profile')
  const qc = useQueryClient()
  const own = useOwnCustomer()
  const customer = own.data ?? null
  const loading = own.isLoading
  const error = own.error ? (own.error instanceof ApiError ? own.error.message : 'Could not load your account.') : null
  // A tab that saves hands back the updated record: show it at once (the write also invalidates the query).
  const setCustomer = (updated: Customer): void => {
    qc.setQueryData(OWN_CUSTOMER_KEY, updated)
  }

  if (!session) return <></>

  return (
    <div className={styles.page}>
      <PageHeader title="Account" meta="Your details, how we contact you, and your privacy choices." />

      {error && <div style={{ marginBottom: 'var(--space-4)' }}><Banner variant="error" title="Couldn't load your account">{error}</Banner></div>}
      {loading && <LinesSkeleton label="Loading your account" />}

      {!loading && !customer && !error && (
        <Banner variant="info" title="No customer profile linked">
          Your sign-in isn&apos;t linked to a customer record yet. Contact support to complete your account setup.
        </Banner>
      )}

      {customer && (
        <>
          <Tabs
            items={[
              { key: 'Profile', label: 'Profile' },
              { key: 'Notifications', label: 'Notifications' },
              { key: 'Privacy', label: 'Privacy' },
            ]}
            active={tab}
            onChange={(t) => setTab(t as TabKey)}
          />
          {tab === 'Profile' && <ProfileTab customer={customer} onSaved={setCustomer} />}
          {tab === 'Notifications' && <NotificationsTab customer={customer} onSaved={setCustomer} />}
          {tab === 'Privacy' && <PrivacyTab customer={customer} onOpenNotifications={() => setTab('Notifications')} />}
        </>
      )}
    </div>
  )
}
