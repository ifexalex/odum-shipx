/**
 * Tenant 360 Users & access tab (platform audit Phase 2c, C-24): tenant admin recovery and admin transfer.
 */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformApi, type TenantUser } from '../../../api/tenantManagement'
import { withQuery } from '../../../test/queryWrapper'
import { UsersTab } from './UsersTab'

const access = vi.hoisted(() => ({ support: true, lifecycle: true }))
vi.mock('../../../hooks/usePlatformSecurity', () => ({
  useCanPlatform: (permission: string) => (permission === 'support' ? access.support : access.lifecycle),
}))
vi.mock('../../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../../api/tenantManagement')>()
  return {
    ...original,
    platformApi: {
      ...original.platformApi,
      tenantUsers: vi.fn(),
      resendTenantAdminInvite: vi.fn(),
      resetTenantAdminPassword: vi.fn(),
      signOutTenantAdmin: vi.fn(),
      transferTenantAdmin: vi.fn(),
    },
  }
})

const TENANT = { id: 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', slug: 'acme', company_name: 'Acme Logistics', status: 'active' as const }

type Roles = [TenantUser['role'], ...TenantUser['role'][]]

function user(id: string, name: string, roles: Roles, overrides: Partial<TenantUser> = {}): TenantUser {
  return {
    id,
    tenant_id: TENANT.id,
    email: `${id}@acme.test`,
    full_name: name,
    role: roles[0],
    roles,
    status: 'active',
    locale: 'en',
    created_at: '2026-11-01T00:00:00Z',
    ...overrides,
  }
}

const ADA = user('u-ada', 'Ada Obi', ['tenant_admin'])
const BO = user('u-bo', 'Bo Chen', ['china_office_staff'])
const CY = user('u-cy', 'Cy Eze', ['customer'])

function renderTab(tenant = TENANT) {
  return render(withQuery(<UsersTab tenant={tenant} />))
}

beforeEach(() => {
  vi.clearAllMocks()
  access.support = true
  access.lifecycle = true
  vi.mocked(platformApi.tenantUsers).mockResolvedValue([ADA, BO, CY])
})

describe('UsersTab', () => {
  it('lists staff only, with every role', async () => {
    renderTab()
    expect(await screen.findByText('Ada Obi')).toBeInTheDocument()
    expect(screen.getByText('Bo Chen')).toBeInTheDocument()
    expect(screen.queryByText('Cy Eze')).not.toBeInTheDocument() // a customer account is not staff
  })

  it('offers recovery on admin rows only', async () => {
    renderTab()
    await screen.findByText('Ada Obi')
    expect(screen.getByRole('button', { name: 'Recovery actions for Ada Obi' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Recovery actions for Bo Chen' })).not.toBeInTheDocument()
  })

  it('resets an admin password with a reason', async () => {
    vi.mocked(platformApi.resetTenantAdminPassword).mockResolvedValue({
      user_id: ADA.id,
      action: 'reset-password',
      done_at: '2026-11-29T10:00:00Z',
      message: 'A password reset email was sent.',
    })
    renderTab()
    await userEvent.click(await screen.findByRole('button', { name: 'Recovery actions for Ada Obi' }))
    await userEvent.click(screen.getByRole('menuitem', { name: 'Send password reset' }))
    const dialog = screen.getByRole('dialog')
    const send = within(dialog).getByRole('button', { name: 'Send reset email' })
    expect(send).toBeDisabled() // no reason yet
    await userEvent.type(within(dialog).getByRole('textbox'), 'Ticket 41')
    await userEvent.click(send)
    expect(platformApi.resetTenantAdminPassword).toHaveBeenCalledWith(TENANT.id, ADA.id, 'Ticket 41')
  })

  it('hides recovery from a role without support, and the transfer without lifecycle', async () => {
    access.support = false
    access.lifecycle = false
    renderTab()
    await screen.findByText('Ada Obi')
    expect(screen.queryByRole('button', { name: /Recovery actions/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Transfer admin rights' })).not.toBeInTheDocument()
  })

  it('offers nothing on an offboarded tenant', async () => {
    renderTab({ ...TENANT, status: 'offboarded' as never })
    await screen.findByText('Ada Obi')
    expect(screen.queryByRole('button', { name: /Recovery actions/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Transfer admin rights' })).not.toBeInTheDocument()
  })

  it('requests a transfer, deactivating an admin who has no other role', async () => {
    vi.mocked(platformApi.transferTenantAdmin).mockResolvedValue({
      outcome: 'pending_approval',
      approval: {} as never,
    })
    renderTab()
    await userEvent.click(await screen.findByRole('button', { name: 'Transfer admin rights' }))
    const dialog = screen.getByRole('dialog')
    const newAdmin = within(dialog).getByRole('combobox', { name: 'New admin' })
    // Only active staff who are not admins yet can be chosen.
    expect(within(newAdmin).queryByRole('option', { name: /Ada Obi/ })).not.toBeInTheDocument()
    await userEvent.selectOptions(newAdmin, BO.id)
    await userEvent.selectOptions(within(dialog).getByRole('combobox', { name: /Take admin rights from/ }), ADA.id)
    const deactivate = within(dialog).getByRole('checkbox', { name: /Also deactivate Ada Obi/ })
    expect(deactivate).toBeChecked()
    expect(deactivate).toBeDisabled() // Ada has no other staff role

    const request = within(dialog).getByRole('button', { name: 'Request transfer' })
    await userEvent.type(within(dialog).getByRole('textbox', { name: /Reason/ }), 'Ada left')
    expect(request).toBeDisabled() // slug not typed yet
    await userEvent.type(within(dialog).getByRole('textbox', { name: /Type acme to confirm/ }), 'acme')
    await userEvent.click(request)
    expect(platformApi.transferTenantAdmin).toHaveBeenCalledWith(TENANT.id, {
      to_user_id: BO.id,
      from_user_id: ADA.id,
      deactivate_previous: true,
      reason: 'Ada left',
      confirm: 'acme',
    })
  })

  it('adds an admin without touching the others when nobody is chosen to replace', async () => {
    vi.mocked(platformApi.transferTenantAdmin).mockResolvedValue({ outcome: 'pending_approval', approval: {} as never })
    renderTab()
    await userEvent.click(await screen.findByRole('button', { name: 'Transfer admin rights' }))
    const dialog = screen.getByRole('dialog')
    await userEvent.selectOptions(within(dialog).getByRole('combobox', { name: 'New admin' }), BO.id)
    await userEvent.type(within(dialog).getByRole('textbox', { name: /Reason/ }), 'Second admin')
    await userEvent.type(within(dialog).getByRole('textbox', { name: /Type acme to confirm/ }), 'acme')
    await userEvent.click(within(dialog).getByRole('button', { name: 'Request transfer' }))
    expect(platformApi.transferTenantAdmin).toHaveBeenCalledWith(TENANT.id, {
      to_user_id: BO.id,
      reason: 'Second admin',
      confirm: 'acme',
    })
  })
})
