import { describe, expect, it } from 'vitest'
import { CONTENT_OUT_MS, TICK_DELAY_MS, TICK_DRAW_MS } from './constants'
import { doneFrame } from './doneFrame'

describe('an answered card turning to its done face', () => {
  it('never has a frame with neither the old content nor the tick, at any time after Send', () => {
    // Every quarter millisecond across the whole change: a frame can land anywhere in it.
    for (let ms = 0; ms <= TICK_DELAY_MS + TICK_DRAW_MS + 20; ms += 0.25) {
      const f = doneFrame(ms)
      expect(f.content > 0.1 || f.tickShown, `${ms} ms`).toBe(true)
    }
  })

  it('keeps the old content until the tick has drawn at least 2% of its stroke', () => {
    for (let ms = 0; ms <= TICK_DELAY_MS + TICK_DRAW_MS + 20; ms += 0.25) {
      const f = doneFrame(ms)
      if (f.content === 0) expect(f.tick, `${ms} ms`).toBeGreaterThanOrEqual(0.02)
    }
  })

  it('shows the old content until the tick takes over, then only the tick', () => {
    expect(doneFrame(0).content).toBe(1)
    expect(doneFrame(CONTENT_OUT_MS / 2).tickShown).toBe(false)
    expect(doneFrame(TICK_DELAY_MS + TICK_DRAW_MS).content).toBe(0)
    expect(doneFrame(TICK_DELAY_MS + TICK_DRAW_MS).tick).toBeCloseTo(1, 6)
  })
})
