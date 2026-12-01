/**
 * How far the chase of an overdue subscription invoice has gone (platform audit Phase 4b, C-14): reminders at 1, 7
 * and 14 days overdue (stages 1–3), then a proposed suspension (stage 4). Shared by the Revenue page and Tenant 360.
 */
import type { SubscriptionInvoice } from '../api/platformRevenue'
import { formatDate } from './format'

export const REMINDER_STAGES = 3

export function dunningText(invoice: Pick<SubscriptionInvoice, 'state' | 'dunning_stage' | 'dunning_last_at'>): string {
  if (invoice.state !== 'overdue' && invoice.dunning_stage === 0) return '—'
  if (invoice.dunning_stage > REMINDER_STAGES) return 'Suspension proposed'
  if (invoice.dunning_stage === 0) return 'Not chased yet'
  const which = invoice.dunning_stage === REMINDER_STAGES ? 'Final reminder' : `Reminder ${invoice.dunning_stage}`
  return invoice.dunning_last_at ? `${which}, ${formatDate(invoice.dunning_last_at)}` : which
}
