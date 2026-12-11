import { useQuery } from '@tanstack/react-query'
import type { JSX } from 'react'
import { Link } from 'react-router-dom'
import { claimsApi, type CustomerItem, type MissingItemStatus, type SeizedItemStatus } from '../../api/claims'
import { claimKeys } from '../../api/keys'
import { Card, ErrorState, Mono, StatusBadge } from '../../design/components'
import { formatDate, formatNgn } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { SectionHead } from '../../shell/SectionHead'

/**
 * "Missing or seized cartons" on a customer's shipment (journey audit CU-17). Staff log these and the customer was
 * never told; they now get a message, and this lists each item with its status and any compensation refund (where
 * they choose credit or bank, JD-3).
 *
 * Renders nothing while there are none, the usual case. A failed load says so, since an empty card would read as
 * "nothing missing".
 */
export function MissingItemsCard({ containerId }: { containerId: string | null | undefined }): JSX.Element | null {
  const { data, error, refetch } = useQuery({
    queryKey: claimKeys.myItems(containerId),
    queryFn: () => claimsApi.listMine(containerId!),
    enabled: !!containerId,
    staleTime: STALE_30S,
  })
  if (error) {
    return (
      <div style={{ marginBottom: 'var(--space-4)' }}>
        <ErrorState compact title="Couldn't check for missing or seized cartons" error={error} onRetry={() => void refetch()} />
      </div>
    )
  }
  const items = data ?? []
  if (items.length === 0) return null

  return (
    <Card padding="default" style={{ marginBottom: 'var(--space-4)' }}>
      <SectionHead
        title="Missing or seized cartons"
        sub="We message you each time one of these changes."
      />
      <ul style={{ listStyle: 'none', margin: 'var(--space-3) 0 0', padding: 0, display: 'grid', gap: 'var(--space-3)' }}>
        {items.map((item) => (
          <ItemRow key={item.id} item={item} />
        ))}
      </ul>
    </Card>
  )
}

function ItemRow({ item }: { item: CustomerItem }): JSX.Element {
  const tags = item.carton_tags.length > 0 ? item.carton_tags.join(', ') : null
  return (
    <li aria-label={`${item.kind === 'missing' ? 'Missing' : 'Seized'} cartons`}>
      <div style={{ display: 'flex', gap: 'var(--space-2)', alignItems: 'center', flexWrap: 'wrap' }}>
        <strong>{item.kind === 'missing' ? 'Missing' : 'Seized'}</strong>
        {item.kind === 'missing' ? (
          <StatusBadge kind="missingItem" status={item.status as MissingItemStatus} audience="customer" />
        ) : (
          <StatusBadge kind="seizedItem" status={item.status as SeizedItemStatus} audience="customer" />
        )}
        <span style={{ color: 'var(--color-ink-3)', fontSize: 'var(--text-sm)' }}>Reported {formatDate(item.reported_at)}</span>
      </div>
      {tags && (
        <div style={{ marginTop: 'var(--space-1)' }}>
          Cartons <Mono>{tags}</Mono>
        </div>
      )}
      {item.description && <p style={{ margin: 'var(--space-1) 0 0' }}>{item.description}</p>}
      {item.refund && (
        <p style={{ margin: 'var(--space-1) 0 0' }}>
          Compensation <Mono>{formatNgn(item.refund.amount_ngn)}</Mono>{' '}
          <Link to={`/my-refunds/${item.refund.id}`}>See the refund</Link>
        </p>
      )}
    </li>
  )
}
