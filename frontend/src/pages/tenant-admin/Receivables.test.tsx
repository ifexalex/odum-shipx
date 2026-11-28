import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { billingApi, type ReceivablesResponse } from '../../api/billing'
import { withQuery } from '../../test/queryWrapper'
import { Receivables } from './Receivables'

vi.mock('../../api/billing', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/billing')>()
  return {
    ...original,
    billingApi: {
      ...original.billingApi,
      receivables: vi.fn(),
      exportReceivables: vi.fn(),
    },
  }
})

const SAMPLE_RECEIVABLES: ReceivablesResponse = {
  as_of_date: '2026-11-28',
  total_outstanding_ngn: '650000',
  total_invoices: 3,
  total_debtors: 2,
  buckets: [
    { key: '0_30', label: '0–30 days', amount_ngn: '100000', invoice_count: 1 },
    { key: '31_60', label: '31–60 days', amount_ngn: '200000', invoice_count: 1 },
    { key: '61_90', label: '61–90 days', amount_ngn: '0', invoice_count: 0 },
    { key: '90_plus', label: 'Over 90 days', amount_ngn: '350000', invoice_count: 1 },
  ],
  debtors: [
    {
      customer_id: 'c1',
      customer_name: 'Ngozi Adeyemi',
      customer_phone: '+2348022222222',
      total_owed_ngn: '350000',
      invoice_count: 1,
      oldest_invoice_date: '2026-08-01',
      oldest_days_overdue: 119,
      goods_on_credit_count: 1,
      credit_carryover_ngn: '350000',
      earliest_credit_due_date: '2026-11-01',
      past_due_credit: true,
      last_payment_at: null,
      effective_credit_limit_ngn: '0',
      over_limit: true,
    },
  ],
}

describe('Receivables (TC-06)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(billingApi.receivables).mockResolvedValue(SAMPLE_RECEIVABLES)
  })

  it('renders all four ageing buckets and debtor row with over-limit badge', async () => {
    render(withQuery(<MemoryRouter><Receivables /></MemoryRouter>))

    expect(await screen.findByText('0–30 days')).toBeInTheDocument()
    expect(screen.getByText('31–60 days')).toBeInTheDocument()
    expect(screen.getByText('61–90 days')).toBeInTheDocument()
    expect(screen.getByText('Over 90 days')).toBeInTheDocument()
    expect(screen.getByText('Ngozi Adeyemi')).toBeInTheDocument()
    expect(screen.getByText('Over limit')).toBeInTheDocument()
  })
})
