/**
 * Feature: chat-virtualizer — while a session opened at the bottom fills its
 * viewport, one recompute mounts at most FOLLOW_UNMEASURED_STEP unmeasured rows
 * above the current window; measured rows are never held back.
 */

import { describe, it, expect } from 'vitest'

import type { HeightIndex } from '../hooks/virtualizer/HeightIndex'
import { FOLLOW_UNMEASURED_STEP, entryFillSettled, unmeasuredStepStart } from '../hooks/virtualizer/windowRange'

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

describe('entryFillSettled', () => {
  const all = (a: number, b: number) => Array.from({ length: b - a }, (_, k) => a + k)
  const laidOut = (h: number) => () => h
  const notMounted = () => undefined

  it('ends the fill once the window reaches the wanted start and every row in it is measured', () => {
    expect(entryFillSettled(index(all(11, 21)), 11, { start: 11, end: 21 }, notMounted)).toBe(true)
    expect(entryFillSettled(index(all(11, 21)), 14, { start: 11, end: 21 }, notMounted)).toBe(true)
  })

  it('keeps the fill on while rows above are still wanted', () => {
    expect(entryFillSettled(index(all(0, 21)), 8, { start: 11, end: 21 }, notMounted)).toBe(false)
  })

  it('keeps the fill on while a row in the window has no real height yet', () => {
    // Row 12 still has its estimated price, so the window it implies can move.
    const measured = [11, 13, 14, 15, 16, 17, 18, 19, 20]
    expect(entryFillSettled(index(measured), 11, { start: 11, end: 21 }, laidOut(80))).toBe(false)
    expect(entryFillSettled(index(measured), 11, { start: 11, end: 21 }, notMounted)).toBe(false)
  })

  it('does not wait on an empty row, which is never measured', () => {
    expect(entryFillSettled(index([11, 13, 14, 15, 16, 17, 18, 19, 20]), 11, { start: 11, end: 21 }, laidOut(0))).toBe(true)
  })
})
