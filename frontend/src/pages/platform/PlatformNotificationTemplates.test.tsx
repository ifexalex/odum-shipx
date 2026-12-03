/** Settings → Message templates (platform audit Phase 5c, C-35): ShipX's defaults, per channel; set and reset. */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { platformTemplatesApi, type PlatformTemplate } from '../../api/platformTemplates'
import { withQuery } from '../../test/queryWrapper'
import { PlatformNotificationTemplates } from './PlatformNotificationTemplates'

vi.mock('../../hooks/usePlatformSecurity', () => ({ useCanPlatform: () => true }))
vi.mock('../../api/platformTemplates', () => ({ platformTemplatesApi: { list: vi.fn(), set: vi.fn(), reset: vi.fn() } }))

const ROWS: PlatformTemplate[] = [
  {
    event_type: 'payment_due', channel: 'sms', placeholders: ['company_name', 'amount'],
    built_in: { body: '{company_name}: pay {amount}', subject: null },
    platform: { body: '{company_name}: please pay {amount}', subject: null, updated_at: '2026-12-01T00:00:00Z', updated_by_name: 'Ada' },
  },
  {
    event_type: 'shipment_update', channel: 'sms', placeholders: ['company_name', 'tracking_code', 'status'],
    built_in: { body: '{company_name}: {tracking_code} is now {status}.', subject: null }, platform: null,
  },
  {
    event_type: 'shipment_update', channel: 'whatsapp', placeholders: ['company_name'],
    built_in: { body: 'shipment_status_update', subject: null }, platform: null,
  },
]

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(platformTemplatesApi.list).mockResolvedValue(ROWS)
})

describe('PlatformNotificationTemplates', () => {
  it('shows each message with the default tenants get', async () => {
    render(withQuery(<PlatformNotificationTemplates />))
    expect(await screen.findByText('{company_name}: please pay {amount}')).toBeInTheDocument()
    expect(screen.getByText('ShipX default')).toBeInTheDocument()
    expect(screen.getByText('Built in')).toBeInTheDocument()
    expect(screen.queryByText('shipment_status_update')).toBeNull() // WhatsApp is on its own tab
  })

  it('sets a default with a variable', async () => {
    vi.mocked(platformTemplatesApi.set).mockResolvedValue(ROWS[1]!)
    render(withQuery(<PlatformNotificationTemplates />))
    const row = (await screen.findByText('Shipment update')).closest('tr')!
    await userEvent.click(within(row).getByRole('button', { name: 'Edit' }))
    const dialog = screen.getByRole('dialog')
    await userEvent.click(within(dialog).getByRole('button', { name: '+ {status}' }))
    await userEvent.click(within(dialog).getByRole('button', { name: 'Save default' }))
    expect(platformTemplatesApi.set).toHaveBeenCalledWith('shipment_update', 'sms', {
      template_body: '{company_name}: {tracking_code} is now {status}. {status}',
    })
  })

  it('resets a default to the built-in wording', async () => {
    vi.mocked(platformTemplatesApi.reset).mockResolvedValue({ ...ROWS[0]!, platform: null })
    render(withQuery(<PlatformNotificationTemplates />))
    await userEvent.click(await screen.findByRole('button', { name: 'Reset to built-in' }))
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Reset to built-in' }))
    expect(platformTemplatesApi.reset).toHaveBeenCalledWith('payment_due', 'sms')
  })
})
