/**
 * Structured suspension (platform audit Phase 2b, C-05): category, internal reason, when, and whether to tell the tenant.
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { platformApi, type Tenant, type TenantSuspension } from '../../../api/tenantManagement'
import { withQuery } from '../../../test/queryWrapper'
import { SuspendTenantModal } from './SuspendTenantModal'

vi.mock('../../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../../api/tenantManagement')>()
  return { ...original, platformApi: { ...original.platformApi, suspendTenant: vi.fn() } }
})

const TENANT: Tenant = {
  id: 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
  company_name: 'Acme Logistics',
  slug: 'acme',
  primary_contact_email: 'ops@acme.test',
  primary_contact_phone: null,
  subscription_tier: 'business',
  status: 'active',
  created_at: '2026-01-14T00:00:00Z',
  offboarded_at: null,
  reactivated_at: null,
}

const NOW = new Date('2026-11-29T09:00:00Z')

function result(status: TenantSuspension['status'], effective_at = NOW.toISOString()) {
  return {
    tenant: { ...TENANT, status: status === 'active' ? ('suspended' as const) : ('active' as const) },
    suspension: {
      id: 's1',
      tenant_id: TENANT.id,
      category: 'non_payment' as const,
      category_label: 'Non-payment',
      reason: 'x',
      status,
      effective_at,
      notify_tenant: true,
      requested_by_name: null,
      requested_at: NOW.toISOString(),
      started_at: null,
      ended_at: null,
      ended_by_name: null,
      end_reason: null,
    },
  }
}

function renderModal() {
  const onDone = vi.fn()
  render(withQuery(<SuspendTenantModal tenant={TENANT} onCancel={vi.fn()} onDone={onDone} />))
  return { onDone }
}

const reason = () => screen.getByRole('textbox', { name: /^Reason/ })

beforeEach(() => {
  vi.clearAllMocks()
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('SuspendTenantModal', () => {
  it('needs a reason, and says it stays internal', async () => {
    renderModal()
    expect(screen.getByRole('button', { name: 'Suspend now' })).toBeDisabled()
    expect(screen.getByText(/The tenant is told the category, never this text/)).toBeInTheDocument()
    await userEvent.type(reason(), 'Unpaid since October')
    expect(screen.getByRole('button', { name: 'Suspend now' })).toBeEnabled()
  })

  it('suspends now with no start time', async () => {
    vi.mocked(platformApi.suspendTenant).mockResolvedValue(result('active'))
    const { onDone } = renderModal()
    await userEvent.type(reason(), 'Unpaid since October')
    await userEvent.click(screen.getByRole('button', { name: 'Suspend now' }))
    expect(platformApi.suspendTenant).toHaveBeenCalledWith(TENANT.id, {
      category: 'non_payment',
      reason: 'Unpaid since October',
      notify_tenant: true,
    })
    expect(onDone).toHaveBeenCalled()
  })

  it('schedules after a grace period, and can keep the tenant uninformed', async () => {
    vi.mocked(platformApi.suspendTenant).mockResolvedValue(result('scheduled', '2026-12-06T09:00:00Z'))
    renderModal()
    await userEvent.selectOptions(screen.getByLabelText('Reason category'), 'security')
    await userEvent.type(reason(), 'Credential stuffing from their admin account')
    await userEvent.click(screen.getByLabelText('In 7 days'))
    expect(screen.getByText(/keeps working until then/)).toBeInTheDocument()
    await userEvent.click(screen.getByLabelText(/Tell the tenant's admins by email/))
    await userEvent.click(screen.getByRole('button', { name: 'Schedule suspension' }))
    expect(platformApi.suspendTenant).toHaveBeenCalledWith(TENANT.id, {
      category: 'security',
      reason: 'Credential stuffing from their admin account',
      notify_tenant: false,
      effective_at: '2026-12-06T09:00:00.000Z',
    })
  })

  it('schedules for a chosen date at 09:00 UTC, within 90 days', async () => {
    vi.mocked(platformApi.suspendTenant).mockResolvedValue(result('scheduled', '2026-12-15T09:00:00Z'))
    renderModal()
    await userEvent.type(reason(), 'Contract lapses')
    await userEvent.click(screen.getByLabelText('On a date'))
    const date = screen.getByLabelText('Suspension date')
    await userEvent.type(date, '2027-06-01')
    expect(screen.getByText(/Pick a date between tomorrow and 90 days from now/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Schedule suspension' })).toBeDisabled()
    await userEvent.clear(date)
    await userEvent.type(date, '2026-12-15')
    await userEvent.click(screen.getByRole('button', { name: 'Schedule suspension' }))
    expect(vi.mocked(platformApi.suspendTenant).mock.calls[0]![1].effective_at).toBe('2026-12-15T09:00:00Z')
  })
})
