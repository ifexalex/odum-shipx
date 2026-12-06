import { describe, expect, it } from 'vitest'
import { sameEmail, suggestEmail } from './emailTypos'

describe('suggestEmail', () => {
  it.each([
    ['ifexalex@gmaila.com', 'ifexalex@gmail.com'], // the address that locked a dev tenant admin out (2026-12-06)
    ['ada@gmial.com', 'ada@gmail.com'],
    ['ada@gmail.co', 'ada@gmail.com'],
    ['ada@hotmial.con', 'ada@hotmail.com'],
    ['Ada.Obi@Yahooo.com', 'Ada.Obi@yahoo.com'],
    ['li@qq.con', 'li@qq.com'],
  ])('suggests the provider %s was meant to be', (typed, meant) => {
    expect(suggestEmail(typed)).toBe(meant)
  })

  it.each(['ada@gmail.com', 'ops@kano-express.ng', 'bello@acme.com', 'li@163.com', 'not-an-email', '@gmail.com', 'ada@localhost'])(
    'leaves %s alone',
    (typed) => {
      expect(suggestEmail(typed)).toBeNull()
    },
  )
})

describe('sameEmail', () => {
  it('ignores case and surrounding spaces', () => {
    expect(sameEmail(' Ada@Gmail.com', 'ada@gmail.com ')).toBe(true)
    expect(sameEmail('ada@gmail.com', 'ada@gmaila.com')).toBe(false)
  })
})
