/**
 * How the run model counts a loop's passes, pages through a loop step's
 * instances, and tells an MCP server's tool call from Kiro Agent's own.
 */
import { describe, expect, it } from 'vitest'

import { kasLoopRow } from '../../../test/kasFixtures'
import type { KasRunNode } from '../../../api/client'
import { loopIterationCount, servedByMcp, stepIterationInstances } from './kasModel'

/** The run's `Fix loop`: two realised iterations, each with a review and a fix step. */
function fixLoop(): KasRunNode {
  const loop = kasLoopRow().nodes.find(node => node.type === 'repeat')
  if (!loop) throw new Error('the loop fixture has no repeat node')
  return loop
}

describe('loopIterationCount', () => {
  it('counts the realised iterations first', () => {
    // Given: a loop with two realised iterations whose live counter says one
    const loop = { ...fixLoop(), loop: { done: 1, max: 3 } }

    // When / Then: the count is the two realised iterations
    expect(loopIterationCount(loop)).toBe(2)
  })

  it('falls back to the live counter, then the iteration index, then no count', () => {
    // Given: the same loop before Kiro Agent lists its iterations
    const loop = { ...fixLoop(), iterations: [] }

    // When / Then: the counter wins, then the index, and with neither there is no count
    expect(loopIterationCount({ ...loop, loop: { done: 1, max: 3 } })).toBe(1)
    expect(loopIterationCount({ ...loop, loop: null, iteration: 2 })).toBe(2)
    expect(loopIterationCount({ ...loop, loop: null, iteration: null })).toBeNull()
  })
})

describe('stepIterationInstances', () => {
  it('lists each realised instance of a loop step in iteration order', () => {
    // Given: the fix loop, whose review step ran in both iterations

    // When: the pager asks for the review step's instances
    const instances = stepIterationInstances(fixLoop(), 'review')

    // Then: one per iteration, in order, each with its own path
    expect(instances.map(node => node.path)).toEqual(['loop/iter-0/review', 'loop/iter-1/review'])
  })

  it('lists nothing for a step the loop does not have or a node that is not a loop', () => {
    // Given: the run's plan step, which is no loop
    const plan = kasLoopRow().nodes[0]

    // When / Then: neither has instances to page through
    expect(stepIterationInstances(fixLoop(), 'deploy')).toEqual([])
    expect(stepIterationInstances(plan, 'plan')).toEqual([])
  })
})

describe('servedByMcp', () => {
  it('says a tool call an MCP server served is never a Kiro Agent workflow tool', () => {
    // Given: tool calls with and without the gateway's MCP server mark
    // When / Then: only a named server counts
    expect(servedByMcp({ meta: { mcp_server: 'github' } })).toBe(true)
    expect(servedByMcp({ meta: { mcp_server: '' } })).toBe(false)
    expect(servedByMcp({ meta: {} })).toBe(false)
  })
})
