/**
 * The text on a line: a small pill at the middle of the line's path, over the line,
 * so a flow's branches read ("yes", "no", "1..*"). A curve's middle is taken from its
 * end and control points, which is close enough for a short label.
 */

import type { Pt } from './canvasModel'

/** Text size of a line's label, in canvas units. */
export const LABEL_SIZE = 11
const PAD_X = 6
const LABEL_H = 18

/**
 * The point halfway along the polyline through *points*. A *curve*'s points are a
 * cubic Bézier's end and control points, so its middle is the curve's t = 0.5 point.
 */
export function routeMidpoint(points: Pt[], curve = false): Pt {
  if (points.length === 0) return { x: 0, y: 0 }
  if (curve && points.length === 4) {
    const [a, c1, c2, b] = points
    return { x: (a.x + 3 * c1.x + 3 * c2.x + b.x) / 8, y: (a.y + 3 * c1.y + 3 * c2.y + b.y) / 8 }
  }
  const lengths = points.slice(1).map((p, i) => Math.hypot(p.x - points[i].x, p.y - points[i].y))
  let left = lengths.reduce((a, b) => a + b, 0) / 2
  for (let i = 0; i < lengths.length; i++) {
    if (left <= lengths[i] && lengths[i] > 0) {
      const t = left / lengths[i]
      return { x: points[i].x + (points[i + 1].x - points[i].x) * t, y: points[i].y + (points[i + 1].y - points[i].y) * t }
    }
    left -= lengths[i]
  }
  return points[points.length - 1]
}

/** Full-width glyphs (CJK, Hangul, kana, emoji) take about one em; other text about 0.6 em. */
const WIDE = /[\u1100-\u115F\u2E80-\uA4CF\uAC00-\uD7A3\uF900-\uFAFF\uFE30-\uFE6F\uFF00-\uFF60\uFFE0-\uFFE6\u{1F300}-\u{1FAFF}]/u

/** The width of one line of text, in canvas units. */
function lineWidth(line: string): number {
  let w = 0
  for (const ch of line) w += WIDE.test(ch) ? LABEL_SIZE : LABEL_SIZE * 0.6
  return w
}

/** A label's pill size, in canvas units. */
export function labelSize(text: string): { w: number; h: number } {
  const lines = text.split('\n')
  return { w: lines.reduce((m, l) => Math.max(m, lineWidth(l)), 0) + PAD_X * 2, h: LABEL_H + (lines.length - 1) * LABEL_SIZE * 1.3 }
}

/**
 * Where a handle for the segment *p*–*q* goes so it does not cover a label at
 * *mid*: the segment's middle when the label is elsewhere, else *gap* along the
 * segment from the label, toward its longer end. It stays *margin* short of both
 * ends, so it never lands on an end handle; a label too long to leave room has the
 * handle there anyway, since a handle that can be grabbed matters more.
 */
export function clearOfLabel(p: Pt, q: Pt, mid: Pt | null, gap: number, margin = 0): Pt {
  const centre = { x: (p.x + q.x) / 2, y: (p.y + q.y) / 2 }
  const len = Math.hypot(q.x - p.x, q.y - p.y)
  if (!mid || len === 0) return centre
  const t = ((mid.x - p.x) * (q.x - p.x) + (mid.y - p.y) * (q.y - p.y)) / (len * len)
  const off = Math.hypot(p.x + (q.x - p.x) * t - mid.x, p.y + (q.y - p.y) * t - mid.y)
  if (t < 0 || t > 1 || off > 1) return centre
  const along = t * len
  if (len < margin * 2) return centre
  const fits = (v: number) => v >= margin && v <= len - margin
  const clamp = (v: number) => Math.min(len - margin, Math.max(margin, v))
  const to = fits(along + gap) ? along + gap : fits(along - gap) ? along - gap : clamp(along < len / 2 ? along + gap : along - gap)
  return { x: p.x + ((q.x - p.x) * to) / len, y: p.y + ((q.y - p.y) * to) / len }
}

/**
 * *place* is a spot chosen for the label (a diagram board's, see diagramLabels.ts),
 * with the thin leader back to its line when it sits away from it; unset, the label
 * sits on the middle of the line.
 */
export default function ConnectorLabel({ text, points, curve = false, interactive = false, place }: { text: string; points: Pt[]; curve?: boolean; interactive?: boolean; place?: { at: Pt; leader?: [Pt, Pt] } }) {
  const at = place?.at ?? routeMidpoint(points, curve)
  const lines = text.split('\n')
  const { w, h } = labelSize(text)
  const leader = place?.leader
  return (
    <g data-testid="canvas-connector-label" style={{ pointerEvents: 'none' }}>
      {leader && <line data-testid="canvas-connector-leader" x1={leader[0].x} y1={leader[0].y} x2={leader[1].x} y2={leader[1].y} stroke="var(--border, #ddd)" strokeWidth={1} />}
      <rect x={at.x - w / 2} y={at.y - h / 2} width={w} height={h} rx={6}
        fill="var(--bg-elevated, #fff)" stroke="var(--border, #ddd)" strokeWidth={1}
        // The pill is part of its line: a press on it selects the line, a double-click opens the field.
        style={interactive ? { pointerEvents: 'all', cursor: 'pointer' } : undefined} />
      <text x={at.x} y={at.y - ((lines.length - 1) * LABEL_SIZE * 1.3) / 2} textAnchor="middle" dominantBaseline="central"
        fontSize={LABEL_SIZE} fill="var(--text, #222)">
        {lines.map((l, i) => <tspan key={i} x={at.x} dy={i === 0 ? 0 : LABEL_SIZE * 1.3}>{l}</tspan>)}
      </text>
    </g>
  )
}
