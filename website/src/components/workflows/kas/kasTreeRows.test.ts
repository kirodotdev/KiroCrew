import { describe, expect, it } from 'vitest'

import type { KasRunNode } from '../../../api/client'
import { kasIncludeRow, kasLoopRow } from '../../../test/kasFixtures'
import { planTreeRows } from './kasTreeRows'

const node = (id: string, type: string, children: KasRunNode[] = []): KasRunNode => ({
  id, path: id, type, agent: null, label: id, maxIterations: null, status: 'pending', sessionId: null, iteration: null, reason: null, children,
})

/** The build-and-verify recipe's shape: a loop holding a step, a fan whose second branch is a fan then a step, and a step. */
const buildAndVerify = (): KasRunNode[] => [
  node('plan', 'step'),
  node('verify-loop', 'repeat', [
    node('implement', 'step'),
    node('checks', 'parallel', [
      node('test-behavior', 'step'),
      node('multi-model-review', 'sequence', [node('reviews', 'parallel', [node('review-a', 'step'), node('review-b', 'step')]), node('aggregate', 'step')]),
    ]),
    node('validate', 'step'),
  ]),
]

describe('planTreeRows', () => {
  it('draws a fan, a branch of one step on its fork and a longer branch on its own spine', () => {
    // Given: the build-and-verify shape
    // When: its rows are planned
    const rows = planTreeRows(buildAndVerify()).map(r => [r.node.id, r.kind, r.lanes.join(' ')])
    // Then: every node a person reads is one row, the review branch below the fan, its aggregate on the branch's spine
    expect(rows).toEqual([
      ['plan', 'step', ''],
      ['verify-loop', 'repeat', ''],
      ['implement', 'step', 'tee'],
      ['checks', 'parallel', 'tee'],
      ['test-behavior', 'step', 'through fork-tee'],
      ['multi-model-review', 'branch', 'through fork-elbow'],
      ['reviews', 'parallel', 'through empty b-tee'],
      ['review-a', 'step', 'through empty b-through fork-tee'],
      ['review-b', 'step', 'through empty b-through fork-elbow'],
      ['aggregate', 'step', 'through empty b-elbow'],
      ['validate', 'step', 'elbow'],
    ])
  })

  it("draws a loop's body once, from its latest pass, each row naming the loop for its pager", () => {
    // Given: a loop that has run two passes
    // When: its rows are planned
    const rows = planTreeRows(kasLoopRow().nodes)
    // Then: the body comes from the second pass and knows its loop
    expect(rows.map(r => r.node.path)).toEqual(['plan', 'loop', 'loop/iter-1/review', 'loop/iter-1/fix'])
    expect(rows.filter(r => r.loop).map(r => r.loop?.id)).toEqual(['loop', 'loop'])
  })

  it('keeps an included workflow as one row, its steps one level deeper and inside it', () => {
    // Given: a run that included a workflow of two steps
    // When: its rows are planned
    const rows = planTreeRows(kasIncludeRow().nodes)
    // Then: the include is a row, its members sit inside it with the prefix to drop, the next step does not
    expect(rows.map(r => [r.node.id, r.kind, r.includePath.join(',')])).toEqual([
      ['plan', 'step', ''],
      ['review', 'include', ''],
      ['review/lint', 'step', 'review'],
      ['review/test', 'step', 'review'],
      ['ship', 'step', ''],
    ])
    expect(rows[2].includeId).toBe('review')
  })

  it('dissolves a plain sequence outside a parallel into its steps', () => {
    // Given: a sequence of two steps between two steps
    // When: its rows are planned
    const rows = planTreeRows([node('a', 'step'), node('grp', 'sequence', [node('b', 'step'), node('c', 'step')]), node('d', 'step')])
    // Then: the steps read as one list, with no row for the sequence
    expect(rows.map(r => r.node.id)).toEqual(['a', 'b', 'c', 'd'])
  })
})
