import { describe, expect, it } from 'vitest'
import { EDGE_FADE_PX, SMALL_W_NARROW } from './constants'
import { inView, rowSight } from './rowSight'

const w = SMALL_W_NARROW
/** The room a phone's row has and its gap, as the page lays them out at each width. */
const PHONES = [[360, 152, 11], [390, 182, 11], [430, 222, 13]] as const

/** Every card's opacity with the first one's left edge at *x*. */
function row(view: number, gap: number, x: number): number[] {
  const see = rowSight(view, w, gap)
  return Array.from({ length: 9 }, (_, i) => {
    const left = x + i * (w + gap)
    return see(inView({ left, right: left + w, width: w }, 0, view))
  })
}

describe('rowSight', () => {
  it.each(PHONES)('draws a card in every place of the row on a %spx phone, and none steps', (_, view, gap) => {
    let before: number[] | null = null
    for (let x = 0; x >= view - 9 * (w + gap) + gap; x -= 1) {
      const now = row(view, gap, x)
      expect(Math.max(...now)).toBeGreaterThan(0.3)
      if (before) now.forEach((o, i) => expect(Math.abs(o - before![i])).toBeLessThan(0.06))
      before = now
    }
  })

  it.each(PHONES)('draws a card whole or not at all where a %spx phone\'s row rests', (_, view, gap) => {
    for (const x of [0, EDGE_FADE_PX - (w + gap), EDGE_FADE_PX - 3 * (w + gap)]) {
      expect(row(view, gap, x).filter(o => o > 0 && o < 1)).toEqual([])
      expect(Math.max(...row(view, gap, x))).toBe(1)
    }
  })

  it('keeps a card drawn on a row narrower than its cards', () => {
    for (let x = 0; x >= -(w + 11); x -= 1) expect(Math.max(...row(110, 11, x))).toBeGreaterThan(0)
  })
})
