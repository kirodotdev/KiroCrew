/**
 * Reading a canvas surface record per section.
 *
 * On a canvas, a thread's or a status's spot is a section, named by the section
 * shape's id: `{ section: <id> }`. Anything else in the record (an anchor another
 * adapter wrote, a section since deleted) is left out of what a section shows.
 */

import type { SurfaceAnchor, SurfaceRecord, SurfaceStatus, SurfaceThread } from '../../../api/client/surfaces'
import type { Pt, Shape } from '../canvasModel'

export const sectionAnchor = (id: string): SurfaceAnchor => ({ section: id })

export const sectionOf = (anchor: SurfaceAnchor | null | undefined): string | null =>
  anchor && typeof anchor.section === 'string' ? anchor.section : null

/**
 * The anchor for a thread started by clicking *p*: the point in canvas units, and
 * the section it landed in when there is one, so an agent knows what it is about.
 */
export function pointAnchor(p: Pt, section: Shape | null): SurfaceAnchor {
  return { x: Math.round(p.x), y: Math.round(p.y), ...(section ? { section: section.id } : {}) }
}

export const pointOf = (anchor: SurfaceAnchor | null | undefined): Pt | null =>
  anchor && typeof anchor.x === 'number' && typeof anchor.y === 'number' ? { x: anchor.x, y: anchor.y } : null

/** The open threads started on a point, each with where its pin goes. */
export function threadPins(record: SurfaceRecord): { thread: SurfaceThread; at: Pt }[] {
  const out: { thread: SurfaceThread; at: Pt }[] = []
  for (const t of record.threads) {
    const at = pointOf(t.anchor)
    if (at && !t.closed) out.push({ thread: t, at })
  }
  return out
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

/** A thread id the surface has not used: one plain name, as the gateway requires. */
export function newThreadId(record: SurfaceRecord, rand: () => number = Math.random): string {
  const used = new Set(record.threads.map(t => t.id))
  for (;;) {
    const id = `t-${Math.floor(rand() * 36 ** 6).toString(36).padStart(6, '0')}`
    if (!used.has(id)) return id
  }
}
