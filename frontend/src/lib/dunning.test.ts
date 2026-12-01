import { describe, expect, it } from 'vitest'
import { dunningText } from './dunning'

describe('dunningText', () => {
  it('names each stage of the chase', () => {
    expect(dunningText({ state: 'paid', dunning_stage: 0, dunning_last_at: null })).toBe('—')
    expect(dunningText({ state: 'overdue', dunning_stage: 0, dunning_last_at: null })).toBe('Not chased yet')
    expect(dunningText({ state: 'overdue', dunning_stage: 1, dunning_last_at: null })).toBe('Reminder 1')
    expect(dunningText({ state: 'overdue', dunning_stage: 3, dunning_last_at: null })).toBe('Final reminder')
    expect(dunningText({ state: 'overdue', dunning_stage: 4, dunning_last_at: '2026-11-20T10:00:00Z' })).toBe('Suspension proposed')
    expect(dunningText({ state: 'paid', dunning_stage: 2, dunning_last_at: '2026-11-20T10:00:00Z' })).toMatch(/^Reminder 2, /)
  })
})
