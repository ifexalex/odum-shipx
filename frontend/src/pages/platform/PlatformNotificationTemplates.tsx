/**
 * Settings → Message templates (platform audit Phase 5c, C-35, PA-19, FR-TN-016): ShipX's default wording.
 *
 * Every notification event per channel, with the built-in text and ShipX's default if one is set. A default reaches
 * every tenant that has not written its own wording for that event; **Reset to built-in** removes it. SMS and email
 * use `{name}` variables (the chips list the ones each event provides); WhatsApp sends templates Meta has approved, so
 * its default is a template name. Tenants on a plan without custom templates always get these defaults.
 */
import { useMemo, useState, type JSX } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ApiError } from '../../api/client'
import { platformTemplateKeys } from '../../api/keys'
import { platformTemplatesApi, type PlatformTemplate, type TemplateChannel } from '../../api/platformTemplates'
import { Badge, Banner, Button, Chip, ConfirmDialog, EmptyState, Field, Modal, PageSkeleton, SearchField, Table } from '../../design/components'
import { toast } from '../../design/toast'
import { useCanPlatform } from '../../hooks/usePlatformSecurity'
import { formatDate } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { FilterBar } from '../../shell/FilterBar'
import { ListPage } from '../../shell/ListPage'
import { PageHeader } from '../../shell/PageHeader'

const CHANNELS: { key: TemplateChannel; label: string }[] = [
  { key: 'sms', label: 'SMS' },
  { key: 'email', label: 'Email' },
  { key: 'whatsapp', label: 'WhatsApp' },
]

function eventLabel(event: string): string {
  const words = event.replace(/_/g, ' ')
  return words.charAt(0).toUpperCase() + words.slice(1)
}

function EditTemplateModal({ template, onClose }: { template: PlatformTemplate; onClose: () => void }): JSX.Element {
  const current = template.platform ?? template.built_in
  const [body, setBody] = useState(current.body)
  const [subject, setSubject] = useState(current.subject ?? '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const isWhatsApp = template.channel === 'whatsapp'

  async function save(): Promise<void> {
    setSaving(true)
    setError(null)
    try {
      await platformTemplatesApi.set(template.event_type, template.channel, {
        template_body: body.trim(),
        ...(template.channel === 'email' && subject.trim() ? { subject: subject.trim() } : {}),
      })
      toast.success('Default saved', 'Every tenant without its own wording for this message gets it.')
      onClose()
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'The default was not saved.')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal
      open
      onClose={onClose}
      title={`${eventLabel(template.event_type)} · ${CHANNELS.find((c) => c.key === template.channel)?.label ?? template.channel}`}
      size="lg"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" loading={saving} disabled={!body.trim()} onClick={() => void save()}>
            Save default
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
      {isWhatsApp && (
        <p style={{ marginTop: 0, fontSize: 'var(--text-sm)' }}>
          WhatsApp sends templates Meta has approved. Enter the name of an approved template; its wording and parameters are set in
          Meta.
        </p>
      )}
      {template.channel === 'email' && <Field label="Subject" maxLength={500} value={subject} onChange={(e) => setSubject(e.target.value)} />}
      <Field
        label={isWhatsApp ? 'Meta template name' : 'Message'}
        multiline={!isWhatsApp}
        rows={6}
        maxLength={20000}
        value={body}
        onChange={(e) => setBody(e.target.value)}
      />
      {!isWhatsApp && (
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-2)', alignItems: 'center' }}>
          <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>Insert:</span>
          {template.placeholders.map((v) => (
            <Chip key={v} onClick={() => setBody((b) => `${b}${b && !b.endsWith(' ') ? ' ' : ''}{${v}}`)}>
              + {`{${v}}`}
            </Chip>
          ))}
        </div>
      )}
      <p style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)', marginBottom: 0 }}>
        Built in: <em>{template.built_in.body}</em>
      </p>
    </Modal>
  )
}

export function PlatformNotificationTemplates(): JSX.Element {
  const canEdit = useCanPlatform('settings')
  const [channel, setChannel] = useState<TemplateChannel>('sms')
  const [search, setSearch] = useState('')
  const [editing, setEditing] = useState<PlatformTemplate | null>(null)
  const [resetting, setResetting] = useState<PlatformTemplate | null>(null)
  const [busy, setBusy] = useState(false)
  const [resetError, setResetError] = useState<string | null>(null)
  const query = useQuery({ queryKey: platformTemplateKeys.list(), queryFn: () => platformTemplatesApi.list(), staleTime: STALE_30S })
  const all = useMemo(() => query.data ?? [], [query.data])
  const visible = useMemo(() => {
    const q = search.trim().toLowerCase()
    return all.filter((t) => t.channel === channel && (!q || t.event_type.includes(q.replace(/ /g, '_'))))
  }, [all, channel, search])

  if (query.isLoading) return <PageSkeleton kind="list" label="Loading message templates" />
  const error = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load the templates.') : null

  async function reset(): Promise<void> {
    if (!resetting) return
    setBusy(true)
    setResetError(null)
    try {
      await platformTemplatesApi.reset(resetting.event_type, resetting.channel)
      toast.success('Back to the built-in wording')
      setResetting(null)
    } catch (err) {
      setResetError(err instanceof ApiError ? err.message : 'The default was not reset.')
    } finally {
      setBusy(false)
    }
  }

  return (
    <ListPage
      header={
        <PageHeader
          title="Message templates"
          meta="ShipX's default wording for each message. Tenants get it until they write their own."
        />
      }
      notices={error ? <Banner variant="error">{error}</Banner> : undefined}
      filters={
        <FilterBar
          label="Filter message templates"
          status={
            <>
              {CHANNELS.map((c) => (
                <Chip key={c.key} active={channel === c.key} onClick={() => setChannel(c.key)}>
                  {c.label} <span style={{ opacity: 0.6 }}>{all.filter((t) => t.channel === c.key && t.platform).length} set</span>
                </Chip>
              ))}
            </>
          }
          search={<SearchField label="Search messages" placeholder="Search by event…" value={search} onChange={setSearch} />}
        />
      }
    >
      <Table
        columns={[{ title: 'Message' }, { title: 'Wording tenants get by default' }, { title: 'Source' }, { title: 'Actions', align: 'right' }]}
        rows={visible.map((t) => ({
          cells: [
            <span key="e" style={{ fontWeight: 600 }}>
              {eventLabel(t.event_type)}
            </span>,
            <span key="b" style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-2)' }} title={(t.platform ?? t.built_in).body}>
              {(t.platform ?? t.built_in).subject ? <strong>{(t.platform ?? t.built_in).subject} · </strong> : null}
              {(t.platform ?? t.built_in).body.length > 140 ? `${(t.platform ?? t.built_in).body.slice(0, 140)}…` : (t.platform ?? t.built_in).body}
            </span>,
            t.platform ? (
              <span key="s">
                <Badge variant="info" size="sm" dot={false}>
                  ShipX default
                </Badge>
                <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-4)' }}>
                  {formatDate(t.platform.updated_at)}
                  {t.platform.updated_by_name ? ` · ${t.platform.updated_by_name}` : ''}
                </span>
              </span>
            ) : (
              <Badge key="s" variant="neutral" size="sm" dot={false}>
                Built in
              </Badge>
            ),
            canEdit ? (
              <span key="a" style={{ display: 'inline-flex', gap: 'var(--space-2)' }}>
                {t.platform && (
                  <Button size="sm" variant="ghost" onClick={() => setResetting(t)}>
                    Reset to built-in
                  </Button>
                )}
                <Button size="sm" variant="secondary" icon="edit" onClick={() => setEditing(t)}>
                  Edit
                </Button>
              </span>
            ) : (
              ''
            ),
          ],
        }))}
        emptyState={<EmptyState compact title="No messages match" icon="bell" />}
      />
      {editing && <EditTemplateModal template={editing} onClose={() => setEditing(null)} />}
      <ConfirmDialog
        open={resetting !== null}
        title="Go back to the built-in wording?"
        confirmLabel="Reset to built-in"
        cancelLabel="Keep the default"
        undo="You can set a default again at any time."
        busy={busy}
        error={resetError}
        onConfirm={() => void reset()}
        onCancel={() => setResetting(null)}
      >
        Tenants without their own wording will get: <em>{resetting?.built_in.body}</em>
      </ConfirmDialog>
    </ListPage>
  )
}
