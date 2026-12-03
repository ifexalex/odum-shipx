/**
 * Shipping-company onboarding queue (platform admin).
 *
 * These are LEADS from logistics companies that submitted the public
 * `/get-started` form (POST /v1/onboarding-requests) — not customers, and not
 * tenants yet: no account exists until an admin provisions one. The admin can
 * mark a lead contacted, reject it (with a reason), or **Provision**, which
 * hands the lead to CreateTenantPage pre-filled; creating the tenant there links
 * it back and flips the lead to `provisioned`.
 *
 * Platform audit Phase 5b (C-27): a pipeline. The stat row shows open leads per stage with how long they have sat there
 * (median days, and how many have no owner; each one filters the list) and, for the last 90 days, the conversion rate
 * and median days to provision. Each lead shows its owner and its age in its stage. Opening one lets an admin set the
 * owner and the next step, add a note (the team's notes are kept apart from the lead's own message) and see the stages
 * it has been through.
 */
import { useMemo, useState, type JSX } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  platformApi,
  type OnboardingRequest,
  type OnboardingRequestDetail,
  type OnboardingRequestStatus,
} from '../../api/tenantManagement'
import {
  useOnboardingPipeline,
  useOnboardingRequest,
  useOnboardingRequests,
  useUpdateOnboardingRequest,
} from '../../hooks/useOnboardingRequests'
import { usePlatformAdmins } from '../../hooks/usePlatformSecurity'
import { ApiError } from '../../api/client'
import { Banner, Button, Chip, Field, Kvp, LinesSkeleton, Modal, SearchField, Select, StatCard, StatusBadge, Table, EmptyState } from '../../design/components'
import { toast } from '../../design/toast'
import { formatDate, formatDateTime } from '../../lib/format'
import { statusLabel, statusesOf } from '../../design/status'
import { FilterBar } from '../../shell/FilterBar'
import { ListPage, StatRow } from '../../shell/ListPage'
import { PageHeader } from '../../shell/PageHeader'

// Leads still worth acting on — a terminal lead (rejected/provisioned) shows no
// row actions.
const OPEN_STATUSES: OnboardingRequestStatus[] = ['new', 'contacted', 'approved']

/** "3 h", "4 d": how long a lead has sat in its stage. */
function ageText(hours: number | undefined): string {
  if (hours === undefined) return '—'
  return hours < 48 ? `${Math.round(hours)} h` : `${Math.round(hours / 24)} d`
}

/** Owner, next step, the team's notes and the stage history of one lead (platform audit Phase 5b). */
function LeadPipelinePanel({ id }: { id: string }): JSX.Element {
  const detail = useOnboardingRequest(id)
  if (!detail.data) return <LinesSkeleton label="Loading the pipeline details" />
  // Keyed on the saved next step, so the field starts from it again after a save or a reload.
  return <LeadPipelineForm key={`${id}:${detail.data.next_step ?? ''}`} lead={detail.data} onNoteAdded={() => void detail.refetch()} />
}

function LeadPipelineForm({ lead, onNoteAdded }: { lead: OnboardingRequestDetail; onNoteAdded: () => void }): JSX.Element {
  const id = lead.id
  const { data: admins } = usePlatformAdmins()
  const update = useUpdateOnboardingRequest()
  const [nextStep, setNextStep] = useState(lead.next_step ?? '')
  const [note, setNote] = useState('')
  const [adding, setAdding] = useState(false)

  function save(body: { owner_id?: string | null; next_step?: string | null }, done: string): void {
    update.mutate(
      { id, ...body },
      {
        onSuccess: () => toast.success(done),
        onError: (err) => toast.error('Not saved', err.message),
      },
    )
  }

  async function addNote(): Promise<void> {
    setAdding(true)
    try {
      await platformApi.addOnboardingNote(id, note.trim())
      setNote('')
      toast.success('Note added')
      onNoteAdded()
    } catch (err) {
      toast.error('Note not added', err instanceof ApiError ? err.message : 'Try again.')
    } finally {
      setAdding(false)
    }
  }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)', borderTop: '1px solid var(--color-line-soft)', paddingTop: 'var(--space-3)' }}>
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(200px, 1fr))', gap: 'var(--space-3)', alignItems: 'end' }}>
        <Select
          label="Owner"
          value={lead.owner_id ?? ''}
          onChange={(e) => save({ owner_id: e.target.value || null }, e.target.value ? 'Owner set' : 'Owner removed')}
        >
          <option value="">No owner</option>
          {(admins ?? [])
            .filter((a) => a.status === 'active')
            .map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
        </Select>
        <div style={{ display: 'flex', gap: 'var(--space-2)', alignItems: 'end' }}>
          <Field label="Next step" maxLength={300} value={nextStep} onChange={(e) => setNextStep(e.target.value)} />
          <Button
            variant="secondary"
            size="sm"
            disabled={nextStep.trim() === (lead.next_step ?? '')}
            onClick={() => save({ next_step: nextStep.trim() || null }, 'Next step saved')}
          >
            Save
          </Button>
        </div>
      </div>
      <div>
        <div style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ink-4)', marginBottom: 'var(--space-1)' }}>
          Stages
        </div>
        <ol style={{ margin: 0, paddingLeft: 'var(--space-5)', fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
          {lead.stages.map((stage) => (
            <li key={`${stage.status}-${stage.entered_at}`}>
              {statusLabel('onboardingRequest', stage.status)} from {formatDateTime(stage.entered_at)}
              {stage.left_at ? ` to ${formatDateTime(stage.left_at)}` : ' (now)'}
            </li>
          ))}
        </ol>
      </div>
      <div>
        <Field label="Add a note" multiline rows={2} maxLength={2000} value={note} onChange={(e) => setNote(e.target.value)} />
        <Button variant="secondary" size="sm" loading={adding} disabled={!note.trim()} onClick={() => void addNote()}>
          Add note
        </Button>
        <ul style={{ listStyle: 'none', margin: 'var(--space-3) 0 0', padding: 0, display: 'grid', gap: 'var(--space-2)' }}>
          {lead.team_notes.map((n) => (
            <li key={n.id} style={{ fontSize: 'var(--text-sm)' }}>
              <span style={{ display: 'block', fontSize: 'var(--text-xs)', color: 'var(--color-ink-4)' }}>
                {n.author_name ?? 'A former admin'} · {formatDateTime(n.created_at)}
              </span>
              <span style={{ whiteSpace: 'pre-wrap' }}>{n.body}</span>
            </li>
          ))}
        </ul>
      </div>
    </div>
  )
}

export function OnboardingRequests(): JSX.Element {
  const navigate = useNavigate()
  const [statusFilter, setStatusFilter] = useState<OnboardingRequestStatus | null>(null)
  const [query, setQuery] = useState('')
  const [viewing, setViewing] = useState<OnboardingRequest | null>(null)
  const { data, isLoading: loading, error } = useOnboardingRequests()
  const { data: pipeline } = useOnboardingPipeline()
  const updateRequest = useUpdateOnboardingRequest()

  const requests = useMemo(() => data ?? [], [data])

  const counts = useMemo(() => {
    const map: Record<OnboardingRequestStatus, number> = {
      new: 0,
      contacted: 0,
      approved: 0,
      rejected: 0,
      provisioned: 0,
    }
    for (const r of requests) map[r.status] += 1
    return map
  }, [requests])

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase()
    return requests.filter((r) => {
      if (statusFilter && r.status !== statusFilter) return false
      if (!q) return true
      return (
        r.company_name.toLowerCase().includes(q) ||
        r.contact_name.toLowerCase().includes(q) ||
        r.contact_email.toLowerCase().includes(q) ||
        r.origin_country.toLowerCase().includes(q) ||
        r.destination_country.toLowerCase().includes(q) ||
        (r.notes ?? '').toLowerCase().includes(q)
      )
    })
  }, [requests, statusFilter, query])

  const pendingCount = counts.new + counts.contacted + counts.approved

  // Reject flow — capture a reason before patching.
  const [rejecting, setRejecting] = useState<OnboardingRequest | null>(null)
  const [rejectReason, setRejectReason] = useState('')

  function markContacted(req: OnboardingRequest): void {
    updateRequest.mutate({ id: req.id, status: 'contacted' })
  }

  function provision(req: OnboardingRequest): void {
    navigate('/platform/tenants/new', { state: { lead: req } })
  }

  function confirmReject(): void {
    if (!rejecting) return
    updateRequest.mutate(
      { id: rejecting.id, status: 'rejected', ...(rejectReason.trim() ? { rejection_reason: rejectReason.trim() } : {}) },
      {
        onSuccess: () => {
          setRejecting(null)
          setRejectReason('')
        },
      },
    )
  }

  return (
    <>
      <ListPage
        header={
          <PageHeader
            title="Onboarding requests"
            meta={[
              'Shipping companies requesting to onboard onto ShipX.',
              pendingCount > 0 && `${pendingCount} awaiting action`,
            ]}
          />
        }
        notices={
          <>
            {error && <Banner variant="error">{error.message}</Banner>}
            {updateRequest.isError && (
              <Banner variant="error" title="Could not update the request">
                {updateRequest.error.message}
              </Banner>
            )}
          </>
        }
        stats={
          pipeline ? (
            <StatRow>
              {pipeline.stages.map((stage) => (
                <StatCard
                  key={stage.status}
                  label={statusLabel('onboardingRequest', stage.status)}
                  value={String(stage.open)}
                  sublabel={[
                    stage.median_days_in_stage !== null ? `median ${stage.median_days_in_stage} d here` : null,
                    stage.unowned ? `${stage.unowned} without an owner` : null,
                  ]
                    .filter(Boolean)
                    .join(' · ') || 'none waiting'}
                  selected={statusFilter === stage.status}
                  onSelect={() => setStatusFilter(statusFilter === stage.status ? null : stage.status)}
                />
              ))}
              <StatCard
                label={`Conversion, ${pipeline.window_days} days`}
                value={pipeline.conversion_rate === null ? '—' : `${pipeline.conversion_rate}%`}
                sublabel={`${pipeline.provisioned} provisioned · ${pipeline.rejected} rejected · ${pipeline.received} received${
                  pipeline.median_days_to_provision !== null ? ` · median ${pipeline.median_days_to_provision} d to provision` : ''
                }`}
              />
            </StatRow>
          ) : undefined
        }
        filters={
          <FilterBar
            label="Filter onboarding requests"
            status={
              <>
                <Chip active={statusFilter === null} onClick={() => setStatusFilter(null)}>
                  All{' '}
                  {requests.length > 0 && <span style={{ opacity: 0.6 }}>{requests.length}</span>}
                </Chip>
                {statusesOf('onboardingRequest').map((status) => (
                  <Chip
                    key={status}
                    active={statusFilter === status}
                    onClick={() => setStatusFilter(statusFilter === status ? null : status)}
                  >
                    {statusLabel('onboardingRequest', status)}{' '}
                    <span style={{ opacity: 0.6 }}>{counts[status]}</span>
                  </Chip>
                ))}
              </>
            }
            search={
              <SearchField
                label="Search onboarding requests"
                placeholder="Company, contact, route, or notes…"
                value={query}
                onChange={setQuery}
              />
            }
          />
        }
      >
        <Table
          columns={[
            { title: 'Company' },
            { title: 'Contact' },
            { title: 'Route' },
            { title: 'Volume (CBM)', type: 'number' },
            { title: 'Status', type: 'status' },
            { title: 'Owner' },
            { title: 'In stage' },
            { title: 'Received', type: 'date' },
            { title: '', type: 'action', width: '280px' },
          ]}
          rows={visible.map((r) => ({
            onOpen: () => setViewing(r),
            openLabel: `Inspect ${r.company_name}`,
            cells: [
              <div key="company" style={{ minWidth: 0 }}>
                <div style={{ fontWeight: 600, fontSize: 'var(--text-sm)' }}>{r.company_name}</div>
                {r.notes && (
                  <div
                    style={{
                      fontSize: 'var(--text-xs)',
                      color: 'var(--color-ink-4)',
                      maxWidth: 260,
                    }}
                    title={r.notes}
                  >
                    {r.notes.length > 60 ? `${r.notes.slice(0, 60)}…` : r.notes}
                  </div>
                )}
                {r.status === 'rejected' && r.rejection_reason && (
                  <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-error)' }}>
                    Rejected: {r.rejection_reason}
                  </div>
                )}
              </div>,
              <div key="contact" style={{ fontSize: 'var(--text-xs)' }}>
                <div style={{ color: 'var(--color-ink-2)' }}>{r.contact_name}</div>
                <div style={{ color: 'var(--color-ink-4)' }}>{r.contact_email}</div>
                {r.contact_phone && (
                  <div style={{ color: 'var(--color-ink-4)' }}>{r.contact_phone}</div>
                )}
              </div>,
              <span key="route" style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                {r.origin_country} → {r.destination_country}
              </span>,
              <span
                key="volume"
                style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}
              >
                {r.monthly_volume ?? '—'}
              </span>,
              <StatusBadge key="status" kind="onboardingRequest" status={r.status} />,
              <span key="owner" style={{ fontSize: 'var(--text-xs)', color: r.owner_name ? 'var(--color-ink-2)' : 'var(--color-ink-4)' }}>
                {r.owner_name ?? 'No owner'}
                {r.next_step && <span style={{ display: 'block', color: 'var(--color-ink-4)' }}>{r.next_step}</span>}
              </span>,
              <span key="age" style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                {OPEN_STATUSES.includes(r.status) ? ageText(r.hours_in_stage) : '—'}
              </span>,
              <span key="date" style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                {formatDate(r.created_at)}
              </span>,
              OPEN_STATUSES.includes(r.status) ? (
                <div
                  key="actions"
                  style={{ display: 'flex', gap: 'var(--space-2)', justifyContent: 'flex-end' }}
                >
                  {r.status === 'new' && (
                    <Button
                      variant="ghost"
                      size="sm"
                      disabled={updateRequest.isPending}
                      onClick={() => markContacted(r)}
                    >
                      Mark contacted
                    </Button>
                  )}
                  <Button
                    variant="danger-ghost"
                    size="sm"
                    disabled={updateRequest.isPending}
                    onClick={() => {
                      setRejectReason('')
                      setRejecting(r)
                    }}
                  >
                    Reject
                  </Button>
                  <Button variant="primary" size="sm" icon="plus" onClick={() => provision(r)}>
                    Provision
                  </Button>
                </div>
              ) : r.status === 'provisioned' && r.tenant_id ? (
                <div key="actions" style={{ display: 'flex', justifyContent: 'flex-end' }}>
                  <Button
                    variant="secondary"
                    size="sm"
                    trailingIcon="arrowright"
                    onClick={() => navigate(`/platform/tenants/${r.tenant_id}`)}
                  >
                    Open tenant
                  </Button>
                </div>
              ) : (
                <span key="actions" />
              ),
            ],
          }))}
          loading={loading}
          emptyState={
            !loading && visible.length === 0 ? (
              <EmptyState
                compact
                title={
                  requests.length === 0
                    ? 'No onboarding requests yet'
                    : 'No requests match the current filter'
                }
              />
            ) : undefined
          }
        />
      </ListPage>
      <Modal
        open={viewing !== null}
        onClose={() => setViewing(null)}
        title={viewing?.company_name ?? 'Onboarding request'}
        size="md"
        footer={
          viewing && (
            <>
              <Button variant="ghost" onClick={() => setViewing(null)}>Close</Button>
              {viewing.status === 'provisioned' && viewing.tenant_id && (
                <Button
                  variant="primary"
                  trailingIcon="arrowright"
                  onClick={() => {
                    const tid = viewing.tenant_id
                    setViewing(null)
                    navigate(`/platform/tenants/${tid}`)
                  }}
                >
                  Open tenant
                </Button>
              )}
              {OPEN_STATUSES.includes(viewing.status) && (
                <Button
                  variant="primary"
                  icon="plus"
                  onClick={() => {
                    const lead = viewing
                    setViewing(null)
                    provision(lead)
                  }}
                >
                  Provision tenant
                </Button>
              )}
            </>
          )
        }
      >
        {viewing && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)' }}>
            <Kvp label="Status" value={<StatusBadge kind="onboardingRequest" status={viewing.status} />} />
            <Kvp label="Contact" value={`${viewing.contact_name} · ${viewing.contact_email}${viewing.contact_phone ? ` · ${viewing.contact_phone}` : ''}`} />
            <Kvp label="Corridor" value={`${viewing.origin_country} → ${viewing.destination_country}`} />
            <Kvp label="Monthly volume" value={viewing.monthly_volume ?? 'Not provided'} />
            <Kvp label="Received" value={formatDateTime(viewing.created_at)} divider={Boolean(viewing.notes || viewing.rejection_reason)} />
            {viewing.notes && (
              <div
                style={{
                  padding: 'var(--space-3)',
                  borderRadius: 'var(--radius-md)',
                  background: 'var(--color-surface-muted)',
                  border: '1px solid var(--color-line-soft)',
                  fontSize: 'var(--text-sm)',
                  whiteSpace: 'pre-wrap',
                }}
              >
                <div style={{ fontSize: 'var(--text-xs)', fontWeight: 700, color: 'var(--color-ink-4)', textTransform: 'uppercase', letterSpacing: 'var(--tracking-label)', marginBottom: 'var(--space-1)' }}>
                  Notes
                </div>
                {viewing.notes}
              </div>
            )}
            {viewing.status === 'rejected' && viewing.rejection_reason && (
              <Banner variant="error" title="Rejection reason">{viewing.rejection_reason}</Banner>
            )}
            <LeadPipelinePanel id={viewing.id} />
          </div>
        )}
      </Modal>
      <Modal
        open={rejecting !== null}
        onClose={() => setRejecting(null)}
        title="Reject onboarding request"
        size="sm"
        footer={
          <>
            <Button
              variant="ghost"
              onClick={() => setRejecting(null)}
              disabled={updateRequest.isPending}
            >
              Cancel
            </Button>
            <Button variant="danger" loading={updateRequest.isPending} onClick={confirmReject}>
              Reject request
            </Button>
          </>
        }
      >
        <p
          style={{
            fontSize: 'var(--text-sm)',
            color: 'var(--color-ink-3)',
            margin: '0 0 var(--space-4)',
          }}
        >
          Rejecting <strong>{rejecting?.company_name}</strong>&apos;s request. The reason is
          recorded for the audit trail; it is not emailed to the company.
        </p>
        <Field
          label="Reason"
          name="rejection_reason"
          placeholder="e.g. Out of serviced corridors"
          value={rejectReason}
          onChange={(e) => setRejectReason(e.target.value)}
          optional
        />
      </Modal>
    </>
  )
}
