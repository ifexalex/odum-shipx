/**
 * 2.3 — Create Tenant: the provisioning form sends the nested backend contract, and (platform audit Phase 4b, C-04) can
 * start the tenant on a trial whose length defaults from Platform Settings. The admin's email is typed twice and a
 * mistyped provider is flagged (found live 2026-12-06: an admin created as `…@gmaila.com` was locked out).
 */
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformApi, platformSettingsApi, type Tenant } from '../../api/tenantManagement'
import { withQuery } from '../../test/queryWrapper'
import { CreateTenantPage } from './CreateTenantPage'

vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    platformApi: { ...original.platformApi, createTenant: vi.fn() },
    platformSettingsApi: { ...original.platformSettingsApi, get: vi.fn(), getPlans: vi.fn() },
  }
})

const CREATED = {
  id: 't9', company_name: 'Kano Express', slug: 'kano-express', subscription_tier: 'starter', status: 'active',
  primary_contact_email: 'ops@kano.test', primary_contact_phone: null, created_at: '2026-12-01T00:00:00Z', offboarded_at: null,
  reactivated_at: null,
} as Tenant

async function fillIn(): Promise<void> {
  await userEvent.type(screen.getByLabelText(/Company name/), 'Kano Express')
  await userEvent.type(screen.getByLabelText(/Primary contact email/), 'ops@kano.test')
  await userEvent.type(screen.getByLabelText(/Full name/), 'Bello Musa')
  await userEvent.type(screen.getByLabelText(/^Email/), 'bello@kano.test')
  await userEvent.type(screen.getByLabelText(/Confirm email/), 'Bello@kano.test ')
}

function renderPage() {
  return render(withQuery(<MemoryRouter><CreateTenantPage /></MemoryRouter>))
}

describe('CreateTenantPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(platformSettingsApi.getPlans).mockResolvedValue({ plans: {} } as never)
    vi.mocked(platformApi.createTenant).mockResolvedValue({ tenant: CREATED, admin_user: {} } as never)
  })

  it('starts the tenant on a trial of the default length when the platform has one', async () => {
    vi.mocked(platformSettingsApi.get).mockResolvedValue({ default_trial_days: 21 } as never)
    renderPage()
    await fillIn()
    expect(await screen.findByLabelText(/Trial length/)).toHaveValue(21)
    await userEvent.click(screen.getByRole('button', { name: 'Create tenant' }))
    expect(platformApi.createTenant).toHaveBeenCalledWith(
      expect.objectContaining({
        company_name: 'Kano Express',
        initial_admin: { email: 'bello@kano.test', full_name: 'Bello Musa' },
        trial_days: 21,
      }),
    )
    expect(await screen.findByText(/as a 21-day trial/)).toBeInTheDocument()
  })

  it('creates a paid tenant when the trial box is cleared', async () => {
    vi.mocked(platformSettingsApi.get).mockResolvedValue({ default_trial_days: 14 } as never)
    renderPage()
    await fillIn()
    await userEvent.click(await screen.findByLabelText(/Start with a free trial/))
    await userEvent.click(screen.getByRole('button', { name: 'Create tenant' }))
    expect(vi.mocked(platformApi.createTenant).mock.calls[0]![0]).not.toHaveProperty('trial_days')
  })

  it('refuses a trial length out of range', async () => {
    vi.mocked(platformSettingsApi.get).mockResolvedValue({ default_trial_days: 0 } as never)
    renderPage()
    await fillIn()
    await userEvent.click(screen.getByLabelText(/Start with a free trial/))
    const days = screen.getByLabelText(/Trial length/)
    await userEvent.clear(days)
    await userEvent.type(days, '400')
    expect(screen.getByRole('button', { name: 'Create tenant' })).toBeDisabled()
  })

  it('will not create the tenant until the admin email is typed the same twice', async () => {
    vi.mocked(platformSettingsApi.get).mockResolvedValue({ default_trial_days: 0 } as never)
    renderPage()
    await userEvent.type(screen.getByLabelText(/Company name/), 'Kano Express')
    await userEvent.type(screen.getByLabelText(/Primary contact email/), 'ops@kano.test')
    await userEvent.type(screen.getByLabelText(/Full name/), 'Bello Musa')
    await userEvent.type(screen.getByLabelText(/^Email/), 'bello@kano.test')
    const create = screen.getByRole('button', { name: 'Create tenant' })
    expect(create).toBeDisabled()
    await userEvent.type(screen.getByLabelText(/Confirm email/), 'bello@kano.tset')
    expect(screen.getByText("Doesn't match the email above")).toBeInTheDocument()
    expect(create).toBeDisabled()
    await userEvent.clear(screen.getByLabelText(/Confirm email/))
    await userEvent.type(screen.getByLabelText(/Confirm email/), 'bello@kano.test')
    expect(create).toBeEnabled()
  })

  it('offers the right provider for a mistyped one, and sends the address trimmed', async () => {
    vi.mocked(platformSettingsApi.get).mockResolvedValue({ default_trial_days: 0 } as never)
    renderPage()
    await userEvent.type(screen.getByLabelText(/Company name/), 'Kano Express')
    await userEvent.type(screen.getByLabelText(/Primary contact email/), 'ops@kano.test')
    await userEvent.type(screen.getByLabelText(/Full name/), 'Bello Musa')
    await userEvent.type(screen.getByLabelText(/^Email/), 'bello@gmaila.com')
    expect(screen.getByText('bello@gmail.com')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Use it' }))
    expect(screen.getByLabelText(/^Email/)).toHaveValue('bello@gmail.com')
    await userEvent.type(screen.getByLabelText(/Confirm email/), 'bello@gmail.com')
    await userEvent.click(screen.getByRole('button', { name: 'Create tenant' }))
    expect(platformApi.createTenant).toHaveBeenCalledWith(
      expect.objectContaining({ initial_admin: { email: 'bello@gmail.com', full_name: 'Bello Musa' } }),
    )
    expect(await screen.findByText(/link to set their password/)).toBeInTheDocument()
  })
})
