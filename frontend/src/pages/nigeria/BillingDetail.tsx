import { useCallback, useEffect, useRef, useState, type JSX } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { billingApi, carryoverApi, type Billing, type Carryover, type CBMDispute } from '../../api/billing'
import { canApplyCarryover, canCancelBilling, canRecordPayment, isTerminalDisputeStatus } from '../../api/billingRules'
import { isFinanceApproverRole, isFinanceOrAdminRole } from '../../auth/permissions'
import { useSession } from '../../auth/useSession'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { billingKeys, releaseNoteKeys } from '../../api/keys'
import { STALE_30S } from '../../lib/queryClient'
import { Action, Banner, ExportButton, Icon, Kvp, Mono, StatusBadge, PageSkeleton, ErrorState, ConfirmDialog } from '../../design/components'
import styles from './BillingDetail.module.css'
import { formatCbm, formatDate, formatNgn } from '../../lib/format'
import { StorageFeeBanner, StorageFeeLog } from './billingDetail/StorageFees'
import { DisputeCard } from './billingDetail/DisputeCard'
import { RecordPaymentModal } from './billingDetail/RecordPaymentModal'
import { AddChargeModal, CancelBillingModal, ApplyCarryoverModal } from './billingDetail/ChargeModals'
import { GenerateReleaseNoteModal } from './billingDetail/GenerateReleaseNoteModal'
import { PaymentsTable } from './billingDetail/Breakdown'
import { InvoiceBreakdown } from '../shared/InvoiceBreakdown'
import { MiscChargesSection } from './billingDetail/MiscCharges'
import { PaymentClaimsSection } from './billingDetail/PaymentClaims'
import { useBreadcrumbLabel } from '../../shell/breadcrumbs'
import { DetailPage } from '../../shell/DetailPage'
import { PageHeader } from '../../shell/PageHeader'
import { Section } from '../../shell/Section'
import { RecordLink } from '../../shell/RecordLink'
import { toast } from '../../design/toast'
import { nextActionLabel } from '../../design/nextAction'
import { runDocument } from '../../lib/documents'


// ---------------------------------------------------------------------------
// Main page
// ---------------------------------------------------------------------------

export function BillingDetail(): JSX.Element {
  const { id } = useParams<{ id: string }>()
  const location = useLocation()
  const navigate = useNavigate()
  const { session } = useSession()
  const role = session?.role ?? 'nigeria_office_staff'
  const qc = useQueryClient()

  // Ground-truth gap found live, reported by the user: "i approved a payment,
  // but it did not record the payment as paid, until i refreshed the page."
  // Every mutation on this page used to refresh only this component's own local
  // `billing` state, never react-query's cache, so `BillingList.tsx`'s
  // `billingKeys.list(...)` query kept serving the pre-mutation row on every
  // other screen until a hard refresh.
  //
  // Since 7.150 the record itself is a query at `billingKeys.detail(id)`, which
  // is a *child* of `billingKeys.all` — so this one invalidation now refreshes
  // this page as well as every list. That is why the six `await load()` calls
  // that used to sit beside each of these calls are gone rather than rewritten:
  // the reload they did is what the invalidation already does.
  const invalidateBillingCaches = useCallback(() => {
    void qc.invalidateQueries({ queryKey: billingKeys.all })
    void qc.invalidateQueries({ queryKey: releaseNoteKeys.all })
  }, [qc])

  // Router state from BillingList seeds the first paint so arriving from the
  // list renders instantly; GET /v1/billing/{id}/detail is the real source and
  // backs direct links plus every refresh after a mutation.
  const routeState = location.state as { billing?: Billing; openModal?: 'payment' | 'release' } | null
  const stateBilling = routeState?.billing ?? null
  const { data: billing = null, isLoading: loading, error: loadError, refetch } = useQuery({
    queryKey: billingKeys.detail(id ?? ''),
    queryFn: () => billingApi.get(id!),
    enabled: !!id,
    ...(stateBilling ? { initialData: stateBilling } : {}),
    staleTime: STALE_30S,
  })
  // Names this record in the breadcrumb once loaded (FD-46).
  useBreadcrumbLabel(billing?.invoice_number)
  const [carryovers, setCarryovers] = useState<Carryover[]>([])
  const [loadingCarryovers, setLoadingCarryovers] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  const applyBilling = (updated: Billing): void => {
    qc.setQueryData(billingKeys.detail(id ?? ''), updated)
  }

  const [showPaymentModal, setShowPaymentModal] = useState(false)
  const [showCancelModal, setShowCancelModal] = useState(false)
  const [showCarryoverModal, setShowCarryoverModal] = useState(false)
  const [showReleaseNoteModal, setShowReleaseNoteModal] = useState(false)
  const [showAddChargeModal, setShowAddChargeModal] = useState(false)
  const [cancelError, setCancelError] = useState<string | null>(null)
  const [waivingFees, setWaivingFees] = useState(false)
  const [confirmWaive, setConfirmWaive] = useState(false)
  const autoOpenedRef = useRef(false)

  // If navigated from a BillingList row action ("Record payment" / "Release"),
  // open the target modal immediately once the invoice is loaded and permitted.
  useEffect(() => {
    if (autoOpenedRef.current || !billing || !routeState?.openModal) return
    if (routeState.openModal === 'payment' && canRecordPayment(billing, role)) {
      autoOpenedRef.current = true
      const timer = setTimeout(() => setShowPaymentModal(true), 0)
      return () => clearTimeout(timer)
    } else if (
      routeState.openModal === 'release' &&
      (role === 'nigeria_office_staff' || isFinanceOrAdminRole(role)) &&
      (billing.payment_status === 'paid' ||
        billing.payment_status === 'overpaid' ||
        billing.payment_status === 'partially_paid')
    ) {
      autoOpenedRef.current = true
      const timer = setTimeout(() => setShowReleaseNoteModal(true), 0)
      return () => clearTimeout(timer)
    }
    return undefined
  }, [billing, role, routeState?.openModal])

  // Storage fee accrual log — loaded lazily once a billing record is known
  const { data: storageFees = [] } = useQuery({
    queryKey: [...billingKeys.detail(id ?? ''), 'storage-fees'],
    queryFn: () => billingApi.listStorageFees(id!),
    enabled: !!id && !!billing && Number(billing.storage_fees_ngn) > 0,
    staleTime: 5 * 60 * 1000,
  })




  async function loadCarryovers(): Promise<void> {
    if (!billing) return
    setLoadingCarryovers(true)
    try {
      // A carryover can only be applied to a billing for the SAME customer
      // (the backend rejects a mismatch, BR-CARRYOVER-003). Scope the list to
      // this billing's customer so the picker only offers applicable balances
      // instead of every customer's — picking a mismatch always failed.
      const result = await carryoverApi.list({
        status: 'outstanding',
        ...(billing.customer_id ? { customer_id: billing.customer_id } : {}),
      })
      setCarryovers(result.data)
    } catch {
      // non-fatal — user can still see the modal with empty state
    } finally {
      setLoadingCarryovers(false)
    }
  }

  function handleDisputeUpdated(updated: CBMDispute): void {
    if (!billing) return
    applyBilling({
      ...billing,
      _active_disputes: billing._active_disputes.map((d) => (d.id === updated.id ? updated : d)),
    })
    invalidateBillingCaches()
  }

  if (loading) return <PageSkeleton kind="detail" label="Loading billing record" />
  if (!billing || (loadError && !billing)) {
    return (
      <>
        <PageHeader title="Invoice" />
        <ErrorState title="Couldn't load this billing record" error={loadError} message="We couldn't find this record. It may have been removed, or the link is out of date." onRetry={() => void refetch()} />
      </>
    )
  }

  const isFinanceOrAdmin = isFinanceOrAdminRole(role)
  const isFinanceApprover = isFinanceApproverRole(role)
  const outstanding = Number(billing.outstanding_ngn)
  const isActionable = canRecordPayment(billing, role)
  const isCarryoverApplicable = canApplyCarryover(billing, role)
  const isCancellable = canCancelBilling(billing, role)
  const canGenerateRelease = (role === 'nigeria_office_staff' || isFinanceOrAdmin) &&
    (billing.payment_status === 'paid' || billing.payment_status === 'overpaid' ||
     billing.payment_status === 'partially_paid')
  const canWaiveFees = isFinanceOrAdmin &&
    Number(billing.storage_fees_ngn) > 0 &&
    !['cancelled', 'waived'].includes(billing.payment_status)
  // Backend guard: misc charges can only be added by Finance/Admin and removed while unpaid by FM/Admin.
  const canRemoveCharge = isFinanceApprover && billing.payment_status === 'unpaid'

  async function handleWaiveStorageFees(): Promise<void> {
    if (!billing) return
    setWaivingFees(true)
    try {
      const updated = await billingApi.waiveStorageFees(billing.id, 'Waived by staff')
      toast.success('Storage fees waived', updated.invoice_number ?? undefined)
      applyBilling(updated)
      invalidateBillingCaches()
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : 'Could not waive storage fees.')
    } finally {
      setWaivingFees(false)
    }
  }



  return (
    <>
      <DetailPage
        header={
          <PageHeader
            title={billing.invoice_number ? `Invoice ${billing.invoice_number}` : 'Invoice'}
            status={<StatusBadge kind="invoice" status={billing.payment_status} />}
            meta={[
              billing.customer_name && billing.customer_id && (
                <RecordLink to={`/admin/customers/${billing.customer_id}`}>
                  {billing.customer_name}
                </RecordLink>
              ),
              billing.container_number && billing.container_id && (
                <>
                  Container{' '}
                  <RecordLink to={`/containers/${billing.container_id}`}>
                    <Mono>{billing.container_number}</Mono>
                  </RecordLink>
                </>
              ),
              billing.billed_at && `Billed ${formatDate(billing.billed_at)}`,
            ]}
            // One next step (FD-23): money owed → record it; settled → release the goods.
            primary={
              isActionable ? (
                <Action variant="primary" icon="coin" onClick={() => setShowPaymentModal(true)}>
                  {nextActionLabel('invoice', 'unpaid')}
                </Action>
              ) : canGenerateRelease ? (
                <Action variant="primary" icon="file" onClick={() => setShowReleaseNoteModal(true)}>
                  {nextActionLabel('invoice', 'paid')}
                </Action>
              ) : null
            }
            actions={
              <>
                <ExportButton
                  formats={['xlsx', 'csv']}
                  onExport={(fmt) => billingApi.export(billing.id, fmt)}
                />
                {isActionable && canGenerateRelease && (
                  <Action
                    variant="secondary"
                    icon="file"
                    onClick={() => setShowReleaseNoteModal(true)}
                  >
                    Generate release note
                  </Action>
                )}
              </>
            }
            more={[
              // The branded invoice the customer receives (FD-39), to print or send.
              {
                label: 'Invoice PDF',
                icon: 'file' as const,
                onSelect: () => void runDocument('the invoice', () => billingApi.invoicePdf(billing.id)),
              },
              ...(isFinanceOrAdmin &&
              billing.payment_status !== 'cancelled' &&
              billing.payment_status !== 'waived'
                ? [
                    {
                      label: 'Add charge',
                      icon: 'plus' as const,
                      mutates: true,
                      onSelect: () => setShowAddChargeModal(true),
                    },
                  ]
                : []),
              ...(isCarryoverApplicable
                ? [
                    {
                      label: 'Apply carryover',
                      mutates: true,
                      onSelect: () => {
                        void loadCarryovers()
                        setShowCarryoverModal(true)
                      },
                    },
                  ]
                : []),
              ...(isCancellable
                ? [
                    {
                      label: 'Cancel billing',
                      tone: 'danger' as const,
                      onSelect: () => {
                        setCancelError(null)
                        setShowCancelModal(true)
                      },
                    },
                  ]
                : []),
            ]}
            moreLabel="More invoice actions"
          />
        }
        notices={
          <>
            {actionError && (
              <Banner variant="error" title="Action failed" onDismiss={() => setActionError(null)}>
                {actionError}
              </Banner>
            )}
            {session?.readOnly && (
              <Banner variant="warning" icon="eye" title="Read-only session">
                You're viewing this tenant as their Tenant Admin for support. Data is fully visible,
                but every create, edit, approve, and delete action is disabled. The session ends
                automatically after 30 minutes or when you exit.
              </Banner>
            )}
            {billing.carried_over_to && (
              <Banner variant="info" title="Balance carried over">
                The remaining balance on this invoice was moved to{' '}
                <RecordLink to={`/billing/${billing.carried_over_to.billing_id}`}>
                  {billing.carried_over_to.invoice_number
                    ? `invoice ${billing.carried_over_to.invoice_number}`
                    : 'a newer invoice'}
                </RecordLink>
                . Record payments on that invoice instead.
              </Banner>
            )}
            {billing._active_disputes.some((d) => !isTerminalDisputeStatus(d.status)) && (
              <Banner variant="warning" title="Active CBM dispute">
                A customer measurement dispute is open on this invoice. Review or resolve it below
                before finalizing payment.
              </Banner>
            )}
            {(Number(billing.storage_fees_ngn) > 0 || billing.release_note_issued_at) && (
              <StorageFeeBanner
                billing={billing}
                storageFees={storageFees}
                canWaive={canWaiveFees}
                onWaive={() => setConfirmWaive(true)}
                waiving={waivingFees}
              />
            )}
          </>
        }
        // Summary + release status + direct customer shortcuts in aside.
        aside={
          <>
            <Section title="Summary">
              <Kvp label="Volume" value={<Mono>{formatCbm(billing.total_cbm)} CBM</Mono>} />
              <Kvp label="Total due" value={<Mono>{formatNgn(billing.total_due_ngn)}</Mono>} />
              <Kvp label="Paid" value={<Mono>{formatNgn(billing.total_paid_ngn)}</Mono>} />
              <Kvp
                label="Outstanding"
                value={
                  <Mono color={outstanding > 0 ? 'var(--color-error)' : undefined}>
                    {formatNgn(outstanding)}
                  </Mono>
                }
                divider={Boolean(billing.release_note_issued_at)}
              />
              {billing.release_note_issued_at && (
                <Kvp
                  label="Release note"
                  divider={false}
                  value={
                    <RecordLink to="/release-notes">
                      Issued {formatDate(billing.release_note_issued_at, 'short')}
                    </RecordLink>
                  }
                />
              )}
            </Section>
            {(billing.customer_phone || billing.customer_email) && (
              <Section title="Customer contact">
                {billing.customer_phone && (
                  <Kvp
                    label="Phone"
                    divider={Boolean(billing.customer_email)}
                    value={
                      <a href={`tel:${billing.customer_phone}`} className={styles.contactLink}>
                        <Icon name="phone" size={12} color="currentColor" />
                        {billing.customer_phone}
                      </a>
                    }
                  />
                )}
                {billing.customer_email && (
                  <Kvp
                    label="Email"
                    divider={false}
                    value={
                      <a href={`mailto:${billing.customer_email}`} className={styles.contactLink}>
                        <Icon name="mail" size={12} color="currentColor" />
                        {billing.customer_email}
                      </a>
                    }
                  />
                )}
              </Section>
            )}
          </>
        }
      >
        {/* Urgent actionable items first: pending transfer claims (Finance/Admin only) & active CBM disputes */}
        {isFinanceOrAdmin && (
          <PaymentClaimsSection
            billingId={billing.id}
            isStaff={isFinanceOrAdmin}
            onChanged={invalidateBillingCaches}
          />
        )}
        {billing._active_disputes.length > 0 && (
          <Section title="CBM disputes">
            {billing._active_disputes.map((d) => (
              <DisputeCard key={d.id} dispute={d} role={role} onUpdated={handleDisputeUpdated} />
            ))}
          </Section>
        )}
        <Section title="Invoice breakdown">
          <InvoiceBreakdown billing={billing} />
        </Section>
        <MiscChargesSection
          billing={billing}
          canRemove={canRemoveCharge}
          onChanged={invalidateBillingCaches}
          onError={setActionError}
        />
        <PaymentsTable
          payments={billing.payments}
          canRequestReversal={isFinanceOrAdminRole(role)}
          onReversalRequested={invalidateBillingCaches}
        />
        {storageFees.length > 0 && (
          <Section title="Storage fee accrual log" flush>
            <StorageFeeLog fees={storageFees} />
          </Section>
        )}
      </DetailPage>
      {/* Modals */}
      <ConfirmDialog
        open={confirmWaive}
        title={`Waive the storage fees on ${billing.invoice_number ?? 'this invoice'}?`}
        confirmLabel="Waive storage fees"
        undo="Fees from later days still accrue; the ones waived now do not come back."
        busy={waivingFees}
        onConfirm={async () => {
          await handleWaiveStorageFees()
          setConfirmWaive(false)
        }}
        onCancel={() => setConfirmWaive(false)}
      >
        {formatNgn(billing.storage_fees_ngn)} of storage fees come off what the customer owes.
      </ConfirmDialog>
      {showAddChargeModal && (
        <AddChargeModal
          billing={billing}
          onCancel={() => setShowAddChargeModal(false)}
          onSuccess={() => {
            setShowAddChargeModal(false)
            // Refreshes the charges list too: MiscChargesSection's query sits under billingKeys.all.
            invalidateBillingCaches()
          }}
        />
      )}
      {showPaymentModal && (
        <RecordPaymentModal
          billing={billing}
          onCancel={() => setShowPaymentModal(false)}
          onSuccess={() => {
            setShowPaymentModal(false)
            invalidateBillingCaches()
          }}
        />
      )}

      {showCancelModal && (
        <CancelBillingModal
          billingId={billing.id}
          error={cancelError}
          creditsNgn={-Number(billing.adjustments_ngn ?? 0)}
          carryoverNgn={billing.carryover_ngn}
          onCancel={() => setShowCancelModal(false)}
          onSuccess={(updated) => {
            setShowCancelModal(false)
            applyBilling(updated)
            invalidateBillingCaches()
          }}
        />
      )}

      {showCarryoverModal && (
        <ApplyCarryoverModal
          billing={billing}
          carryovers={carryovers}
          loading={loadingCarryovers}
          onCancel={() => setShowCarryoverModal(false)}
          onSuccess={() => {
            setShowCarryoverModal(false)
            invalidateBillingCaches()
          }}
        />
      )}

      {showReleaseNoteModal && (
        <GenerateReleaseNoteModal
          billing={billing}
          onCancel={() => setShowReleaseNoteModal(false)}
          onSuccess={(created) => {
            setShowReleaseNoteModal(false)
            invalidateBillingCaches()
            void qc.invalidateQueries({ queryKey: releaseNoteKeys.all })
            if (created?.id) {
              navigate(`/release-notes/${created.id}`, { state: { note: created } })
            } else {
              navigate('/release-notes')
            }
          }}
        />
      )}
    </>
  )
}
