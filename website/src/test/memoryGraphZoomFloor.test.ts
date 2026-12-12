import { describe, expect, it } from 'vitest'
import { STRETCH_LIMIT, atFloor, floorK, floored, restingView, stretchK } from '../pages/overview/memoryGraph/zoomFloor'
import { fitBox } from '../pages/overview/memoryGraph/graphView'

const BOUNDS: [number, number, number, number] = [-100, -50, 100, 50]
const SIZE = { width: 800, height: 420 }
const FIT = fitBox(BOUNDS, SIZE)

describe('the zoom-out floor: the fit view', () => {
  it('is the fit view of the bounds in the frame, and follows the frame and the bounds', () => {
    expect(floorK(BOUNDS, SIZE)).toBe(FIT.k)
    expect(floorK(BOUNDS, { width: 400, height: 420 })).toBeLessThan(FIT.k)
    expect(floorK([-200, -100, 200, 100], SIZE)).toBeCloseTo(FIT.k / 2, 9)
    expect(floorK(undefined, SIZE)).toBe(0)
  })

  it('zooms freely above the floor', () => {
    expect(stretchK(FIT.k * 4, 1.6, FIT.k)).toBeCloseTo(FIT.k * 2.5, 12)
    expect(stretchK(FIT.k, 1 / 1.6, FIT.k)).toBeCloseTo(FIT.k * 1.6, 12)
  })

  it('stretches past the floor at the input pace first, slower with each step, never below the limit', () => {
    const step = 1.01
    let k = FIT.k, last = 0
    // The first step past the floor moves the view as much as the input does: no jump at the floor.
    k = stretchK(k, step, FIT.k)
    expect(Math.log(FIT.k / k)).toBeCloseTo(Math.log(step), 3)
    last = Math.log(FIT.k / k)
    for (let i = 0; i < 400; i++) {
      const before = k
      k = stretchK(k, step, FIT.k)
      const moved = Math.log(before / k)
      expect(moved).toBeGreaterThan(0)
      expect(moved).toBeLessThanOrEqual(last + 1e-12)
      expect(moved).toBeLessThanOrEqual(Math.log(step))
      last = moved
    }
    for (let i = 0; i < 1000; i++) k = stretchK(k, 1.49, FIT.k)
    expect(k / FIT.k).toBeGreaterThan(STRETCH_LIMIT)
    expect(k / FIT.k).toBeLessThan(STRETCH_LIMIT + 1e-3)
  })

  it('unwinds the same curve when zoomed back in, through the floor and on', () => {
    let k = FIT.k
    for (let i = 0; i < 30; i++) k = stretchK(k, 1.05, FIT.k)
    for (let i = 0; i < 30; i++) k = stretchK(k, 1 / 1.05, FIT.k)
    expect(k / FIT.k).toBeCloseTo(1, 9)
    expect(stretchK(k, 1 / 1.6, FIT.k) / FIT.k).toBeCloseTo(1.6, 9)
  })

  it('is hard under reduced motion: no stretch, stops on the floor', () => {
    expect(stretchK(FIT.k * 1.2, 1.6, FIT.k, false)).toBe(FIT.k)
    expect(stretchK(FIT.k, 1.49, FIT.k, false)).toBe(FIT.k)
    expect(stretchK(FIT.k * 2, 1.6, FIT.k, false)).toBeCloseTo(FIT.k * 1.25, 12)
  })

  it('rests on exactly the fit view: past it the camera goes there, on or above it stays', () => {
    expect(restingView({ cx: 30, cy: 9, k: FIT.k * 0.8 }, BOUNDS, SIZE)).toEqual(FIT)
    expect(restingView({ ...FIT }, BOUNDS, SIZE)).toBeNull()
    expect(restingView({ cx: 30, cy: 9, k: FIT.k * 1.01 }, BOUNDS, SIZE)).toBeNull()
    expect(restingView({ cx: 0, cy: 0, k: 1e-3 }, undefined, SIZE)).toBeNull()
  })

  it('lands a flight that would end zoomed out past the fit view on it, centred', () => {
    expect(floored({ cx: 50, cy: 20, k: FIT.k / 1.6 }, BOUNDS, SIZE)).toEqual(FIT)
    expect(floored({ cx: 50, cy: 20, k: FIT.k * (1 - 1e-12) }, BOUNDS, SIZE)).toEqual(FIT)
    expect(floored({ cx: 50, cy: 20, k: FIT.k * (1 + 1e-12) }, BOUNDS, SIZE)).toEqual(FIT)
    const near = { cx: 50, cy: 20, k: FIT.k * 1.6 }
    expect(floored(near, BOUNDS, SIZE)).toBe(near)
  })

  it('counts a view a float away from the fit view as on it', () => {
    expect(atFloor(FIT.k * (1 + 1e-9), FIT.k)).toBe(true)
    expect(atFloor(FIT.k * 1.01, FIT.k)).toBe(false)
    expect(atFloor(1, 0)).toBe(false)
  })
})
