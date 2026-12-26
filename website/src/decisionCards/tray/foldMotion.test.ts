import { describe, expect, it } from 'vitest'
import { foldAt, FOLD_FACE_IN } from './foldMotion'

const PILL = { w: 66, h: 32 }, TRAY = { w: 308, h: 126 }

describe('the tray folding to its pill and back', () => {
  it.each([
    ['unfolds out of the pill', PILL, TRAY, true],
    ['folds into the pill', TRAY, PILL, false],
  ] as const)('%s over its frames, its face never drawn outside its plate', (_n, from, to, expand) => {
    const first = foldAt(from, to, 0, 0, expand)
    // The first frame is the box it folds from: no frame shows the new size at once.
    expect(first.plate.width).toBeCloseTo(from.w, 5)
    expect(first.plate.height).toBeCloseTo(from.h, 5)
    // Standing on the box's bottom edge, centred on it.
    expect(first.plate.top + first.plate.height).toBeCloseTo(to.h, 5)
    expect(first.plate.left + first.plate.width / 2).toBeCloseTo(to.w / 2, 5)
    let prevH = first.plate.height
    for (let i = 1; i <= 20; i++) {
      const p = i / 20, d = foldAt(from, to, p, p, expand)
      // One way only, a share of the change per step.
      expect(Math.abs(d.plate.height - prevH)).toBeLessThanOrEqual(Math.abs(to.h - from.h) / 20 + 1e-6)
      prevH = d.plate.height
      const fx0 = d.face.x, fy0 = d.face.y, fx1 = fx0 + to.w * d.face.scale, fy1 = fy0 + to.h * d.face.scale
      expect(fx0).toBeGreaterThanOrEqual(d.plate.left - 1e-6)
      expect(fy0).toBeGreaterThanOrEqual(d.plate.top - 1e-6)
      expect(fx1).toBeLessThanOrEqual(d.plate.left + d.plate.width + 1e-6)
      expect(fy1).toBeLessThanOrEqual(d.plate.top + d.plate.height + 1e-6)
      // The face it leaves stays inside the plate too, at its own box's size.
      const ox1 = d.out.x + from.w * d.out.scale, oy1 = d.out.y + from.h * d.out.scale
      expect(d.out.x).toBeGreaterThanOrEqual(d.plate.left - 1e-6)
      expect(d.out.y).toBeGreaterThanOrEqual(d.plate.top - 1e-6)
      expect(ox1).toBeLessThanOrEqual(d.plate.left + d.plate.width + 1e-6)
      expect(oy1).toBeLessThanOrEqual(d.plate.top + d.plate.height + 1e-6)
      // The old face and the new one overlap: one of them always shows.
      expect(Math.max(d.out.opacity, d.face.opacity)).toBeGreaterThan(0.1)
    }
    const last = foldAt(from, to, 1, 1, expand)
    expect(last.plate).toEqual({ left: 0, top: 0, width: to.w, height: to.h })
    expect(last.face).toEqual({ x: 0, y: 0, scale: 1, opacity: 1 })
  })

  it('fades the new face in from the mock\u2019s share of the time', () => {
    expect(foldAt(PILL, TRAY, 0.3, FOLD_FACE_IN.expand, true).face.opacity).toBe(0)
    expect(foldAt(TRAY, PILL, 0.3, FOLD_FACE_IN.minimize, false).face.opacity).toBe(0)
    expect(foldAt(PILL, TRAY, 0.9, 0.9, true).face.opacity).toBeGreaterThan(0.8)
  })
})
