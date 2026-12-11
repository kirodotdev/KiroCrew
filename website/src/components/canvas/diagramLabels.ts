/**
 * Where a diagram board's line labels go: the spot that covers least. Pure.
 *
 * Spots are tried leg by leg, the longest leg first: beside the leg (above or below
 * a flat one, on the side of a standing one that faces the drawing's middle first),
 * then on it, then further off, at its middle and then nearer its ends. Each spot is
 * scored by what its pill would cover (a shape or another label most, a frame's title
 * next, then a frame's edge and other lines), and the first spot that covers nothing
 * wins. A label that would still cover words is moved further out, with a thin
 * leader back to its line. A second pass re-places the labels that still cover
 * something, now that every other label is known.
 */

import type { Connector, Pt, Shape } from './canvasModel'
import { FRAME_HEAD } from './canvasModel'
import { labelSize } from './ConnectorLabel'

/** A label's centre, and the leader from its pill to its line when it sits away from it. */
export interface PlannedLabel { at: Pt; leader?: [Pt, Pt] }

/** What a pill covering each thing costs. */
const COST = { shape: 10, label: 10, title: 8, frameEdge: 4, line: 2, ownCrossing: 1, cramped: 2 } as const
/** A cost at or past which the label covers words, and moves out to a ring with a leader. */
const COVERS_WORDS = 8
const RINGS = [56, 84, 120, 160]
/** A pill further than this from its line gets a leader. */
const LEADER_PAST = 14
/** How far along a leg spots are tried, in order. */
const ALONG = [0.5, 0.3, 0.7, 0.12, 0.88]
/** Room a pill keeps from a leg's corners, and from the end an arrow points into. */
const CORNER_ROOM = 6
const ARROW_ROOM = 16

interface Rect { x0: number; y0: number; x1: number; y1: number }
interface Seg { p: Pt; q: Pt }

const box = (at: Pt, w: number, h: number): Rect => ({ x0: at.x - w / 2, y0: at.y - h / 2, x1: at.x + w / 2, y1: at.y + h / 2 })
const overlaps = (a: Rect, b: Rect) => a.x0 < b.x1 && a.x1 > b.x0 && a.y0 < b.y1 && a.y1 > b.y0
const inside = (a: Rect, b: Rect) => a.x0 >= b.x0 && a.x1 <= b.x1 && a.y0 >= b.y0 && a.y1 <= b.y1
const hits = (s: Seg, r: Rect) =>
  Math.max(s.p.x, s.q.x) > r.x0 && Math.min(s.p.x, s.q.x) < r.x1 && Math.max(s.p.y, s.q.y) > r.y0 && Math.min(s.p.y, s.q.y) < r.y1
const segsOf = (pts: Pt[]): Seg[] => pts.slice(1).map((q, i) => ({ p: pts[i], q }))
const rectOf = (s: Shape): Rect => ({ x0: s.x, y0: s.y, x1: s.x + s.w, y1: s.y + s.h })

/** The point on segment *s* nearest *p*. */
function nearest(s: Seg, p: Pt): Pt {
  const dx = s.q.x - s.p.x
  const dy = s.q.y - s.p.y
  const len = dx * dx + dy * dy
  const t = len ? Math.max(0, Math.min(1, ((p.x - s.p.x) * dx + (p.y - s.p.y) * dy) / len)) : 0
  return { x: s.p.x + dx * t, y: s.p.y + dy * t }
}

/** The point of *r*'s edge nearest *p*, for a leader's end at the pill. */
const edgeToward = (r: Rect, p: Pt): Pt => ({ x: Math.max(r.x0, Math.min(r.x1, p.x)), y: Math.max(r.y0, Math.min(r.y1, p.y)) })

interface Scene { shapes: Rect[]; titles: Rect[]; frames: Rect[] }

function sceneOf(shapes: Shape[]): Scene {
  const scene: Scene = { shapes: [], titles: [], frames: [] }
  for (const s of shapes) {
    if (s.kind !== 'section') { scene.shapes.push(rectOf(s)); continue }
    scene.frames.push(rectOf(s))
    if (s.titleInside && (s.text || s.subtitle)) {
      const band = s.subtitle ? FRAME_HEAD.bandWithSubtitle : FRAME_HEAD.band
      const w = s.subtitle ? s.w : Math.min(s.w, FRAME_HEAD.x * 2 + s.text.length * FRAME_HEAD.titleSize * 0.62)
      scene.titles.push({ x0: s.x, y0: s.y, x1: s.x + w, y1: s.y + band })
    }
  }
  return scene
}

function costOf(r: Rect, own: Seg[], others: Seg[], labels: Rect[], scene: Scene): number {
  let cost = 0
  for (const s of scene.shapes) if (overlaps(r, s)) cost += COST.shape
  for (const l of labels) if (overlaps(r, l)) cost += COST.label
  for (const t of scene.titles) if (overlaps(r, t)) cost += COST.title
  for (const f of scene.frames) if (overlaps(r, f) && !inside(r, f)) cost += COST.frameEdge
  for (const s of others) if (hits(s, r)) cost += COST.line
  const crossings = own.filter(s => hits(s, r)).length
  return cost + Math.max(0, crossings - 1) * COST.ownCrossing
}

interface Spot { at: Pt; cramped: boolean }

/** The spots tried for a pill of *w* by *h* on the line through *pts*, most natural first. */
function spots(pts: Pt[], w: number, h: number, arrows: Connector['arrows'], middle: Pt): Spot[] {
  const legs = segsOf(pts).map((s, i) => ({ ...s, i, len: Math.abs(s.q.x - s.p.x) + Math.abs(s.q.y - s.p.y) }))
  const last = legs.length - 1
  const out: Spot[] = []
  for (const leg of [...legs].sort((a, b) => b.len - a.len || a.i - b.i)) {
    if (leg.len < 0.01) continue
    const flat = Math.abs(leg.p.y - leg.q.y) < 0.01
    const extent = flat ? w : h
    const startRoom = leg.i === 0 ? (arrows === 'both' ? ARROW_ROOM : CORNER_ROOM) : CORNER_ROOM
    const endRoom = leg.i === last ? ((arrows ?? 'end') === 'none' ? CORNER_ROOM : ARROW_ROOM) : CORNER_ROOM
    const cramped = leg.len - startRoom - endRoom < extent
    const ux = (leg.q.x - leg.p.x) / leg.len
    const uy = (leg.q.y - leg.p.y) / leg.len
    const offsets = flat
      ? [-13, 13, 0, -35, 35]
      : (() => {
          const toward = middle.x < leg.p.x ? -1 : 1
          return [toward * (8 + w / 2), -toward * (8 + w / 2), 0, toward * (30 + w / 2), -toward * (30 + w / 2)]
        })()
    for (const t of cramped ? [0.5] : ALONG) {
      const d = cramped ? leg.len / 2 : Math.max(startRoom + extent / 2, Math.min(leg.len - endRoom - extent / 2, t * leg.len))
      const base = { x: leg.p.x + ux * d, y: leg.p.y + uy * d }
      for (const o of offsets) out.push({ at: flat ? { x: base.x, y: base.y + o } : { x: base.x + o, y: base.y }, cramped })
    }
  }
  return out
}

interface Line { c: Connector; points: Pt[] }

function place(line: Line, others: Seg[], labels: Rect[], scene: Scene, middle: Pt): { label: PlannedLabel; cost: number; rect: Rect } {
  const { w, h } = labelSize(line.c.label!)
  const own = segsOf(line.points)
  let best: { at: Pt; cost: number } | null = null
  for (const s of spots(line.points, w, h, line.c.arrows, middle)) {
    const cost = costOf(box(s.at, w, h), own, others, labels, scene) + (s.cramped ? COST.cramped : 0)
    if (!best || cost < best.cost) best = { at: s.at, cost }
    if (cost === 0) break
  }
  if (!best) best = { at: line.points[0], cost: Infinity }
  if (best.cost >= COVERS_WORDS) {
    // Out to a ring round the longest leg's middle, with a leader back to the line.
    const longest = own.reduce((a, b) => (Math.hypot(b.q.x - b.p.x, b.q.y - b.p.y) > Math.hypot(a.q.x - a.p.x, a.q.y - a.p.y) ? b : a))
    const anchor = { x: (longest.p.x + longest.q.x) / 2, y: (longest.p.y + longest.q.y) / 2 }
    for (const d of RINGS) {
      for (let k = 0; k < 8; k++) {
        const at = { x: anchor.x + Math.cos((k * Math.PI) / 4) * d, y: anchor.y + Math.sin((k * Math.PI) / 4) * d }
        const cost = costOf(box(at, w, h), own, others, labels, scene)
        if (cost < best.cost) best = { at, cost }
      }
    }
  }
  const rect = box(best.at, w, h)
  const onLine = own.map(s => nearest(s, best!.at)).reduce((a, b) =>
    Math.hypot(b.x - best!.at.x, b.y - best!.at.y) < Math.hypot(a.x - best!.at.x, a.y - best!.at.y) ? b : a)
  const tip = edgeToward(rect, onLine)
  const far = Math.hypot(tip.x - onLine.x, tip.y - onLine.y) > LEADER_PAST
  return { label: { at: best.at, ...(far ? { leader: [tip, onLine] as [Pt, Pt] } : {}) }, cost: best.cost, rect }
}

/** Each labelled line's label spot, by connector id. */
export function placeLabels(shapes: Shape[], lines: Line[]): Map<string, PlannedLabel> {
  const scene = sceneOf(shapes)
  const all = shapes.filter(s => s.kind !== 'section')
  const middle = all.length
    ? { x: all.reduce((n, s) => n + s.x + s.w / 2, 0) / all.length, y: all.reduce((n, s) => n + s.y + s.h / 2, 0) / all.length }
    : { x: 0, y: 0 }
  const segs = lines.map(l => segsOf(l.points))
  const othersOf = (i: number) => segs.flatMap((s, j) => (j === i ? [] : s))
  const placed = new Map<number, { label: PlannedLabel; cost: number; rect: Rect }>()
  lines.forEach((line, i) => {
    if (!line.c.label || line.points.length < 2) return
    placed.set(i, place(line, othersOf(i), [...placed.values()].map(p => p.rect), scene, middle))
  })
  for (const [i, got] of placed) {
    if (got.cost === 0) continue
    const rest = [...placed].filter(([j]) => j !== i).map(([, p]) => p.rect)
    const again = place(lines[i], othersOf(i), rest, scene, middle)
    if (again.cost < got.cost) placed.set(i, again)
  }
  return new Map([...placed].map(([i, p]) => [lines[i].c.id, p.label]))
}
