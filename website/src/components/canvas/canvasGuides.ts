/**
 * Alignment and spacing guides: while a shape is moved, drawn or resized, the
 * edges and centre of its box are compared with those of the other shapes, and
 * the box snaps to a match that is within reach. Pure geometry; the editor
 * decides which shapes count (the ones in view) and draws the result.
 */

export interface Box { x: number; y: number; w: number; h: number }
export type Axis = 'x' | 'y'

/** An alignment line: at `at` on `axis`, running from `from` to `to` across the other axis. */
export interface GuideLine { axis: Axis; at: number; from: number; to: number }
/** A spacing marker: the gap from `from` to `to` along `axis`, drawn at `at` across the other axis. */
export interface GuideGap { axis: Axis; from: number; to: number; at: number }
export interface Guides { lines: GuideLine[]; gaps: GuideGap[] }

/** Which anchors of a box take part: 0 is its low edge, 0.5 its centre, 1 its high edge. */
export type Anchors = readonly number[]
const ALL: Anchors = [0, 0.5, 1]
const SAME = 0.5
/** Two gaps this close count as equal: a centred spot between shapes can land half a unit off after rounding. */
const GAP_SAME = 1
/** How far a spacing marker sits beyond the shapes it measures. */
const MARK_OFFSET = 12

const lo = (b: Box, a: Axis) => (a === 'x' ? b.x : b.y)
const len = (b: Box, a: Axis) => (a === 'x' ? b.w : b.h)
const hi = (b: Box, a: Axis) => lo(b, a) + len(b, a)
const cross = (a: Axis): Axis => (a === 'x' ? 'y' : 'x')
/** Whether `o` holds all of `b`: a section or background the shape sits in, never a neighbour of it. */
const contains = (o: Box, b: Box) => o.x <= b.x && o.y <= b.y && o.x + o.w >= b.x + b.w && o.y + o.h >= b.y + b.h
/** The shapes in a row beside `box` on `axis`: those that overlap it across, bar the ones it sits inside. */
const rowOf = (box: Box, others: Box[], axis: Axis) => others.filter(o => overlaps(o, box, cross(axis)) && !contains(o, box))
const overlaps = (a: Box, b: Box, axis: Axis) => lo(a, axis) < hi(b, axis) && lo(b, axis) < hi(a, axis)
const shift = (b: Box, axis: Axis, d: number): Box => (axis === 'x' ? { ...b, x: b.x + d } : { ...b, y: b.y + d })

/** The SVG path of a spacing marker: a line along the gap with a tick, `tick` long each side, at both ends. */
export function gapPath(m: GuideGap, tick: number): string {
  const p = (along: number, across: number) => (m.axis === 'x' ? [along, across] : [across, along])
  return [
    ['M', ...p(m.from, m.at)], ['L', ...p(m.to, m.at)],
    ['M', ...p(m.from, m.at - tick)], ['L', ...p(m.from, m.at + tick)],
    ['M', ...p(m.to, m.at - tick)], ['L', ...p(m.to, m.at + tick)],
  ].map(c => c.join(' ')).join(' ')
}

/** Whether `b` shows in the view rectangle `view` (world units). */
export const inView = (b: Box, view: Box) => overlaps(b, view, 'x') && overlaps(b, view, 'y')

/** The shift along `axis` that lines `box` up with, or spaces it like, the others; null when nothing is within `tol`. */
function pull(box: Box, others: Box[], axis: Axis, tol: number, anchors: Anchors, spacing: boolean): number | null {
  let best: number | null = null
  let bestAbs = Infinity
  const offer = (d: number) => { if (Math.abs(d) <= tol && Math.abs(d) < bestAbs) { best = d; bestAbs = Math.abs(d) } }
  for (const f of anchors) {
    const at = lo(box, axis) + f * len(box, axis)
    for (const o of others) for (const g of ALL) offer(lo(o, axis) + g * len(o, axis) - at)
  }
  if (spacing) {
    const row = rowOf(box, others, axis).sort((p, q) => lo(p, axis) - lo(q, axis))
    const w = len(box, axis)
    // A spacing spot counts only where the box would sit clear of every shape in the row.
    const spot = (to: number) => {
      const d = to - lo(box, axis)
      // Out of reach or no nearer than the match so far: skip the scan of the row.
      if (Math.abs(d) <= tol && Math.abs(d) < bestAbs && !row.some(o => lo(o, axis) < to + w && to < hi(o, axis))) offer(d)
    }
    for (let i = 0; i + 1 < row.length; i++) {
      const gap = lo(row[i + 1], axis) - hi(row[i], axis)
      if (gap < 0) continue
      // Between two shapes, centred in their gap.
      if (gap >= w) spot((hi(row[i], axis) + lo(row[i + 1], axis) - w) / 2)
      // Beside any shape, as far from it as these two are from each other.
      for (const r of row) {
        spot(hi(r, axis) + gap)
        spot(lo(r, axis) - gap - w)
      }
    }
  }
  return best
}

/**
 * How far to shift `box` on each axis to snap it, null on an axis with nothing
 * within `tol`; only the given anchors of each axis take part. Give it the box
 * as the pointer places it, before the grid rounds it, or a guide off the grid
 * is out of reach.
 */
export function snapDelta(box: Box, others: Box[], tol: number, xs: Anchors = ALL, ys: Anchors = ALL, spacing = false): { dx: number | null; dy: number | null } {
  const dx = pull(box, others, 'x', tol, xs, spacing)
  // y is judged against x as snapped, so a row is the row the shape will land in.
  const dy = pull(shift(box, 'x', dx ?? 0), others, 'y', tol, ys, spacing)
  return { dx, dy }
}

/** The guides to draw for `box` where it stands: every alignment it has and every equal gap it makes. */
export function guidesFor(box: Box, others: Box[], xs: Anchors = ALL, ys: Anchors = ALL, spacing = false): Guides {
  const lines = new Map<string, GuideLine>()
  const gaps: GuideGap[] = []
  for (const axis of ['x', 'y'] as const) {
    const c = cross(axis)
    for (const f of axis === 'x' ? xs : ys) {
      const at = lo(box, axis) + f * len(box, axis)
      for (const o of others) for (const g of ALL) {
        if (Math.abs(lo(o, axis) + g * len(o, axis) - at) > SAME) continue
        const key = `${axis}:${Math.round(at * 2)}`
        const from = Math.min(lo(box, c), lo(o, c))
        const to = Math.max(hi(box, c), hi(o, c))
        const seen = lines.get(key)
        lines.set(key, seen ? { ...seen, from: Math.min(seen.from, from), to: Math.max(seen.to, to) } : { axis, at, from, to })
      }
    }
    if (!spacing) continue
    const row = [...rowOf(box, others, axis), box].sort((p, q) => lo(p, axis) - lo(q, axis))
    const at = row.indexOf(box)
    const gapAt = (i: number) => lo(row[i + 1], axis) - hi(row[i], axis)
    const mine = [at - 1, at].filter(i => i >= 0 && i + 1 < row.length && gapAt(i) >= 1).map(gapAt)
    for (const g of mine) {
      const equal = row.slice(0, -1).map((_, i) => i).filter(i => Math.abs(gapAt(i) - g) <= GAP_SAME)
      if (equal.length < 2) continue
      for (const i of equal) {
        const [p, q] = [row[i], row[i + 1]]
        // Drawn just clear of the two shapes, so it never hides behind them or lies on an alignment line.
        const mark: GuideGap = { axis, from: hi(p, axis), to: lo(q, axis), at: Math.max(hi(p, c), hi(q, c)) + MARK_OFFSET }
        if (!gaps.some(m => m.axis === axis && m.from === mark.from && m.to === mark.to && m.at === mark.at)) gaps.push(mark)
      }
    }
  }
  return { lines: [...lines.values()], gaps }
}
