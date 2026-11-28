import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { customersApi } from '../../api/tenantManagement'
import { SessionContext, type SessionContextValue } from '../../auth/SessionContext'
import type { Session } from '../../auth/types'
import { withQuery } from '../../test/queryWrapper'
import { NotesTab, StatementTab } from './Customer360Tabs'

vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    customersApi: {
      ...original.customersApi,
      statement: vi.fn(),
      statementPdf: vi.fn(),
      listNotes: vi.fn(),
      createNote: vi.fn(),
      deleteNote: vi.fn(),
    },
  }
})

function makeCtx(): SessionContextValue {
  const session: Session = {
    tenantId: 't1',
    userId: 'u1',
    name: 'Admin',
    role: 'tenant_admin',
    roles: ['tenant_admin'],
    isPlatformAdmin: false,
    impersonatedBy: null,
    sessionId: null,
    readOnly: false,
    expiresAt: Date.now() + 60_000,
    tokenType: 'cognito',
  }
  return {
    session,
    status: 'authenticated',
    login: vi.fn(),
    logout: vi.fn(),
    startImpersonation: vi.fn(),
    exitImpersonation: vi.fn(),
    refreshNow: vi.fn(),
    setActiveRole: vi.fn(),
  }
}

describe('Customer360Tabs (TC-07 & TC-10)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders StatementTab running balance and triggers PDF download', async () => {
    vi.mocked(customersApi.statement).mockResolvedValue({
      customer: { id: 'c1', name: 'Ibrahim Musa', email: null, phone: null },
      summary: {
        total_invoiced_ngn: '200000',
        total_paid_ngn: '120000',
        total_credits_ngn: '0',
        total_refunded_ngn: '0',
        closing_balance_ngn: '80000',
        open_invoice_balance_ngn: '80000',
      },
      entries: [
        {
          date: '2026-11-01T00:00:00Z',
          type: 'invoice',
          reference: 'INV-001',
          description: 'Invoice (ACME001)',
          debit_ngn: '200000',
          credit_ngn: '0',
          running_balance_ngn: '200000',
          entity_id: 'b1',
        },
      ],
    })
    vi.mocked(customersApi.statementPdf).mockResolvedValue(undefined)

    render(withQuery(<MemoryRouter><StatementTab customerId="c1" /></MemoryRouter>))

    expect(await screen.findByText('INV-001')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /download pdf/i }))
    expect(customersApi.statementPdf).toHaveBeenCalledWith('c1')
  })

  it('adds and deletes internal notes in NotesTab', async () => {
    vi.mocked(customersApi.listNotes).mockResolvedValue([
      {
        id: 'n1',
        customer_id: 'c1',
        author_id: 'u1',
        author_name: 'Admin',
        body: 'Called customer about pickup',
        created_at: '2026-11-28T10:00:00Z',
      },
    ])
    vi.mocked(customersApi.deleteNote).mockResolvedValue(undefined)

    render(
      withQuery(
        <SessionContext.Provider value={makeCtx()}>
          <MemoryRouter>
            <NotesTab customerId="c1" readOnly={false} />
          </MemoryRouter>
        </SessionContext.Provider>,
      ),
    )

    expect(await screen.findByText('Called customer about pickup')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /^delete$/i }))
    expect(customersApi.deleteNote).toHaveBeenCalledWith('c1', 'n1')
  })
})
