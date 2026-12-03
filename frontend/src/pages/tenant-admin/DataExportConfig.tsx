/**
 * Tenant Admin — Full Data Export (/admin/config/data-export, Phase 4, TC-21, D7).
 *
 * Lets a tenant admin request a full company archive (same format as offboarding export)
 * at most once every 24 hours, protected by step-up re-authentication, an audit row, and
 * a 5-minute presigned download link.
 */
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useState, type JSX } from 'react'
import { ApiError } from '../../api/client'
import { configKeys } from '../../api/keys'
import { configApi } from '../../api/tenantManagement'
import { Action, Banner, Card, ErrorState, Kvp, Mono, PageSkeleton, StatusBadge } from '../../design/components'
import { toast } from '../../design/toast'
import { useQuota } from '../../hooks/useQuota'
import { formatCount, formatDateTime } from '../../lib/format'
import { STALE_30S } from '../../lib/queryClient'
import { FeatureGate } from '../../shell/FeatureGate'
import { PageHeader } from '../../shell/PageHeader'
import { SectionHead } from '../../shell/SectionHead'

function formatBytes(bytes: number | null): string {
  if (bytes == null) return '—'
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${bytes} B`
}

export function DataExportConfig(): JSX.Element {
  const qc = useQueryClient()
  const { hasFeature } = useQuota()
  const canUseExport = hasFeature('full_data_export')
  const [requesting, setRequesting] = useState(false)
  const [downloading, setDownloading] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  const exportQ = useQuery({
    queryKey: configKeys.dataExport(),
    queryFn: () => configApi.getDataExport(),
    staleTime: STALE_30S,
    enabled: canUseExport,
  })

  async function handleRequestExport(): Promise<void> {
    setRequesting(true)
    setActionError(null)
    try {
      const updated = await configApi.requestDataExport()
      qc.setQueryData(configKeys.dataExport(), updated)
      toast.success('Data export queued', 'We will prepare your archive in the background.')
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : 'Could not queue data export.')
    } finally {
      setRequesting(false)
    }
  }

  async function handleDownload(): Promise<void> {
    setDownloading(true)
    setActionError(null)
    try {
      const link = await configApi.createDataExportLink()
      window.open(link.download_url, '_blank', 'noopener,noreferrer')
      toast.success('Download link issued', 'Valid for 5 minutes.')
    } catch (err) {
      setActionError(err instanceof ApiError ? err.message : 'Could not generate download link.')
    } finally {
      setDownloading(false)
    }
  }

  if (!canUseExport) {
    return (
      <div>
        <PageHeader
          title="Data export"
          meta="Download a complete archive of your company's records in JSONL format."
        />
        <FeatureGate
          feature="full_data_export"
          requiredTier="enterprise"
          title="Self-Service Full Tenant Data Export"
          description="Download a daily SHA-256 verified archive of your company's entire operational and audit history for compliance, backup, or external BI."
          benefits={[
            'Complete JSONL archive across shipments, invoices, claims, and audit logs',
            'Step-up password re-authentication and 5-minute presigned download links',
            'Automatic credential redaction and SHA-256 integrity verification',
          ]}
        >
          {null}
        </FeatureGate>
      </div>
    )
  }

  if (exportQ.isPending) {
    return <PageSkeleton kind="form" label="Loading export status" />
  }

  if (exportQ.error || !exportQ.data) {
    return (
      <div>
        <PageHeader title="Data export" />
        <ErrorState title="Couldn't load export status" error={exportQ.error} onRetry={() => void exportQ.refetch()} />
      </div>
    )
  }

  const exp = exportQ.data

  return (
    <div>
      <PageHeader
        title="Data export"
        meta="Download a complete archive of your company's records in JSONL format."
      />

      {actionError && (
        <div style={{ marginBottom: 'var(--space-4)' }}>
          <Banner variant="error">{actionError}</Banner>
        </div>
      )}

      <Card padding="large" style={{ marginBottom: 'var(--space-4)' }}>
        <SectionHead
          title="Full company archive"
          sub="Includes customers, containers, packing lists, invoices, payments, release notes, claims, and audit logs. Secrets are stripped automatically."
        />

        <div style={{ marginTop: 'var(--space-3)' }}>
          <Kvp label="Archive status" value={<StatusBadge kind="offboardingExport" status={exp.status} />} />
          <Kvp
            label="Last requested"
            value={exp.requested_at ? formatDateTime(exp.requested_at) : 'Never'}
          />
          {exp.completed_at && (
            <Kvp label="Completed" value={formatDateTime(exp.completed_at)} />
          )}
          {exp.row_count != null && (
            <Kvp label="Records exported" value={formatCount(exp.row_count)} />
          )}
          {exp.size_bytes != null && (
            <Kvp label="Archive size" value={formatBytes(exp.size_bytes)} />
          )}
          {exp.sha256 && (
            <Kvp label="SHA-256" value={<Mono>{exp.sha256.slice(0, 24)}…</Mono>} />
          )}
          <Kvp
            label="Rate limit & security"
            value="At most once every 24 hours · Requires password re-authentication · Audited · 5-minute link"
            divider={false}
          />
        </div>

        {exp.next_allowed_at && !exp.can_request && (
          <div style={{ marginTop: 'var(--space-4)' }}>
            <Banner variant="info">
              Next full export can be requested after {formatDateTime(exp.next_allowed_at)}.
            </Banner>
          </div>
        )}

        <div style={{ display: 'flex', gap: 'var(--space-2)', marginTop: 'var(--space-4)', flexWrap: 'wrap' }}>
          <Action
            variant="primary"
            icon="download"
            loading={requesting}
            disabled={!exp.can_request}
            onClick={() => void handleRequestExport()}
          >
            Request full export
          </Action>
          {exp.status === 'completed' && (
            <Action
              variant="secondary"
              icon="download"
              loading={downloading}
              onClick={() => void handleDownload()}
            >
              Download archive (5-min link)
            </Action>
          )}
        </div>
      </Card>
    </div>
  )
}
