/**
 * Let a customer's goods go with storage fees unpaid (journey audit JD-4).
 *
 * The warehouse cannot record a pickup while storage on the invoice is unpaid (`STORAGE_FEES_OUTSTANDING`). Nigeria
 * office staff and tenant admins can allow it with a reason, which goes in the audit log. The allowance covers the
 * storage unpaid now: a day's fee charged afterwards stops the pickup again.
 */
import { useState, type JSX } from 'react'
import { ApiError } from '../../api/client'
import { releaseNotesApi, type ReleaseNote } from '../../api/releaseNotes'
import { Banner, Button, Field, Modal, Mono } from '../../design/components'
import { toast } from '../../design/toast'
import { formatNgn } from '../../lib/format'

const MAX_REASON = 1000

interface AllowUnpaidStorageModalProps {
  note: ReleaseNote
  onCancel: () => void
  onAllowed: (note: ReleaseNote) => void
}

export function AllowUnpaidStorageModal({ note, onCancel, onAllowed }: AllowUnpaidStorageModalProps): JSX.Element {
  const [reason, setReason] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const trimmed = reason.trim()

  async function handleAllow(): Promise<void> {
    if (!trimmed) {
      setError('Say why the goods may go before the storage is paid.')
      return
    }
    setSubmitting(true)
    setError(null)
    try {
      const updated = await releaseNotesApi.allowUnpaidStorage(note.id, trimmed)
      toast.success('Pickup allowed', 'The warehouse can now release the goods. The storage is still owed.')
      onAllowed(updated)
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not allow this pickup.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <Modal
      open
      title="Allow pickup with storage unpaid"
      size="sm"
      onClose={onCancel}
      footer={
        <>
          <Button variant="ghost" onClick={onCancel} disabled={submitting}>
            Cancel
          </Button>
          <Button variant="primary" loading={submitting} onClick={() => void handleAllow()}>
            Allow pickup
          </Button>
        </>
      }
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
        {error && (
          <Banner variant="error" title="Not allowed">
            {error}
          </Banner>
        )}
        <p style={{ margin: 0 }}>
          {formatNgn(note.unpaid_storage_ngn ?? 0)} of storage fees on the invoice for <Mono>{note.reference_number}</Mono>{' '}
          are unpaid. Allowing the pickup lets the warehouse release the goods now; the customer still owes the fees.
        </p>
        <p style={{ margin: 0, color: 'var(--color-ink-3)' }}>
          This covers what is unpaid today. If another day's storage is charged before collection, the pickup stops again.
        </p>
        <Field
          label="Reason"
          name="storage_override_reason"
          multiline
          maxLength={MAX_REASON}
          placeholder="e.g. Customer is paying the storage at the counter"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </div>
    </Modal>
  )
}
