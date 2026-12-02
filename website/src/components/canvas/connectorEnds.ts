/**
 * A connector's two ends. Each end is on a shape or free at a point; a line
 * whose ends are both free is a plain line or arrow. Dropping a free end on a
 * shape attaches it and dragging an end off its shape frees it, so a line is
 * never redrawn to change what it joins. Deleting a shape deletes the lines on
 * it, free ends or not, as it always has. Pure.
 */

import type { Connector, ConnectorSide, Pt, Shape } from './canvasModel'
import { connectorRoute, pointBox, type Box, type LineLook } from './connectorGeometry'

export type End = 'from' | 'to'

/** The shape id an end is on, if it is on one. */
const endShape = (c: Connector, end: End) => (end === 'from' ? c.from : c.to)

/** Whether an end is free: at a point rather than on a shape. */
export const isFree = (c: Connector, end: End) => endShape(c, end) === undefined

/** Whether *c* runs between two of *ids*. */
export function joins(c: Connector, ids: ReadonlySet<string>): boolean {
  return c.from !== undefined && c.to !== undefined && ids.has(c.from) && ids.has(c.to)
}

/** The box an end sits on: its shape, or its point as a bare box. Null when its shape is gone. */
export function endBox(c: Connector, end: End, byId: ReadonlyMap<string, Shape>): Box | null {
  const id = endShape(c, end)
  if (id !== undefined) return byId.get(id) ?? null
  const p = end === 'from' ? c.fromPt : c.toPt
  return p ? pointBox(p) : null
}

/** The route between a connector's two ends, or null when one of its shapes is gone. */
export function routeBetween(c: Connector, byId: ReadonlyMap<string, Shape>, look?: LineLook) {
  const from = endBox(c, 'from', byId)
  const to = endBox(c, 'to', byId)
  return from && to ? connectorRoute(from, to, c, look) : null
}

/**
 * Whether *c*'s two ends meet at one point, as two free ends snapped to the same
 * grid point do. Such a line has no length to draw or grab, so it is never made.
 */
export function collapsed(c: Connector, byId: ReadonlyMap<string, Shape>): boolean {
  // Two shapes edge to edge share an anchor, and a connector between them stays valid.
  if (!isFree(c, 'from') && !isFree(c, 'to')) return false
  const route = routeBetween(c, byId)
  return !route || Math.hypot(route.b.x - route.a.x, route.b.y - route.a.y) < 1
}

/** Whether two connectors hold the same values, whatever order their keys were set in. */
export function sameLine(a: Connector, b: Connector): boolean {
  const canon = (c: Connector) => JSON.stringify(Object.keys(c).sort().map(k => [k, c[k as keyof Connector]]))
  return canon(a) === canon(b)
}

/** *c* without one end's fields. A hand-shaped route was for the old ends, so it goes too. */
function without(c: Connector, end: End): Connector {
  const out = { ...c }
  const keys = end === 'from' ? (['from', 'fromPt', 'fromSide'] as const) : (['to', 'toPt', 'toSide'] as const)
  for (const k of [...keys, 'route'] as const) delete out[k]
  return out
}

/** *c* with one end on shape *id*, pinned to *side* when one is given. */
export function attach(c: Connector, end: End, id: string, side?: ConnectorSide): Connector {
  const out = without(c, end)
  if (end === 'from') return { ...out, from: id, ...(side ? { fromSide: side } : {}) }
  return { ...out, to: id, ...(side ? { toSide: side } : {}) }
}

/** *c* with one end free at *at*, rounded to whole canvas units. */
export function detach(c: Connector, end: End, at: Pt): Connector {
  const p = { x: Math.round(at.x), y: Math.round(at.y) }
  return end === 'from' ? { ...without(c, 'from'), fromPt: p } : { ...without(c, 'to'), toPt: p }
}

/** Every free end's point: what a line with no shape under it adds to a canvas's extent. */
export function freePoints(connectors: Connector[]): Pt[] {
  const out: Pt[] = []
  for (const c of connectors) {
    if (c.fromPt) out.push(c.fromPt)
    if (c.toPt) out.push(c.toPt)
  }
  return out
}

/** *c* with its free ends, and any hand-shaped route, moved by *dx*, *dy*. Ends on shapes stay. */
export function shifted(c: Connector, dx: number, dy: number): Connector {
  const by = (p: Pt) => ({ x: Math.round(p.x + dx), y: Math.round(p.y + dy) })
  return {
    ...c,
    ...(c.fromPt ? { fromPt: by(c.fromPt) } : {}),
    ...(c.toPt ? { toPt: by(c.toPt) } : {}),
    ...(c.route ? { route: c.route.map(by) } : {}),
  }
}

/** Whether *c* has an end on one of the shapes *ids*: deleting them deletes it too. */
export function touches(c: Connector, ids: ReadonlySet<string>): boolean {
  return (c.from !== undefined && ids.has(c.from)) || (c.to !== undefined && ids.has(c.to))
}
