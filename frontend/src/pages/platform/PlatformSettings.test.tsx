/**
 * PlatformSettings' three panels read through React Query (audit FE-05). Each used to fetch in an effect and had no
 * tests. These pin what the effects did: fill the form from the server, report a failed read, and show a save at once.
 */
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError } from '../../api/client'
import { platformOpsApi } from '../../api/platformOps'
import { platformSettingsApi } from '../../api/tenantManagement'
import { withQuery } from '../../test/queryWrapper'
import { PlatformSettings } from './PlatformSettings'

vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    platformSettingsApi: {
      get: vi.fn(), update: vi.fn(), getGateways: vi.fn(), updateGateway: vi.fn(), testGateway: vi.fn(), getPlans: vi.fn(), updatePlan: vi.fn(),
    },
  }
})

vi.mock('../../api/platformOps', () => ({ platformOpsApi: { providers: vi.fn() } }))

const PLANS = {
  starter: { users: 5, containers_per_month: 10, storage_gb: 5 },
  business: { users: 25, containers_per_month: 50, storage_gb: 50 },
  enterprise: { users: 999999, containers_per_month: 999999, storage_gb: 999999 },
}
const failure = (detail: string) =>
  new ApiError({ type: 'about:blank', title: 'Server Error', status: 500, detail, error_code: 'INTERNAL' }, null)

function renderAt(path: string) {
  return render(withQuery(<MemoryRouter initialEntries={[path]}><PlatformSettings /></MemoryRouter>))
}

beforeEach(() => {
  for (const fn of Object.values(platformSettingsApi)) vi.mocked(fn).mockReset()
  vi.mocked(platformOpsApi.providers).mockResolvedValue([
    { channel: 'sms', provider: "Africa's Talking", configured: true, warning: null },
    { channel: 'whatsapp', provider: 'Meta WhatsApp Cloud API', configured: false, warning: null },
    { channel: 'email', provider: 'Amazon SES', configured: true, warning: null },
  ])
})

describe('PlatformSettings — what the page promises (PA-01, PA-08, PA-09)', () => {
  it('states that maintenance takes every tenant offline, in the text and the confirmation', async () => {
    vi.mocked(platformSettingsApi.get).mockResolvedValue({ platform_email_from: 'ops@shipx.test', max_tenants: 40, maintenance_mode: false })
    renderAt('/platform/settings')
    expect(await screen.findByText(/Takes ShipX offline for every tenant/)).toBeInTheDocument()
    expect(screen.queryByText(/Existing sessions keep working/)).toBeNull()
    await userEvent.click(screen.getByRole('switch', { name: 'Maintenance mode' }))
    await userEvent.click(screen.getByRole('button', { name: 'Save settings' }))
    expect(await screen.findByText(/Every tenant goes offline at once/)).toBeInTheDocument()
    expect(platformSettingsApi.update).not.toHaveBeenCalled()
  })

  it('edits the platform name, support email and default trial days', async () => {
    vi.mocked(platformSettingsApi.get).mockResolvedValue({
      platform_name: 'ShipX', support_email: 'help@shipx.test', platform_email_from: 'ops@shipx.test',
      max_tenants: 40, default_trial_days: 14, maintenance_mode: false,
    })
    vi.mocked(platformSettingsApi.update).mockResolvedValue({})
    renderAt('/platform/settings')
    const name = await screen.findByDisplayValue('ShipX')
    expect(screen.getByDisplayValue('help@shipx.test')).toBeInTheDocument()
    expect(screen.getByDisplayValue('14')).toBeInTheDocument()
    await userEvent.clear(name)
    await userEvent.type(name, 'ShipX Africa')
    await userEvent.click(screen.getByRole('button', { name: 'Save settings' }))
    await waitFor(() =>
      expect(platformSettingsApi.update).toHaveBeenCalledWith({
        platform_name: 'ShipX Africa', support_email: 'help@shipx.test', platform_email_from: 'ops@shipx.test',
        max_tenants: 40, default_trial_days: 14, maintenance_mode: false,
        notification_unit_costs: { sms: null, whatsapp: null, email: null },
      }),
    )
  })

  it('says which providers actually send, and that the stored keys are not used yet', async () => {
    vi.mocked(platformSettingsApi.getGateways).mockResolvedValue({ sms: { api_key: '****', sender_id: 'ShipX' }, whatsapp: {}, email: {} })
    renderAt('/platform/settings/notifications')
    expect(await screen.findByText(/Africa's Talking for SMS/)).toBeInTheDocument()
    expect(screen.getByText(/Meta WhatsApp Cloud API for WhatsApp \(not configured\)/)).toBeInTheDocument()
    expect(screen.getByText(/not\s+used to send yet/)).toBeInTheDocument()
  })

  it('sends a real test to the typed number and shows what the provider said', async () => {
    vi.mocked(platformSettingsApi.getGateways).mockResolvedValue({ sms: { api_key: '****', sender_id: 'ShipX' }, whatsapp: {}, email: {} })
    vi.mocked(platformSettingsApi.testGateway).mockResolvedValue({
      channel: 'sms', provider: "Africa's Talking", success: false, destination: '+23481****253', message_id: null,
      error: "Africa's Talking refused the request: HTTP 401 (check the API key and username)", tested_at: '2026-11-29T10:00:00Z',
    })
    renderAt('/platform/settings/notifications')
    const [smsTest] = await screen.findAllByRole('button', { name: 'Send test' })
    await userEvent.click(smsTest!)
    const dialog = await screen.findByRole('dialog')
    const send = within(dialog).getByRole('button', { name: 'Send test' })
    expect(send).toBeDisabled()
    await userEvent.type(within(dialog).getByLabelText('Phone number'), '0816 976 0253')
    await userEvent.click(send)
    expect(platformSettingsApi.testGateway).toHaveBeenCalledWith('sms', '0816 976 0253')
    expect(await within(dialog).findByText(/HTTP 401 \(check the API key and username\)/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Check fields' })).toBeNull()
  })
})

describe('PlatformSettings — General', () => {
  it('fills the form from the saved settings', async () => {
    vi.mocked(platformSettingsApi.get).mockResolvedValue({ platform_email_from: 'ops@shipx.test', max_tenants: 40, maintenance_mode: false })
    renderAt('/platform/settings')
    expect(await screen.findByDisplayValue('ops@shipx.test')).toBeInTheDocument()
    expect(screen.getByDisplayValue('40')).toBeInTheDocument()
  })

  it('says so when the settings cannot be read', async () => {
    vi.mocked(platformSettingsApi.get).mockRejectedValue(failure('Something went wrong on our side. Try again; if it keeps happening, contact support.'))
    renderAt('/platform/settings')
    expect(await screen.findByText('Something went wrong on our side. Try again; if it keeps happening, contact support.')).toBeInTheDocument()
    expect(screen.queryByText('Loading settings…')).toBeNull()
  })

  it('saves what was edited and confirms it', async () => {
    vi.mocked(platformSettingsApi.get).mockResolvedValue({ platform_email_from: 'ops@shipx.test', max_tenants: 40, maintenance_mode: false })
    vi.mocked(platformSettingsApi.update).mockResolvedValue({ platform_email_from: 'ops@shipx.test', max_tenants: 60, maintenance_mode: false })
    renderAt('/platform/settings')
    const max = await screen.findByDisplayValue('40')
    await userEvent.clear(max)
    await userEvent.type(max, '60')
    await userEvent.click(screen.getByRole('button', { name: 'Save settings' }))
    await waitFor(() =>
      expect(platformSettingsApi.update).toHaveBeenCalledWith({
        platform_email_from: 'ops@shipx.test', max_tenants: 60, maintenance_mode: false,
        notification_unit_costs: { sms: null, whatsapp: null, email: null },
      }),
    )
    expect(await screen.findByText('Platform settings saved')).toBeInTheDocument()
    expect(screen.getByDisplayValue('60')).toBeInTheDocument()
  })

  it('saves a cost per message, and a blank one as no estimate', async () => {
    vi.mocked(platformSettingsApi.get).mockResolvedValue({ max_tenants: 40, notification_unit_costs: { sms: 0.025, whatsapp: null, email: null } })
    vi.mocked(platformSettingsApi.update).mockResolvedValue({ max_tenants: 40 })
    renderAt('/platform/settings')
    expect(await screen.findByDisplayValue('0.025')).toBeInTheDocument()
    await userEvent.type(screen.getByLabelText('Per email'), '0.0001')
    await userEvent.click(screen.getByRole('button', { name: 'Save settings' }))
    await waitFor(() =>
      expect(vi.mocked(platformSettingsApi.update).mock.calls[0]?.[0].notification_unit_costs).toEqual({ sms: 0.025, whatsapp: null, email: 0.0001 }),
    )
  })

  it('keeps the form and reports a failed save', async () => {
    vi.mocked(platformSettingsApi.get).mockResolvedValue({ platform_email_from: 'ops@shipx.test', max_tenants: 40, maintenance_mode: false })
    vi.mocked(platformSettingsApi.update).mockRejectedValue(failure('max_tenants is below the current tenant count'))
    renderAt('/platform/settings')
    await screen.findByDisplayValue('40')
    await userEvent.click(screen.getByRole('button', { name: 'Save settings' }))
    expect(await screen.findByText('Something went wrong on our side. Try again; if it keeps happening, contact support.')).toBeInTheDocument()
    expect(screen.getByDisplayValue('ops@shipx.test')).toBeInTheDocument()
  })
})

describe('PlatformSettings — Notification providers', () => {
  it('shows a card per provider with its saved values', async () => {
    vi.mocked(platformSettingsApi.getGateways).mockResolvedValue({ sms: { sender_id: 'ShipX' }, whatsapp: {}, email: {} })
    renderAt('/platform/settings/notifications')
    expect(await screen.findByDisplayValue('ShipX')).toBeInTheDocument()
    expect(platformSettingsApi.getGateways).toHaveBeenCalledTimes(1)
  })

  it('says so when the providers cannot be read', async () => {
    vi.mocked(platformSettingsApi.getGateways).mockRejectedValue(failure('Something went wrong on our side. Try again; if it keeps happening, contact support.'))
    renderAt('/platform/settings/notifications')
    expect(await screen.findByText('Something went wrong on our side. Try again; if it keeps happening, contact support.')).toBeInTheDocument()
  })
})

describe('PlatformSettings — Plans & limits', () => {
  it('shows each tier with its limits', async () => {
    vi.mocked(platformSettingsApi.getPlans).mockResolvedValue({ plans: PLANS })
    renderAt('/platform/settings/plans')
    expect(await screen.findByRole('button', { name: 'Save starter limits' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Save business limits' })).toBeInTheDocument()
    expect(screen.getByDisplayValue('25')).toBeInTheDocument()
  })

  it('says so when the plans cannot be read', async () => {
    vi.mocked(platformSettingsApi.getPlans).mockRejectedValue(failure('Something went wrong on our side. Try again; if it keeps happening, contact support.'))
    renderAt('/platform/settings/plans')
    expect(await screen.findByText('Something went wrong on our side. Try again; if it keeps happening, contact support.')).toBeInTheDocument()
  })

  it('saves a tier and keeps the page showing the plans', async () => {
    vi.mocked(platformSettingsApi.getPlans).mockResolvedValue({ plans: PLANS })
    vi.mocked(platformSettingsApi.updatePlan).mockResolvedValue({ plans: { ...PLANS, starter: { ...PLANS.starter, users: 8 } } })
    renderAt('/platform/settings/plans')
    await userEvent.click(await screen.findByRole('button', { name: 'Save starter limits' }))
    await waitFor(() => expect(platformSettingsApi.updatePlan).toHaveBeenCalledWith('starter', { users: 5, containers_per_month: 10, storage_gb: 5 }))
    expect(screen.getByRole('button', { name: 'Save enterprise limits' })).toBeInTheDocument()
  })

  it('shows the price read-only from the plan version and saves limits and the description', async () => {
    const fullPlans = {
      starter: { users: 5, containers_per_month: 5, storage_gb: 5, warehouses: 2, messages_per_month: 1500 },
      business: { users: 20, containers_per_month: 15, storage_gb: 25, warehouses: 5, messages_per_month: 6000 },
      enterprise: { users: 100, containers_per_month: 40, storage_gb: 100, warehouses: 999999, messages_per_month: 18000 },
    }
    const pricing = {
      starter: { name: 'Starter', version: 2, monthly_price_ngn: 75000, monthly_price_usd: 52, description: 'Starter tier' },
      business: { name: 'Business', version: 1, monthly_price_ngn: 200000, monthly_price_usd: 138, description: 'Business tier' },
      enterprise: { name: 'Enterprise', version: 1, monthly_price_ngn: null, monthly_price_usd: 345, description: 'Enterprise tier' },
    }
    vi.mocked(platformSettingsApi.getPlans).mockResolvedValue({ plans: fullPlans, pricing })
    vi.mocked(platformSettingsApi.updatePlan).mockResolvedValue({
      plans: { ...fullPlans, starter: { ...fullPlans.starter, warehouses: 3, messages_per_month: 2000 } },
      pricing: { ...pricing, starter: { ...pricing.starter, version: 3, description: 'Small teams' } },
    })
    renderAt('/platform/settings/plans')

    // Prices come from the plan version (migration 096) and are changed on the Plans page, with a second admin.
    const starterPrice = await screen.findByTestId('starter-price')
    expect(starterPrice).toHaveTextContent('Price (version 2)')
    expect(starterPrice).toHaveTextContent(/75,000 · \$52(\.00)? a month/)
    expect(screen.getByTestId('enterprise-price')).not.toHaveTextContent('₦')
    expect(screen.queryByDisplayValue('75000')).not.toBeInTheDocument()
    expect(screen.getAllByRole('link', { name: 'Change the price (needs a second admin)' })[0]).toHaveAttribute('href', '/platform/plans')

    const whInput = screen.getByDisplayValue('2')
    await userEvent.clear(whInput)
    await userEvent.type(whInput, '3')
    const msgInput = screen.getByDisplayValue('1500')
    await userEvent.clear(msgInput)
    await userEvent.type(msgInput, '2000')
    const description = screen.getByDisplayValue('Starter tier')
    await userEvent.clear(description)
    await userEvent.type(description, 'Small teams')

    await userEvent.click(screen.getByRole('button', { name: 'Save starter plan' }))

    await waitFor(() =>
      expect(platformSettingsApi.updatePlan).toHaveBeenCalledWith('starter', {
        users: 5,
        containers_per_month: 5,
        storage_gb: 5,
        warehouses: 3,
        messages_per_month: 2000,
        description: 'Small teams',
      }),
    )
    expect(await screen.findByText('Plan updated')).toBeInTheDocument()
  })
})
