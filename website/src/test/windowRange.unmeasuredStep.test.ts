/**
 * Feature: chat-virtualizer — while a session opened at the bottom fills its
 * viewport, one recompute mounts at most FOLLOW_UNMEASURED_STEP unmeasured rows
 * above the current window; measured rows are never held back.
 */

import { describe, it, expect } from 'vitest'

import type { HeightIndex } from '../hooks/virtualizer/HeightIndex'
import { FOLLOW_UNMEASURED_STEP, unmeasuredStepStart } from '../hooks/virtualizer/windowRange'

const index = (measured: Iterable<number>) => {
  const set = new Set(measured)
  return { peekMeasured: (i: number) => (set.has(i) ? 50 : undefined) } as unknown as HeightIndex
}

describe('unmeasuredStepStart', () => {
  it('stops after the step when the rows above the window are unmeasured', () => {
    expect(FOLLOW_UNMEASURED_STEP).toBe(3)
    expect(unmeasuredStepStart(index([]), 0, { start: 11, end: 21 })).toBe(8)
  })

  it('lets measured rows through without counting them', () => {
    // 10 and 9 have cached heights, so 8, 7 and 6 are the step.
    expect(unmeasuredStepStart(index([9, 10]), 0, { start: 11, end: 21 })).toBe(6)
    expect(unmeasuredStepStart(index([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10]), 0, { start: 11, end: 21 })).toBe(0)
  })

  it('leaves a target within the step, a shrink and an empty window alone', () => {
    expect(unmeasuredStepStart(index([]), 9, { start: 11, end: 21 })).toBe(9)
    expect(unmeasuredStepStart(index([]), 14, { start: 11, end: 21 })).toBe(14)
    expect(unmeasuredStepStart(index([]), 0, { start: 0, end: 0 })).toBe(0)
  })
})
