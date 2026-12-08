/**
 * The render benchmark's run folding (scripts/lib/bench-stats.mjs): commits and
 * renders are gated on the lowest run, so one run that timing split into extra
 * commits cannot fail the budget, and that run is reported with the commit
 * roots and components its extra commits came from.
 */
import { describe, expect, it } from 'vitest'
// @ts-expect-error -- untyped .mjs helper shared with the Node benchmark
import { extraCommits, gatedValue, median } from '../../scripts/lib/bench-stats.mjs'

const run = (commits: number, renders: number, dispatches: number, roots: Record<string, number>, comp: Record<string, number>) => ({
  commits, renders, dispatches, selectorCalls: dispatches * 100, roots,
  comp: Object.fromEntries(Object.entries(comp).map(([k, n]) => [k, { n, mounts: 0 }])),
})

// Three s1x5 samples from one CI job: two runs with two extra commits each.
const runs = [
  run(199, 9477, 1426, { 'Sidebar:hook': 150, 'App:selector': 2 }, { SessionRow: 7000, ChatPage: 30 }),
  run(199, 9529, 1474, { 'Sidebar:hook': 150, 'App:selector': 2 }, { SessionRow: 7040, ChatPage: 30 }),
  run(197, 8025, 1342, { 'Sidebar:hook': 150 }, { SessionRow: 6000, ChatPage: 30 }),
]

describe('bench-stats', () => {
  it('gates commits and renders on the lowest run and the rest on the median', () => {
    expect(gatedValue(runs, 'commits')).toBe(197)
    expect(gatedValue(runs, 'renders')).toBe(8025)
    expect(gatedValue(runs, 'dispatches')).toBe(1426)
    expect(gatedValue(runs, 'selectorCalls')).toBe(142600)
    expect(median([4, 1, 3, 2])).toBe(2.5)
  })

  it('still sees a change that raises every run', () => {
    const raised = runs.map((r) => ({ ...r, renders: r.renders + 2000 }))
    expect(gatedValue(raised, 'renders')).toBe(10025)
  })

  it('names the roots and components of the extra commits', () => {
    const extra = extraCommits(runs)
    expect(extra.map((e: { run: number }) => e.run)).toEqual([1, 2])
    expect(extra[0]).toEqual({
      run: 1, commits: 2, renders: 1452,
      roots: { 'App:selector': 2 }, components: { SessionRow: 1000 },
    })
  })

  it('reports nothing when the runs agree or there is one run', () => {
    expect(extraCommits([runs[2], runs[2]])).toEqual([])
    expect(extraCommits([runs[0]])).toEqual([])
  })
})
