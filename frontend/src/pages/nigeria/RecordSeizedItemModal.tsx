import { useMemo, useState, type JSX } from 'react'
import { useQuery } from '@tanstack/react-query'
import { ApiError } from '../../api/client'
import { seizedItemsApi, type SeizedItem } from '../../api/claims'
import { packingListKeys } from '../../api/keys'
import { packingListApi, type PackingList } from '../../api/packingList'
import { useContainerLookup } from '../../hooks/useContainers'
import { useCustomerLookup } from '../../hooks/useCustomers'
import { Banner, Button, Chip, Field, Modal, Mono, Select } from '../../design/components'
import { toast } from '../../design/toast'
import { STALE_30S } from '../../lib/queryClient'

export interface RecordSeizedItemModalProps {
  /** Pre-selected container when launched from a container detail page. */
  containerId?: string
  containerNumber?: string
  /** Optional already-loaded packing lists for the container. */
  packingLists?: PackingList[]
  onCancel: () => void
  onSuccess: (created: SeizedItem) => void
}

export function RecordSeizedItemModal({
  containerId: initialContainerId,
  containerNumber,
  packingLists: initialPackingLists,
  onCancel,
  onSuccess,
}: RecordSeizedItemModalProps): JSX.Element {
  const [containerId, setContainerId] = useState(initialContainerId ?? '')
  const [customerId, setCustomerId] = useState('')
  const [selectedTags, setSelectedTags] = useState<string[]>([])
  const [manualTags, setManualTags] = useState('')
  const [reason, setReason] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [idempotencyKey] = useState(() => crypto.randomUUID())

  const { data: containersPage, isLoading: containersLoading } = useContainerLookup(
    { limit: 100 },
    !initialContainerId,
  )
  const { data: customersPage, isLoading: customersLoading } = useCustomerLookup()
  const containers = containersPage?.data ?? []
  const allCustomers = customersPage?.data ?? []

  const plQuery = useQuery({
    queryKey: packingListKeys.lookup({ container_id: containerId, limit: 100 }),
    queryFn: () => packingListApi.list({ container_id: containerId, limit: 100 }),
    enabled: Boolean(containerId) && !initialPackingLists,
    staleTime: STALE_30S,
  })

  const packingLists = initialPackingLists ?? plQuery.data?.data ?? []

  // Customers present on the selected container appear first; fall back to full customer list.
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
    Boolean(containerId) &&
    Boolean(customerId) &&
    allTags.length > 0 &&
    reason.trim().length > 0 &&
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
      const created = await seizedItemsApi.create(
        {
          container_id: containerId,
          customer_id: customerId,
          carton_tags: allTags,
          reason: reason.trim(),
        },
        idempotencyKey,
      )
      toast.success('Seized item recorded', created.container_number ?? containerNumber ?? undefined)
      onSuccess(created)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not record seized item.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open
      onClose={onCancel}
      title="Record seized item"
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
            Record seized item
          </Button>
        </>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && (
          <Banner variant="error" title="Could not record seized item">
            {error}
          </Banner>
        )}

        {initialContainerId ? (
          <div>
            <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-4)', marginBottom: 'var(--space-1)' }}>
              Container
            </div>
            <Mono>{containerNumber ?? initialContainerId}</Mono>
          </div>
        ) : (
          <Select
            label="Container"
            required
            value={containerId}
            onChange={(e) => {
              setContainerId(e.target.value)
              setCustomerId('')
              setSelectedTags([])
            }}
          >
            <option value="">
              {containersLoading ? 'Fetching containers…' : 'Select container'}
            </option>
            {containers.map((c) => (
              <option key={c.id} value={c.id}>
                {c.container_number} ({c.status.replace(/_/g, ' ')})
              </option>
            ))}
          </Select>
        )}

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
              Select affected carton tags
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
          placeholder="e.g. ACM-MSCU9900123-001, ACM-MSCU9900123-002"
          helper="Separate multiple carton tags with commas or spaces."
          value={manualTags}
          onChange={(e) => setManualTags(e.target.value)}
        />

        <Field
          label="Seizure reason & agency details"
          name="reason"
          required
          multiline
          placeholder="e.g. Detained by Nigeria Customs Service at Apapa port for NAFDAC clearance inspection"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </div>
    </Modal>
  )
}
