/**
 * Customer damage claim filing wizard — 3 steps: Details → Evidence → Review.
 *
 * Evidence upload uses EvidenceUploader (same component as staff ClaimDetail).
 * presignedUploadApi is wired AFTER the claim is created (we need a claim_id).
 *
 * Step 1 picks from the customer's own arrived shipments (a dropdown, not a
 * free-text container field) — damage/loss can't be assessed on cargo that's
 * still loading or at sea, so anything not yet arrived is never offered here.
 * `services/claims/service.py::file_claim` enforces the same rule server-side
 * (`_PRE_ARRIVAL_STATUSES`) — this is the UX half of that fix, found live
 * (2026-09-06) after a claim was filed against a container still `loading`.
 */

import { useEffect, useRef, useState, type JSX } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { claimsApi, presignedUploadApi, type FileDamageClaimInput } from '../../api/claims'
import { packingListApi, type PackingList } from '../../api/packingList'
import { type UploadedEvidence } from '../nigeria/EvidenceUploader'
import { Banner, Button, Check, Field, Select, LinesSkeleton } from '../../design/components'
import { PageHeader } from '../../shell/PageHeader'
import { UnsavedChangesGuard } from '../../shell/UnsavedChangesGuard'
import { EvidenceUploader } from '../nigeria/EvidenceUploader'
import styles from './customer.module.css'
import { statusLabel } from '../../design/status'
import { toast } from '../../design/toast'
import { ResultScreen } from '../../shell/ResultScreen'
import { plural } from '../../lib/format'

type Step = 'details' | 'evidence' | 'review'

// Mirrors services/claims/service.py's `_PRE_ARRIVAL_STATUSES` complement —
// a claim can only be filed once the container has physically arrived.
const ARRIVED_STATUSES: ReadonlySet<string> = new Set(['arrived', 'customs_clearance', 'cleared', 'at_warehouse', 'fully_released'])

export function MyClaimsNew(): JSX.Element {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const idempotencyKey = useRef(crypto.randomUUID())

  const [step, setStep] = useState<Step>('details')
  const [shipments, setShipments] = useState<PackingList[] | null>(null)
  const [shipmentsError, setShipmentsError] = useState<string | null>(null)
  const [selectedShipmentId, setSelectedShipmentId] = useState(
    () => searchParams.get('shipment_id') ?? '',
  )
  const [description, setDescription] = useState('')
  const [cartonsRaw, setCartonsRaw] = useState('')
  const [shipmentCartons, setShipmentCartons] = useState<{ tag: string; description: string }[]>([])
  const [selectedTags, setSelectedTags] = useState<string[]>([])
  const [claimId, setClaimId] = useState<string | null>(null)
  const [uploadedEvidence, setUploadedEvidence] = useState<UploadedEvidence[]>([])
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [done, setDone] = useState(false)

  useEffect(() => {
    let active = true
    packingListApi
      .list({ limit: 100 })
      .then((result) => {
        if (!active) return
        setShipments(result.data)
      })
      .catch((err: unknown) => {
        if (!active) return
        setShipmentsError(err instanceof ApiError ? err.message : 'Could not load your shipments.')
        setShipments([])
      })
    return () => {
      active = false
    }
  }, [])

  const arrivedShipments = (shipments ?? []).filter(
    (pl) => pl.container_status && ARRIVED_STATUSES.has(pl.container_status),
  )
  const selectedShipment = arrivedShipments.find((pl) => pl.id === selectedShipmentId) ?? null

  // Load the chosen shipment's cartons so affected ones can be ticked instead of typed. Best-effort: if it cannot
  // be loaded, the free-text field below still works.
  useEffect(() => {
    let active = true
    // eslint-disable-next-line react-hooks/set-state-in-effect -- reset when the shipment changes
    setSelectedTags([])
    setShipmentCartons([])
    if (!selectedShipmentId || typeof packingListApi.get !== 'function') return
    packingListApi
      .get(selectedShipmentId)
      .then((pl) => {
        if (!active) return
        const seen = new Set<string>()
        const cartons: { tag: string; description: string }[] = []
        for (const item of pl?.items ?? []) {
          if (item.carton_tag && !seen.has(item.carton_tag)) {
            seen.add(item.carton_tag)
            cartons.push({ tag: item.carton_tag, description: item.description })
          }
        }
        setShipmentCartons(cartons)
      })
      .catch(() => {
        if (active) setShipmentCartons([])
      })
    return () => {
      active = false
    }
  }, [selectedShipmentId])

  const manualTags = cartonsRaw.split(/[\n,\s]+/).map((t) => t.trim()).filter(Boolean)
  const cartonsAffected = Array.from(new Set([...selectedTags, ...manualTags]))

  function toggleCarton(tag: string, checked: boolean): void {
    setSelectedTags((prev) => (checked ? [...prev, tag] : prev.filter((t) => t !== tag)))
  }

  // A claim being written but not yet filed (FD-54). Once filed it exists, and adding evidence is optional.
  const unsaved =
    step === 'details' &&
    !submitting &&
    (selectedShipmentId !== '' || description.trim() !== '' || cartonsRaw.trim() !== '' || selectedTags.length > 0)

  async function handleCreateClaim(): Promise<void> {
    if (!selectedShipment?.container_number) return
    setSubmitting(true)
    setError(null)
    try {
      const body: FileDamageClaimInput = {
        container_id: selectedShipment.container_number,
        description,
        cartons_affected: cartonsAffected.length > 0 ? cartonsAffected : undefined,
      }
      const claim = await claimsApi.file(body, idempotencyKey.current)
      toast.success('Claim filed', claim.reference ?? undefined)
      setClaimId(claim.id)
      setStep('evidence')
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not file your claim.')
    } finally {
      setSubmitting(false)
    }
  }

  function handleDone(): void {
    setDone(true)
    setTimeout(() => navigate('/my-claims'), 1500)
  }

  if (done) {
    return (
      <ResultScreen
        tone="success"
        title="Claim filed"
      >
        Our team will contact you once we begin the inspection.
      </ResultScreen>
    )
  }

  const STEP_LABELS: Record<Step, string> = {
    details: 'Step 1 of 3 — Details',
    evidence: 'Step 2 of 3 — Evidence',
    review: 'Step 3 of 3 — Review',
  }

  return (
    <div className={styles.page}>
      <UnsavedChangesGuard when={unsaved}>Your claim has not been filed yet, and what you wrote will be lost.</UnsavedChangesGuard>
      <PageHeader title="File a damage claim" />

      <p className={styles.stepIndicator}>{STEP_LABELS[step]}</p>

      {/* Step 1: Details */}
      {step === 'details' && (
        <div className={styles.formCard}>
          {error && <Banner variant="error" title="Could not file claim">{error}</Banner>}
          {shipmentsError && <Banner variant="error" title="Could not load your shipments">{shipmentsError}</Banner>}

          {shipments === null ? (
            <LinesSkeleton label="Loading your shipments" />
          ) : arrivedShipments.length === 0 ? (
            <Banner variant="info" title="Nothing to claim against yet">
              A claim can only be filed once a shipment has arrived in Nigeria — damage or loss
              can't be assessed while cargo is still loading or at sea. Check back once your
              shipment shows as arrived on{' '}
              <a href="/my-shipments" onClick={(e) => { e.preventDefault(); navigate('/my-shipments') }}>
                My Shipments
              </a>.
            </Banner>
          ) : (
            <div className={styles.selectField}>
              <Select label="Which shipment?"
                id="claim-shipment"
                value={selectedShipmentId}
                onChange={(e) => setSelectedShipmentId(e.target.value)}
              >
                <option value="" disabled>Select an arrived shipment…</option>
                {arrivedShipments.map((pl) => (
                  <option key={pl.id} value={pl.id}>
                    {pl.reference ?? 'Shipment'} — Container {pl.container_number ?? 'not assigned yet'}
                    {' '}({statusLabel('container', pl.container_status ?? '', 'customer')})
                  </option>
                ))}
              </Select>
            </div>
          )}

          {arrivedShipments.length > 0 && (
            <>
              <Field
                label="Description of damage"
                name="description"
                required
                multiline
                placeholder="Describe what was damaged, how it was found, and estimated extent…"
                value={description}
                onChange={(e) => setDescription(e.target.value)}
              />
              {shipmentCartons.length > 0 && (
                <div>
                  <div className={styles.cartonPickerLabel}>Which cartons were affected? (tap to select)</div>
                  <div className={styles.cartonPicker}>
                    {shipmentCartons.map((c) => (
                      <Check
                        key={c.tag}
                        label={`${c.tag} — ${c.description}`}
                        checked={selectedTags.includes(c.tag)}
                        onChange={(checked) => toggleCarton(c.tag, checked)}
                      />
                    ))}
                  </div>
                </div>
              )}
              <Field
                label={shipmentCartons.length > 0 ? 'Other carton tags' : 'Carton tags affected'}
                name="cartons"
                multiline
                optional
                placeholder={'One per line, or comma-separated\ne.g. ACME-001-001, ACME-001-002'}
                value={cartonsRaw}
                onChange={(e) => setCartonsRaw(e.target.value)}
              />
            </>
          )}
          {arrivedShipments.length > 0 && (
            <p className={styles.stepNote}>
              Filing submits your claim right away. You can attach photos and videos in the next step, or add them later
              from the claim page.
            </p>
          )}
          <div className={styles.formActions}>
            <Button variant="ghost" onClick={() => navigate(arrivedShipments.length > 0 ? '/my-claims' : '/my-shipments')}>
              {arrivedShipments.length > 0 ? 'Cancel' : 'Back to My Shipments'}
            </Button>
            {arrivedShipments.length > 0 && (
              <Button
                variant="primary"
                loading={submitting}
                disabled={!selectedShipmentId || !description.trim()}
                onClick={() => void handleCreateClaim()}
              >
                File claim &amp; next: add evidence
              </Button>
            )}
          </div>
        </div>
      )}

      {/* Step 2: Evidence */}
      {step === 'evidence' && claimId && (
        <div className={styles.formCard}>
          <Banner variant="info">
            Attach photos or PDF documents of the damage to support your claim (JPEG, PNG or PDF). You can attach up to 10 files.
          </Banner>
          <EvidenceUploader
            getPresignedUrl={(f) => presignedUploadApi.getUrl(claimId, f.name, f.type, f.size)}
            confirmUpload={(evidenceId) => presignedUploadApi.confirm(claimId, evidenceId)}
            onUploaded={(ev) => setUploadedEvidence((prev) => [...prev, ev])}
          />
          <div className={styles.formActions}>
            <Button variant="ghost" onClick={() => setStep('review')}>Skip — add later</Button>
              <Button
              variant="primary"
              onClick={() => setStep('review')}
              >
              {uploadedEvidence.length > 0 ? `Next: Review (${plural(uploadedEvidence.length, 'file')})` : 'Next: Review'}
            </Button>
          </div>
        </div>
      )}

      {/* Step 3: Review */}
      {step === 'review' && (
        <div className={styles.formCard}>
          <Banner variant="success">
            Your claim has been filed and queued for inspection. Here is a summary of what we received.
          </Banner>
          <div style={{ fontSize: 'var(--text-md)', lineHeight: 'var(--leading-body)' }}>
            <p><strong>Shipment:</strong> {selectedShipment?.reference ?? 'Shipment'} — Container {selectedShipment?.container_number ?? 'not assigned yet'}</p>
            <p><strong>Description:</strong> {description}</p>
            {cartonsAffected.length > 0 && (
              <p><strong>Cartons affected:</strong> {cartonsAffected.join(', ')}</p>
            )}
            <p><strong>Evidence files:</strong> {uploadedEvidence.length > 0 ? `${plural(uploadedEvidence.length, 'file')} uploaded` : 'None'}</p>
          </div>
          <div className={styles.formActions}>
            <Button variant="ghost" onClick={() => setStep('evidence')}>Back</Button>
              <Button variant="primary" onClick={handleDone}>
              Done — view my claims
            </Button>
          </div>
        </div>
      )}
    </div>
  )
}
