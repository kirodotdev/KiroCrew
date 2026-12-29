import { describe, expect, it } from 'vitest'
import { normalizeUsageScores } from './useAppsData'

describe('normalizeUsageScores', () => {
  it('keeps finite scores in [0, 1] by app name', () => {
    expect(normalizeUsageScores({ a: 0.5, b: 0, c: 1 })).toEqual({ a: 0.5, b: 0, c: 1 })
  })

  it('drops every entry that is not a usable score', () => {
    expect(normalizeUsageScores({
      nan: Number.NaN, inf: Infinity, neg: -0.1, big: 2, str: '0.5', bool: true, nul: null, ok: 0.2,
    })).toEqual({ ok: 0.2 })
  })

  it.each([undefined, null, 'x', 3, [0.5], true])('reads %p as no scores', raw => {
    expect(normalizeUsageScores(raw)).toEqual({})
  })
})
