import { describe, expect, it } from 'vitest'
import { textLines } from './motionFrame'
import { movingTitleWidth, TITLE_WHOLE_AT, titleWholeK } from './trayMotion'

describe('a heading’s lines, from its text boxes', () => {
  it('one line boxed per font run (a Chinese run and a Latin run a few px apart) is one line', () => {
    // As an engine that boxes each font run apart gives a 16 px heading at line height 20:
    // a Chinese run | a Latin run beside it | the last Chinese run on the second line.
    const rects = [
      { left: 16, top: 40, right: 190, bottom: 60 },
      { left: 190, top: 42.5, right: 300, bottom: 59 },
      { left: 16, top: 60, right: 62, bottom: 80 },
    ]
    expect(textLines(rects, 20)).toEqual({ lines: 2, first: 284 })
  })

  it('collapsed spaces give empty boxes that count for nothing', () => {
    const rects = [{ left: 0, top: 0, right: 120, bottom: 20 }, { left: 120, top: 0, right: 120, bottom: 20 }, { left: 0, top: 30, right: 0, bottom: 30 }]
    expect(textLines(rects, 20)).toEqual({ lines: 1, first: 120 })
  })

  it('no box: no line', () => {
    expect(textLines([], 20)).toEqual({ lines: 0, first: 0 })
  })
})

describe('the moving title’s box', () => {
  // A phone's small title (112 px at 12 px) going to a 16 px heading whose first line is 300 px.
  const a = { w: 112, fs: 12 }, b = { first: 300, fs: 16 }
  const fsAt = (k: number) => 12 + 4 * k

  it('meets the resting title at the seam, so no frame steps there', () => {
    expect(movingTitleWidth(a, b, fsAt(0.2), 0.2)).toBeCloseTo((112 * fsAt(0.2)) / 12, 5)
  })

  it('holds the heading’s whole first line once the heading’s later lines start to show', () => {
    // Every k from TITLE_WRAP (0.85) on: the card stands open there and its title is never cut.
    for (const k of [0.85, 0.9, 0.95, 0.99, 1]) {
      const fs = fsAt(k)
      expect(movingTitleWidth(a, b, fs, k)).toBeGreaterThanOrEqual((b.first * fs) / b.fs)
    }
  })

  it('holds the whole first line on every frame where the card is nearly open', () => {
    // The title is drawn at the heading's size times the card's scale, so a card at
    // TITLE_WHOLE_AT of its open size has its title at k = (0.88 x 16 - 12) / 4 = 0.52.
    expect(titleWholeK(12, 16)).toBeCloseTo((TITLE_WHOLE_AT * 16 - 12) / 4, 5)
    for (let s = TITLE_WHOLE_AT; s <= 1.0001; s += 0.01) {
      const fs = Math.max(12, 16 * s), k = (fs - 12) / 4
      expect(movingTitleWidth(a, b, fs, k)).toBeGreaterThanOrEqual((b.first * fs) / b.fs)
    }
  })

  it('never wider than the first line, and widening on every step of k', () => {
    let was = 0
    for (let k = 0.2; k <= 1.0001; k += 0.01) {
      const fs = fsAt(k), w = movingTitleWidth(a, b, fs, k)
      expect(w).toBeLessThanOrEqual((b.first * fs) / b.fs + fs / 5 + 1e-9)
      expect(w).toBeGreaterThanOrEqual(was - 1e-9)
      was = w
    }
  })

  it('keeps room past the line, so its last letters are never cut: half an em on one line, a fifth when it wraps', () => {
    expect(movingTitleWidth(a, { ...b, lines: 1 }, 16, 1)).toBeCloseTo(300 + 8, 5)
    expect(movingTitleWidth(a, { ...b, lines: 2 }, 16, 1)).toBeCloseTo(300 + 3.2, 5)
  })

  it('a first line shorter than the small title keeps the small title’s box', () => {
    expect(movingTitleWidth(a, { first: 60, fs: 16 }, 15, 0.9)).toBeCloseTo((112 * 15) / 12, 5)
  })
})
