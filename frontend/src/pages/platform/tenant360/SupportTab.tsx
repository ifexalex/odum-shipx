/**
 * Tenant 360 Support tab (platform audit Phase 2b, C-10): internal notes, the tenant's contacts, and its support
 * (impersonation) sessions.
 *
 * Notes are for platform staff only; the tenant never sees them. Anyone with the support permission can add and pin a
 * note; only its author or a platform owner can delete it (the API enforces the same). One contact can be primary: it
 * becomes the "Primary contact" in the page header.
 */
import { useQueryClient } from '@tanstack/react-query'
import { useState, type JSX } from 'react'
import { ApiError } from '../../../api/client'
import { platformTenantKeys } from '../../../api/keys'
import {
  platformApi,
  type TenantContact,
  type TenantContactInput,
  type TenantContactRole,
  type TenantNote,
} from '../../../api/tenantManagement'
import {
  Badge,
  Banner,
  Button,
  Card,
  CheckboxField,
  ConfirmDialog,
  EmptyState,
  Field,
  LinesSkeleton,
  Modal,
  Mono,
  Select,
  Table,
} from '../../../design/components'
import { toast } from '../../../design/toast'
import {
  usePlatformImpersonationSessions,
  usePlatformSupportSessionAccess,
  usePlatformTenantContacts,
  usePlatformTenantNotes,
} from '../../../hooks/usePlatformTenants'
import { useCanPlatform, usePlatformMe } from '../../../hooks/usePlatformSecurity'
import { formatDateTime } from '../../../lib/format'
import { SectionHead } from '../../../shell/SectionHead'
import styles from '../admin.module.css'

function message(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback
}

// ---------------------------------------------------------------------------
// Notes
// ---------------------------------------------------------------------------

function NotesCard({ tenantId, canWrite }: { tenantId: string; canWrite: boolean }): JSX.Element {
  const qc = useQueryClient()
  const { data: me } = usePlatformMe()
  const { data: notes = [], isLoading, error } = usePlatformTenantNotes(tenantId)
  const [body, setBody] = useState('')
  const [pinned, setPinned] = useState(false)
  const [saving, setSaving] = useState(false)
  const [saveError, setSaveError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState<TenantNote | null>(null)
  const [busyId, setBusyId] = useState<string | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)

  const refresh = () => qc.invalidateQueries({ queryKey: platformTenantKeys.notes(tenantId) })

  async function handleAdd(): Promise<void> {
    setSaving(true)
    setSaveError(null)
    try {
      await platformApi.addTenantNote(tenantId, { body: body.trim(), pinned })
      setBody('')
      setPinned(false)
      await refresh()
      toast.success('Note added')
    } catch (err) {
      setSaveError(message(err, 'Could not save the note.'))
    } finally {
      setSaving(false)
    }
  }

  async function togglePin(note: TenantNote): Promise<void> {
    setBusyId(note.id)
    try {
      await platformApi.updateTenantNote(tenantId, note.id, { pinned: !note.pinned })
      await refresh()
    } catch (err) {
      toast.error('Could not change the pin', message(err, 'Try again.'))
    } finally {
      setBusyId(null)
    }
  }

  async function handleDelete(): Promise<void> {
    if (!deleting) return
    setBusyId(deleting.id)
    setDeleteError(null)
    try {
      await platformApi.deleteTenantNote(tenantId, deleting.id)
      await refresh()
      setDeleting(null)
      toast.success('Note deleted')
    } catch (err) {
      setDeleteError(message(err, 'Could not delete the note.'))
    } finally {
      setBusyId(null)
    }
  }

  const mayDelete = (note: TenantNote) => canWrite && (note.author_id === me?.id || me?.role === 'owner')

  return (
    <Card padding="default">
      <SectionHead title="Internal notes" sub="Platform staff only. The tenant never sees these." />
      {canWrite && (
        <div style={{ marginTop: 'var(--space-3)', display: 'grid', gap: 'var(--space-3)' }}>
          {saveError && <Banner variant="error">{saveError}</Banner>}
          <Field
            label="New note"
            name="tenant_note"
            multiline
            rows={3}
            placeholder="Context for whoever picks this tenant up next: promises made, quirks, open questions…"
            value={body}
            onChange={(e) => setBody(e.target.value)}
          />
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 'var(--space-3)', flexWrap: 'wrap' }}>
            <CheckboxField label="Pin to the top" checked={pinned} onChange={setPinned} />
            <Button variant="primary" size="sm" loading={saving} disabled={!body.trim()} onClick={() => void handleAdd()}>
              Add note
            </Button>
          </div>
        </div>
      )}
      {error && <div style={{ marginTop: 'var(--space-3)' }}><Banner variant="error">{message(error, 'Could not load notes.')}</Banner></div>}
      {isLoading ? (
        <LinesSkeleton label="Loading notes" />
      ) : notes.length === 0 ? (
        <EmptyState compact title="No notes yet" />
      ) : (
        <ul style={{ listStyle: 'none', margin: 'var(--space-4) 0 0', padding: 0, display: 'grid', gap: 'var(--space-3)' }}>
          {notes.map((n) => (
            <li key={n.id} style={{ padding: 'var(--space-3)', border: '1px solid var(--color-line-soft)', borderRadius: 'var(--radius-md)' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 'var(--space-2)', flexWrap: 'wrap' }}>
                <span style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)', fontWeight: 600 }}>
                  {n.pinned && <Badge variant="info" size="sm" dot={false}>Pinned</Badge>}
                  {n.author_name ?? 'Platform admin'} · {formatDateTime(n.created_at)}
                </span>
                {canWrite && (
                  <span style={{ display: 'flex', gap: 'var(--space-1)' }}>
                    <Button variant="ghost" size="sm" loading={busyId === n.id && !deleting} onClick={() => void togglePin(n)}>
                      {n.pinned ? 'Unpin' : 'Pin'}
                    </Button>
                    {mayDelete(n) && (
                      <Button variant="danger-ghost" size="sm" onClick={() => setDeleting(n)}>
                        Delete
                      </Button>
                    )}
                  </span>
                )}
              </div>
              <p style={{ margin: 'var(--space-2) 0 0', fontSize: 'var(--text-sm)', whiteSpace: 'pre-wrap' }}>{n.body}</p>
            </li>
          ))}
        </ul>
      )}
      <ConfirmDialog
        open={deleting !== null}
        title="Delete this note?"
        confirmLabel="Delete note"
        undo={false}
        busy={busyId !== null}
        error={deleteError}
        onConfirm={() => void handleDelete()}
        onCancel={() => {
          setDeleting(null)
          setDeleteError(null)
        }}
      >
        The note is removed for every platform admin. The audit log keeps a record that it existed, not its text.
      </ConfirmDialog>
    </Card>
  )
}

// ---------------------------------------------------------------------------
// Contacts
// ---------------------------------------------------------------------------

const CONTACT_ROLES: { value: TenantContactRole; label: string }[] = [
  { value: 'owner', label: 'Owner' },
  { value: 'billing', label: 'Billing' },
  { value: 'technical', label: 'Technical' },
  { value: 'operations', label: 'Operations' },
  { value: 'other', label: 'Other' },
]

const ROLE_LABEL = Object.fromEntries(CONTACT_ROLES.map((r) => [r.value, r.label])) as Record<TenantContactRole, string>

interface ContactModalProps {
  tenantId: string
  contact: TenantContact | null
  onClose: () => void
  onSaved: () => void
}

function ContactModal({ tenantId, contact, onClose, onSaved }: ContactModalProps): JSX.Element {
  const [name, setName] = useState(contact?.name ?? '')
  const [role, setRole] = useState<TenantContactRole>(contact?.role ?? 'owner')
  const [email, setEmail] = useState(contact?.email ?? '')
  const [phone, setPhone] = useState(contact?.phone ?? '')
  const [isPrimary, setIsPrimary] = useState(contact?.is_primary ?? false)
  const [notes, setNotes] = useState(contact?.notes ?? '')
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const canSave = name.trim() !== '' && (email.trim() !== '' || phone.trim() !== '')

  async function handleSave(): Promise<void> {
    setSaving(true)
    setError(null)
    const body: TenantContactInput = {
      name: name.trim(),
      role,
      email: email.trim(),
      phone: phone.trim(),
      is_primary: isPrimary,
      notes: notes.trim(),
    }
    // An edit sends only what changed, so the audit row names exactly the fields the admin touched.
    const changes = contact
      ? (Object.fromEntries(
          Object.entries(body).filter(([key, value]) => (contact[key as keyof TenantContactInput] ?? '') !== (value ?? '')),
        ) as Partial<TenantContactInput>)
      : body
    if (contact && Object.keys(changes).length === 0) {
      setSaving(false)
      onClose()
      return
    }
    try {
      if (contact) await platformApi.updateTenantContact(tenantId, contact.id, changes)
      else await platformApi.addTenantContact(tenantId, body)
      toast.success(contact ? 'Contact updated' : 'Contact added', body.name)
      onSaved()
    } catch (err) {
      setError(message(err, 'Could not save the contact.'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Modal open onClose={onClose} title={contact ? `Edit ${contact.name}` : 'Add a contact'} size="sm">
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && <Banner variant="error">{error}</Banner>}
        <Field label="Name" name="contact_name" required value={name} onChange={(e) => setName(e.target.value)} />
        <Select label="Role" value={role} onChange={(e) => setRole(e.target.value as TenantContactRole)}>
          {CONTACT_ROLES.map((r) => (
            <option key={r.value} value={r.value}>
              {r.label}
            </option>
          ))}
        </Select>
        <Field label="Email" name="contact_email" type="email" optional value={email} onChange={(e) => setEmail(e.target.value)} />
        <Field
          label="Phone"
          name="contact_phone"
          type="tel"
          optional
          helper="An email or a phone number is required."
          value={phone}
          onChange={(e) => setPhone(e.target.value)}
        />
        <Field label="Notes" name="contact_notes" optional multiline rows={2} value={notes} onChange={(e) => setNotes(e.target.value)} />
        <CheckboxField
          label="Primary contact"
          hint="Shown in the page header. Marking this one unmarks the current primary contact."
          checked={isPrimary}
          onChange={setIsPrimary}
        />
        <div className={styles.modalActions}>
          <Button variant="ghost" onClick={onClose} disabled={saving}>
            Cancel
          </Button>
          <Button variant="primary" loading={saving} disabled={!canSave} onClick={() => void handleSave()}>
            {contact ? 'Save contact' : 'Add contact'}
          </Button>
        </div>
      </div>
    </Modal>
  )
}

function ContactsCard({ tenantId, canWrite }: { tenantId: string; canWrite: boolean }): JSX.Element {
  const qc = useQueryClient()
  const { data: contacts = [], isLoading, error } = usePlatformTenantContacts(tenantId)
  const [editing, setEditing] = useState<TenantContact | 'new' | null>(null)
  const [removing, setRemoving] = useState<TenantContact | null>(null)
  const [busy, setBusy] = useState(false)
  const [removeError, setRemoveError] = useState<string | null>(null)

  // The primary contact also shows in the page header, which reads the summary.
  const refresh = () => qc.invalidateQueries({ queryKey: platformTenantKeys.all })

  async function handleRemove(): Promise<void> {
    if (!removing) return
    setBusy(true)
    setRemoveError(null)
    try {
      await platformApi.removeTenantContact(tenantId, removing.id)
      await refresh()
      toast.success('Contact removed', removing.name)
      setRemoving(null)
    } catch (err) {
      setRemoveError(message(err, 'Could not remove the contact.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Card padding="none">
      <div className={styles.cardHeader} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 'var(--space-3)' }}>
        <SectionHead title="Contacts" sub="The people you deal with at this tenant" />
        {canWrite && (
          <Button variant="secondary" size="sm" icon="plus" onClick={() => setEditing('new')}>
            Add contact
          </Button>
        )}
      </div>
      {error && <div style={{ padding: 'var(--space-3) var(--space-5)' }}><Banner variant="error">{message(error, 'Could not load contacts.')}</Banner></div>}
      <Table
        columns={[{ title: 'Name' }, { title: 'Role' }, { title: 'Email' }, { title: 'Phone' }, ...(canWrite ? [{ title: '', align: 'right' as const }] : [])]}
        rows={contacts.map((c) => ({
          cells: [
            <span key="n" style={{ display: 'flex', alignItems: 'center', gap: 'var(--space-2)' }}>
              {c.name}
              {c.is_primary && <Badge variant="success" size="sm" dot={false}>Primary</Badge>}
            </span>,
            <span key="r">{ROLE_LABEL[c.role]}</span>,
            <span key="e">{c.email ?? '—'}</span>,
            <Mono key="p">{c.phone ?? '—'}</Mono>,
            ...(canWrite
              ? [
                  <span key="a" style={{ display: 'flex', justifyContent: 'flex-end', gap: 'var(--space-1)' }}>
                    <Button variant="ghost" size="sm" aria-label={`Edit ${c.name}`} onClick={() => setEditing(c)}>
                      Edit
                    </Button>
                    <Button variant="danger-ghost" size="sm" aria-label={`Remove ${c.name}`} onClick={() => setRemoving(c)}>
                      Remove
                    </Button>
                  </span>,
                ]
              : []),
          ],
        }))}
        emptyState={isLoading ? <LinesSkeleton label="Loading contacts" /> : <EmptyState compact title="No contacts recorded" />}
      />
      {editing && (
        <ContactModal
          tenantId={tenantId}
          contact={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null)
            void refresh()
          }}
        />
      )}
      <ConfirmDialog
        open={removing !== null}
        title={`Remove ${removing?.name ?? 'this contact'}?`}
        confirmLabel="Remove contact"
        undo="Add them again if this was a mistake."
        busy={busy}
        error={removeError}
        onConfirm={() => void handleRemove()}
        onCancel={() => {
          setRemoving(null)
          setRemoveError(null)
        }}
      >
        Their details are deleted from ShipX.
      </ConfirmDialog>
    </Card>
  )
}

// ---------------------------------------------------------------------------
// Support sessions
// ---------------------------------------------------------------------------

/** Every request a support session made, oldest first: method, route (ids hidden), status (impersonation audit IM-09). */
function SessionAccessModal({ sessionId, onClose }: { sessionId: string; onClose: () => void }): JSX.Element {
  const { data: entries = [], isLoading, error } = usePlatformSupportSessionAccess(sessionId)
  return (
    <Modal open onClose={onClose} title="Pages opened in this session" size="lg">
      {error && <Banner variant="error">{message(error, 'Could not load what the session opened.')}</Banner>}
      <Table
        columns={[{ title: 'Time', type: 'date' }, { title: 'Request' }, { title: 'Result', type: 'status' }]}
        rows={entries.map((e) => ({
          cells: [
            <Mono key="t">{formatDateTime(e.created_at)}</Mono>,
            <Mono key="r">
              {e.method} {e.route}
            </Mono>,
            <Badge key="s" variant={e.status < 400 ? 'success' : 'warning'} size="sm">
              {e.status}
            </Badge>,
          ],
        }))}
        emptyState={
          isLoading ? <LinesSkeleton label="Loading pages" /> : <EmptyState compact title="Nothing was opened in this session" />
        }
      />
    </Modal>
  )
}

function SessionsCard({ tenantId }: { tenantId: string }): JSX.Element {
  const { data: sessions = [], isLoading, error } = usePlatformImpersonationSessions(tenantId)
  const [viewing, setViewing] = useState<string | null>(null)
  return (
    <Card padding="none">
      <div className={styles.cardHeader}>
        <SectionHead title="Support sessions" sub="Read-only impersonation of this tenant, newest first" />
      </div>
      {error && <div style={{ padding: 'var(--space-3) var(--space-5)' }}><Banner variant="error">{message(error, 'Could not load sessions.')}</Banner></div>}
      <Table
        columns={[
          { title: 'Platform admin' },
          { title: 'Reason' },
          { title: 'Started', type: 'date' },
          { title: 'Ended', type: 'date' },
          { title: 'Status', type: 'status' },
        ]}
        rows={sessions.map((s) => ({
          // Opening a session lists the pages it opened (impersonation audit IM-09).
          onOpen: () => setViewing(s.id),
          openLabel: `Show the pages opened in ${s.admin_name ?? 'this admin'}'s session`,
          cells: [
            <span key="a">{s.admin_name ?? 'Unknown admin'}</span>,
            <span key="r">
              {s.reason ?? 'Not recorded'}
              {s.ticket_ref && <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>Ticket {s.ticket_ref}</span>}
            </span>,
            <Mono key="s">{formatDateTime(s.started_at)}</Mono>,
            <Mono key="e">{s.ended_at ? formatDateTime(s.ended_at) : '—'}</Mono>,
            s.active ? (
              <Badge key="st" variant="warning" size="sm">Live</Badge>
            ) : (
              <Badge key="st" variant="neutral" size="sm">{s.end_reason ? s.end_reason.replace(/_/g, ' ') : 'Expired'}</Badge>
            ),
          ],
        }))}
        emptyState={isLoading ? <LinesSkeleton label="Loading sessions" /> : <EmptyState compact title="No support sessions" />}
      />
      {viewing && <SessionAccessModal sessionId={viewing} onClose={() => setViewing(null)} />}
    </Card>
  )
}

export function SupportTab({ tenantId }: { tenantId: string }): JSX.Element {
  const canWrite = useCanPlatform('support')
  return (
    <div style={{ display: 'grid', gap: 'var(--space-4)' }}>
      <NotesCard tenantId={tenantId} canWrite={canWrite} />
      <ContactsCard tenantId={tenantId} canWrite={canWrite} />
      <SessionsCard tenantId={tenantId} />
    </div>
  )
}
