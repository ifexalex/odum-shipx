/**
 * Tenant notification templates (platform audit Phase 5c, C-35): every event with where its wording comes from,
 * variables inserted as `{name}` (the editor used to insert `{{name}}`, which the sender cannot render), Reset to default.
 */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { configApi, type NotificationTemplate } from '../../api/tenantManagement'
import { withQuery } from '../../test/queryWrapper'
import { NotificationTemplates } from './NotificationTemplates'

vi.mock('../../hooks/useQuota', () => ({ useQuota: () => ({ hasFeature: () => true }) }))
vi.mock('../../api/tenantManagement', async (importOriginal) => {
  const original = await importOriginal<typeof import('../../api/tenantManagement')>()
  return {
    ...original,
    configApi: {
      ...original.configApi,
      listNotificationTemplates: vi.fn(),
      upsertNotificationTemplate: vi.fn(),
      resetNotificationTemplate: vi.fn(),
    },
  }
})

const TEMPLATES: NotificationTemplate[] = [
  {
    event_type: 'customer_invite', channel: 'sms', template_body: 'Our own invite: {invite_link}', subject: null, source: 'tenant',
    default_body: '{company_name}: create your account {invite_link}', default_subject: null, default_source: 'platform',
    placeholders: ['company_name', 'name', 'invite_link'], id: 't1',
  },
  {
    event_type: 'payment_due', channel: 'sms', template_body: '{company_name}: pay {amount}', subject: null, source: 'built_in',
    default_body: '{company_name}: pay {amount}', default_subject: null, default_source: 'built_in',
    placeholders: ['company_name', 'amount'], id: null,
  },
]

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(configApi.listNotificationTemplates).mockResolvedValue(TEMPLATES)
})

describe('NotificationTemplates', () => {
  it('lists every event with its source', async () => {
    render(withQuery(<NotificationTemplates />))
    expect(await screen.findByText('Your own')).toBeInTheDocument()
    expect(screen.getByText('Built in')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Reset to default' })).toHaveLength(1) // only for the tenant's own
  })

  it('inserts the event’s own variables as {name}', async () => {
    vi.mocked(configApi.upsertNotificationTemplate).mockResolvedValue({ ...TEMPLATES[1]!, source: 'tenant' })
    render(withQuery(<NotificationTemplates />))
    await screen.findByText('Built in')
    await userEvent.click(screen.getByRole('button', { name: '+ {amount}' }))
    const saves = screen.getAllByRole('button', { name: 'Save template' })
    await userEvent.click(saves[1]!)
    expect(configApi.upsertNotificationTemplate).toHaveBeenCalledWith('payment_due', 'sms', {
      template_body: '{company_name}: pay {amount} {amount}',
      subject: undefined,
    })
  })

  it('resets the tenant’s own wording to the default', async () => {
    vi.mocked(configApi.resetNotificationTemplate).mockResolvedValue({ ...TEMPLATES[0]!, source: 'platform' })
    render(withQuery(<NotificationTemplates />))
    await userEvent.click(await screen.findByRole('button', { name: 'Reset to default' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText(/ShipX.s default/)).toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole('button', { name: 'Reset to default' }))
    expect(configApi.resetNotificationTemplate).toHaveBeenCalledWith('customer_invite', 'sms')
  })
})
