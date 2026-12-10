import { describe, expect, it, beforeEach } from 'vitest'
import { EXPLORE_SHARE, RECOMMENDED_TOP, exploreSeed, rankByUsage, usageScore } from './usageRank'

type App = { name: string; displayName: string; _registry?: string }

const app = (name: string, extra: Partial<App> = {}): App => ({ name, displayName: name, ...extra })

// 20 scored apps s00..s19 (s00 best) and 5 with no score n0..n4.
const scored = Array.from({ length: 20 }, (_, i) => app(`s${String(i).padStart(2, '0')}`))
const unscored = Array.from({ length: 5 }, (_, i) => app(`n${i}`))
const scores = Object.fromEntries(scored.map((a, i) => [a.name, 1 - i / 100]))
const all = [...unscored, ...scored].reverse()

const rank = (seed: string, apps: readonly App[] = all, extra = {}) =>
  rankByUsage(apps, { seed, scores, ...extra }).map(a => a.name)

describe('rankByUsage', () => {
  // The score slots are the first-screen rows the explore picks do not take:
  // with ten rows and two picks they sit at positions 0,1,2, 4,5, 7,8,9.
  const scoreSlots = (out: string[]) => out.filter((_, i) => i < RECOMMENDED_TOP && i !== 3 && i !== 6)

  it('fills 80% of the first screen with scored apps, better ones more often', () => {
    const seen = new Map<string, number>()
    const days = 2000
    for (let d = 0; d < days; d++) {
      const slots = scoreSlots(rank(`day${d}:x`))
      expect(slots).toHaveLength(8)
      for (const n of slots) {
        expect(n.startsWith('s')).toBe(true)
        seen.set(n, (seen.get(n) ?? 0) + 1)
      }
    }
    const share = (n: string) => (seen.get(n) ?? 0) / days
    expect(share('s00')).toBeGreaterThan(share('s07'))
    expect(share('s07')).toBeGreaterThan(share('s15'))
    // No fixed best-8: the 9th and the last scored app still win score slots.
    expect(share('s08')).toBeGreaterThan(0.1)
    expect(share('s19')).toBeGreaterThan(0)
    expect(share('s07')).toBeLessThan(0.9)
  })

  it('varies which app leads, and keeps a far better app first', () => {
    const leads = new Set<string>()
    for (let d = 0; d < 200; d++) leads.add(rank(`day${d}:x`)[0])
    expect(leads.size).toBeGreaterThan(3)
    // 0.003 is 1/40 of 0.12: 8 * ln(40) = 29.5 is more than the widest gap two
    // Gumbel draws from a 32-bit generator can open (about 25.3), so only a
    // draw of exactly 0 (1 in 2 ** 32) could put another app ahead of s00.
    const far = { ...scores, s00: 0.12 }
    for (const s of Object.keys(far)) if (s !== 's00') far[s] = 0.003
    for (let d = 0; d < 200; d++) {
      expect(rankByUsage(all, { seed: `day${d}:y`, scores: far })[0].name).toBe('s00')
    }
  })

  it('gives about 20% of the first screen to explore picks from outside the score slots', () => {
    const out = rank('2026-12-08:a')
    const slots = new Set(scoreSlots(out))
    const explore = out.slice(0, RECOMMENDED_TOP).filter(n => !slots.has(n))
    expect(explore).toHaveLength(Math.round(RECOMMENDED_TOP * EXPLORE_SHARE))
    expect(explore).toHaveLength(2)
  })

  it('keeps score order after the first screen', () => {
    const tail = rank('2026-12-08:b').slice(RECOMMENDED_TOP).filter(n => n.startsWith('s'))
    expect(tail).toEqual([...tail].sort())
  })

  it('fills score slots with unscored apps by name when too few apps are scored', () => {
    const out = rankByUsage(all, { seed: 'k', scores: { s05: 0.5 } }).map(a => a.name)
    expect(scoreSlots(out)[0]).toBe('s05')
    expect(scoreSlots(out).slice(1)).toEqual([...scoreSlots(out).slice(1)].sort())
  })

  it('never repeats or drops an app', () => {
    for (const seed of ['a', 'b', 'c', 'd', 'e', 'f']) {
      const out = rank(seed)
      expect(new Set(out).size).toBe(all.length)
      expect([...out].sort()).toEqual(all.map(a => a.name).sort())
    }
  })

  it('holds still for one seed and changes across seeds', () => {
    expect(rank('2026-12-08:x')).toEqual(rank('2026-12-08:x'))
    const heads = new Set(['1', '2', '3', '4', '5', '6', '7', '8'].map(d => rank(`2026-12-0${d}:x`).slice(0, 10).join()))
    expect(heads.size).toBeGreaterThan(1)
  })

  it('lets apps with no data reach the first screen through explore', () => {
    const reached = new Set<string>()
    for (let d = 0; d < 60; d++) {
      for (const n of rank(`day${d}:x`).slice(0, RECOMMENDED_TOP)) if (n.startsWith('n')) reached.add(n)
    }
    expect([...reached].sort()).toEqual(['n0', 'n1', 'n2', 'n3', 'n4'])
  })

  it('lists apps with no data after the scored ones, by name', () => {
    const tail = rank('z').slice(RECOMMENDED_TOP)
    const unscoredTail = tail.filter(n => n.startsWith('n'))
    expect(tail.slice(tail.length - unscoredTail.length)).toEqual(unscoredTail)
    expect(unscoredTail).toEqual([...unscoredTail].sort())
  })

  it('does not score a row from an added registry, even under an official name', () => {
    expect(usageScore(app('s00', { _registry: 'mine' }), scores)).toBeUndefined()
    const out = rank('q', [app('s00', { _registry: 'mine' }), app('s05')], { top: 1, exploreShare: 0 })
    expect(out[0]).toBe('s05')
  })

  it('keeps plain score order, with no explore picks, on a list no longer than the first screen', () => {
    // With nothing beyond the first screen, the only explore candidates would
    // be the lowest rows, and the same bottom row would move up for everyone.
    for (const size of [3, 5, RECOMMENDED_TOP]) {
      const list = [unscored[0], ...scored.slice(0, size - 1)]
      const want = rankByUsage(list, { seed: 'x', scores, exploreShare: 0 }).map(a => a.name)
      for (const seed of ['a', 'b', 'c', 'd']) expect(rank(seed, list)).toEqual(want)
      expect(want[want.length - 1]).toBe('n0')
    }
  })

  it('explores once the list has one row beyond the first screen', () => {
    const list = [...scored.slice(0, RECOMMENDED_TOP), unscored[0]]
    const heads = new Set(['a', 'b', 'c', 'd', 'e', 'f'].map(seed => rank(seed, list).slice(0, RECOMMENDED_TOP).join()))
    expect(heads.size).toBeGreaterThan(1)
  })

  it('keeps plain name order, with no explore picks, when no row has a score', () => {
    const names = all.map(a => a.name).sort()
    for (const seed of ['a', 'b', 'c']) {
      expect(rankByUsage(all, { seed, scores: {} }).map(a => a.name)).toEqual(names)
      expect(rankByUsage(all, { seed, scores: { other: 0.5 } }).map(a => a.name)).toEqual(names)
    }
  })

  it('does not reorder its input', () => {
    const input = [...all]
    rank('m', input)
    expect(input).toEqual(all)
  })
})

describe('exploreSeed', () => {
  beforeEach(() => localStorage.clear())

  it('is the UTC day plus an id kept in this browser', () => {
    const a = exploreSeed(new Date('2026-12-08T23:00:00Z'))
    const b = exploreSeed(new Date('2026-12-08T01:00:00Z'))
    const c = exploreSeed(new Date('2026-12-09T01:00:00Z'))
    expect(a).toBe(b)
    expect(a.startsWith('2026-12-08:')).toBe(true)
    expect(c).toBe(a.replace('2026-12-08', '2026-12-09'))
  })
})

