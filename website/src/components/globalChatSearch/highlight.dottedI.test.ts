import { expect, it } from 'vitest'
import { matchRanges } from './highlight'

it('keeps ranges aligned after a dotted capital i', () => {
  expect(matchRanges('İstanbul', 'bul')).toEqual([[5, 8]])
})
