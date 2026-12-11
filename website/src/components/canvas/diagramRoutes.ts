/**
 * A diagram board's lines, routed together rather than one at a time. Pure.
 *
 * Only a board in diagram mode is routed this way (`plansLines`), and only its elbow
 * lines between two shapes that nobody has shaped by hand; every other line keeps
 * the per-line route of `connectorGeometry.ts`.
 *
 * 1. Sides: a line leaves across the wider of the two gaps between its shapes, unless
 *    a side is pinned.
 * 2. Ports: lines on one side of one shape are spread along it, ordered by where
 *    their far ends are, so they neither meet in one point nor cross near the shape.
 *    Three or more that all head past a trunk line just out from that side share it
 *    instead: they leave from the side's middle, run along the trunk, and part there.
 * 3. Route: the plain elbow when it keeps clear of every other shape, of the frames'
 *    title bands and of frames holding neither end; otherwise the cheapest route on a
 *    grid of lines drawn just clear of those obstacles (length, plus a cost per bend);
 *    failing that, the cheapest clear route from other sides.
 * 4. Lanes: middle legs of different lines that run along the same line are moved
 *    apart into tracks, so each line can be followed.
 * 5. Labels: `diagramLabels.ts` places each line's label where it covers least.
 */

import type { Connector, Pt, Shape } from './canvasModel'
import { FRAME_HEAD } from './canvasModel'
import {
  NORMAL, SIDES, STUB, elbowPoints, elbowThrough, sideAnchor, type Box, type LineLook, type Route, type Side,
} from './connectorGeometry'
import { placeLabels, type PlannedLabel } from './diagramLabels'

/** Whether a board's lines are routed together: a diagram board's are. */
export const plansLines = (mode?: string): boolean => mode === 'diagram'

/** A routed line: its drawn route, the sides it uses and, when it has text, where that goes. */
export type PlannedRoute = Route & { sides: [Side, Side]; label?: PlannedLabel }

/** Room a line keeps from a shape it passes. */
export const PASS_GAP = 8
/** How far outside an obstacle a grid line runs. */
const CLEAR = 16
/** How far past its two ends a line's grid reaches. */
const SEARCH_PAD = 240
/** Limits that keep one search cheap; past them the line takes another way. */
const MAX_CELLS = 40_000
const MAX_EXPANDED = 60_000
/** What a bend costs, as length. */
const BEND = 48
/** What moving an end off the side it would face costs, as length. */
const SIDE_CHANGE = 64
/** The pull toward the middle between the two ends, per grid step, so a centred route wins ties. */
const MIDDLE_PULL = 0.05
/** Tracks of lines that share a line, and the least length a leg next to a moved one keeps. */
export const LANE = 12
const MIN_LEG = 6
/** A trunk: at least this many lines on one side, running this far out of it, with
 *  every far end at least this much past it. */
const TRUNK_MIN = 3
export const TRUNK_OUT = 40
const TRUNK_MARGIN = 24

export interface Rect { x0: number; y0: number; x1: number; y1: number }

export const rectOf = (b: Box, pad = 0): Rect => ({ x0: b.x - pad, y0: b.y - pad, x1: b.x + b.w + pad, y1: b.y + b.h + pad })

/** Whether the axis-aligned segment *p*–*q* runs through the inside of *r*. */
export const segmentHits = (p: Pt, q: Pt, r: Rect): boolean =>
  Math.max(p.x, q.x) > r.x0 && Math.min(p.x, q.x) < r.x1 && Math.max(p.y, q.y) > r.y0 && Math.min(p.y, q.y) < r.y1

const centre = (b: Box): Pt => ({ x: b.x + b.w / 2, y: b.y + b.h / 2 })
const isHorizontal = (s: Side) => s === 'left' || s === 'right'
const OPPOSITE: Record<Side, Side> = { top: 'bottom', bottom: 'top', left: 'right', right: 'left' }

/** The two sides across the wider of the gaps between *a* and *b*. */
export function autoSides(a: Box, b: Box): [Side, Side] {
  const h = Math.max(b.x - (a.x + a.w), a.x - (b.x + b.w))
  const v = Math.max(b.y - (a.y + a.h), a.y - (b.y + b.h))
  const ca = centre(a)
  const cb = centre(b)
  if (h >= v) return cb.x >= ca.x ? ['right', 'left'] : ['left', 'right']
  return cb.y >= ca.y ? ['bottom', 'top'] : ['top', 'bottom']
}

/** The point *t* of the way along *side* of *b*. */
const along = (b: Box, side: Side, t: number): Pt =>
  side === 'top' ? { x: b.x + b.w * t, y: b.y }
    : side === 'bottom' ? { x: b.x + b.w * t, y: b.y + b.h }
      : side === 'left' ? { x: b.x, y: b.y + b.h * t }
        : { x: b.x + b.w, y: b.y + b.h * t }

/** Drops repeated points and points a line runs straight through. */
export function straighten(pts: Pt[]): Pt[] {
  const out: Pt[] = []
  for (const p of pts) {
    const last = out[out.length - 1]
    if (last && Math.abs(last.x - p.x) < 0.01 && Math.abs(last.y - p.y) < 0.01) continue
    if (out.length >= 2) {
      const q = out[out.length - 2]
      const cross = (last.x - q.x) * (p.y - q.y) - (last.y - q.y) * (p.x - q.x)
      const onward = (last.x - q.x) * (p.x - last.x) + (last.y - q.y) * (p.y - last.y)
      if (Math.abs(cross) < 0.01 && onward >= 0) { out[out.length - 1] = p; continue }
    }
    out.push(p)
  }
  return out
}

interface Plan {
  c: Connector
  from: Shape
  to: Shape
  sides: [Side, Side]
  anchors: [Pt, Pt]
  /** What the line keeps clear of, and its own two shapes (which it may only touch). */
  obstacles: Rect[]
  own: [Rect, Rect]
  /** One of a side's lines sharing a trunk: the end on that side, and the trunk's coordinate. */
  bundle?: { end: 0 | 1; trunk: number }
}

const routable = (c: Connector, byId: ReadonlyMap<string, Shape>) =>
  c.from !== undefined && c.to !== undefined && c.from !== c.to && byId.has(c.from) && byId.has(c.to)
  && (c.line ?? 'elbow') === 'elbow' && !c.route?.length && c.aim !== 'center'

const holds = (frame: Shape, s: Shape) => {
  const p = centre(s)
  return p.x >= frame.x && p.x <= frame.x + frame.w && p.y >= frame.y && p.y <= frame.y + frame.h
}

/** A frame's title band: as wide as its title, the whole width with a subtitle. */
export function titleBand(f: Shape): Rect | null {
  if (!f.titleInside || (!f.text && !f.subtitle)) return null
  const band = f.subtitle ? FRAME_HEAD.bandWithSubtitle : FRAME_HEAD.band
  const w = f.subtitle ? f.w : Math.min(f.w, FRAME_HEAD.x * 2 + f.text.length * FRAME_HEAD.titleSize * 0.62)
  return { x0: f.x, y0: f.y, x1: f.x + w, y1: f.y + band }
}

/** What a line from *from* to *to* keeps clear of. */
function obstaclesFor(shapes: Shape[], from: Shape, to: Shape): Rect[] {
  const out: Rect[] = []
  for (const s of shapes) {
    if (s.id === from.id || s.id === to.id) continue
    if (s.kind !== 'section') { out.push(rectOf(s, PASS_GAP)); continue }
    const band = titleBand(s)
    if (band) out.push(band)
    if (!holds(s, from) && !holds(s, to)) out.push(rectOf(s, PASS_GAP))
  }
  return out
}

/** Whether a route through *pts* keeps clear of everything it must. */
function clear(pts: Pt[], plan: Pick<Plan, 'obstacles' | 'own'>): boolean {
  for (let i = 1; i < pts.length; i++) {
    const p = pts[i - 1]
    const q = pts[i]
    if (plan.obstacles.some(r => segmentHits(p, q, r))) return false
    if (plan.own.some(r => segmentHits(p, q, r))) return false
  }
  return true
}

const bends = (pts: Pt[]) => Math.max(0, pts.length - 2)
const lengthOf = (pts: Pt[]) => pts.slice(1).reduce((n, p, i) => n + Math.abs(p.x - pts[i].x) + Math.abs(p.y - pts[i].y), 0)

/** How far a line runs out of its side: shorter when the two shapes face each other closely. */
function stubOf(a: Pt, sa: Side, b: Pt, sb: Side): number {
  if (sb !== OPPOSITE[sa]) return STUB
  const n = NORMAL[sa]
  const gap = (b.x - a.x) * n.x + (b.y - a.y) * n.y
  return gap >= 0 && gap < STUB * 2 ? Math.max(4, gap / 2) : STUB
}

/** Unique sorted grid values. */
function gridValues(values: number[], lo: number, hi: number): number[] {
  const sorted = values.filter(v => v >= lo && v <= hi).sort((p, q) => p - q)
  const out: number[] = []
  for (const v of sorted) if (!out.length || v - out[out.length - 1] > 0.01) out.push(v)
  return out
}

const DIRS: Pt[] = [{ x: 1, y: 0 }, { x: 0, y: 1 }, { x: -1, y: 0 }, { x: 0, y: -1 }]
const dirOf = (n: Pt) => DIRS.findIndex(d => d.x === n.x && d.y === n.y)

class Heap {
  private items: [number, number][] = []
  get size() { return this.items.length }
  push(cost: number, state: number) {
    const a = this.items
    a.push([cost, state])
    let i = a.length - 1
    while (i > 0) {
      const up = (i - 1) >> 1
      if (a[up][0] <= a[i][0]) break
      ;[a[up], a[i]] = [a[i], a[up]]
      i = up
    }
  }
  pop(): [number, number] {
    const a = this.items
    const top = a[0]
    const last = a.pop()!
    if (a.length) {
      a[0] = last
      let i = 0
      for (;;) {
        const l = i * 2 + 1
        const r = l + 1
        let m = i
        if (l < a.length && a[l][0] < a[m][0]) m = l
        if (r < a.length && a[r][0] < a[m][0]) m = r
        if (m === i) break
        ;[a[m], a[i]] = [a[i], a[m]]
        i = m
      }
    }
    return top
  }
}

/**
 * The cheapest route from *a* on side *sa* to *b* on side *sb* on a grid of lines
 * just clear of the obstacles, or null when there is none within the search's limits.
 */
function search(a: Pt, sa: Side, b: Pt, sb: Side, plan: Pick<Plan, 'obstacles' | 'own'>): Pt[] | null {
  const stub = stubOf(a, sa, b, sb)
  const p1 = { x: a.x + NORMAL[sa].x * stub, y: a.y + NORMAL[sa].y * stub }
  const p2 = { x: b.x + NORMAL[sb].x * stub, y: b.y + NORMAL[sb].y * stub }
  if (!clear([a, p1], plan) || !clear([p2, b], plan)) return null
  const bx0 = Math.min(a.x, b.x) - SEARCH_PAD
  const bx1 = Math.max(a.x, b.x) + SEARCH_PAD
  const by0 = Math.min(a.y, b.y) - SEARCH_PAD
  const by1 = Math.max(a.y, b.y) + SEARCH_PAD
  const near = plan.obstacles.filter(r => r.x1 > bx0 && r.x0 < bx1 && r.y1 > by0 && r.y0 < by1)
  const edges = [...near, ...plan.own]
  const midX = (p1.x + p2.x) / 2
  const midY = (p1.y + p2.y) / 2
  const xsRaw = [p1.x, p2.x, midX, bx0, bx1]
  const ysRaw = [p1.y, p2.y, midY, by0, by1]
  const out = CLEAR - PASS_GAP
  for (const r of near) { xsRaw.push(r.x0 - out, r.x1 + out); ysRaw.push(r.y0 - out, r.y1 + out) }
  for (const r of plan.own) { xsRaw.push(r.x0 - CLEAR, r.x1 + CLEAR); ysRaw.push(r.y0 - CLEAR, r.y1 + CLEAR) }
  // Midway between neighbouring edges with room between them, so a line can run down a gutter.
  const between = (vals: number[]) => {
    const s = [...new Set(vals)].sort((p, q) => p - q)
    for (let i = 1; i < s.length; i++) if (s[i] - s[i - 1] > CLEAR * 2) vals.push((s[i] + s[i - 1]) / 2)
  }
  between(xsRaw.concat(edges.flatMap(r => [r.x0, r.x1])))
  between(ysRaw.concat(edges.flatMap(r => [r.y0, r.y1])))
  const xs = gridValues(xsRaw, bx0, bx1)
  const ys = gridValues(ysRaw, by0, by1)
  if (xs.length * ys.length > MAX_CELLS) return null
  const ix = (v: number) => xs.findIndex(x => Math.abs(x - v) <= 0.01)
  const iy = (v: number) => ys.findIndex(y => Math.abs(y - v) <= 0.01)
  const [sx, sy, gx, gy] = [ix(p1.x), iy(p1.y), ix(p2.x), iy(p2.y)]
  if (sx < 0 || sy < 0 || gx < 0 || gy < 0) return null
  const nx = xs.length
  const ny = ys.length
  const state = (i: number, j: number, d: number) => (j * nx + i) * 4 + d
  const best = new Float64Array(nx * ny * 4).fill(Infinity)
  const prev = new Int32Array(nx * ny * 4).fill(-1)
  const startDir = dirOf(NORMAL[sa])
  const enterDir = dirOf({ x: -NORMAL[sb].x, y: -NORMAL[sb].y })
  const heap = new Heap()
  const s0 = state(sx, sy, startDir)
  best[s0] = 0
  heap.push(0, s0)
  let found = -1
  let foundCost = Infinity
  let expanded = 0
  while (heap.size) {
    const [g, st] = heap.pop()
    if (g > best[st]) continue
    if (g >= foundCost) break
    if (++expanded > MAX_EXPANDED) return null
    const d = st % 4
    const cell = (st - d) / 4
    const i = cell % nx
    const j = (cell - i) / nx
    if (i === gx && j === gy) {
      const total = g + (d === enterDir ? 0 : BEND)
      if (d !== (enterDir + 2) % 4 && total < foundCost) { foundCost = total; found = st }
      continue
    }
    for (let nd = 0; nd < 4; nd++) {
      if (nd === (d + 2) % 4) continue
      const ni = i + DIRS[nd].x
      const nj = j + DIRS[nd].y
      if (ni < 0 || nj < 0 || ni >= nx || nj >= ny) continue
      const p = { x: xs[i], y: ys[j] }
      const q = { x: xs[ni], y: ys[nj] }
      if (edges.some(r => segmentHits(p, q, r))) continue
      const len = Math.abs(q.x - p.x) + Math.abs(q.y - p.y)
      const off = nd % 2 === 0 ? Math.abs(q.y - midY) : Math.abs(q.x - midX)
      const cost = g + len + (nd === d ? 0 : BEND) + MIDDLE_PULL * off
      const ns = state(ni, nj, nd)
      if (cost < best[ns]) { best[ns] = cost; prev[ns] = st; heap.push(cost, ns) }
    }
  }
  if (found < 0) return null
  const path: Pt[] = []
  for (let st = found; st >= 0; st = prev[st]) {
    const cell = (st - (st % 4)) / 4
    path.push({ x: xs[cell % nx], y: ys[Math.floor(cell / nx)] })
  }
  path.reverse()
  return straighten([a, ...path, b])
}

/** The route of one line, on its planned sides and ports, or a cheaper clear one from other sides. */
/** A trunk line's route: out of its side's middle to the trunk, along it, and on to its far end. */
function trunkRoute(plan: Plan): Pt[] {
  const { end, trunk } = plan.bundle!
  const side = plan.sides[end]
  const hub = plan.anchors[end]
  const far = plan.anchors[end === 0 ? 1 : 0]
  const h = isHorizontal(side)
  const pts = straighten([hub, h ? { x: trunk, y: hub.y } : { x: hub.x, y: trunk }, h ? { x: trunk, y: far.y } : { x: far.x, y: trunk }, far])
  return end === 0 ? pts : pts.reverse()
}

function routeOne(plan: Plan): { points: Pt[]; sides: [Side, Side]; trunk?: boolean } {
  const [sa, sb] = plan.sides
  if (plan.bundle) {
    const pts = trunkRoute(plan)
    if (clear(pts, plan)) return { points: pts, sides: plan.sides, trunk: true }
  }
  const [a, b] = plan.anchors
  const simple = elbowPoints(a, sa, b, sb, plan.from, plan.to)
  if (clear(simple, plan)) return { points: simple, sides: plan.sides }
  const grid = search(a, sa, b, sb, plan)
  if (grid) return { points: grid, sides: plan.sides }
  // From other sides, for an end nobody pinned: the cheapest clear route wins.
  let bestPts: Pt[] | null = null
  let bestSides: [Side, Side] = plan.sides
  let bestCost = Infinity
  for (const fa of plan.c.fromSide ? [sa] : SIDES) {
    for (const fb of plan.c.toSide ? [sb] : SIDES) {
      if (fa === sa && fb === sb) continue
      const aa = sideAnchor(plan.from, fa)
      const bb = sideAnchor(plan.to, fb)
      const plain = elbowPoints(aa, fa, bb, fb, plan.from, plan.to)
      const pts = clear(plain, plan) ? plain : search(aa, fa, bb, fb, plan)
      if (!pts) continue
      const cost = lengthOf(pts) + BEND * bends(pts) + SIDE_CHANGE * (Number(fa !== sa) + Number(fb !== sb))
      if (cost < bestCost) { bestCost = cost; bestPts = pts; bestSides = [fa, fb] }
    }
  }
  return bestPts ? { points: bestPts, sides: bestSides } : { points: simple, sides: plan.sides }
}

/** The lines' sides, with the lines on one side of one shape spread along it by their far ends. */
function plans(shapes: Shape[], connectors: Connector[], byId: ReadonlyMap<string, Shape>): Plan[] {
  const out: Plan[] = []
  for (const c of connectors) {
    if (!routable(c, byId)) continue
    const from = byId.get(c.from!)!
    const to = byId.get(c.to!)!
    const [fa, fb] = autoSides(from, to)
    const sides: [Side, Side] = [c.fromSide ?? fa, c.toSide ?? fb]
    out.push({
      c, from, to, sides,
      anchors: [sideAnchor(from, sides[0]), sideAnchor(to, sides[1])],
      obstacles: obstaclesFor(shapes, from, to),
      own: [rectOf(from, -2), rectOf(to, -2)],
    })
  }
  const groups = new Map<string, { plan: Plan; end: 0 | 1 }[]>()
  for (const plan of out) {
    for (const end of [0, 1] as const) {
      const shape = end === 0 ? plan.from : plan.to
      const key = `${shape.id}\u0000${plan.sides[end]}`
      const list = groups.get(key) ?? []
      list.push({ plan, end })
      groups.set(key, list)
    }
  }
  for (const list of groups.values()) {
    if (list.length < 2) continue
    const side = list[0].plan.sides[list[0].end]
    const far = (e: { plan: Plan; end: 0 | 1 }) => centre(e.end === 0 ? e.plan.to : e.plan.from)
    list.sort((p, q) => (isHorizontal(side) ? far(p).y - far(q).y : far(p).x - far(q).x) || p.plan.c.id.localeCompare(q.plan.c.id))
    list.forEach((e, i) => {
      const shape = e.end === 0 ? e.plan.from : e.plan.to
      e.plan.anchors[e.end] = along(shape, side, (i + 1) / (list.length + 1))
    })
  }
  // Three or more lines on one side, all heading past where a trunk would run, share
  // one: they leave from the side's middle and part at their far ends.
  for (const list of groups.values()) {
    if (list.length < TRUNK_MIN) continue
    const side = list[0].plan.sides[list[0].end]
    const hubShape = list[0].end === 0 ? list[0].plan.from : list[0].plan.to
    const mid = sideAnchor(hubShape, side)
    const n = isHorizontal(side) ? NORMAL[side].x : NORMAL[side].y
    const trunk = (isHorizontal(side) ? mid.x : mid.y) + n * TRUNK_OUT
    const beyond = list.every(e => {
      const farEnd = e.end === 0 ? 1 : 0
      if (e.plan.bundle || e.plan.sides[farEnd] !== OPPOSITE[side]) return false
      const fa = e.plan.anchors[farEnd]
      return ((isHorizontal(side) ? fa.x : fa.y) - trunk) * n >= TRUNK_MARGIN
    })
    if (!beyond) continue
    for (const e of list) {
      e.plan.anchors[e.end] = mid
      e.plan.bundle = { end: e.end, trunk }
    }
  }
  return out
}

/** Middle legs of different lines that share a line, moved into tracks LANE apart. */
export function separateLanes(routes: Pt[][]): void {
  type Leg = { r: number; k: number; lo: number; hi: number; order: number }
  const byLine = new Map<string, Leg[]>()
  routes.forEach((pts, r) => {
    for (let k = 1; k <= pts.length - 3; k++) {
      const p = pts[k]
      const q = pts[k + 1]
      const flat = Math.abs(p.y - q.y) < 0.01
      const key = `${flat ? 'h' : 'v'}${Math.round(flat ? p.y : p.x)}`
      const lo = flat ? Math.min(p.x, q.x) : Math.min(p.y, q.y)
      const hi = flat ? Math.max(p.x, q.x) : Math.max(p.y, q.y)
      // Where the line comes from and goes to across the leg: lines from the lower side keep the lower track.
      const order = flat ? pts[k - 1].y + pts[k + 2].y : pts[k - 1].x + pts[k + 2].x
      const list = byLine.get(key) ?? []
      list.push({ r, k, lo, hi, order })
      byLine.set(key, list)
    }
  })
  for (const [key, legs] of byLine) {
    if (legs.length < 2) continue
    const flat = key[0] === 'h'
    legs.sort((p, q) => p.lo - q.lo)
    // Runs of legs whose extents overlap.
    const runs: Leg[][] = []
    let end = -Infinity
    for (const leg of legs) {
      if (runs.length && leg.lo < end - 2) { runs[runs.length - 1].push(leg); end = Math.max(end, leg.hi) }
      else { runs.push([leg]); end = leg.hi }
    }
    for (const run of runs) {
      if (new Set(run.map(l => l.r)).size < 2) continue
      run.sort((p, q) => p.order - q.order || p.r - q.r)
      run.forEach((leg, i) => {
        const pts = routes[leg.r]
        const off = (i - (run.length - 1) / 2) * LANE
        const axis = flat ? 'y' : 'x'
        const v = pts[leg.k][axis] + off
        if (Math.abs(v - pts[leg.k - 1][axis]) < MIN_LEG || Math.abs(v - pts[leg.k + 2][axis]) < MIN_LEG) return
        pts[leg.k] = { ...pts[leg.k], [axis]: v }
        pts[leg.k + 1] = { ...pts[leg.k + 1], [axis]: v }
      })
    }
  }
}

/** Every routed line of a diagram board, by connector id. A line not in the map keeps its own route. */
export function planLines(shapes: Shape[], connectors: Connector[], look: LineLook): Map<string, PlannedRoute> {
  const byId = new Map(shapes.map(s => [s.id, s]))
  const planned = plans(shapes, connectors, byId)
  const routed = planned.map(routeOne)
  // A trunk's lines share their first legs on purpose.
  separateLanes(routed.filter(r => !r.trunk).map(r => r.points))
  const labels = placeLabels(shapes, planned.map((p, i) => ({ c: p.c, points: routed[i].points })))
  const out = new Map<string, PlannedRoute>()
  planned.forEach((p, i) => {
    const drawn = elbowThrough(routed[i].points, p.from, p.to, p.c, look)
    const label = labels.get(p.c.id)
    out.set(p.c.id, { ...drawn, sides: routed[i].sides, ...(label ? { label } : {}) })
  })
  return out
}
