/**
 * Where an answered card is at each moment of its flight to the count.
 *
 * Pure geometry, ported from the approved mock (`geom`, `topS`, `box`, `fit`): a cubic
 * Bézier from the card's centre to the count's, lifted into an arc; the card tilts to
 * `FLIGHT_TILT_DEG` on the way up and straightens a little at the end, keeps most of its
 * size until the top of the arc ('late' shape, wide screens) and shrinks to
 * `LAND_WIDTH_PX` as it lands, fading over the last 5 %. `fitFlight` picks the highest
 * arc and the largest tilt for which no frame leaves the window.
 */
import { FLIGHT_MARGIN_PX, FLIGHT_TILT_DEG, LAND_WIDTH_PX, LATE_MIN_SCALE } from './constants'

export interface Point { x: number; y: number }

export interface Flight {
  /** The card's centre at take-off and its size. */
  from: Point
  w: number
  h: number
  /** The count's centre. */
  to: Point
  /** The window's size. */
  view: { w: number; h: number }
  /** Keep the size until the top of the arc (wide screens). */
  late: boolean
  /** The lift and the tilt `fitFlight` settled on. */
  k: number
  rot: number
}

export interface FlightFrame { x: number; y: number; scale: number; rot: number; opacity: number }

const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v))
const lerp = (a: number, b: number, p: number) => a + (b - a) * p
/** 0 before *a*, 1 after *b*, linear between. */
export const win = (p: number, a: number, b: number) => (p <= a ? 0 : p >= b ? 1 : (p - a) / (b - a))

function lifts(f: Pick<Flight, 'h' | 'late'>) {
  const L1 = clamp(f.h * 0.95 + 60, 160, 520)
  return { L1, L2: L1 * (f.late ? 1.1 : 0.9) }
}

function bez(f: Flight, s: number, k: number): Point {
  const { L1, L2 } = lifts(f)
  const P0 = f.from, P3 = f.to
  const P1 = { x: P0.x + (P3.x - P0.x) * (f.late ? 0 : 0.15), y: P0.y - L1 * k }
  const P2 = { x: P3.x + (P0.x - P3.x) * 0.1, y: Math.min(P3.y, P0.y) - L2 * k }
  const m = 1 - s
  return {
    x: m * m * m * P0.x + 3 * m * m * s * P1.x + 3 * m * s * s * P2.x + s * s * s * P3.x,
    y: m * m * m * P0.y + 3 * m * m * s * P1.y + 3 * m * s * s * P2.y + s * s * s * P3.y,
  }
}

/** The path parameter at the top of the arc. */
export function arcTop(f: Flight, k: number = f.k): number {
  let best = 0, by = Infinity
  for (let i = 1; i < 60; i++) {
    const s = i / 60, y = bez(f, s, k).y
    if (y < by) { by = y; best = s }
  }
  return clamp(best, 0.15, 0.85)
}

/** The card at time *u* (0..1) of the flight. */
export function flightAt(f: Flight, u: number, k: number = f.k, rotMax: number = f.rot): FlightFrame {
  const s = f.late ? clamp(u, 0, 1) : Math.pow(clamp(u, 0, 1), 1.5)
  const { x, y } = bez(f, s, k)
  const sEnd = LAND_WIDTH_PX / f.w
  const sh = Math.pow(s, 0.65)
  let scale = lerp(1, sEnd, sh)
  if (f.late) {
    const st = arcTop(f, k)
    scale = s < st ? lerp(1, LATE_MIN_SCALE, Math.min(1, s / (0.3 * st))) : lerp(LATE_MIN_SCALE, sEnd, Math.pow((s - st) / (1 - st), 0.8))
  }
  const rot = rotMax * win(sh, 0.05, 0.6) * (1 - 0.4 * win(u, 0.7, 1))
  return { x, y, scale, rot, opacity: 1 - win(u, 0.95, 1) }
}

/** The box the tilted, scaled card covers at *g*. */
export function frameBox(f: Pick<Flight, 'w' | 'h'>, g: FlightFrame) {
  const r = (g.rot * Math.PI) / 180, c = Math.abs(Math.cos(r)), s = Math.abs(Math.sin(r))
  const hw = ((f.w * c + f.h * s) / 2) * g.scale, hh = ((f.w * s + f.h * c) / 2) * g.scale
  return { l: g.x - hw, r: g.x + hw, t: g.y - hh, b: g.y + hh }
}

/** The flight with the highest arc and the largest tilt that stay inside the window. */
export function fitFlight(base: Omit<Flight, 'k' | 'rot'>, tilt: number = FLIGHT_TILT_DEG): Flight {
  const M = FLIGHT_MARGIN_PX
  const f: Flight = { ...base, k: 0.25, rot: 0 }
  for (const k of [1, 0.85, 0.7, 0.55, 0.4, 0.25]) {
    for (const rot of [tilt, tilt * 0.6, tilt * 0.3, 0]) {
      let ok = true
      for (let n = 1; n <= 40 && ok; n++) {
        const bx = frameBox(f, flightAt(f, n / 40, k, rot))
        if (bx.t < M || bx.l < M || bx.r > f.view.w - M || bx.b > f.view.h - M) ok = false
      }
      if (ok) return { ...f, k, rot }
    }
  }
  return f
}

/** *g* moved so the card stays wholly inside the window. */
export function keepInView(f: Flight, g: FlightFrame): FlightFrame {
  const M = FLIGHT_MARGIN_PX, bx = frameBox(f, g)
  let { x, y } = g
  if (bx.t < M) y += M - bx.t
  if (bx.l < M) x += M - bx.l
  if (bx.r > f.view.w - M) x -= bx.r - (f.view.w - M)
  return { ...g, x, y }
}
