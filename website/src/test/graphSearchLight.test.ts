import { describe, it, expect } from 'vitest'

import { SEARCH } from '../../scripts/cosmos-graph-activity.mjs'
import {
  SEARCH_DIM_MS, SEARCH_EXIT_MS, SEARCH_PULSE_MS, SEARCH_PULSE_TOP, SEARCH_RISE_MS, SEARCH_SPREAD_MS,
  KEPT_NO_HIT, dimAt, packSearch, planSearch, rankDelay,
} from '../pages/overview/memoryGraph/graphSearchLight'

const match = (id: string, score: number, cluster = 0) => ({ id, score, cluster })
const node = (id: string, cluster = 0) => ({ id, cluster, kind: 'fact', x: 0, y: 0, weight: 1, label: id, ref: id, record: { kind: 'fact', id } })

describe('the search light-up plan', () => {
  it('uses the same timings as the point shader', () => {
    expect(SEARCH).toEqual({ RISE_MS: SEARCH_RISE_MS, DIM_MS: SEARCH_DIM_MS, EXIT_MS: SEARCH_EXIT_MS, PULSE_MS: SEARCH_PULSE_MS })
    // The rest of the graph lands with the last hit.
    expect(SEARCH_DIM_MS).toBe(SEARCH_SPREAD_MS + SEARCH_RISE_MS)
  })

  it('lights by rank: the best at once, the last at the end of the spread, earliest ranks closest together', () => {
    expect(rankDelay(0, 50)).toBe(0)
    expect(rankDelay(49, 50)).toBeCloseTo(SEARCH_SPREAD_MS)
    expect(rankDelay(1, 50) - rankDelay(0, 50)).toBeGreaterThan(rankDelay(49, 50) - rankDelay(48, 50))
    expect(rankDelay(0, 1)).toBe(0)
  })

  it('ranks by score whatever order the server sent, glows relative to the set, and pulses only the top ten', () => {
    const matches = Array.from({ length: 30 }, (_, i) => match(`m${i}`, i / 29, i % 3))
    const plan = planSearch(matches, 1000, 0)
    const best = plan.hits.get('m29')!, worst = plan.hits.get('m0')!
    expect(best).toEqual({ at: 1000, glow: 1, pulse: true })
    expect(worst.at).toBeCloseTo(1000 + SEARCH_SPREAD_MS)
    expect(worst.glow).toBe(0)
    expect([...plan.hits.values()].filter(h => h.pulse)).toHaveLength(SEARCH_PULSE_TOP)
  })

  it('packs arrival and glow for the shown marks, -1 for what is no hit', () => {
    const plan = planSearch([match('a', 1), match('b', 0)], 500, 0)
    const { at, strength } = packSearch(plan, { items: [node('x'), node('a'), node('b')] as never }, 100)
    expect([...at]).toEqual([-1, 400, 400 + SEARCH_SPREAD_MS])
    expect(strength[1]).toBeCloseTo(1.999)
    expect(strength[2]).toBeCloseTo(1)
  })

  it('packs a kept mark that is no hit as KEPT_NO_HIT with no glow, and leaves a kept hit as its hit', () => {
    const plan = planSearch([match('a', 1), match('b', 0)], 500, 0)
    const items = { items: [node('x'), node('a'), node('b'), node('y')] as never }
    const plain = packSearch(plan, items, 100)
    const kept = packSearch(plan, items, 100, new Set(['x', 'a']))
    expect([...kept.at]).toEqual([KEPT_NO_HIT, plain.at[1], plain.at[2], -1])
    expect([...kept.strength]).toEqual([...plain.strength])
    expect(kept.strength[0]).toBe(0)
  })

  it('starts a new search from how dim the graph is, and an exit takes it back to none', () => {
    const plan = planSearch([match('a', 1)], 0, 0)
    expect(dimAt(null, 0, null)).toBe(0)
    expect(dimAt(plan, 0, null)).toBe(0)
    const mid = dimAt(plan, SEARCH_DIM_MS / 2, null)
    expect(mid).toBeGreaterThan(0.5)
    expect(mid).toBeLessThan(1)
    expect(dimAt(plan, SEARCH_DIM_MS * 2, null)).toBe(1)
    expect(dimAt(planSearch([match('a', 1)], 0, 0.9), 0, null)).toBeCloseTo(0.9)
    expect(dimAt(plan, SEARCH_DIM_MS * 2 + SEARCH_EXIT_MS, SEARCH_DIM_MS * 2)).toBe(0)
  })
})
