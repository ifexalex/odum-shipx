/**
 * Staff file a damage claim on a customer's behalf (journey audit Phase 3a, CU-13, owner decision JD-5 A).
 *
 * Replaces the "Log claim" button's link to `/claims/new`, a route that never existed. Staff pick an arrived
 * container, then a customer with goods on it (approved or pending packing lists), then optionally the cartons.
 *
 * The claim window: a customer cannot file once `claims.window_days` have passed since their last collection; staff
 * can, with a reason. The API says when one is needed (`LATE_REASON_REQUIRED`); the reason field then appears with the
 * API's message, and the claim is saved with the reason on the next submit.
 */
import { useMemo, useState, type JSX } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ApiError } from '../../api/client'
import { claimsApi, type Claim } from '../../api/claims'
import { CLAIMABLE_CONTAINER_STATUSES } from '../../api/claimsRules'
import { containerKeys, packingListKeys } from '../../api/keys'
import { packingListApi } from '../../api/packingList'
import { containersApi } from '../../api/tracking'
import { Banner, Button, Chip, Field, Modal, Mono, Select } from '../../design/components'
import { toast } from '../../design/toast'
import { STALE_30S } from '../../lib/queryClient'

/** Packing lists that put a customer's goods on a container; drafts and rejected lists do not. */
const _LISTS_WITH_GOODS: ReadonlySet<string> = new Set(['pending_approval', 'approved'])

export interface FileClaimModalProps {
  onCancel: () => void
  onSuccess: (created: Claim) => void
}

export function FileClaimModal({ onCancel, onSuccess }: FileClaimModalProps): JSX.Element {
  const [containerId, setContainerId] = useState('')
  const [customerId, setCustomerId] = useState('')
  const [selectedTags, setSelectedTags] = useState<string[]>([])
  const [description, setDescription] = useState('')
  const [claimedAmount, setClaimedAmount] = useState('')
  const [lateNotice, setLateNotice] = useState<string | null>(null)
  const [lateReason, setLateReason] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [idempotencyKey, setIdempotencyKey] = useState(() => crypto.randomUUID())

  const containerParams = { status: CLAIMABLE_CONTAINER_STATUSES.join(','), limit: 100 }
  const containersQ = useQuery({
    queryKey: containerKeys.lookup(containerParams),
    queryFn: () => containersApi.list(containerParams),
    staleTime: STALE_30S,
  })
  const containers = containersQ.data?.data ?? []

  const plParams = { container_id: containerId, limit: 100 }
  const plQuery = useQuery({
    queryKey: packingListKeys.lookup(plParams),
    queryFn: () => packingListApi.list(plParams),
    enabled: Boolean(containerId),
    staleTime: STALE_30S,
  })
  const lists = useMemo(
    () => (plQuery.data?.data ?? []).filter((pl) => pl.customer_id && _LISTS_WITH_GOODS.has(pl.status)),
    [plQuery.data],
  )

  const customerOptions = useMemo(() => {
    const byId = new Map<string, string>()
    for (const pl of lists) byId.set(pl.customer_id, pl.customer_name ?? pl.customer_id)
    return [...byId.entries()].map(([id, name]) => ({ id, name }))
  }, [lists])

  const availableTags = useMemo(() => {
    const tags = new Set<string>()
    for (const pl of lists) {
      if (pl.customer_id !== customerId) continue
      for (const item of pl.items ?? []) if (item.carton_tag) tags.add(item.carton_tag)
    }
    return [...tags]
  }, [lists, customerId])

  const parsedClaimedAmount = claimedAmount.trim() === '' ? null : Number(claimedAmount)
  const claimedAmountInvalid =
    parsedClaimedAmount !== null && (!Number.isFinite(parsedClaimedAmount) || parsedClaimedAmount <= 0)
  const needsReason = lateNotice !== null
  const canSubmit =
    Boolean(containerId) &&
    Boolean(customerId) &&
    description.trim().length > 0 &&
    !claimedAmountInvalid &&
    (!needsReason || lateReason.trim().length > 0) &&
    !submitting

  function resetLate(): void {
    setLateNotice(null)
    setLateReason('')
  }

  function toggleTag(tag: string): void {
    setSelectedTags((prev) => (prev.includes(tag) ? prev.filter((t) => t !== tag) : [...prev, tag]))
  }

  async function handleSubmit(): Promise<void> {
    if (!canSubmit) return
    setSubmitting(true)
    setError(null)
    try {
      const created = await claimsApi.file(
        {
          container_id: containerId,
          customer_id: customerId,
          description: description.trim(),
          ...(selectedTags.length > 0 ? { cartons_affected: selectedTags } : {}),
          ...(parsedClaimedAmount !== null ? { claimed_amount_ngn: claimedAmount.trim() } : {}),
          ...(needsReason ? { late_reason: lateReason.trim() } : {}),
        },
        idempotencyKey,
      )
      toast.success('Claim filed', created.reference ?? undefined)
      onSuccess(created)
    } catch (err) {
      if (err instanceof ApiError && err.ruleId === 'LATE_REASON_REQUIRED') {
        // Nothing was saved: the retry with a reason is a new request, so it needs its own key.
        setLateNotice(err.message)
        setIdempotencyKey(crypto.randomUUID())
      } else {
        setError(err instanceof ApiError ? err.message : 'Could not file the claim.')
      }
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open
      onClose={onCancel}
      title="File a damage claim"
      size="sm"
      footer={
        <>
          <Button variant="ghost" onClick={onCancel} disabled={submitting}>
            Cancel
          </Button>
          <Button variant="primary" loading={submitting} disabled={!canSubmit} onClick={() => void handleSubmit()}>
            {needsReason ? 'Accept late claim' : 'File claim'}
          </Button>
        </>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && (
          <Banner variant="error" title="Could not file the claim">
            {error}
          </Banner>
        )}

        <Select
          label="Container"
          required
          value={containerId}
          onChange={(e) => {
            setContainerId(e.target.value)
            setCustomerId('')
            setSelectedTags([])
            resetLate()
          }}
        >
          <option value="">{containersQ.isLoading ? 'Fetching containers…' : 'Select an arrived container'}</option>
          {containers.map((c) => (
            <option key={c.id} value={c.id}>
              {c.container_number}
            </option>
          ))}
        </Select>

        <Select
          label="Customer"
          required
          disabled={!containerId}
          value={customerId}
          onChange={(e) => {
            setCustomerId(e.target.value)
            setSelectedTags([])
            resetLate()
          }}
        >
          <option value="">
            {!containerId ? 'Select a container first' : plQuery.isLoading ? 'Fetching customers…' : 'Select customer'}
          </option>
          {customerOptions.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </Select>

        {availableTags.length > 0 && (
          <div>
            <div style={{ fontSize: 'var(--text-xs)', fontWeight: 600, color: 'var(--color-ink-2)', marginBottom: 'var(--space-2)' }}>
              Damaged cartons (optional)
            </div>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-2)' }}>
              {availableTags.map((tag) => (
                <Chip key={tag} active={selectedTags.includes(tag)} onClick={() => toggleTag(tag)}>
                  <Mono>{tag}</Mono>
                </Chip>
              ))}
            </div>
          </div>
        )}

        <Field
          label="What is damaged"
          name="description"
          required
          multiline
          placeholder="Describe the damage the customer reported…"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
        />

        <Field
          label="Claimed amount (₦)"
          name="claimed_amount_ngn"
          type="number"
          optional
          placeholder="e.g. 50000"
          error={claimedAmountInvalid ? 'Enter an amount greater than 0.' : undefined}
          helper="Estimated value of the damage, used to route high-value claims to Finance Manager."
          value={claimedAmount}
          onChange={(e) => setClaimedAmount(e.target.value)}
        />

        {needsReason && (
          <>
            <Banner variant="warning" title="The claim window has closed">
              {lateNotice}
            </Banner>
            <Field
              label="Reason for accepting it late"
              name="late_reason"
              required
              multiline
              maxLength={1000}
              helper="Kept on the claim for staff. The customer is not shown it."
              value={lateReason}
              onChange={(e) => setLateReason(e.target.value)}
            />
          </>
        )}
      </div>
    </Modal>
  )
}
