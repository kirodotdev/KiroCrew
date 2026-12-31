import { describe, expect, it } from 'vitest'
import type { GraphOverview } from '../api/client/memory'
import { fmtNumber, fmtPercentFloor } from '../i18n/format'
import { i18nT } from '../i18n/t'
import { BUILD_PHASES, graphBuildSteps } from '../pages/overview/memoryGraph/graphBuildSteps'

const K = 'pages.overview.memoryGraphTab.'
const building = (extra: Partial<GraphOverview>): GraphOverview => ({ status: 'building', progress: 0.3, rows: 23015, ...extra })
const current = (o: GraphOverview) => graphBuildSteps(o)!.stages.find(s => s.state === 'current')!

describe('graphBuildSteps', () => {
  it('lists every stage in order: earlier ones done, the current one marked, later ones to come', () => {
    const steps = graphBuildSteps(building({ phase: 'link', done: 4, total: 30 }))!
    expect(steps.stages.map(s => s.id)).toEqual([...BUILD_PHASES])
    const link = BUILD_PHASES.indexOf('link')
    expect(steps.stages.map(s => s.state)).toEqual(BUILD_PHASES.map((_, i) => i < link ? 'done' : i === link ? 'current' : 'todo'))
    // Only the current stage carries a count.
    expect(steps.stages.filter(s => s.count).map(s => s.id)).toEqual(['link'])
    expect(steps.current).toBe(i18nT(`${K}build_phase_link`))
  })

  it('counts memories in a single-pass stage, and a percent where the count is of passes', () => {
    expect(current(building({ phase: 'save', done: 4000, total: 23015 })).count)
      .toBe(i18nT(`${K}build_count`, { done: fmtNumber(4000), total: fmtNumber(23015) }))
    // Reading counts row reads over three passes: never a number of memories.
    expect(current(building({ phase: 'read', done: 46029, total: 69045 })).count).toBe(fmtPercentFloor(46029 / 69045, 0))
    expect(current(building({ phase: 'name', done: 100, total: 46030 })).count).toBe(fmtPercentFloor(100 / 46030, 0))
    expect(current(building({ phase: 'titles', done: 46029, total: 46030 })).count).toBe(fmtPercentFloor(46029 / 46030, 0))
    expect(fmtPercentFloor(46029 / 46030, 0)).not.toBe(fmtPercentFloor(1, 0))
  })

  it('shows a stage with no count of memories as running, with no number', () => {
    expect(current(building({ phase: 'group' })).count).toBeUndefined()
    // The load counts files of the redaction chain, not memories.
    expect(current(building({ phase: 'load', rows: 0, done: 40, total: 88 })).count).toBeUndefined()
  })

  it('titles the wait with the memory count once it is known', () => {
    expect(graphBuildSteps(building({ phase: 'read', done: 0, total: 9 }))!.title)
      .toBe(i18nT(`${K}build_title`, { count: 23015, formatted: fmtNumber(23015) }))
    expect(graphBuildSteps(building({ phase: 'load', rows: 0, done: 0, total: 88 }))!.title)
      .toBe(i18nT(`${K}loading_graph_data`))
  })

  it('reports nothing for an answer with no phase, or one it does not know', () => {
    expect(graphBuildSteps({ status: 'building' })).toBeNull()
    expect(graphBuildSteps(undefined)).toBeNull()
    expect(graphBuildSteps({ status: 'building', phase: 'later' as never, rows: 3 })).toBeNull()
    expect(graphBuildSteps({ status: 'ready', phase: 'read', rows: 3 })).toBeNull()
  })
})
