/**
 * Notification template editor.
 *
 * SMS character counter (spec requirement — 07_domain_modules.md 7.9):
 *  - ≤ 160 chars → 1 segment (gray)
 *  - 161–320 chars → 2 segments (amber warning)
 *  - > 320 chars → 3+ segments (red warning)
 *
 * This is a cost/deliverability signal, NOT validation that blocks save.
 *
 * Platform audit Phase 5c (C-35): every event is listed, with where its wording comes from (your own, ShipX's default,
 * or built in) and **Reset to default** for your own. Variables are the ones each event provides, inserted as
 * `{name}`: the button used to insert `{{name}}`, which the sender cannot render, so every such message fell back to a
 * generic one. WhatsApp messages use templates approved by Meta, so their "body" is a template name.
 */

import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useMemo, useState, type JSX } from 'react'
import { ApiError } from '../../api/client'
import { configApi, type NotificationTemplate } from '../../api/tenantManagement'
import { configKeys } from '../../api/keys'
import { STALE_5_MIN } from '../../lib/queryClient'
import { useQuota } from '../../hooks/useQuota'
import { Badge, Banner, Button, Chip, ConfirmDialog, EmptyState, Field, LinesSkeleton } from '../../design/components'
import { FeatureGate } from '../../shell/FeatureGate'
import { PageHeader } from '../../shell/PageHeader'
import { Tabs } from '../../shell/Tabs'
import styles from './admin.module.css'
import waStyles from './NotificationTemplates.module.css'
import { toast } from '../../design/toast'

const CHANNEL_ORDER = ['sms', 'whatsapp', 'email'] as const
const CHANNEL_LABELS: Record<string, string> = {
  sms: 'SMS',
  whatsapp: 'WhatsApp',
  email: 'Email',
}

const SOURCE_LABELS: Record<string, string> = {
  tenant: 'Your own',
  platform: 'ShipX default',
  built_in: 'Built in',
}

// ---------------------------------------------------------------------------
// SMS counter
// ---------------------------------------------------------------------------

function SmsCounter({ text }: { text: string }): JSX.Element {
  const len = text.length
  const segments = len === 0 ? 0 : len <= 160 ? 1 : len <= 320 ? 2 : Math.ceil(len / 160)
  const cssClass = len === 0 || len <= 160 ? styles.smsCounterOk : len <= 320 ? styles.smsCounterWarn : styles.smsCounterError

  return (
    <span className={`${styles.smsCounter} ${cssClass}`}>
      {len} chars · {segments} SMS segment{segments !== 1 ? 's' : ''}
      {len > 160 && len <= 320 && ' ⚠'}
      {len > 320 && ' ✗ high cost'}
    </span>
  )
}

// ---------------------------------------------------------------------------
// Single template card
// ---------------------------------------------------------------------------

interface TemplateCardProps {
  template: NotificationTemplate
  onSaved: (updated: NotificationTemplate) => void
}

function SourceBadge({ source }: { source?: string }): JSX.Element | null {
  if (!source) return null
  return (
    <Badge variant={source === 'tenant' ? 'info' : 'neutral'} size="sm" dot={false}>
      {SOURCE_LABELS[source] ?? source}
    </Badge>
  )
}

function TemplateCard({ template, onSaved }: TemplateCardProps): JSX.Element {
  const [body, setBody] = useState(template.template_body)
  const [subject, setSubject] = useState(template.subject ?? '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [confirmReset, setConfirmReset] = useState(false)
  const isWhatsApp = template.channel === 'whatsapp'
  const variables = template.placeholders ?? []

  const isSms = template.channel === 'sms'
  const dirty = body !== template.template_body || subject !== (template.subject ?? '')

  function insertVariable(variable: string): void {
    const token = `{${variable}}`
    setBody((prev) => (prev && !prev.endsWith(' ') && !prev.endsWith('\n') ? `${prev} ${token}` : `${prev}${token}`))
  }

  async function handleReset(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      const updated = await configApi.resetNotificationTemplate(template.event_type, template.channel)
      onSaved(updated)
      setConfirmReset(false)
      toast.success('Back to the default wording')
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not reset the template.')
    } finally {
      setSaving(false)
    }
  }

  async function handleSave(): Promise<void> {
    if (!dirty || !body.trim()) return
    setSaving(true)
    setError(null)
    try {
      const updated = await configApi.upsertNotificationTemplate(
        template.event_type,
        template.channel,
        { template_body: body, subject: subject || undefined },
      )
      onSaved(updated)
      toast.success('Message template saved')
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not save template.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className={styles.templateCard}>
      <div className={styles.templateHeader}>
        <div>
          <span className={styles.templateEventType}>{template.event_type.replace(/_/g, ' ')}</span>
          <span style={{ marginLeft: 'var(--space-2)', fontSize: 'var(--text-xs)', fontWeight: 700, padding: 'var(--space-0-5) var(--space-2)', borderRadius: 'var(--radius-sm)', background: 'var(--color-surface-muted)', color: 'var(--color-ink-4)' }}>
            {CHANNEL_LABELS[template.channel] ?? template.channel.toUpperCase()}
          </span>
          <span style={{ marginLeft: 'var(--space-2)' }}>
            <SourceBadge source={template.source} />
          </span>
        </div>
      </div>

      {error && <Banner variant="error">{error}</Banner>}

      {template.channel === 'email' && (
        <Field
          label="Subject"
          name={`subject-${template.event_type}-${template.channel}`}
          optional
          value={subject}
          onChange={(e) => setSubject(e.target.value)}
        />
      )}

      {isWhatsApp && (
        <p style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)', margin: '0 0 var(--space-2)' }}>
          WhatsApp sends templates Meta has approved. Enter the name of an approved template; its wording is set in Meta.
        </p>
      )}

      <Field
        label={isWhatsApp ? 'Meta template name' : 'Message body'}
        name={`template_body_${template.event_type}_${template.channel}`}
        multiline={!isWhatsApp}
        rows={5}
        value={body}
        onChange={(e) => setBody(e.target.value)}
        placeholder={isWhatsApp ? 'approved_template_name' : 'Use {name} for a value this message provides'}
        helper={isSms ? <SmsCounter text={body} /> : undefined}
      />

      {!isWhatsApp && variables.length > 0 && (
        <div className={waStyles.varRow}>
          <span className={waStyles.varLabel}>Insert variable:</span>
          {variables.map((v) => (
            <Chip key={v} onClick={() => insertVariable(v)}>
              + {`{${v}}`}
            </Chip>
          ))}
        </div>
      )}

      <div className={waStyles.cardActions}>
        {template.source === 'tenant' && !dirty && (
          <Button variant="ghost" size="sm" disabled={saving} onClick={() => setConfirmReset(true)}>
            Reset to default
          </Button>
        )}
        {dirty && (
          <Button
            variant="ghost"
            size="sm"
            disabled={saving}
            onClick={() => {
              setBody(template.template_body)
              setSubject(template.subject ?? '')
              setError(null)
            }}
          >
            Discard
          </Button>
        )}
        <Button
          variant="primary"
          size="sm"
          loading={saving}
          disabled={!dirty || !body.trim()}
          onClick={() => void handleSave()}
        >
          Save template
        </Button>
      </div>
      <ConfirmDialog
        open={confirmReset}
        title="Go back to the default wording?"
        confirmLabel="Reset to default"
        cancelLabel="Keep mine"
        undo="You can write your own again at any time."
        busy={saving}
        error={error}
        onConfirm={() => void handleReset()}
        onCancel={() => setConfirmReset(false)}
      >
        Your customers will get {template.default_source === 'platform' ? "ShipX's default" : 'the built-in'} message for this
        event: <em>{template.default_body}</em>
      </ConfirmDialog>
    </div>
  )
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

export function NotificationTemplates(): JSX.Element {
  const qc = useQueryClient()
  const { hasFeature } = useQuota()
  const canCustomiseTemplates = hasFeature('custom_notification_templates')
  const [selectedChannel, setSelectedChannel] = useState<string>('sms')

  const { data: templates = [], isLoading: loading, error: loadError } = useQuery({
    queryKey: configKeys.notifications(),
    queryFn: () => configApi.listNotificationTemplates(),
    staleTime: STALE_5_MIN,
    enabled: canCustomiseTemplates,
  })

  const error = loadError
    ? loadError instanceof ApiError
      ? loadError.message
      : 'Could not load templates.'
    : null

  // The PUT response carries the saved template, so write it straight into the
  // cache for an immediate frame. api/cacheInvalidation.ts also invalidates
  // configKeys.all for /v1/tenant/notification-templates, which reconciles
  // against the server right after — this just avoids a visible round-trip.
  function handleSaved(updated: NotificationTemplate): void {
    qc.setQueryData<NotificationTemplate[]>(configKeys.notifications(), (prev) =>
      (prev ?? []).map((t) =>
        t.event_type === updated.event_type && t.channel === updated.channel ? updated : t,
      ),
    )
  }

  const channels = useMemo(() => {
    const present = new Set(templates.map((t) => t.channel))
    const ordered: string[] = CHANNEL_ORDER.filter((c) => present.has(c))
    for (const c of present) {
      if (!ordered.includes(c)) ordered.push(c)
    }
    return ordered
  }, [templates])

  const activeChannel = channels.includes(selectedChannel) ? selectedChannel : (channels[0] ?? 'sms')

  const visibleTemplates = useMemo(
    () => templates.filter((t) => t.channel === activeChannel),
    [templates, activeChannel],
  )

  return (
    <div>
      <PageHeader
        title="Notification templates"
        meta="Customise SMS, WhatsApp, and Email messages sent to customers."
      />

      {!canCustomiseTemplates ? (
        <FeatureGate
          feature="custom_notification_templates"
          requiredTier="business"
          title="Custom Notification Templates"
          description="Tailor every SMS, WhatsApp, and email alert with your own wording, tone, and dynamic shipment variables."
          benefits={[
            'Edit SMS, WhatsApp, and email copy per lifecycle event',
            'Live WhatsApp preview and SMS segment cost counter',
            'Insert dynamic variables like invoice number and tracking link',
          ]}
        >
          {null}
        </FeatureGate>
      ) : (
        <>
      {error && <div className={styles.banner}><Banner variant="error">{error}</Banner></div>}
      {loading && <LinesSkeleton label="Loading templates" />}

      {!loading && templates.length === 0 && (
        <EmptyState
          title="No notification templates"
          body="ShipX sends no messages you can reword yet."
        />
      )}

      {!loading && channels.length > 0 && (
        <>
          <div className={waStyles.tabsWrap}>
            <Tabs
              active={activeChannel}
              onChange={setSelectedChannel}
              items={channels.map((ch) => ({
                key: ch,
                label: CHANNEL_LABELS[ch] ?? ch.toUpperCase(),
                count: templates.filter((t) => t.channel === ch).length,
              }))}
            />
          </div>

          {visibleTemplates.map((t) => (
            <TemplateCard
              key={`${t.event_type}-${t.channel}-${t.template_body}-${t.subject ?? ''}`}
              template={t}
              onSaved={handleSaved}
            />
          ))}
        </>
      )}
        </>
      )}
    </div>
  )
}
