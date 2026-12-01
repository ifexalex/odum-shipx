/**
 * Start a support session (platform audit Phase 3c, C-23, decision D5): a read-only look inside a tenant as its admin,
 * for 30 minutes, with a stated reason and an optional support ticket. Every platform admin sees the session while it
 * is live and any of them can end it. The tenant does not see it in its own activity log.
 */
import { useState, type JSX } from 'react'
import { Button, Field, Modal } from '../../../design/components'

export interface ImpersonateModalProps {
  tenantName: string
  busy: boolean
  onStart: (reason: string, ticketRef: string | undefined) => void
  onClose: () => void
}

export function ImpersonateModal({ tenantName, busy, onStart, onClose }: ImpersonateModalProps): JSX.Element {
  const [reason, setReason] = useState('')
  const [ticket, setTicket] = useState('')
  return (
    <Modal
      open
      onClose={onClose}
      title={`Look inside ${tenantName}`}
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" icon="eye" loading={busy} disabled={!reason.trim()} onClick={() => onStart(reason.trim(), ticket.trim() || undefined)}>
            Start support session
          </Button>
        </>
      }
    >
      <p style={{ marginTop: 0, fontSize: 'var(--text-sm)' }}>
        You will see ShipX as this tenant&apos;s admin, read-only, for up to 30 minutes. The reason is recorded with the
        session, and every platform admin can see and end it.
      </p>
      <Field
        label="Reason"
        multiline
        rows={3}
        maxLength={500}
        value={reason}
        onChange={(e) => setReason(e.target.value)}
        helper="What you are checking, e.g. why an invoice does not show for a customer."
      />
      <Field label="Support ticket" optional maxLength={100} value={ticket} onChange={(e) => setTicket(e.target.value)} />
    </Modal>
  )
}
