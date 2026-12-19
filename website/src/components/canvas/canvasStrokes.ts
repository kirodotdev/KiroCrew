/**
 * Pen strokes: how one is read from and written to the file, drawn and moved.
 *
 * JSON Canvas has no object for a stroke, so strokes go in an added top-level
 * `strokes` list that other readers skip, each entry
 * `{ "id", "points": "x,y x,y ...", "swatch", "weight" }`: its points in canvas
 * units to one decimal, its colour and weight only when set.
 */

import { smoothPath } from '../../lib/smoothPath'
import { SWATCH_STYLE, toSwatch, toWeight, type Canvas, type Obj, type Pt, type Stroke } from './canvasModel'
import { CONN_INK } from './canvasPaint'
import { STROKE_WIDTH } from './shapeLook'

/** The added top-level list of pen strokes. */
export const STROKES = 'strokes'

/**
 * Whether *c* can take pen strokes: not when its file's top-level `strokes` is
 * another app's value (not a list), which a stroke would overwrite.
 */
export const canHoldStrokes = (c: Canvas) => !c.source || !Object.hasOwn(c.source.top, STROKES)

/** A point to the one decimal the file keeps, so what is drawn is what is saved. */
export const roundPt = (p: Pt): Pt => ({ x: Math.round(p.x * 10) / 10, y: Math.round(p.y * 10) / 10 })

/** A stroke's points from the file, or null unless they are at least two valid `x,y` pairs. */
function readPoints(v: unknown): Pt[] | null {
  if (typeof v !== 'string') return null
  const points: Pt[] = []
  for (const pair of v.split(' ')) {
    if (!pair) continue
    const xy = pair.split(',')
    const p = { x: Number(xy[0]), y: Number(xy[1]) }
    if (xy.length !== 2 || !xy[0] || !xy[1] || !Number.isFinite(p.x) || !Number.isFinite(p.y)) return null
    points.push(p)
  }
  return points.length >= 2 ? points : null
}

/** Whether a `strokes` entry is one Kiro can draw; any other with an id is kept and written back as it was. */
export const strokeOk = (o: Obj) => readPoints(o.points) !== null

/** The stroke a drawable `strokes` entry holds. */
export function readStroke(o: Obj, id: string): Stroke {
  const color = toSwatch(o.swatch)
  const weight = toWeight(o.weight)
  return {
    id, points: readPoints(o.points) ?? [],
    ...(color ? { color } : {}),
    ...(weight && weight !== 'medium' ? { weight } : {}),
  }
}

export function writeStroke(s: Stroke): Obj {
  return {
    id: s.id,
    points: s.points.map(roundPt).map(p => `${p.x},${p.y}`).join(' '),
    ...(s.color ? { swatch: s.color } : {}),
    ...(s.weight ? { weight: s.weight } : {}),
  }
}

/** A stroke's width and colour on the canvas. */
export const strokeWidth = (s: Pick<Stroke, 'weight'>) => STROKE_WIDTH[s.weight ?? 'medium']
export const strokeColor = (s: Pick<Stroke, 'color'>) => (s.color ? SWATCH_STYLE[s.color].stroke : CONN_INK)

/** The SVG path that draws *points*, smoothed. */
export const strokePath = (points: Pt[]) => smoothPath(points.map(p => [p.x, p.y]))

/** *s* moved by (dx, dy). */
export const shiftedStroke = (s: Stroke, dx: number, dy: number): Stroke => ({ ...s, points: s.points.map(p => roundPt({ x: p.x + dx, y: p.y + dy })) })
