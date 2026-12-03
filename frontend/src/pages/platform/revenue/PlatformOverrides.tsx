/**
 * Plans → Overrides (platform audit Phase 4c, C-15, PA-19): the register of limit overrides across tenants.
 *
 * Every override in force, soonest to end first: tenant, limit, value, reason, who set it and when it ends. "Ending in
 * 14 days" narrows the list. Overrides are added and removed on each tenant's Usage & limits tab (rows link there);
 * they lapse by themselves on their end date.
 */
import { useState, type JSX } from 'react'
import { Link } from 'react-router-dom'
import { ApiError } from '../../../api/client'
import type { LimitOverride } from '../../../api/platformControls'
import { Banner, Chip, EmptyState, PageSkeleton, Table } from '../../../design/components'
import { useOverrideRegister } from '../../../hooks/usePlatformControls'
import { formatCount, formatDate } from '../../../lib/format'
import { FilterBar } from '../../../shell/FilterBar'
import { ListPage } from '../../../shell/ListPage'
import { PageHeader } from '../../../shell/PageHeader'

const UNLIMITED = 999999

function valueText(o: LimitOverride): string {
  if (o.value >= UNLIMITED) return 'Unlimited'
  return o.dimension === 'storage_gb' ? `${o.value} GB` : formatCount(o.value)
}

export function PlatformOverrides(): JSX.Element {
  const [soonOnly, setSoonOnly] = useState(false)
  const all = useOverrideRegister(null)
  const query = useOverrideRegister(soonOnly ? (all.data?.expiring_days ?? 14) : null)
  if (all.isLoading) return <PageSkeleton kind="list" label="Loading overrides" />
  const error = query.error ? (query.error instanceof ApiError ? query.error.message : 'Could not load the overrides.') : null
  const overrides = query.data?.overrides ?? []
  const days = all.data?.expiring_days ?? 14

  return (
    <ListPage
      header={
        <PageHeader
          title="Limit overrides"
          meta="Every limit override in force, soonest to end first. Add or remove them on a tenant's Usage & limits tab."
        />
      }
      notices={error ? <Banner variant="error">{error}</Banner> : undefined}
      filters={
        <FilterBar
          label="Filter overrides"
          status={
            <>
              <Chip active={!soonOnly} onClick={() => setSoonOnly(false)}>
                In force <span style={{ opacity: 0.6 }}>{all.data?.overrides.length ?? 0}</span>
              </Chip>
              <Chip active={soonOnly} onClick={() => setSoonOnly(true)}>
                Ending in {days} days <span style={{ opacity: 0.6 }}>{all.data?.expiring_soon ?? 0}</span>
              </Chip>
            </>
          }
        />
      }
    >
      <Table
        columns={[
          { title: 'Tenant' },
          { title: 'Limit' },
          { title: 'Override', align: 'right' },
          { title: 'Reason' },
          { title: 'Set by' },
          { title: 'Ends' },
        ]}
        rows={overrides.map((o) => ({
          cells: [
            <Link key="t" to={`/platform/tenants/${o.tenant_id}?tab=usage`}>
              {o.company_name}
            </Link>,
            o.dimension_label,
            valueText(o),
            o.reason,
            `${o.created_by_name ?? 'ShipX'} · ${formatDate(o.created_at)}`,
            formatDate(o.expires_at),
          ],
        }))}
        loading={query.isLoading}
        emptyState={
          <EmptyState compact title={soonOnly ? `Nothing ends in the next ${days} days` : 'No overrides in force'} icon="edit" />
        }
      />
    </ListPage>
  )
}
