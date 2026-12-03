import { useQuery } from '@tanstack/react-query'
import { type JSX } from 'react'
import { useNavigate } from 'react-router-dom'
import { ApiError } from '../../api/client'
import { releaseNoteKeys } from '../../api/keys'
import { releaseNotesApi } from '../../api/releaseNotes'
import { Card, EmptyState, ErrorState, Mono, PageSkeleton, StatusBadge, Table } from '../../design/components'
import { formatDate } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { PageHeader } from '../../shell/PageHeader'

export function MyReleaseNotes(): JSX.Element {
  const navigate = useNavigate()
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: releaseNoteKeys.lookup({ limit: 100 }),
    queryFn: () => releaseNotesApi.list({ limit: 100 }),
    staleTime: STALE_30S,
  })
  const notes = data?.data ?? []

  if (isLoading) return <PageSkeleton kind="list" label="Loading your release notes" />

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--space-5)' }}>
      <PageHeader
        title="Release notes"
        meta="Pickup passes issued once your cargo is cleared and ready for warehouse collection."
      />

      {error && (
        <ErrorState
          compact
          title="Couldn't load your release notes"
          error={error instanceof ApiError ? error : null}
          message={error instanceof ApiError ? error.message : 'Please try again.'}
          onRetry={() => void refetch()}
        />
      )}

      <Card padding="none">
        <Table
          columns={[
            { title: 'Reference', type: 'reference' },
            { title: 'Container', type: 'reference' },
            { title: 'Packages', type: 'number' },
            { title: 'Status', type: 'status' },
            { title: 'Issued', type: 'date' },
          ]}
          rows={notes.map((n) => ({
            onOpen: () => navigate(`/my-release-notes/${n.id}`),
            cells: [
              <Mono key="ref" color="var(--color-ink)">{n.reference_number}</Mono>,
              <Mono key="ctn">{n.container_number ?? '—'}</Mono>,
              <Mono key="cnt">
                {n.package_unit
                  ? `${n.packages_released ?? n.carton_count} ${n.package_unit}`
                  : n.carton_count}
              </Mono>,
              <StatusBadge key="status" kind="releaseNote" status={n.status} />,
              <span key="date" style={{ fontSize: 'var(--text-xs)', color: 'var(--color-ink-3)' }}>
                {formatDate(n.authorized_at)}
              </span>,
            ],
          }))}
          emptyState={
            <EmptyState
              compact
              icon="qr"
              title="No release notes yet"
              body="Once your invoice is settled and your container reaches the warehouse, your release note will appear here."
            />
          }
        />
      </Card>
    </div>
  )
}
