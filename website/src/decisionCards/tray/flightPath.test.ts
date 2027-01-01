import { describe, it, expect } from 'vitest'
import { fitFlight, flightAt, frameBox } from './flightPath'
import { FLIGHT_MARGIN_PX, FLIGHT_TILT_DEG, LAND_WIDTH_PX } from './constants'

const view = { w: 1280, h: 800 }
const base = { from: { x: 700, y: 560 }, w: 420, h: 300, to: { x: 270, y: 715 }, view, late: true }

describe('flight path', () => {
  it('starts on the card and lands on the count at the landing size, faded out', () => {
    const f = fitFlight(base)
    const a = flightAt(f, 0), z = flightAt(f, 1)
    expect([a.x, a.y, a.scale, a.opacity]).toEqual([700, 560, 1, 1])
    expect(a.rot).toBeCloseTo(0)
    expect(z.x).toBeCloseTo(270)
    expect(z.y).toBeCloseTo(715)
    expect(z.scale * base.w).toBeCloseTo(LAND_WIDTH_PX)
    expect(z.opacity).toBe(0)
  })

  it('tilts to -15 degrees when the window has room, and keeps the card inside the window', () => {
    const f = fitFlight(base)
    expect(f.rot).toBe(FLIGHT_TILT_DEG)
    const tilts = Array.from({ length: 41 }, (_, i) => flightAt(f, i / 40).rot)
    expect(Math.min(...tilts)).toBeLessThan(FLIGHT_TILT_DEG * 0.9)
    for (let i = 1; i <= 40; i++) {
      const b = frameBox(f, flightAt(f, i / 40))
      expect(b.t).toBeGreaterThanOrEqual(FLIGHT_MARGIN_PX)
      expect(b.l).toBeGreaterThanOrEqual(FLIGHT_MARGIN_PX)
      expect(b.r).toBeLessThanOrEqual(view.w - FLIGHT_MARGIN_PX)
    }
  })

  it('lowers the arc and the tilt in a short window rather than leave it', () => {
    const f = fitFlight({ ...base, view: { w: 390, h: 420 }, from: { x: 195, y: 230 }, w: 358, to: { x: 60, y: 380 }, late: false })
    expect(f.k).toBeLessThan(1)
  })
})
