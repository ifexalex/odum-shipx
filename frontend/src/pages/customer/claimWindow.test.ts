import { describe, expect, it } from 'vitest'
import { claimWindowCopy } from './claimWindow'

describe('claimWindowCopy (journey audit CU-13)', () => {
  it("states the tenant's window from collection", () => {
    expect(claimWindowCopy(7)).toBe('Report damage within 7 days of collecting your goods')
    expect(claimWindowCopy(1)).toBe('Report damage within 1 day of collecting your goods')
  })

  it('never guesses a number while the setting loads', () => {
    expect(claimWindowCopy(undefined)).toBe('Report damage soon after you collect your goods')
  })
})
