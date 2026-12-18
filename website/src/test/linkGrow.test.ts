import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { LINK_GROW_MS, LinkGrowth, growShare } from '../pages/overview/memoryGraph/linkGrow'

// The test owns every animation frame: each step runs the frames asked for, at the time it names.
let frames = new Map<number, FrameRequestCallback>(), next = 0
const step = (now: number) => { const due = [...frames.values()]; frames = new Map(); for (const cb of due) cb(now) }
beforeEach(() => {
  frames = new Map(); next = 0
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => { frames.set(++next, cb); return next })
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames.delete(id) })
})
afterEach(() => { vi.unstubAllGlobals() })

describe('a growth held while the view moves', () => {
  it('keeps the lines unseen and its clock unstarted until the move ends, then grows from there', () => {
    let moving = true, draws = 0
    const growth = new LinkGrowth(() => { draws++ }, () => moving)
    growth.from = 2
    growth.start(false)
    step(100); step(116); step(800)
    // Held: nothing drawn of the lines, no draw asked for, still waiting for a frame.
    expect(growth.share).toBe(0)
    expect(draws).toBe(0)
    expect(frames.size).toBe(1)
    moving = false
    step(1000)
    expect(growth.share).toBe(0)
    step(1000 + LINK_GROW_MS / 2)
    // Its clock started at the first frame after the move, not at the click.
    expect(growth.share).toBeCloseTo(growShare(LINK_GROW_MS / 2), 9)
    step(1000 + LINK_GROW_MS)
    expect(growth.share).toBe(1)
    expect(frames.size).toBe(0)
  })
})
