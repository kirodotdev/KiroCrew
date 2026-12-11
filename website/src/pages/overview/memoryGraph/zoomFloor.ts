/**
 * The memory graph's farthest view: the fit view, the whole store just inside
 * the frame (`fitBox` of the overview's bounds, as the fit button gives it).
 *
 * The camera never rests zoomed out past it. A pinch or a wheel zoom may stretch
 * past it against growing resistance, and the tab flies back to the fit view when
 * the hand lets go. The buttons and keys stop on it, and so does every flight.
 * The floor is read from the bounds and the frame each time, so it follows a
 * resize, a rotation and a new overview.
 */
import type { GraphBbox } from '../../../api/client/memory'
import { fitBox, type Size, type View } from './graphView'

/** The least share of its fit size the graph shows while a hand stretches it out. */
export const STRETCH_LIMIT = 0.7
/** A wheel zoom (a trackpad pinch too) has ended once no wheel event came for this long. */
export const WHEEL_RELEASE_MS = 200
const GIVE = Math.log(1 / STRETCH_LIMIT)
/** Relative slack, so a view a float away from the fit view counts as on it. */
const SLACK = 1e-6

/** The fit view's scale, or 0 without bounds (no floor). */
export const floorK = (bounds: GraphBbox | undefined, size: Size) => bounds ? fitBox(bounds, size).k : 0

/** True when scale `k` is zoomed out to the floor or past it. */
export const atFloor = (k: number, floor: number) => floor > 0 && k <= floor * (1 + SLACK)

/**
 * The scale after a hand zooms by `factor` (above 1 zooms out) from `k`. Above the
 * floor it is `k / factor`. Past it the input is stretched in log zoom: the shown
 * overshoot is GIVE * (1 - e^(-raw / GIVE)), which starts at the same pace as the
 * input, slows with each further unit and never reaches STRETCH_LIMIT. It is applied
 * from `k` itself, so zooming back in unwinds the same curve. With `give` false
 * (reduced motion) the floor is hard.
 */
export function stretchK(k: number, factor: number, floor: number, give = true): number {
  if (!(floor > 0)) return k / factor
  if (!give) return Math.max(floor, k / factor)
  const shown = Math.max(0, Math.log(floor / k))
  // The raw input that puts the view where it is now: log zoom above the floor, negative past it.
  const at = shown > 0 ? GIVE * Math.log(1 - Math.min(shown / GIVE, 1 - 1e-12)) : Math.log(k / floor)
  const next = at - Math.log(factor)
  return next >= 0 ? floor * Math.exp(next) : floor * Math.exp(-GIVE * (1 - Math.exp(next / GIVE)))
}

/** The fit view when `view` is zoomed out past it, else null: where the camera rests. */
export function restingView(view: View, bounds: GraphBbox | undefined, size: Size): View | null {
  const floor = floorK(bounds, size)
  return bounds && floor > 0 && view.k < floor * (1 - SLACK) ? fitBox(bounds, size) : null
}

/** A flight's target, or the fit view when that target is zoomed out to it or past it, so
 *  a step that ends a float away from the fit view ends on it. */
export const floored = (to: View, bounds: GraphBbox | undefined, size: Size): View =>
  bounds && atFloor(to.k, floorK(bounds, size)) ? fitBox(bounds, size) : to
