/**
 * Duplicate Customer Merge Modal (Tenant Admin Phase 3, TC-11).
 *
 * Two-step flow:
 *   1. Search & pick the surviving target customer, then request a dry-run preview.
 *   2. Review exact counts of records moving + portal login impact, then confirm merge.
 */
import { useQuery } from '@tanstack/react-query'
import { useMemo, useState, type JSX } from 'react'
import { ApiError } from '../../api/client'
import { customerKeys } from '../../api/keys'
import { customersApi, type Customer, type CustomerMergeResult } from '../../api/tenantManagement'
import { Action, Banner, Button, Kvp, Modal, SearchField, Select } from '../../design/components'
import { toast } from '../../design/toast'
import { useQuota } from '../../hooks/useQuota'
import { STALE_30S } from '../../lib/queryClient'
import { FeatureGate } from '../../shell/FeatureGate'

interface CustomerMergeModalProps {
  sourceCustomer: Customer
  onCancel: () => void
  onMerged: (targetCustomerId: string) => void
}

const LOGIN_ACTION_LABEL: Record<string, string> = {
  none: 'Neither record has a portal login.',
  keep_target: 'Target customer keeps their existing portal login.',
  transfer_source_login: 'Source customer portal login will be transferred to the target.',
  deactivate_source_login: 'Target keeps their login; duplicate customer-only login on the source will be deactivated.',
  unlink_staff_login_keep_target: 'Source is linked to a staff account; it will be unlinked without deactivating the staff login.',
}

export function CustomerMergeModal({
  sourceCustomer,
  onCancel,
  onMerged,
}: CustomerMergeModalProps): JSX.Element {
  const { hasFeature } = useQuota()
  const canMerge = hasFeature('customer_360_merge')
  const [search, setSearch] = useState('')
  const [targetId, setTargetId] = useState('')
  const [preview, setPreview] = useState<CustomerMergeResult | null>(null)
  const [loadingPreview, setLoadingPreview] = useState(false)
  const [merging, setMerging] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const candidatesQ = useQuery({
    queryKey: customerKeys.lookup({ q: search.trim() || undefined, limit: 50 }),
    queryFn: () => customersApi.list({ q: search.trim() || undefined, limit: 50 }),
    staleTime: STALE_30S,
    enabled: canMerge,
  })

  const options = useMemo(() => {
    const items = candidatesQ.data?.data ?? []
    return items
      .filter((c) => c.id !== sourceCustomer.id && !c.anonymised_at)
      .map((c) => ({
        value: c.id,
        label: [c.name ?? 'Unnamed', c.phone, c.email].filter(Boolean).join(' · '),
      }))
  }, [candidatesQ.data, sourceCustomer.id])

  async function handlePreview(): Promise<void> {
    if (!targetId) return
    setLoadingPreview(true)
    setError(null)
    try {
      const res = await customersApi.merge({
        source_customer_id: sourceCustomer.id,
        target_customer_id: targetId,
        dry_run: true,
      })
      setPreview(res)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not preview customer merge.')
    } finally {
      setLoadingPreview(false)
    }
  }

  async function handleConfirmMerge(): Promise<void> {
    if (!targetId) return
    setMerging(true)
    setError(null)
    try {
      const res = await customersApi.merge({
        source_customer_id: sourceCustomer.id,
        target_customer_id: targetId,
        dry_run: false,
      })
      toast.success('Customer merged', `${res.total_moved} linked records moved`)
      onMerged(targetId)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not merge customers.')
    } finally {
      setMerging(false)
    }
  }

  const nonZeroCounts = preview
    ? Object.entries(preview.moved_counts).filter(([, count]) => count > 0)
    : []

  return (
    <Modal open onClose={onCancel} title="Merge duplicate customer" size="md">
      <FeatureGate
        feature="customer_360_merge"
        requiredTier="business"
        title="Customer 360° & Atomic Duplicate Merge"
        description="Safely combine duplicate customer profiles across shipments, invoices, release notes, claims, and portal logins with a dry-run preview."
        benefits={[
          'Atomic 15-table merge with zero orphaned invoices or cargo',
          'Preview exact record counts and login impact before confirming',
          'Internal staff notes on customer 360° profiles',
        ]}
      >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && <Banner variant="error">{error}</Banner>}

        <Banner variant="warning" title="This record will be merged and archived">
          Every shipment, invoice, release note, claim, refund, carryover, and note belonging to{' '}
          <strong>{sourceCustomer.name ?? sourceCustomer.id}</strong> will move to the customer you choose below.
        </Banner>

        {!preview ? (
          <>
            <SearchField
              label="Filter surviving customer"
              placeholder="Search by name, phone, or email…"
              value={search}
              onChange={setSearch}
            />
            <Select
              label="Merge into (surviving customer)"
              name="target_customer_id"
              value={targetId}
              onChange={(e) => setTargetId(e.target.value)}
              options={[
                { value: '', label: options.length > 0 ? 'Select surviving customer…' : 'No matching customers' },
                ...options,
              ]}
            />
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 'var(--space-2)' }}>
              <Button variant="ghost" onClick={onCancel} disabled={loadingPreview}>
                Cancel
              </Button>
              <Action
                variant="primary"
                loading={loadingPreview}
                disabled={!targetId}
                onClick={() => void handlePreview()}
              >
                Preview merge
              </Action>
            </div>
          </>
        ) : (
          <>
            <div>
              <Kvp label="Source (will be archived)" value={preview.source_customer?.name ?? sourceCustomer.name ?? '—'} />
              <Kvp label="Target (will keep all history)" value={preview.target_customer?.name ?? targetId} />
              <Kvp label="Total records moving" value={String(preview.total_moved)} />
              <Kvp
                label="Portal login"
                value={LOGIN_ACTION_LABEL[preview.portal_login_action] ?? preview.portal_login_action}
                divider={nonZeroCounts.length > 0 || preview.backfill_fields.length > 0}
              />
              {nonZeroCounts.map(([table, count], idx) => (
                <Kvp
                  key={table}
                  label={table.replace(/_/g, ' ')}
                  value={`${count} ${count === 1 ? 'record' : 'records'}`}
                  divider={idx < nonZeroCounts.length - 1 || preview.backfill_fields.length > 0}
                />
              ))}
              {preview.backfill_fields.length > 0 && (
                <Kvp
                  label="Contact fields copied to target"
                  value={preview.backfill_fields.join(', ')}
                  divider={false}
                />
              )}
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 'var(--space-2)' }}>
              <Button variant="ghost" onClick={() => setPreview(null)} disabled={merging}>
                Back
              </Button>
              <Action variant="danger" loading={merging} onClick={() => void handleConfirmMerge()}>
                Confirm merge
              </Action>
            </div>
          </>
        )}
      </div>
      </FeatureGate>
    </Modal>
  )
}
