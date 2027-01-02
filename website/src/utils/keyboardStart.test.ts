import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { FRAME_MS, springAt, turnedOver } from './keyboardSpring'
import { PAUSE_LEADS_MS, keyboardStart, watchKeyboardStart } from './keyboardStart'

const LEAD = 107

it.each([
  ['takes the first frame after a pause as the sign', 90, 0, { starts: 90 + PAUSE_LEADS_MS, sure: true }],
  ['takes one that comes much later than the last keyboard did', 260, 17, { starts: 260 + PAUSE_LEADS_MS, sure: true }],
  ['passes over a pause that ends long before a keyboard can come', 36, 0, undefined],
  ['passes over a frame that is one late', 50, 17, undefined],
  ['goes by the last keyboard when no pause came', LEAD, LEAD - FRAME_MS, { starts: LEAD + 8, sure: false }],
])('%s', (_, now, last, told) => {
  expect(keyboardStart(now, last, 0, LEAD)).toEqual(told)
})

describe('looking for the frame that tells', () => {
  beforeEach(() => { vi.useFakeTimers({ toFake: ['performance', 'requestAnimationFrame', 'cancelAnimationFrame'] }) })
  afterEach(() => { vi.useRealTimers() })

  it('tells once, in time for the keyboard', () => {
    const tell = vi.fn(), tapped = performance.now()
    watchKeyboardStart(tapped, LEAD, 400, tell)
    vi.advanceTimersByTime(80)
    expect(tell).not.toHaveBeenCalled()
    vi.advanceTimersByTime(600)
    expect(tell.mock.calls).toEqual([[tapped + LEAD + 8, false]])
  })

  it('tells nothing once it is stopped', () => {
    const tell = vi.fn(), stop = watchKeyboardStart(performance.now(), LEAD, 400, tell)
    vi.advanceTimersByTime(50)
    stop()
    vi.advanceTimersByTime(600)
    expect(tell).not.toHaveBeenCalled()
  })
})

it.each([-60, -30, 30, 60])('goes over to a keyboard that is %i ms off with no jump and never back', off => {
  const spring = { from: 660, to: 255, velocity: 0, rate: 23.5 }
  const on = (ms: number) => springAt(spring, Math.max(0, ms)), was = (ms: number) => on(ms + 60), to = (ms: number) => on(ms + 60 + off)
  const way = turnedOver(was, to)
  // What is seen until the page can show it is the old way still.
  expect(way(0)).toBeCloseTo(was(0), 5)
  expect(way(FRAME_MS)).toBeCloseTo(was(FRAME_MS), 5)
  for (let ms = 0; ms < 500; ms += FRAME_MS) {
    const step = way(ms) - way(ms + FRAME_MS)
    expect(step).toBeGreaterThanOrEqual(0)
    expect(step).toBeLessThan(100)
    if (ms > 150) expect(way(ms)).toBeCloseTo(Math.min(way(ms), to(ms)), 5)
  }
  expect(way(1000)).toBeCloseTo(255, 1)
})
