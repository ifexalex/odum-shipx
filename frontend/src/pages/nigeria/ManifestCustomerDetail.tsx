import { useQuery } from '@tanstack/react-query'
import { useState, type JSX } from 'react'
import { useParams } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { formatCbm } from '../../api/decimal'
import { manifestKeys } from '../../api/keys'
import { manifestApi, orderedPackageMix } from '../../api/manifest'
import {
  Button,
  EmptyState,
  ErrorState,
  Mono,
  PageSkeleton,
  StatCard,
  StatusBadge,
  Table,
} from '../../design/components'
import { runDocument } from '../../lib/documents'
import { formatDate, formatKg, plural } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { useBreadcrumbLabel } from '../../shell/breadcrumbs'
import { DetailPage } from '../../shell/DetailPage'
import { PageHeader } from '../../shell/PageHeader'
import { RecordLink } from '../../shell/RecordLink'
import { Section } from '../../shell/Section'
import styles from './ManifestCustomerDetail.module.css'

function formatDimensions(
  l: string | number | null,
  w: string | number | null,
  h: string | number | null,
): string {
  if (l == null || w == null || h == null) return '—'
  return `${l} × ${w} × ${h}`
}

function formatPackageUnit(unit: string | null): string {
  if (!unit) return 'Carton'
  return unit.charAt(0).toUpperCase() + unit.slice(1).replace(/_/g, ' ')
}

export function ManifestCustomerDetail(): JSX.Element {
  const { id, customerId } = useParams<{ id: string; customerId: string }>()
  const [downloadingPdf, setDownloadingPdf] = useState(false)

  const {
    data: detail = null,
    isLoading: loading,
    error: loadError,
    refetch,
  } = useQuery({
    queryKey: manifestKeys.customer(id ?? '', customerId ?? ''),
    queryFn: () => manifestApi.getCustomer(id!, customerId!),
    enabled: Boolean(id && customerId),
    staleTime: STALE_30S,
  })

  useBreadcrumbLabel(detail?.container_number, '/manifests/:id')
  useBreadcrumbLabel(detail?.customer_name)

  async function handleDownloadPdf(): Promise<void> {
    if (!id || !customerId) return
    setDownloadingPdf(true)
    try {
      await runDocument('the customer offload PDF', () =>
        manifestApi.pdf(id, { variant: 'offload', customerId }),
      )
    } finally {
      setDownloadingPdf(false)
    }
  }

  if (loading && !detail) return <PageSkeleton kind="detail" label="Loading customer manifest items" />
  if (loadError && !detail) {
    return (
      <>
        <PageHeader title="Manifest customer" />
        <ErrorState
          title="Couldn't load customer items"
          error={loadError}
          message={
            loadError instanceof ApiError
              ? loadError.message
              : "We couldn't find approved cargo for this customer on this manifest."
          }
          onRetry={() => void refetch()}
        />
      </>
    )
  }
  if (!detail) return <></>

  const packageMixParts = orderedPackageMix(detail.package_mix)
  const packageTotal = packageMixParts.reduce((sum, p) => sum + p.qty, 0) || detail.carton_count
  const packageMixLabel = packageMixParts.map((p) => `${p.qty} ${p.abbr}`).join(' · ')
  const customerLabel = detail.customer_name ?? detail.customer_id

  return (
    <DetailPage
      header={
        <PageHeader
          title={customerLabel}
          status={
            detail.verification_status ? (
              <StatusBadge kind="manifest" status={detail.verification_status} />
            ) : undefined
          }
          meta={[
            detail.customer_phone && <Mono key="phone">{detail.customer_phone}</Mono>,
            detail.container_number && (
              <span key="container">
                Container{' '}
                <RecordLink to={`/containers/${detail.container_id}`}>
                  <Mono>{detail.container_number}</Mono>
                </RecordLink>
              </span>
            ),
            plural(detail.packing_list_count, 'packing list'),
            `${plural(packageTotal, 'package')}${packageMixLabel ? ` (${packageMixLabel})` : ''}`,
            `${formatCbm(detail.total_cbm)} CBM`,
          ]}
          primary={
            <Button
              variant="primary"
              icon="download"
              mutates={false}
              loading={downloadingPdf}
              onClick={() => void handleDownloadPdf()}
            >
              Download offload PDF
            </Button>
          }
        />
      }
    >
      <div className={styles.statsRow}>
        <StatCard label="Packing lists" value={detail.packing_list_count} icon="file" />
        <StatCard
          label="Packages"
          value={packageTotal}
          icon="package"
          sublabel={packageMixLabel || undefined}
        />
        <StatCard label="Total CBM" value={formatCbm(detail.total_cbm)} icon="container" />
        <StatCard
          label="Total weight"
          value={`${formatKg(detail.total_weight_kg)} kg`}
          icon="package"
        />
      </div>

      <Section
        title={`Combined items (${detail.items.length})`}
        sub={
          detail.packing_list_count > 1
            ? `Every item collated across all ${detail.packing_list_count} approved packing lists for ${customerLabel} in this container`
            : `All approved items for ${customerLabel} in this container`
        }
        flush
      >
        <Table
          columns={[
            { title: 'Carton tag', type: 'reference' },
            { title: 'Packing list', type: 'reference' },
            { title: 'Tracking code', type: 'reference' },
            { title: 'Description' },
            { title: 'Type' },
            { title: 'Qty', type: 'number' },
            { title: 'L × W × H (cm)', type: 'number' },
            { title: 'CBM', type: 'number' },
            { title: 'Weight (kg)', type: 'number' },
          ]}
          rows={detail.items.map((item) => {
            const weight =
              item.weight_actual_kg != null ? item.weight_actual_kg : item.weight_dispatch_kg
            return {
              cells: [
                <Mono key="tag">{item.carton_tag ?? '—'}</Mono>,
                <RecordLink key="pl" to={`/packing-lists/${item.packing_list_id}`}>
                  <Mono>{item.packing_list_reference ?? item.packing_list_id.slice(0, 8)}</Mono>
                </RecordLink>,
                <Mono key="tracking">{item.tracking_code ?? '—'}</Mono>,
                <span key="desc">{item.description ?? '—'}</span>,
                <span key="unit">{formatPackageUnit(item.package_unit)}</span>,
                <Mono key="qty">{item.quantity}</Mono>,
                <Mono key="dims">
                  {formatDimensions(item.length_cm, item.width_cm, item.height_cm)}
                </Mono>,
                <Mono key="cbm">{formatCbm(item.cbm)}</Mono>,
                <Mono key="weight">{weight != null ? formatKg(weight) : '—'}</Mono>,
              ],
            }
          })}
          emptyState={<EmptyState compact title="No items on these packing lists" />}
        />
      </Section>

      <Section
        title={`Included packing lists (${detail.packing_lists.length})`}
        sub="Open any individual packing list for edits, documents, or approval history"
        flush
      >
        <Table
          columns={[
            { title: 'Reference', type: 'reference' },
            { title: 'Supplier' },
            { title: 'Packages', type: 'number' },
            { title: 'Volume (CBM)', type: 'number' },
            { title: 'Weight (kg)', type: 'number' },
            { title: 'Created' },
          ]}
          rows={detail.packing_lists.map((pl) => ({
            cells: [
              <RecordLink key="ref" to={`/packing-lists/${pl.id}`}>
                <Mono>{pl.reference ?? pl.id.slice(0, 8)}</Mono>
              </RecordLink>,
              <span key="supplier" className={pl.supplier_name ? undefined : styles.dimText}>
                {pl.supplier_name ?? '—'}
              </span>,
              <Mono key="cartons">{pl.carton_count}</Mono>,
              <Mono key="cbm">{formatCbm(pl.total_cbm)}</Mono>,
              <Mono key="weight">{formatKg(pl.total_weight_kg)}</Mono>,
              <span key="created" className={styles.dimText}>
                {pl.created_at ? formatDate(pl.created_at) : '—'}
              </span>,
            ],
          }))}
          emptyState={<EmptyState compact title="No packing lists found" />}
        />
      </Section>

      {detail.missing_items.length > 0 && (
        <Section
          title="Missing cartons reported"
          sub="Cartons logged as missing for this customer during manifest verification"
          flush
        >
          <Table
            columns={[
              { title: 'Carton tags', type: 'reference' },
              { title: 'Description' },
              { title: 'Status' },
            ]}
            rows={detail.missing_items.map((mi) => ({
              cells: [
                <div key="tags" className={styles.tagChips}>
                  {mi.carton_tags.map((tag) => (
                    <span key={tag} className={styles.missingChip}>
                      {tag}
                    </span>
                  ))}
                </div>,
                <span key="desc">{mi.description ?? '—'}</span>,
                <span key="status" className={styles.dimText}>
                  {mi.status.replace(/_/g, ' ')}
                </span>,
              ],
            }))}
          />
        </Section>
      )}
    </DetailPage>
  )
}
