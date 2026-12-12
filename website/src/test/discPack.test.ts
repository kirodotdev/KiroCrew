import { describe, expect, it } from 'vitest'
import fixture from './fixtures/discPack.json'
import { PACK_ROUNDS, discShifts, gapOf, separate, touching } from '../pages/overview/memoryGraph/discPack'

type Case = { name: string; x: number[]; y: number[]; r: number[]; shifts: number[]; extra: number }
const cases = (fixture as { cases: Case[] }).cases
const discsOf = (c: Case) => c.r.map((r, i) => ({ x: c.x[i], y: c.y[i], r }))
/** Each case is packed once for the whole file: a pack of the larger case takes
 *  seconds under coverage, and every test below reads the same result. */
const packs = new Map<Case, Float64Array>()
const packOf = (c: Case) => { let s = packs.get(c); if (!s) { s = discShifts(discsOf(c)); packs.set(c, s) } return s }
/** CPU-bound under coverage (a pack is O(discs^2) per round): its own bound, not the suite's 15 s. */
const PACK_TIMEOUT_MS = 60_000

describe('the page packer is the build\'s _separate, bit for bit', () => {
  it.each(cases.map(c => [c.name, c] as const))('%s', (_name, c) => {
    const got = packOf(c)
    expect(got.length).toBe(c.shifts.length)
    // Every number, compared with Object.is: the page and Python give the same bits.
    const differ = c.shifts.flatMap((want, i) => (Object.is(got[i], want) ? [] : [i]))
    expect(differ).toEqual([])
  }, PACK_TIMEOUT_MS)

  it('pins both a case that clears in the build\'s rounds and one that needs more', () => {
    expect(cases.map(c => c.extra > 0).sort()).toEqual([false, true])
  })
})

describe('discShifts', () => {
  const placed = (discs: { x: number; y: number; r: number }[], packed?: Float64Array) => {
    const s = packed ?? discShifts(discs)
    const cp = Float64Array.from(discs.flatMap((d, i) => [d.x + s[2 * i], d.y + s[2 * i + 1]]))
    return { s, cp, rad: Float64Array.from(discs, d => d.r) }
  }

  it('leaves no two rims touching', () => {
    for (const c of cases) {
      const { cp, rad } = placed(discsOf(c), packOf(c))
      expect(touching(cp, rad)).toBe(false)
    }
  }, PACK_TIMEOUT_MS)

  it('keeps going past the build\'s rounds while rims touch', () => {
    const c = cases.find(k => k.extra > 0)!
    const discs = discsOf(c)
    const cp0 = Float64Array.from(discs.flatMap(d => [d.x, d.y])), rad = Float64Array.from(discs, d => d.r)
    expect(touching(separate(cp0, rad, gapOf(rad), PACK_ROUNDS), rad)).toBe(true)
    expect(touching(placed(discs, packOf(c)).cp, rad)).toBe(false)
  }, PACK_TIMEOUT_MS)

  it('parts discs on one centre near where they were, not by blowing the whole picture up', () => {
    // Two discs at one centre push each other along no direction until set a little apart.
    const { s, cp, rad } = placed([{ x: 0, y: 0, r: 5 }, { x: 0, y: 0, r: 5 }, { x: 40, y: 0, r: 5 }])
    expect(touching(cp, rad)).toBe(false)
    expect(Math.max(...[...s].map(Math.abs))).toBeLessThan(20)
  })

  it('moves nothing when no disc grew into another', () => {
    const { s } = placed([{ x: 0, y: 0, r: 5 }, { x: 100, y: 0, r: 5 }])
    expect([...s]).toEqual([0, 0, 0, 0])
  })
})
