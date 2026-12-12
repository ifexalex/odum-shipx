/**
 * Read-only Rates & Policies reference for Finance roles (/finance/rates, Phase 3).
 *
 * Tenant Admin exclusively owns all pricing, FX, CBM, charge-type, and policy edits;
 * Finance staff inspect active rates and rules here without mutation controls.
 */
import { useQuery } from '@tanstack/react-query'
import type { JSX } from 'react'
import { configKeys } from '../../api/keys'
import { configApi } from '../../api/tenantManagement'
import {
  Badge,
  Banner,
  Card,
  EmptyState,
  ErrorState,
  Kvp,
  Mono,
  Table,
} from '../../design/components'
import { formatDate, formatNgn, formatUsd } from '../../lib/format'
import { STALE_5_MIN } from '../../lib/queryClient'
import { PageHeader } from '../../shell/PageHeader'
import { SectionHead } from '../../shell/SectionHead'
import styles from './finance.module.css'

export function FinanceRatesPage(): JSX.Element {
  const dollarQuery = useQuery({
    queryKey: configKeys.dollar(),
    queryFn: configApi.getDollarRate,
    staleTime: STALE_5_MIN,
  })
  const cbmQuery = useQuery({
    queryKey: configKeys.cbm(),
    queryFn: configApi.getCbmRate,
    staleTime: STALE_5_MIN,
  })
  const chargeTypesQuery = useQuery({
    queryKey: configKeys.chargeTypes(),
    queryFn: configApi.listChargeTypes,
    staleTime: STALE_5_MIN,
  })
  const policiesQuery = useQuery({
    queryKey: configKeys.policies(),
    queryFn: configApi.getPolicies,
    staleTime: STALE_5_MIN,
  })

  const fx = dollarQuery.data
  const cbm = cbmQuery.data
  const chargeTypes = chargeTypesQuery.data ?? []
  const policies = policiesQuery.data?.policies

  return (
    <div className={styles.page}>
      <PageHeader
        title="Rates and policies"
        meta="Read-only reference of active exchange rates, CBM tariffs, charge types, and approval thresholds."
      />

      <Banner variant="info">
        Pricing, exchange rates, charge types, and financial policies are managed by your Tenant Admin under Settings.
      </Banner>

      <div className={styles.sectionGrid}>
        <Card>
          <SectionHead title="USD / NGN exchange rate" />
          {dollarQuery.error ? (
            <ErrorState compact title="Couldn't load exchange rate" error={dollarQuery.error} onRetry={() => void dollarQuery.refetch()} />
          ) : (
            <div className={styles.kvpList}>
              <Kvp label="Effective rate" value={fx ? <Mono>{formatNgn(fx.rate)} / $1</Mono> : '—'} />
              <Kvp
                label="Markup"
                value={
                  fx ? (
                    <Mono>
                      {fx.markup_type === 'percentage' ? `${fx.markup_value}%` : formatNgn(fx.markup_value)}
                    </Mono>
                  ) : (
                    '—'
                  )
                }
              />
              <Kvp
                label="Rate source"
                value={
                  fx ? (
                    <Badge variant="info">
                      {fx.rate_source === 'live' ? 'Live market' : fx.rate_source === 'last_known' ? 'Last known' : 'Manual'}
                    </Badge>
                  ) : (
                    '—'
                  )
                }
              />
              {fx?.fetched_at && <Kvp label="Last fetched" value={formatDate(fx.fetched_at)} />}
            </div>
          )}
        </Card>

        <Card>
          <SectionHead title="CBM freight tariff" />
          {cbmQuery.error ? (
            <ErrorState compact title="Couldn't load CBM tariff" error={cbmQuery.error} onRetry={() => void cbmQuery.refetch()} />
          ) : (
            <div className={styles.kvpList}>
              <Kvp label="Billing currency" value={cbm ? <Badge variant="neutral">{cbm.currency.toUpperCase()}</Badge> : '—'} />
              <Kvp label="Mode" value={cbm ? (cbm.rate_mode === 'per_package_type' ? 'Per package type' : 'Flat rate') : '—'} />
              <Kvp
                label="Carton rate"
                value={
                  cbm ? (
                    <Mono>{cbm.currency === 'ngn' ? formatNgn(cbm.carton_rate) : formatUsd(cbm.carton_rate)} / CBM</Mono>
                  ) : (
                    '—'
                  )
                }
              />
              {cbm?.rate_mode === 'per_package_type' && (
                <>
                  <Kvp
                    label="Bag rate"
                    value={
                      <Mono>{cbm.currency === 'ngn' ? formatNgn(cbm.bag_rate) : formatUsd(cbm.bag_rate)} / CBM</Mono>
                    }
                  />
                  <Kvp
                    label="Bale rate"
                    value={
                      <Mono>{cbm.currency === 'ngn' ? formatNgn(cbm.bale_rate) : formatUsd(cbm.bale_rate)} / CBM</Mono>
                    }
                  />
                </>
              )}
            </div>
          )}
        </Card>
      </div>

      <Card>
        <SectionHead title="Configured charge types" sub="Available fee categories when adding miscellaneous invoice charges." />
        {chargeTypesQuery.error ? (
          <ErrorState compact title="Couldn't load charge types" error={chargeTypesQuery.error} onRetry={() => void chargeTypesQuery.refetch()} />
        ) : (
          <Table
            columns={[
              { title: 'Name' },
              { title: 'Default amount (₦)', type: 'money' },
              { title: 'Status', type: 'status' },
            ]}
            loading={chargeTypesQuery.isLoading}
            rows={chargeTypes.map((ct) => ({
              cells: [
                <span key="name">{ct.name}</span>,
                <Mono key="amt">{ct.amount_ngn ? formatNgn(ct.amount_ngn) : 'Variable'}</Mono>,
                <Badge key="st" variant={ct.is_active ? 'success' : 'neutral'}>
                  {ct.is_active ? 'Active' : 'Inactive'}
                </Badge>,
              ],
            }))}
            emptyState={
              !chargeTypesQuery.isLoading && chargeTypes.length === 0 ? (
                <EmptyState compact title="No charge types configured" />
              ) : undefined
            }
          />
        )}
      </Card>

      <Card>
        <SectionHead title="Active financial policies" sub="Effective-dated rules governing storage fees, approvals, claims, and credit limits." />
        {policiesQuery.error ? (
          <ErrorState compact title="Couldn't load policies" error={policiesQuery.error} onRetry={() => void policiesQuery.refetch()} />
        ) : (
          <div className={styles.kvpList}>
            <Kvp
              label="Storage free grace period"
              value={policies?.storage_fee ? `${policies.storage_fee.grace_period_days} days` : '—'}
            />
            <Kvp
              label="Daily storage fee"
              value={
                policies?.storage_fee ? (
                  <Mono>{formatNgn(policies.storage_fee.daily_fee_per_carton_ngn)} / carton / day</Mono>
                ) : (
                  '—'
                )
              }
            />
            <Kvp
              label="Junior staff approval threshold"
              value={
                policies?.refund_threshold_usd ? (
                  <Mono>{formatUsd(policies.refund_threshold_usd.staff_limit)}</Mono>
                ) : (
                  '—'
                )
              }
            />
            <Kvp
              label="Default customer credit limit"
              value={
                policies?.credit_defaults ? (
                  <Mono>{formatNgn(policies.credit_defaults.default_credit_limit_ngn)}</Mono>
                ) : (
                  '—'
                )
              }
            />
            <Kvp
              label="Damage claim window"
              value={policies?.claims ? `${policies.claims.window_days} days from collection` : '—'}
            />
            <Kvp
              label="Paid invoice CBM dispute window"
              value={policies?.cbm_dispute ? `${policies.cbm_dispute.paid_window_days} days from invoice date` : '—'}
            />
          </div>
        )}
      </Card>
    </div>
  )
}
