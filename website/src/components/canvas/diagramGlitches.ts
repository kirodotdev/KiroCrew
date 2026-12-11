/**
 * What is wrong with a diagram board as the page draws it, and what the page can put
 * right itself. The gateway applies the fixes as a step of the board's agent and tells
 * the agent about the rest (surface_tidy.py).
 *
 * Two kinds of measure:
 * - From the drawn page (`measureDrawn`): text that does not fit its box, read off the
 *   text's own overflow, which a growth of the box fixes; words drawn over another
 *   shape, read off the text's own lines, and shapes or frames over one another, which
 *   moving one of the two clear fixes; a word broken across two lines, a last line of
 *   one short word, and a frame title cut short.
 * - From the routed lines (`lineGlitches`, the routes of `diagramRoutes.ts`): a line
 *   through a shape it does not join, a label over a shape or another label, a shape
 *   over a frame's title, and two lines on one track.
 */

import type { Connector, Pt, Shape } from './canvasModel'
import { labelSize } from './ConnectorLabel'
import { rectOf, segmentHits, titleBand, type PlannedRoute, type Rect } from './diagramRoutes'

export type GlitchKind = 'text-collision' | 'overset' | 'frames-overlap' | 'overlap' | 'split-word' | 'runt' | 'truncated' | 'line-through' | 'label-crowded' | 'title-collision' | 'lines-merge'
export interface Glitch { kind: GlitchKind; id: string; text: string }
/** Grow shape *id* to height *h* so its text fits, or move it clear of shape *clear*. */
export type Fix = { id: string; h: number } | { id: string; clear: string }

/** The grid a grown shape's height lands on. */
const GRID = 8
/** Overflow below this is rounding, not text that does not fit. */
const SLACK = 2
/** Two lines nearer than this, along at least MERGE_RUN, run on one track. */
const MERGE_NEAR = 3
const MERGE_RUN = 24

const overlaps = (a: Rect, b: Rect) => a.x0 < b.x1 - 1 && a.x1 > b.x0 + 1 && a.y0 < b.y1 - 1 && a.y1 > b.y0 + 1
const up = (v: number) => Math.ceil(v / GRID) * GRID

/** The element that holds a shape's text: a page's body, else the shape's own text block. */
function textOf(el: Element): HTMLElement | null {
  const page = el.querySelector<HTMLElement>(':scope > [data-testid="canvas-page"]')
  if (page) return page
  const divs = Array.from(el.children).filter((c): c is HTMLElement => c instanceof HTMLElement && c.tagName === 'DIV')
  return divs.length ? divs[divs.length - 1] : null
}

/**
 * Text that does not fit as drawn under *root*, each with the height its box needs,
 * and frame titles cut short. Only rectangles, stickies and pages are grown: a text box
 * already sizes itself to its text.
 */
export function measureDrawn(root: ParentNode, shapes: Shape[]): { glitches: Glitch[]; fixes: Fix[] } {
  const glitches: Glitch[] = []
  const fixes: Fix[] = []
  const byId = new Map(shapes.map(s => [s.id, s]))
  for (const el of Array.from(root.querySelectorAll('[data-shape-id]'))) {
    const s = byId.get(el.getAttribute('data-shape-id') ?? '')
    if (!s || s.locked) continue
    if (s.kind === 'section') {
      const title = s.titleInside ? textOf(el) : null
      if (title && s.text && title.scrollWidth > title.clientWidth + SLACK) {
        glitches.push({ kind: 'truncated', id: s.id, text: `"${s.text.slice(0, 60)}"` })
      }
      continue
    }
    if (s.kind !== 'rect' && s.kind !== 'sticky') continue
    const text = textOf(el)
    if (!text) continue
    const over = text.scrollHeight - text.clientHeight
    if (over <= SLACK) continue
    const h = up(s.h + over)
    fixes.push({ id: s.id, h })
    glitches.push({ kind: 'overset', id: s.id, text: `needs ${h} high, is ${Math.round(s.h)}` })
  }
  const collided = collisions(root, shapes)
  const covered = coverings(shapes, collided.pairs)
  return {
    glitches: [...collided.glitches, ...glitches, ...covered.glitches, ...wordGlitches(root, shapes)],
    fixes: [...collided.fixes, ...fixes, ...covered.fixes],
  }
}

/**
 * Shapes over one another that the words check did not already name, frames included:
 * two frames neither of which holds the other, or two shapes neither of which holds the
 * other. The later in reading order moves clear, unless it is locked.
 */
function coverings(shapes: Shape[], named: Set<string>): { glitches: Glitch[]; fixes: Fix[] } {
  const glitches: Glitch[] = []
  const fixes: Fix[] = []
  const frames = shapes.filter(s => s.kind === 'section')
  // A stamp (a short text on a card's corner) sits over its card on purpose.
  const solid = shapes.filter(s => s.kind !== 'section' && !(s.kind === 'text' && s.text.trim().length <= 2))
  const pair = (a: Shape, b: Shape, kind: 'frames-overlap' | 'overlap') => {
    const key = [a.id, b.id].sort().join('\u0000')
    if (named.has(key) || inside(a, b) || inside(b, a) || !overlaps(rectOf(a), rectOf(b))) return
    named.add(key)
    const [first, later] = readsBefore(a, b) ? [a, b] : [b, a]
    const [mover, still] = later.locked ? [first, later] : [later, first]
    glitches.push({ kind, id: first.id, text: `'${later.id}' sits over it` })
    if (!mover.locked) fixes.push({ id: mover.id, clear: still.id })
  }
  frames.forEach((f, i) => frames.slice(i + 1).forEach(g => pair(f, g, 'frames-overlap')))
  solid.forEach((s, i) => solid.slice(i + 1).forEach(o => pair(s, o, 'overlap')))
  return { glitches, fixes }
}

/** Where each word of a text element is drawn: its text and the tops of its line boxes. */
function wordsOf(text: HTMLElement): { word: string; tops: number[] }[] {
  const out: { word: string; tops: number[] }[] = []
  const walker = document.createTreeWalker(text, NodeFilter.SHOW_TEXT)
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const body = n.textContent ?? ''
    for (const m of body.matchAll(/\S+/g)) {
      const range = document.createRange()
      range.setStart(n, m.index)
      range.setEnd(n, m.index + m[0].length)
      const tops = [...new Set(Array.from(range.getClientRects()).filter(r => r.width > 0).map(r => Math.round(r.top)))]
      if (tops.length) out.push({ word: m[0], tops })
    }
  }
  return out
}

/** The most letters a last line may hold and still be a runt. */
const RUNT_CHARS = 6

/**
 * Words a box breaks across two lines, and a box whose last line is one short word.
 * Pages are long text: only their split words are named.
 */
function wordGlitches(root: ParentNode, shapes: Shape[]): Glitch[] {
  const out: Glitch[] = []
  const byId = new Map(shapes.map(s => [s.id, s]))
  for (const el of Array.from(root.querySelectorAll('[data-shape-id]'))) {
    const s = byId.get(el.getAttribute('data-shape-id') ?? '')
    if (!s || (s.kind !== 'rect' && s.kind !== 'sticky')) continue
    const text = textOf(el)
    if (!text) continue
    const words = wordsOf(text)
    const split = words.find(w => w.tops.length > 1)
    if (split) out.push({ kind: 'split-word', id: s.id, text: `"${split.word.slice(0, 40)}"` })
    if (s.format === 'md' || words.length < 3) continue
    const lines = [...new Set(words.flatMap(w => w.tops))].sort((a, b) => a - b)
    const last = words.filter(w => w.tops[w.tops.length - 1] === lines[lines.length - 1])
    if (lines.length >= 2 && last.length === 1 && last[0].word.length <= RUNT_CHARS) {
      out.push({ kind: 'runt', id: s.id, text: `"${last[0].word}" alone on the last line` })
    }
  }
  return out
}

/** The lines of a shape's drawn text, in canvas units, cut to its own box. */
function drawnLines(el: Element, s: Shape): Rect[] {
  const text = textOf(el)
  const box = el.getBoundingClientRect()
  if (!text || !box.width || !s.w) return []
  const k = box.width / s.w
  const range = document.createRange()
  range.selectNodeContents(text)
  const out: Rect[] = []
  for (const r of Array.from(range.getClientRects())) {
    if (r.width <= 0 || r.height <= 0) continue
    const line = { x0: s.x + (r.left - box.left) / k, y0: s.y + (r.top - box.top) / k, x1: s.x + (r.right - box.left) / k, y1: s.y + (r.bottom - box.top) / k }
    const cut = { x0: Math.max(line.x0, s.x), y0: Math.max(line.y0, s.y), x1: Math.min(line.x1, s.x + s.w), y1: Math.min(line.y1, s.y + s.h) }
    if (cut.x1 > cut.x0 && cut.y1 > cut.y0) out.push(cut)
  }
  return out
}

const inside = (a: Shape, b: Shape) => a.x >= b.x && a.y >= b.y && a.x + a.w <= b.x + b.w && a.y + a.h <= b.y + b.h
/** Reading order: top to bottom, rows within a grid step, then left to right. */
const readsBefore = (a: Shape, b: Shape) => (Math.abs(a.y - b.y) > GRID ? a.y < b.y : a.x < b.x)

/**
 * Words drawn over another shape. Each pair is named once, and the later of the two in
 * reading order is the one to move, unless it is locked. A stamp (a short text on a
 * card's corner) and a shape wholly inside another are drawn that way on purpose.
 */
function collisions(root: ParentNode, shapes: Shape[]): { glitches: Glitch[]; fixes: Fix[]; pairs: Set<string> } {
  const glitches: Glitch[] = []
  const fixes: Fix[] = []
  const byId = new Map(shapes.map(s => [s.id, s]))
  const solid = shapes.filter(s => s.kind !== 'section')
  const seen = new Set<string>()
  for (const el of Array.from(root.querySelectorAll('[data-shape-id]'))) {
    const s = byId.get(el.getAttribute('data-shape-id') ?? '')
    if (!s || s.kind === 'section' || s.text.trim().length <= 2) continue
    const lines = drawnLines(el, s)
    if (!lines.length) continue
    for (const o of solid) {
      if (o.id === s.id || inside(s, o) || inside(o, s)) continue
      const key = [s.id, o.id].sort().join('\u0000')
      if (seen.has(key) || !lines.some(l => overlaps(l, rectOf(o)))) continue
      seen.add(key)
      const [first, later] = readsBefore(s, o) ? [s, o] : [o, s]
      const [mover, still] = later.locked ? [first, later] : [later, first]
      if (mover.locked) continue
      fixes.push({ id: mover.id, clear: still.id })
      glitches.push({ kind: 'text-collision', id: s.id, text: `its words run over '${o.id}'` })
    }
  }
  return { glitches, fixes, pairs: seen }
}

type Seg = [Pt, Pt]
const segsOf = (pts: Pt[]): Seg[] => pts.slice(1).map((q, i) => [pts[i], q])

/** What the routed lines of a diagram board run into. */
export function lineGlitches(shapes: Shape[], connectors: Connector[], planned: ReadonlyMap<string, PlannedRoute>): Glitch[] {
  const out: Glitch[] = []
  const boxes = shapes.filter(s => s.kind !== 'section')
  const bands = shapes.filter(s => s.kind === 'section').map(f => ({ f, band: titleBand(f, shapes) })).filter(b => b.band) as { f: Shape; band: Rect }[]
  const lines = connectors.filter(c => planned.has(c.id))
  // Lines through shapes they do not join; each shape once.
  const through = new Set<string>()
  for (const c of lines) {
    const route = planned.get(c.id)!
    for (const s of boxes) {
      if (s.id === c.from || s.id === c.to || through.has(s.id)) continue
      const r = rectOf(s, -1)
      if (segsOf(route.points).some(([p, q]) => segmentHits(p, q, r))) {
        through.add(s.id)
        out.push({ kind: 'line-through', id: s.id, text: `the line from '${c.from}' to '${c.to}'` })
      }
    }
  }
  // Labels over shapes or over one another.
  const plates: { id: string; r: Rect }[] = []
  for (const c of lines) {
    const at = planned.get(c.id)!.label?.at
    if (!c.label || !at) continue
    const { w, h } = labelSize(c.label)
    plates.push({ id: c.id, r: { x0: at.x - w / 2, y0: at.y - h / 2, x1: at.x + w / 2, y1: at.y + h / 2 } })
  }
  for (const [i, p] of plates.entries()) {
    const hit = boxes.find(s => overlaps(p.r, rectOf(s))) ?? null
    const other = hit ? null : plates.find((q, j) => j !== i && overlaps(p.r, q.r))
    if (hit) out.push({ kind: 'label-crowded', id: p.id, text: `its label covers '${hit.id}'` })
    else if (other) out.push({ kind: 'label-crowded', id: p.id, text: `its label covers the label of '${other.id}'` })
  }
  // Shapes over a frame's title.
  for (const { f, band } of bands) {
    const hit = boxes.find(s => overlaps(band, rectOf(s)))
    if (hit) out.push({ kind: 'title-collision', id: f.id, text: `'${hit.id}' covers it` })
  }
  // Two lines on one track, unless they meet at a shape, where lines join by design.
  for (let i = 0; i < lines.length; i++) {
    for (let j = i + 1; j < lines.length; j++) {
      const a = lines[i]
      const b = lines[j]
      if ([a.from, a.to].some(e => e === b.from || e === b.to)) continue
      if (shareTrack(planned.get(a.id)!.points, planned.get(b.id)!.points)) {
        out.push({ kind: 'lines-merge', id: a.id, text: `it runs on one track with '${b.id}'` })
      }
    }
  }
  return out
}

/** Whether two routes run along one line, within MERGE_NEAR, for at least MERGE_RUN. */
function shareTrack(a: Pt[], b: Pt[]): boolean {
  for (const [p, q] of segsOf(a)) {
    const flat = Math.abs(p.y - q.y) < 0.01
    for (const [r, s] of segsOf(b)) {
      if (flat !== Math.abs(r.y - s.y) < 0.01) continue
      const across = flat ? Math.abs(p.y - r.y) : Math.abs(p.x - r.x)
      if (across > MERGE_NEAR) continue
      const [lo1, hi1] = flat ? [Math.min(p.x, q.x), Math.max(p.x, q.x)] : [Math.min(p.y, q.y), Math.max(p.y, q.y)]
      const [lo2, hi2] = flat ? [Math.min(r.x, s.x), Math.max(r.x, s.x)] : [Math.min(r.y, s.y), Math.max(r.y, s.y)]
      if (Math.min(hi1, hi2) - Math.max(lo1, lo2) >= MERGE_RUN) return true
    }
  }
  return false
}
