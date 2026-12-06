/**
 * Tenant Admin — Plan & Billing (/admin/plan, Phase 4, TC-20).
 *
 * Displays the tenant's current ShipX tier, price, monthly renewal date, effective limits
 * vs real-time usage, available plan comparison, ShipX invoices, and upgrade request flow.
 *
 * On a trial (platform audit Phase 4b, C-04) the page says when it ends instead of a renewal date, and what happens
 * then; overdue invoices say so above the list.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState, type JSX } from 'react'
import { useSearchParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { configKeys } from '../../api/keys'
import {
  quotaApi,
  type SubscriptionTier,
  type TenantAddonKind,
  type TenantBillingCycle,
} from '../../api/tenantManagement'
import {
  Action,
  Badge,
  Banner,
  Button,
  Card,
  EmptyState,
  ErrorState,
  Field,
  Modal,
  Mono,
  PageSkeleton,
  StatCard,
  StatusBadge,
  Table,
} from '../../design/components'
import { toast } from '../../design/toast'
import { formatCount, formatDate, formatMinor, formatNgn, formatUsd, plural } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { PageHeader } from '../../shell/PageHeader'
import { SectionHead } from '../../shell/SectionHead'

function formatLimit(n: number): string {
  return n >= 999999 ? 'Unlimited' : String(n)
}

function hasPlanFeature(features: Record<string, boolean> | string[] | undefined, key: string): boolean {
  if (!features) return false
  if (Array.isArray(features)) return features.includes(key)
  return Boolean(features[key])
}

export function TenantPlan(): JSX.Element {
  const qc = useQueryClient()
  const [upgradeTier, setUpgradeTier] = useState<SubscriptionTier | null>(null)
  const [notes, setNotes] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [submitError, setSubmitError] = useState<string | null>(null)
  const [payingId, setPayingId] = useState<string | null>(null)
  const [searchParams, setSearchParams] = useSearchParams()
  const verifiedRef = useRef<string | null>(null)

  const planQ = useQuery({
    queryKey: configKeys.plan(),
    queryFn: () => quotaApi.getMyPlan(),
    staleTime: STALE_30S,
  })

  // Back from Paystack (migration 099): `?invoice=` is ours, `reference` is appended by Paystack. Ask the server to
  // confirm with Paystack directly, once, rather than wait for the webhook; then clear the URL.
  const returnedInvoice = searchParams.get('invoice')
  const returnedReference = searchParams.get('reference') ?? searchParams.get('trxref')
  useEffect(() => {
    if (!returnedInvoice || !returnedReference || verifiedRef.current === returnedReference) return
    verifiedRef.current = returnedReference
    void (async () => {
      try {
        const result = await quotaApi.verifyInvoicePayment(returnedInvoice, returnedReference)
        if (result.status === 'paid') toast.success('Invoice paid', 'Thank you. Your payment was received.')
        else toast.info('Payment not confirmed yet', 'Paystack has not confirmed it. Refresh in a minute.')
      } catch (err) {
        toast.error('Could not confirm the payment', err instanceof ApiError ? err.message : undefined)
      } finally {
        void qc.invalidateQueries({ queryKey: configKeys.plan() })
        setSearchParams({}, { replace: true })
      }
    })()
  }, [returnedInvoice, returnedReference, qc, setSearchParams])

  const [buyingCredits, setBuyingCredits] = useState(false)

  // A credit pack is a purchase invoice (migration 100): raise it, then pay it like any other.
  async function handleBuyCredits(): Promise<void> {
    setBuyingCredits(true)
    try {
      const invoice = await quotaApi.buyMessageCredits(1)
      await handlePayInvoice(invoice.invoice_id)
    } catch (err) {
      toast.error('Could not buy message credits', err instanceof ApiError ? err.message : undefined)
    } finally {
      setBuyingCredits(false)
    }
  }

  const [addonBusy, setAddonBusy] = useState<string | null>(null)
  const [cycleBusy, setCycleBusy] = useState<TenantBillingCycle | null>(null)

  async function handleCycle(cycle: TenantBillingCycle): Promise<void> {
    setCycleBusy(cycle)
    try {
      const result = await quotaApi.setBillingCycle(cycle)
      toast.success(
        result.pending_billing_cycle ? 'Billing will change' : 'Billing stays as it is',
        result.pending_billing_cycle ? 'From your next billing period.' : undefined,
      )
      void qc.invalidateQueries({ queryKey: configKeys.plan() })
    } catch (err) {
      toast.error('Could not change how you pay', err instanceof ApiError ? err.message : undefined)
    } finally {
      setCycleBusy(null)
    }
  }

  // An add-on is a purchase invoice too (migration 101): raise it, then pay it; it starts when paid.
  async function handleBuyAddon(kind: TenantAddonKind): Promise<void> {
    setAddonBusy(kind)
    try {
      const invoice = await quotaApi.buyAddon(kind, 1)
      await handlePayInvoice(invoice.invoice_id)
    } catch (err) {
      toast.error('Could not buy the add-on', err instanceof ApiError ? err.message : undefined)
    } finally {
      setAddonBusy(null)
    }
  }

  async function handleCancelAddon(addonId: string): Promise<void> {
    setAddonBusy(addonId)
    try {
      const ended = await quotaApi.cancelAddon(addonId)
      toast.success('Seats will stop', `They end on ${formatDate(ended.ends_on)}; you are not charged after that.`)
      void qc.invalidateQueries({ queryKey: configKeys.plan() })
    } catch (err) {
      toast.error('Could not cancel', err instanceof ApiError ? err.message : undefined)
    } finally {
      setAddonBusy(null)
    }
  }

  async function handlePayInvoice(invoiceId: string): Promise<void> {
    setPayingId(invoiceId)
    try {
      const callbackUrl = `${window.location.origin}/admin/plan?invoice=${invoiceId}`
      const session = await quotaApi.payInvoice(invoiceId, callbackUrl)
      window.location.assign(session.authorization_url)
    } catch (err) {
      toast.error('Could not start the payment', err instanceof ApiError ? err.message : undefined)
      setPayingId(null)
    }
  }

  async function handleRequestUpgrade(): Promise<void> {
    if (!upgradeTier) return
    setSubmitting(true)
    setSubmitError(null)
    try {
      await quotaApi.requestPlanUpgrade({ requested_tier: upgradeTier, notes: notes.trim() || undefined })
      void qc.invalidateQueries({ queryKey: configKeys.plan() })
      toast.success('Upgrade request sent', 'The ShipX team has been notified.')
      setUpgradeTier(null)
      setNotes('')
    } catch (err) {
      setSubmitError(err instanceof ApiError ? err.message : 'Could not submit upgrade request.')
    } finally {
      setSubmitting(false)
    }
  }

  if (planQ.isPending) {
    return <PageSkeleton kind="detail" label="Loading plan details" />
  }

  if (planQ.error || !planQ.data) {
    return (
      <div>
        <PageHeader title="Plan & billing" />
        <ErrorState title="Couldn't load plan details" error={planQ.error} onRetry={() => void planQ.refetch()} />
      </div>
    )
  }

  const plan = planQ.data
  const tierRank: Record<SubscriptionTier, number> = { starter: 0, business: 1, enterprise: 2 }
  const onTrial = plan.subscription_status === 'trialing' && plan.trial_ends_at !== null
  const overdueCount = plan.invoices.filter((inv) => inv.status === 'overdue').length

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-5)' }}>
      <PageHeader
        title="Plan & billing"
        meta={
          onTrial
            ? `${plan.plan_name} plan · Free trial until ${formatDate(plan.trial_ends_at)}`
            : plan.monthly_price_ngn
              ? `${plan.plan_name} plan · ${formatNgn(plan.monthly_price_ngn)}/mo (${plan.monthly_price_usd != null ? formatUsd(plan.monthly_price_usd) : formatMinor(plan.price_minor, plan.currency)}) · Renews ${formatDate(plan.renewal_date)}`
            : `${plan.plan_name} plan · ${formatMinor(plan.price_minor, plan.currency)}/mo · Renews ${formatDate(plan.renewal_date)}`
        }
      />

      {onTrial && (
        <Banner variant="info" title={`Your trial ends on ${formatDate(plan.trial_ends_at)}`}>
          To keep using ShipX after that, ask the ShipX team to move you to the {plan.plan_name} plan at{' '}
          {formatMinor(plan.price_minor, plan.currency)} a month. If the trial ends first, your team cannot sign in until it
          does; your data is kept.
        </Banner>
      )}

      {overdueCount > 0 && (
        <Banner variant="warning" title={overdueCount === 1 ? 'An invoice is overdue' : `${overdueCount} invoices are overdue`}>
          Please pay quoting the invoice number below. If you have already paid, reply to the reminder email with the payment
          reference.
        </Banner>
      )}

      {plan.pending_upgrade_request && (
        <Banner variant="info" title="Upgrade request submitted">
          You requested an upgrade to <strong>{plan.pending_upgrade_request.requested_tier}</strong> on{' '}
          {formatDate(plan.pending_upgrade_request.requested_at)}. The ShipX team will reach out shortly.
        </Banner>
      )}

      <div
        style={{
          display: 'grid',
          gridTemplateColumns: 'repeat(auto-fit, minmax(210px, 1fr))',
          gap: 'var(--space-3)',
        }}
      >
        <StatCard
          label="Current plan"
          value={plan.plan_name}
          icon="star"
          sublabel={
            plan.monthly_price_ngn
              ? `${formatNgn(plan.monthly_price_ngn)} / month (${plan.monthly_price_usd != null ? formatUsd(plan.monthly_price_usd) : formatMinor(plan.price_minor, plan.currency)})`
              : `${formatMinor(plan.price_minor, plan.currency)} / month`
          }
        />
        <StatCard
          label="Staff seats"
          value={`${plan.limits.users.used} / ${formatLimit(plan.limits.users.max)}`}
          icon="users"
          sublabel="Active staff accounts"
        />
        <StatCard
          label="Containers this month"
          value={`${plan.limits.containers_per_month.used} / ${formatLimit(plan.limits.containers_per_month.max)}`}
          icon="container"
          sublabel={`Period ${plan.period}`}
        />
        {plan.limits.warehouses && (
          <StatCard
            label="Warehouses"
            value={`${plan.limits.warehouses.used} / ${formatLimit(plan.limits.warehouses.max)}`}
            icon="building"
            sublabel="Active branch locations"
          />
        )}
        {plan.limits.messages_per_month && (
          <StatCard
            label="Messages this month"
            value={`${formatCount(plan.limits.messages_per_month.used)} / ${formatLimit(plan.limits.messages_per_month.max)}`}
            icon="bell"
            sublabel="WhatsApp & SMS alerts"
          />
        )}
        <StatCard
          label={onTrial ? 'Trial ends' : 'Next renewal'}
          value={formatDate(onTrial ? plan.trial_ends_at : plan.renewal_date)}
          icon="calendar"
          sublabel={`Storage: ${plan.limits.storage_gb.used} / ${formatLimit(plan.limits.storage_gb.max)} GB`}
        />
      </div>

      <Card padding="large">
        <SectionHead
          title="Available plans"
          sub="Request an upgrade anytime — our platform team activates new limits without downtime."
        />
        <div
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))',
            gap: 'var(--space-4)',
            marginTop: 'var(--space-3)',
          }}
        >
          {plan.available_plans.map((p) => {
            const canUpgrade = tierRank[p.tier] > tierRank[plan.subscription_tier]
            return (
              <div
                key={p.tier}
                style={{
                  border: p.is_current ? '2px solid var(--color-primary)' : '1px solid var(--color-line-soft)',
                  borderRadius: 'var(--radius-md)',
                  padding: 'var(--space-4)',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 'var(--space-3)',
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                  <strong style={{ fontSize: 'var(--text-md)', color: 'var(--color-ink)' }}>{p.name}</strong>
                  {p.is_current && <Badge variant="primary">Current plan</Badge>}
                </div>
                <div>
                  <span style={{ fontSize: 'var(--text-xl)', fontWeight: 700, color: 'var(--color-ink)' }}>
                    {p.monthly_price_ngn
                      ? formatNgn(p.monthly_price_ngn)
                      : formatMinor(p.billing_cycle === 'annual' ? Math.round(p.price_minor / 12) : p.price_minor, p.currency)}
                  </span>
                  <span style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                    {p.monthly_price_ngn ? ` / month (${p.monthly_price_usd != null ? formatUsd(p.monthly_price_usd) : formatMinor(p.billing_cycle === 'annual' ? Math.round(p.price_minor / 12) : p.price_minor, p.currency)})` : ' / month'}
                  </span>
                </div>
                <p style={{ margin: 0, fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>{p.description}</p>
                <div style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-2)', display: 'flex', flexDirection: 'column', gap: 'var(--space-1)' }}>
                  <span>Up to {formatLimit(p.limits.users)} staff seats</span>
                  <span>Up to {formatLimit(p.limits.containers_per_month)} containers / month</span>
                  {p.limits.warehouses !== undefined && <span>Up to {formatLimit(p.limits.warehouses)} warehouses</span>}
                  <span>{formatLimit(p.limits.storage_gb)} GB document storage</span>
                  {p.limits.messages_per_month !== undefined && (
                    <span>{formatLimit(p.limits.messages_per_month)} WA/SMS messages / month</span>
                  )}
                  {hasPlanFeature(p.features, 'automated_storage_fees') && (
                    <span>Automated storage fees, ageing &amp; approvals inbox</span>
                  )}
                  {hasPlanFeature(p.features, 'deeper_reports') && (
                    <span>Deeper reports, custom branding &amp; PDF statements</span>
                  )}
                  {hasPlanFeature(p.features, 'byo_paystack') && (
                    <span>BYO-Paystack, white-label, enforced MFA &amp; webhooks</span>
                  )}
                </div>
                {canUpgrade && (
                  <Button variant="primary" size="sm" onClick={() => setUpgradeTier(p.tier)}>
                    Request {p.name}
                  </Button>
                )}
              </div>
            )
          })}
        </div>
      </Card>

      {plan.billing && plan.billing.options.length > 1 && (
        <Card>
          <SectionHead
            title="How you pay"
            sub="Pay ahead and save: a quarter is 10% off and a year is two months free. A change starts with your next billing period."
          />
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-3)' }}>
            {plan.billing.options.map((option) => {
              const current = option.cycle === plan.billing?.billing_cycle
              const pending = option.cycle === plan.billing?.pending_billing_cycle
              const label = ({ monthly: 'Monthly', quarterly: 'Every 3 months', annual: 'Yearly' } as const)[option.cycle]
              return (
                <div key={option.cycle} data-testid={`cycle-${option.cycle}`} style={{ minWidth: 180 }}>
                  <p style={{ margin: 0, fontWeight: 600 }}>{label}</p>
                  <p style={{ margin: 0 }}>{formatMinor(option.price_minor, 'NGN')}</p>
                  {option.saving_minor > 0 && (
                    <p style={{ margin: 0, color: 'var(--color-ink-3)', fontSize: 'var(--text-sm)' }}>
                      Save {formatMinor(option.saving_minor, 'NGN')}
                    </p>
                  )}
                  {current && !plan.billing?.pending_billing_cycle ? (
                    <Badge>Current</Badge>
                  ) : pending ? (
                    <Badge>From next period</Badge>
                  ) : (
                    <Button variant="secondary" size="sm" loading={cycleBusy === option.cycle} onClick={() => void handleCycle(option.cycle)}>
                      {current ? 'Keep paying this way' : `Switch to ${label.toLowerCase()}`}
                    </Button>
                  )}
                </div>
              )
            })}
          </div>
        </Card>
      )}

      {plan.addons && (plan.addons.offers.length > 0 || plan.addons.held.length > 0) && (
        <Card>
          <SectionHead
            title="Add-ons"
            sub="Grow past your plan's limits without changing plan. An add-on starts when its invoice is paid."
          />
          <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-3)' }}>
            {plan.addons.offers.map((offer) => (
              <div key={offer.kind} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 'var(--space-4)' }}>
                <span>
                  {offer.kind === 'extra_seats' ? 'Extra staff seat' : 'Extra container this month'}:{' '}
                  {formatMinor(offer.unit_price_minor, 'NGN')}
                  {offer.recurring ? ' a month' : ' each'}
                </span>
                <Button
                  variant="secondary"
                  size="sm"
                  loading={addonBusy === offer.kind}
                  onClick={() => void handleBuyAddon(offer.kind)}
                >
                  {offer.kind === 'extra_seats' ? 'Add a seat' : 'Add a container'}
                </Button>
              </div>
            ))}
            {plan.addons.held.map((addon) => (
              <div key={addon.id} data-testid="held-addon" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 'var(--space-4)' }}>
                <span>
                  {plural(addon.quantity, addon.kind === 'extra_seats' ? 'extra seat' : 'extra container')}
                  {addon.status === 'pending_payment' ? ' (waiting for payment)' : ''}
                  {addon.ends_on ? ` until ${formatDate(addon.ends_on)}` : ''}
                </span>
                {addon.recurring && addon.status === 'active' && !addon.ends_on && (
                  <Button
                    variant="ghost"
                    size="sm"
                    loading={addonBusy === addon.id}
                    onClick={() => void handleCancelAddon(addon.id)}
                  >
                    Stop at period end
                  </Button>
                )}
              </div>
            ))}
          </div>
        </Card>
      )}

      {plan.message_credits && (
        <Card>
          <SectionHead
            title="Message credits"
            sub="WhatsApp and SMS over your monthly quota are never held back. They use these credits first, then are added to your next ShipX invoice."
          />
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 'var(--space-6)', alignItems: 'center' }}>
            <div>
              <p style={{ margin: 0, color: 'var(--color-ink-3)', fontSize: 'var(--text-sm)' }}>Credits left</p>
              <p data-testid="credit-balance" style={{ margin: 0, fontSize: 'var(--text-xl)' }}>
                {formatCount(plan.message_credits.balance)}
              </p>
            </div>
            <div>
              <p style={{ margin: 0, color: 'var(--color-ink-3)', fontSize: 'var(--text-sm)' }}>Over the quota</p>
              <p style={{ margin: 0 }}>{formatMinor(plan.message_credits.overage_rate_minor, 'NGN')} a message</p>
            </div>
            {plan.message_credits.pending_overage_minor > 0 && (
              <div>
                <p style={{ margin: 0, color: 'var(--color-ink-3)', fontSize: 'var(--text-sm)' }}>On your next invoice</p>
                <p data-testid="pending-overage" style={{ margin: 0 }}>
                  {formatMinor(plan.message_credits.pending_overage_minor, 'NGN')}
                </p>
              </div>
            )}
            <Button variant="secondary" loading={buyingCredits} onClick={() => void handleBuyCredits()}>
              Buy {formatCount(plan.message_credits.pack_size)} for {formatMinor(plan.message_credits.pack_price_minor, 'NGN')}
            </Button>
          </div>
        </Card>
      )}

      <Card padding="none">
        <div style={{ padding: 'var(--space-4)' }}>
          <SectionHead
            title="ShipX invoices"
            sub="Issued each billing period in naira. Pay an open one here by card or bank transfer through Paystack."
          />
        </div>
        <Table
          columns={[
            { title: 'Invoice' },
            { title: 'Period' },
            { title: 'Amount', align: 'right' }, // in each invoice's own currency
            { title: 'Status' },
            { title: '', align: 'right' },
          ]}
          rows={plan.invoices.map((inv) => ({
            cells: [
              <Mono key="id">{inv.id}</Mono>,
              <span key="p">{inv.period}</span>,
              <Mono key="a">{formatMinor(inv.amount_minor, inv.currency)}</Mono>,
              <StatusBadge key="s" kind="subscriptionInvoice" status={inv.status} />,
              inv.payable_online ? (
                <Button
                  key="pay"
                  size="sm"
                  variant="accent"
                  loading={payingId === inv.invoice_id}
                  disabled={payingId !== null && payingId !== inv.invoice_id}
                  onClick={() => void handlePayInvoice(inv.invoice_id)}
                >
                  Pay {formatMinor(inv.amount_minor, inv.currency)}
                </Button>
              ) : (
                <span key="pay" />
              ),
            ],
          }))}
          emptyState={
            <EmptyState
              compact
              title="No subscription invoices yet"
              body="ShipX subscription invoices will appear here as billing cycles are issued."
            />
          }
        />
      </Card>

      {upgradeTier && (
        <Modal open onClose={() => setUpgradeTier(null)} title={`Request upgrade to ${upgradeTier}`} size="sm">
          <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-4)' }}>
            {submitError && <Banner variant="error">{submitError}</Banner>}
            <p style={{ margin: 0, fontSize: 'var(--text-sm)', color: 'var(--color-ink-2)' }}>
              Your request goes directly to the ShipX platform team so we can raise your limits promptly.
            </p>
            <Field
              label="Notes for the ShipX team"
              name="upgrade_notes"
              multiline
              rows={3}
              optional
              placeholder="Expected container volume, team size, or preferred start date…"
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
            />
            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 'var(--space-2)' }}>
              <Button variant="ghost" onClick={() => setUpgradeTier(null)} disabled={submitting}>
                Cancel
              </Button>
              <Action variant="primary" loading={submitting} onClick={() => void handleRequestUpgrade()}>
                Send upgrade request
              </Action>
            </div>
          </div>
        </Modal>
      )}
    </div>
  )
}
