/**
 * Feature: chat-virtualizer -- rows that draw nothing.
 *
 * A row of a chat can have no height: a reply without visible text, a turn of hidden
 * steps. Its box tells it from a row that was not laid out at all: it has a width.
 * Such a row is measured like any other, at 0 (older pages wait until the rows around
 * the reader are measured, see blankRowPaging.test.tsx), and a row that starts or
 * stops to draw moves no reader.
 *
 * `useVirtualChat.zeroHeightGuard.test.tsx` holds the other half: a hidden pane, whose
 * rows have neither a width nor a height.
 */
import { act } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { closeList, openList, rows, type ListProps } from './flowList'

/** The height of a row, and what the list prices one at that nobody has measured. */
const ROW = 100
const ESTIMATE = 77
/** The rows that differ from `ROW`. */
let heights: Record<string, number>

const canMeasure = () => true
const list = (count: number, over: Partial<ListProps> = {}): ListProps =>
  ({ items: rows('m', count), sessionId: 'chat', canMeasure, estimatedHeight: ESTIMATE, followOutput: true, ...over })
/** A list of `count` rows, opened at its end. */
const open = (count: number, width?: number) => openList(list(count), id => heights[id] ?? ROW, width)
/** These rows change their height, and the observer tells so in the same frame. */
function resize(t: ReturnType<typeof open>, next: Record<string, number>) {
  Object.assign(heights, next)
  t.observe()
}

describe('useVirtualChat: a row that draws nothing', () => {
  beforeEach(() => { localStorage.clear(); vi.useFakeTimers(); heights = {} })
  afterEach(() => { closeList(); vi.useRealTimers() })

  it('is measured in the commit that mounts it, and in the one that gives the list another width, and takes no room', () => {
    heights.m5 = 0
    const t = open(5)
    for (const heightScopeKey of [undefined, 'chat:w2']) {
      t.show(list(6, { heightScopeKey }))
      // No frame has run yet, so no observer has told of it.
      expect(t.api().farmIsMeasured(5)).toBe(true)
      t.settle()
    }
    expect(t.api().totalHeight).toBe(5 * ROW)
  })

  it('is not measured in a pane that is not laid out', () => {
    heights.m2 = 0
    const t = open(6, 0)
    expect(t.api().farmIsMeasured(2)).toBe(false)
    expect(t.api().farmIsMeasured(3)).toBe(true)
  })

  it('is taken from the measure farm where the list is laid out', () => {
    const t = open(40)
    expect(t.api().farmRowMounted(2)).toBe(false)
    const before = t.api().totalHeight
    let taken: boolean | undefined
    act(() => { taken = t.api().farmRecord(2, 'm2', 0) })
    t.settle()
    expect(taken).toBe(true)
    expect(t.api().farmIsMeasured(2)).toBe(true)
    // Every row that nobody has measured is priced by the mounted ones, all of `ROW`.
    expect(t.api().totalHeight).toBe(before - ROW)
  })

  describe('above a reader who scrolled up', () => {
    /** m19 and m20 are above the screen, m21 crosses its top edge, and m22 is read. */
    const read = (t: ReturnType<typeof open>) => t.screen().find(r => r.id === 'm22')?.top
    /** The changes move the reader neither at once nor later. */
    const expectStill = (t: ReturnType<typeof open>, ...changes: Record<string, number>[]) => {
      const was = read(t)!
      for (const change of changes) resize(t, change)
      expect(read(t)).toBeCloseTo(was)
      t.settle()
      expect(read(t)).toBeCloseTo(was)
    }

    it('appears without moving them', () => {
      heights.m20 = 0
      const t = open(40)
      t.readAt(20 * ROW + 50)
      expectStill(t, { m20: ROW })
    })

    it('goes away, and comes back, without moving them', () => {
      const t = open(40)
      t.readAt(21 * ROW + 50)
      expectStill(t, { m20: 0 })
      expectStill(t, { m20: ROW })
    })

    it('goes away under the top edge of the screen while a row further up changes twice in the same frame', () => {
      const t = open(40)
      t.readAt(21 * ROW + 50)
      expectStill(t, { m19: ROW + 30, m21: 0 }, { m19: ROW + 40 })
    })
  })

  it('appears in a followed list, and the list stays at its end', () => {
    heights.m38 = 0
    const t = open(40)
    expect(t.below()).toBe(0)
    resize(t, { m38: ROW })
    expect(t.below()).toBe(0)
  })
})
