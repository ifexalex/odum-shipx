/**
 * P2-1 — customer notification language: the Notifications tab exposes an
 * EN / ZH picker and saves it as `locale` (customer.locale drives the EN/ZH
 * template set in the notification flow).
 *
 * Only what changed is sent. Saving `notification_consent` is what records that the
 * customer made a choice, so a language change must not drag the channel list along.
 */
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../api/client'
import { customersApi, type Customer } from '../../api/tenantManagement'
import { SessionContext, type SessionContextValue } from '../../auth/SessionContext'
import type { Session } from '../../auth/types'
import { Account } from './Account'
import { withQuery } from '../../test/queryWrapper'

vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    customersApi: {
      ...original.customersApi,
      list: vi.fn(),
      update: vi.fn(),
      requestContactChange: vi.fn(),
      confirmContactChange: vi.fn(),
      anonymise: vi.fn(),
    },
  }
})

const CUSTOMER: Customer = {
  id: 'cust1', tenant_id: 't1', name: 'Ngozi Okonkwo', phone: '+2348012345678',
  email: 'ngozi@example.com', whatsapp: null, address: null, anonymised_at: null,
  user_id: 'u1', consent_given_at: '2026-01-01T00:00:00Z',
  notification_consent: ['sms'], locale: 'en',
}

function makeSession(): Session {
  return {
    tenantId: 't1', userId: 'u1', name: 'Ngozi', role: 'customer', roles: ['customer'],
    isPlatformAdmin: false, impersonatedBy: null, sessionId: null,
    readOnly: false, expiresAt: Date.now() + 60_000, tokenType: 'cognito',
  }
}

function renderPage() {
  const ctx: SessionContextValue = {
    session: makeSession(), status: 'authenticated',
    login: vi.fn(), logout: vi.fn(), startImpersonation: vi.fn(),
    exitImpersonation: vi.fn(), refreshNow: vi.fn(), setActiveRole: vi.fn(),
  }
  return render(withQuery(
    <SessionContext.Provider value={ctx}>
      <MemoryRouter>
        <Account />
      </MemoryRouter>
    </SessionContext.Provider>,
  ))
}

function listOk(customer: Customer) {
  return { data: [customer], meta: { pagination: { has_more: false, next_cursor: null, total_count: 1 } } } as never
}

describe('Account — notification language (P2-1)', () => {
  beforeEach(() => vi.clearAllMocks())

  async function openNotifications(customer: Customer) {
    vi.mocked(customersApi.list).mockResolvedValue(listOk(customer))
    renderPage()
    await waitFor(() => expect(screen.getByText('Notifications')).toBeInTheDocument())
    await userEvent.click(screen.getByText('Notifications'))
  }

  it('saves only the language when only the language changed', async () => {
    vi.mocked(customersApi.update).mockResolvedValue({ ...CUSTOMER, locale: 'zh' })
    await openNotifications(CUSTOMER)

    expect(screen.getByRole('group', { name: 'Message language' })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('radio', { name: /中文/ }))
    await userEvent.click(screen.getByRole('button', { name: /Save preferences/ }))

    await waitFor(() => expect(customersApi.update).toHaveBeenCalledWith('cust1', { locale: 'zh' }))
  })

  it('does not record a channel choice the customer never made when they change language', async () => {
    // An imported customer: nothing recorded. Sending their empty default would opt them out of everything.
    const imported: Customer = { ...CUSTOMER, notification_consent: [], consent_given_at: null }
    vi.mocked(customersApi.update).mockResolvedValue({ ...imported, locale: 'zh' })
    await openNotifications(imported)

    await userEvent.click(screen.getByRole('radio', { name: /中文/ }))
    await userEvent.click(screen.getByRole('button', { name: /Save preferences/ }))

    await waitFor(() => expect(customersApi.update).toHaveBeenCalled())
    expect(vi.mocked(customersApi.update).mock.calls[0]?.[1]).not.toHaveProperty('notification_consent')
  })

  it('saves the channels when a channel changed', async () => {
    vi.mocked(customersApi.update).mockResolvedValue({ ...CUSTOMER, notification_consent: ['sms', 'email'] })
    await openNotifications(CUSTOMER)

    await userEvent.click(screen.getByRole('switch', { name: /email/i }))
    await userEvent.click(screen.getByRole('button', { name: /Save preferences/ }))

    await waitFor(() =>
      expect(customersApi.update).toHaveBeenCalledWith('cust1', { notification_consent: expect.arrayContaining(['sms', 'email']) }),
    )
    expect(vi.mocked(customersApi.update).mock.calls[0]?.[1]).not.toHaveProperty('locale')
  })

  it('says plainly which messages these choices cover', async () => {
    await openNotifications(CUSTOMER)
    expect(screen.getByText(/always sent/i)).toBeInTheDocument()
    expect(screen.getByText(/optional messages such as announcements and offers/i)).toBeInTheDocument()
  })

  it('save stays disabled while nothing changed', async () => {
    vi.mocked(customersApi.list).mockResolvedValue(listOk(CUSTOMER))
    renderPage()

    await waitFor(() => expect(screen.getByText('Notifications')).toBeInTheDocument())
    await userEvent.click(screen.getByText('Notifications'))

    expect(screen.getByRole('button', { name: /Save preferences/ })).toBeDisabled()
    // English is pre-selected from the stored locale
    expect(screen.getByRole('radio', { name: /English/ })).toBeChecked()
  })
})

/**
 * CU-22 — a new phone or WhatsApp number is confirmed with a code texted to it, never saved straight from the form.
 */
describe('Account — changing a number needs a code (CU-22)', () => {
  beforeEach(() => vi.clearAllMocks())

  async function openProfile(customer: Customer) {
    vi.mocked(customersApi.list).mockResolvedValue(listOk(customer))
    renderPage()
    await waitFor(() => expect(screen.getByLabelText('Phone number', { selector: 'input' })).toBeInTheDocument())
  }

  async function typeNumber(label: string, digits: string) {
    const input = screen.getByLabelText(label, { selector: 'input' })
    await userEvent.clear(input)
    await userEvent.type(input, digits)
  }

  it('texts a code to the new phone and saves only once the code is confirmed', async () => {
    vi.mocked(customersApi.requestContactChange).mockResolvedValue({
      field: 'phone', sent_to_masked: '+23480****999', expires_at: '2026-12-09T10:10:00Z',
    })
    vi.mocked(customersApi.confirmContactChange).mockResolvedValue({ ...CUSTOMER, phone: '+2348099999999' })
    await openProfile(CUSTOMER)

    await typeNumber('Phone number', '8099999999')
    await userEvent.click(screen.getByRole('button', { name: /Update profile/ }))

    await waitFor(() =>
      expect(customersApi.requestContactChange).toHaveBeenCalledWith('cust1', { field: 'phone', value: '+2348099999999' }),
    )
    expect(customersApi.update).not.toHaveBeenCalled()
    expect(await screen.findByText(/We texted a code to \+23480\*\*\*\*999/)).toBeInTheDocument()

    await userEvent.type(screen.getByLabelText('Code', { selector: 'input' }), '048213')
    await userEvent.click(screen.getByRole('button', { name: /Confirm/ }))

    await waitFor(() => expect(customersApi.confirmContactChange).toHaveBeenCalledWith('cust1', '048213'))
    await waitFor(() => expect(screen.queryByLabelText('Code', { selector: 'input' })).not.toBeInTheDocument())
  })

  it('shows a wrong code under the code field and keeps the change pending', async () => {
    const { ApiError } = await import('../../api/client')
    vi.mocked(customersApi.requestContactChange).mockResolvedValue({
      field: 'whatsapp', sent_to_masked: '+23480****111', expires_at: '2026-12-09T10:10:00Z',
    })
    vi.mocked(customersApi.confirmContactChange).mockRejectedValue(
      new ApiError(
        {
          type: 'about:blank', title: 'Validation failed', status: 422, detail: 'That code is not right. 4 tries left.',
          error_code: 'VALIDATION_ERROR',
        } as never,
        null,
      ),
    )
    await openProfile(CUSTOMER)

    await typeNumber('WhatsApp number', '8011111111')
    await userEvent.click(screen.getByRole('button', { name: /Update profile/ }))
    await waitFor(() =>
      expect(customersApi.requestContactChange).toHaveBeenCalledWith('cust1', { field: 'whatsapp', value: '+2348011111111' }),
    )

    await userEvent.type(await screen.findByLabelText('Code', { selector: 'input' }), '000000')
    await userEvent.click(screen.getByRole('button', { name: /Confirm/ }))

    expect(await screen.findByText(/4 tries left/)).toBeInTheDocument()
    expect(screen.getByLabelText('Code', { selector: 'input' })).toBeInTheDocument()
  })

  it('removes a WhatsApp number straight away, without a code', async () => {
    const withWhatsapp = { ...CUSTOMER, whatsapp: '+2348011111111' }
    vi.mocked(customersApi.update).mockResolvedValue({ ...CUSTOMER, whatsapp: null })
    await openProfile(withWhatsapp)

    await userEvent.clear(screen.getByLabelText('WhatsApp number', { selector: 'input' }))
    await userEvent.click(screen.getByRole('button', { name: /Update profile/ }))

    await waitFor(() => expect(customersApi.update).toHaveBeenCalledWith('cust1', { whatsapp: '' }))
    expect(customersApi.requestContactChange).not.toHaveBeenCalled()
  })

  it('asks for one number at a time', async () => {
    await openProfile(CUSTOMER)

    await typeNumber('Phone number', '8099999999')
    await typeNumber('WhatsApp number', '8011111111')
    await userEvent.click(screen.getByRole('button', { name: /Update profile/ }))

    expect(await screen.findByText(/Change one number at a time/)).toBeInTheDocument()
    expect(customersApi.requestContactChange).not.toHaveBeenCalled()
  })
})

describe('Account — deleting the account (journey audit CU-15, JD-7)', () => {
  beforeEach(() => vi.clearAllMocks())

  it('says when deletion is possible and shows what is still open when it is refused', async () => {
    const detail =
      "Your account can't be deleted yet: you have goods not yet collected (container MSCU1234567). You can delete it once these are settled."
    vi.mocked(customersApi.list).mockResolvedValue(listOk(CUSTOMER))
    vi.mocked(customersApi.anonymise).mockRejectedValue(
      new ApiError({ type: 'about:blank', title: 'x', status: 422, detail, error_code: 'BUSINESS_RULE_VIOLATION', rule_id: 'ACCOUNT_HAS_OPEN_ITEMS' }, null),
    )
    renderPage()
    await userEvent.click(await screen.findByText('Privacy'))

    expect(screen.getByText(/once your goods are collected, your invoices are paid, and any damage claims or refunds are closed/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Delete my account' }))
    await userEvent.type(screen.getByLabelText(/type "DELETE" to confirm/i), 'DELETE')
    await userEvent.click(screen.getByRole('button', { name: /permanently delete my data/i }))

    expect(await screen.findByText(detail)).toBeInTheDocument()
  })
})
