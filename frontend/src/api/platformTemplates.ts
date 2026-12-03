/**
 * ShipX's default notification templates (platform audit Phase 5c, C-35): the wording every tenant gets until it
 * writes its own. Per event and channel: the built-in text, ShipX's default if set, and the event's variables.
 */
import { apiRequest } from './client'

export type TemplateChannel = 'sms' | 'email' | 'whatsapp'

export interface PlatformTemplate {
  event_type: string
  channel: TemplateChannel
  placeholders: string[]
  built_in: { body: string; subject: string | null }
  platform: { body: string; subject: string | null; updated_at: string; updated_by_name: string | null } | null
}

export const platformTemplatesApi = {
  list: () => apiRequest<PlatformTemplate[]>({ method: 'GET', path: '/v1/platform/notification-templates' }),
  set: (eventType: string, channel: TemplateChannel, body: { template_body: string; subject?: string }) =>
    apiRequest<PlatformTemplate>({
      method: 'PUT',
      path: `/v1/platform/notification-templates/${eventType}/${channel}`,
      body,
    }),
  reset: (eventType: string, channel: TemplateChannel) =>
    apiRequest<PlatformTemplate>({ method: 'DELETE', path: `/v1/platform/notification-templates/${eventType}/${channel}` }),
}
