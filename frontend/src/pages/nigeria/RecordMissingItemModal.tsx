import { useMemo, useState, type JSX } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ApiError } from '../../api/client'
import { missingItemsApi, type MissingItem } from '../../api/claims'
import { manifestKeys, packingListKeys } from '../../api/keys'
import { manifestApi } from '../../api/manifest'
import { packingListApi } from '../../api/packingList'
import { useCustomerLookup } from '../../hooks/useCustomers'
import { Banner, Button, Chip, Field, Modal, Mono, Select } from '../../design/components'
import { toast } from '../../design/toast'
import { STALE_30S } from '../../lib/queryClient'

export interface RecordMissingItemModalProps {
  onCancel: () => void
  onSuccess: (created: MissingItem) => void
}

export function RecordMissingItemModal({
  onCancel,
  onSuccess,
}: RecordMissingItemModalProps): JSX.Element {
  const [manifestId, setManifestId] = useState('')
  const [customerId, setCustomerId] = useState('')
  const [selectedTags, setSelectedTags] = useState<string[]>([])
  const [manualTags, setManualTags] = useState('')
  const [description, setDescription] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [idempotencyKey] = useState(() => crypto.randomUUID())

  const manifestsQ = useQuery({
    queryKey: manifestKeys.lookup({ limit: 100 }),
    queryFn: () => manifestApi.list({ limit: 100 }),
    staleTime: STALE_30S,
  })
  const manifests = manifestsQ.data?.data ?? []
  const selectedManifest = manifests.find((m) => m.id === manifestId) ?? null
  const containerId = selectedManifest?.container_id ?? ''

  const { data: customersPage, isLoading: customersLoading } = useCustomerLookup()
  const allCustomers = customersPage?.data ?? []

  const plQuery = useQuery({
    queryKey: packingListKeys.lookup({ container_id: containerId, limit: 100 }),
    queryFn: () => packingListApi.list({ container_id: containerId, limit: 100 }),
    enabled: Boolean(containerId),
    staleTime: STALE_30S,
  })
  const packingLists = plQuery.data?.data ?? []

  const customerOptions = useMemo(() => {
    const containerCustomers = new Map<string, string>()
    for (const pl of packingLists) {
      if (pl.customer_id) {
        containerCustomers.set(pl.customer_id, pl.customer_name ?? pl.customer_id)
      }
    }
    if (containerCustomers.size > 0) {
      return [...containerCustomers.entries()].map(([id, name]) => ({ id, name }))
    }
    return allCustomers.map((c) => ({ id: c.id, name: c.name }))
  }, [packingLists, allCustomers])

  const availableTags = useMemo(() => {
    const tags = new Set<string>()
    for (const pl of packingLists) {
      if (customerId && pl.customer_id !== customerId) continue
      for (const item of pl.items ?? []) {
        if (item.carton_tag) tags.add(item.carton_tag)
      }
    }
    return [...tags]
  }, [packingLists, customerId])

  const parsedManualTags = useMemo(
    () =>
      manualTags
        .split(/[\s,]+/)
        .map((t) => t.trim())
        .filter(Boolean),
    [manualTags],
  )

  const allTags = useMemo(
    () => [...new Set([...selectedTags, ...parsedManualTags])],
    [selectedTags, parsedManualTags],
  )

  const canSubmit =
    Boolean(manifestId) &&
    Boolean(customerId) &&
    allTags.length > 0 &&
    description.trim().length > 0 &&
    !submitting

  function toggleTag(tag: string): void {
    setSelectedTags((prev) =>
      prev.includes(tag) ? prev.filter((t) => t !== tag) : [...prev, tag],
    )
  }

  async function handleSubmit(): Promise<void> {
    if (!canSubmit) return
    setSubmitting(true)
    setError(null)
    try {
      const created = await missingItemsApi.create(
        {
          manifest_id: manifestId,
          customer_id: customerId,
          carton_tags: allTags,
          description: description.trim(),
        },
        idempotencyKey,
      )
      toast.success('Missing item reported', created.container_number ?? undefined)
      onSuccess(created)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not report missing item.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open
      onClose={onCancel}
      title="Report missing item"
      size="sm"
      footer={
        <>
          <Button variant="ghost" onClick={onCancel} disabled={submitting}>
            Cancel
          </Button>
          <Button
            variant="primary"
            loading={submitting}
            disabled={!canSubmit}
            onClick={() => void handleSubmit()}
          >
            Report missing item
          </Button>
        </>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && (
          <Banner variant="error" title="Could not report missing item">
            {error}
          </Banner>
        )}

        <Select
          label="Manifest / Container"
          required
          value={manifestId}
          onChange={(e) => {
            setManifestId(e.target.value)
            setCustomerId('')
            setSelectedTags([])
          }}
        >
          <option value="">
            {manifestsQ.isLoading ? 'Fetching manifests…' : 'Select container manifest'}
          </option>
          {manifests.map((m) => (
            <option key={m.id} value={m.id}>
              {m.container_number ?? m.id.slice(0, 8)} ({m.verification_status.replace(/_/g, ' ')})
            </option>
          ))}
        </Select>

        <Select
          label="Customer"
          required
          value={customerId}
          onChange={(e) => {
            setCustomerId(e.target.value)
            setSelectedTags([])
          }}
        >
          <option value="">
            {customersLoading ? 'Fetching customers…' : 'Select customer'}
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
              Select missing carton tags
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
          label={availableTags.length > 0 ? 'Additional carton tags' : 'Carton tags'}
          name="carton_tags"
          required={selectedTags.length === 0}
          optional={selectedTags.length > 0}
          placeholder="e.g. ACM-MSCU9900124-001"
          helper="Separate multiple carton tags with commas or spaces."
          value={manualTags}
          onChange={(e) => setManualTags(e.target.value)}
        />

        <Field
          label="Shortage description"
          name="description"
          required
          multiline
          placeholder="Describe what was missing during warehouse unpacking or handover…"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
        />
      </div>
    </Modal>
  )
}
