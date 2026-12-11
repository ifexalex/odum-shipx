import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { configApi, type TenantPoliciesResponse } from '../../api/tenantManagement'
import { withQuery } from '../../test/queryWrapper'
import { PoliciesConfig } from './PoliciesConfig'

vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    configApi: {
      ...original.configApi,
      getPolicies: vi.fn(),
      updatePolicy: vi.fn(),
    },
  }
})

const SAMPLE_POLICIES: TenantPoliciesResponse = {
  policies: {
    storage_fee: { enabled: true, grace_period_days: 14, daily_fee_per_carton_ngn: 500 },
    refund_threshold_usd: { staff_limit: 50, requires_manager_above: 50 },
    credit_defaults: { default_credit_limit_ngn: 200000, default_credit_terms_days: 14 },
    dispute_escalation: { enabled: true, auto_escalate_days: 5 },
    reminder_days: { storage_first_reminder: 7, storage_final_reminder: 13 },
    claims: { window_days: 7 },
    release_note: { validity_days: null },
    cbm_dispute: { paid_window_days: 14 },
  },
  scheduled: {},
  history: [],
  default_effective_date: '2026-11-29',
}

describe('PoliciesConfig (TC-01)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(configApi.getPolicies).mockResolvedValue(SAMPLE_POLICIES)
  })

  it('renders all seven policy sections and submits an effective-dated update', async () => {
    vi.mocked(configApi.updatePolicy).mockResolvedValue(SAMPLE_POLICIES)
    render(withQuery(<MemoryRouter><PoliciesConfig /></MemoryRouter>))

    expect(await screen.findByText('Storage fees')).toBeInTheDocument()
    expect(screen.getByText('Refund & claim approval limit')).toBeInTheDocument()
    expect(screen.getByText('Default customer credit')).toBeInTheDocument()
    expect(screen.getByText('Dispute auto-escalation')).toBeInTheDocument()
    expect(screen.getByText('Storage pickup reminders')).toBeInTheDocument()
    expect(screen.getByText('Damage claim window')).toBeInTheDocument()
    expect(screen.getByText('Release note validity')).toBeInTheDocument()

    const limitInput = screen.getByLabelText(/staff approval limit/i)
    await userEvent.clear(limitInput)
    await userEvent.type(limitInput, '100')
    await userEvent.click(screen.getByRole('button', { name: /save refund & claim approval limit/i }))

    expect(configApi.updatePolicy).toHaveBeenCalledWith({
      policy_key: 'refund_threshold_usd',
      value: { staff_limit: 100 },
      effective_date: '2026-11-29',
    })
  })

  it('saves the claim window (journey audit CU-13, JD-5)', async () => {
    vi.mocked(configApi.updatePolicy).mockResolvedValue(SAMPLE_POLICIES)
    render(withQuery(<MemoryRouter><PoliciesConfig /></MemoryRouter>))

    const input = await screen.findByLabelText(/days after collection/i)
    await userEvent.clear(input)
    await userEvent.type(input, '14')
    await userEvent.click(screen.getByRole('button', { name: /save damage claim window/i }))

    expect(configApi.updatePolicy).toHaveBeenCalledWith({
      policy_key: 'claims',
      value: { window_days: 14 },
      effective_date: '2026-11-29',
    })
  })

  it('saves how long a paid invoice can be disputed (journey audit JD-8)', async () => {
    vi.mocked(configApi.updatePolicy).mockResolvedValue(SAMPLE_POLICIES)
    render(withQuery(<MemoryRouter><PoliciesConfig /></MemoryRouter>))

    const input = await screen.findByLabelText(/days after the invoice date/i)
    expect(input).toHaveValue(14)
    await userEvent.clear(input)
    await userEvent.type(input, '30')
    await userEvent.click(screen.getByRole('button', { name: /save cbm disputes after payment/i }))

    expect(configApi.updatePolicy).toHaveBeenCalledWith({
      policy_key: 'cbm_dispute',
      value: { paid_window_days: 30 },
      effective_date: '2026-11-29',
    })
  })

  it('release note validity left empty follows the grace period (NS-04)', async () => {
    vi.mocked(configApi.updatePolicy).mockResolvedValue(SAMPLE_POLICIES)
    render(withQuery(<MemoryRouter><PoliciesConfig /></MemoryRouter>))

    expect(await screen.findByText(/leave empty to match the free storage period \(14 days\)/i)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /save release note validity/i }))
    expect(configApi.updatePolicy).toHaveBeenLastCalledWith({
      policy_key: 'release_note',
      value: { validity_days: null },
      effective_date: '2026-11-29',
    })

    await userEvent.type(screen.getByLabelText(/valid for/i), '30')
    await userEvent.click(screen.getByRole('button', { name: /save release note validity/i }))
    expect(configApi.updatePolicy).toHaveBeenLastCalledWith({
      policy_key: 'release_note',
      value: { validity_days: 30 },
      effective_date: '2026-11-29',
    })
  })

  it('reminders send only the first day; the final one follows the grace period (CU-18)', async () => {
    vi.mocked(configApi.updatePolicy).mockResolvedValue(SAMPLE_POLICIES)
    render(withQuery(<MemoryRouter><PoliciesConfig /></MemoryRouter>))

    expect(await screen.findByText(/the final reminder goes on day 14/i)).toBeInTheDocument()
    expect(screen.queryByLabelText(/final reminder \(day\)/i)).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /save storage pickup reminders/i }))

    expect(configApi.updatePolicy).toHaveBeenCalledWith({
      policy_key: 'reminder_days',
      value: { storage_first_reminder: 7 },
      effective_date: '2026-11-29',
    })
  })
})
