/**
 * Reading a canvas surface record per section.
 *
 * On a canvas, a status's spot is a section, named by the section shape's id:
 * `{ section: <id> }`. Anything else in the record (an anchor another adapter wrote,
 * a section since deleted) is left out of what a section shows.
 */

import type { SurfaceAnchor, SurfaceRecord, SurfaceStatus } from '../../../api/client/surfaces'
import type { Pt, Shape } from '../canvasModel'

export const sectionAnchor = (id: string): SurfaceAnchor => ({ section: id })

export const sectionOf = (anchor: SurfaceAnchor | null | undefined): string | null =>
  anchor && typeof anchor.section === 'string' ? anchor.section : null

/** On a Work board a status can also name one shape: `{ shape: <id> }`. */
export const shapeOf = (anchor: SurfaceAnchor | null | undefined): string | null =>
  anchor && typeof anchor.shape === 'string' ? anchor.shape : null

/** The status shown on each shape a status names by `{ shape }`. */
export function statusByShape(record: SurfaceRecord): Map<string, SurfaceStatus> {
  const out = new Map<string, SurfaceStatus>()
  for (const s of record.status) {
    const id = shapeOf(s.anchor)
    if (id) out.set(id, s)
  }
  return out
}

/**
 * The work going on now: the newest running status whose spot is still on the board,
 * and that spot's id. The record lists each spot's status in the order it was last set.
 */
export function workingNow(record: SurfaceRecord, shapes: readonly Shape[]): { id: string; status: SurfaceStatus } | null {
  const ids = new Set(shapes.map(s => s.id))
  for (let i = record.status.length - 1; i >= 0; i--) {
    const s = record.status[i]
    const id = shapeOf(s.anchor) ?? sectionOf(s.anchor)
    if (s.state === 'running' && id && ids.has(id)) return { id, status: s }
  }
  return null
}

/** The status shown on each section. */
export function statusBySection(record: SurfaceRecord): Map<string, SurfaceStatus> {
  const out = new Map<string, SurfaceStatus>()
  for (const s of record.status) {
    const id = sectionOf(s.anchor)
    if (id) out.set(id, s)
  }
  return out
}

/** Whether agents may not change the section *id*: its own rule, else the default. */
export function isProtected(record: SurfaceRecord, id: string): boolean {
  const rule = record.access.rules.find(r => sectionOf(r.anchor) === id)
  return (rule?.rule ?? record.access.default) === 'deny'
}

/** The access rules with section *id* protected or not, keeping every other rule. */
export function withProtection(record: SurfaceRecord, id: string, protect: boolean) {
  const rules = record.access.rules.filter(r => sectionOf(r.anchor) !== id)
  const wanted = protect ? 'deny' : 'allow'
  if (record.access.default !== wanted) rules.push({ anchor: sectionAnchor(id), rule: wanted })
  return { default: record.access.default, rules }
}

/** The innermost section under *p*, or null. Smallest wins, so a section nested in another is the one meant. */
export function sectionAt(shapes: readonly Shape[], p: Pt): Shape | null {
  let best: Shape | null = null
  for (const s of shapes) {
    if (s.kind !== 'section') continue
    if (p.x < s.x || p.x > s.x + s.w || p.y < s.y || p.y > s.y + s.h) continue
    if (!best || s.w * s.h < best.w * best.h) best = s
  }
  return best
}
