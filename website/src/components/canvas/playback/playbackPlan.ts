/**
 * What a canvas change looks like as a sequence of steps, and how long each
 * takes, so a change made elsewhere (the surface conductor, a thread) can play
 * on the board one step at a time instead of appearing all at once.
 *
 * The saved canvas is never touched here: the steps only drive a display copy
 * of the board, and the last step always leaves it equal to the saved canvas.
 *
 * Stage 1 works the steps out from the two canvases (`planSteps`). Order:
 * removals first, then new sections, then new shapes section by section (top to
 * bottom inside each), then moves, text and colour changes, then new lines.
 */
import type { Canvas, Connector, Pt, Shape } from '../canvasModel'

export type Step =
  | { op: 'delete'; id: string }
  | { op: 'unlink'; id: string }
  | { op: 'add'; shape: Shape }
  | { op: 'move'; id: string; x: number; y: number; w: number; h: number }
  | { op: 'text'; id: string; from: string; to: string }
  | { op: 'style'; id: string; patch: Partial<Shape> }
  | { op: 'connect'; connector: Connector }

export interface Box { x: number; y: number; w: number; h: number }

/** The editor's camera: canvas px = canvas units × zoom + (x, y). */
export interface View { x: number; y: number; zoom: number }

/** More steps than this jump straight to the result: a show that long says nothing. */
export const MAX_STEPS = 120

const GEOMETRY = new Set(['id', 'x', 'y', 'w', 'h', 'text'])

/** Fields other than place, size and text that differ, as a patch to the new values. */
function stylePatch(a: Shape, b: Shape): Partial<Shape> | null {
  const patch: Record<string, unknown> = {}
  const keys = new Set([...Object.keys(a), ...Object.keys(b)])
  for (const k of keys) {
    if (GEOMETRY.has(k)) continue
    const va = (a as unknown as Record<string, unknown>)[k]
    const vb = (b as unknown as Record<string, unknown>)[k]
    if (va !== vb) patch[k] = vb
  }
  return Object.keys(patch).length ? (patch as Partial<Shape>) : null
}

const centre = (s: Box): Pt => ({ x: s.x + s.w / 2, y: s.y + s.h / 2 })
const inside = (p: Pt, b: Box) => p.x >= b.x && p.x <= b.x + b.w && p.y >= b.y && p.y <= b.y + b.h

/** Reading order: left to right by column, top to bottom inside it. */
const reading = (a: Box, b: Box) => (Math.abs(a.x - b.x) > 40 ? a.x - b.x : a.y - b.y)

const sameConnector = (a: Connector, b: Connector) => JSON.stringify(a) === JSON.stringify(b)

export function planSteps(before: Canvas, after: Canvas): Step[] {
  const was = new Map(before.shapes.map(s => [s.id, s]))
  const now = new Map(after.shapes.map(s => [s.id, s]))
  const steps: Step[] = []

  const nowLinks = new Map(after.connectors.map(c => [c.id, c]))
  for (const c of before.connectors) {
    const next = nowLinks.get(c.id)
    if (!next || !sameConnector(c, next)) steps.push({ op: 'unlink', id: c.id })
  }
  for (const s of before.shapes) if (!now.has(s.id)) steps.push({ op: 'delete', id: s.id })

  // New shapes: sections first, then each section's new contents, then the rest.
  const added = after.shapes.filter(s => !was.has(s.id))
  const sections = after.shapes.filter(s => s.kind === 'section').sort(reading)
  const newSections = added.filter(s => s.kind === 'section').sort(reading)
  const others = added.filter(s => s.kind !== 'section')
  const home = (s: Shape) => sections.findIndex(sec => inside(centre(s), sec))
  others.sort((a, b) => {
    const ha = home(a), hb = home(b)
    if (ha !== hb) return (ha < 0 ? Infinity : ha) - (hb < 0 ? Infinity : hb)
    return reading(a, b)
  })
  for (const s of [...newSections, ...others]) steps.push({ op: 'add', shape: s })

  for (const b of after.shapes) {
    const a = was.get(b.id)
    if (!a) continue
    if (a.x !== b.x || a.y !== b.y || a.w !== b.w || a.h !== b.h) steps.push({ op: 'move', id: b.id, x: b.x, y: b.y, w: b.w, h: b.h })
    if (a.text !== b.text) steps.push({ op: 'text', id: b.id, from: a.text, to: b.text })
    const patch = stylePatch(a, b)
    if (patch) steps.push({ op: 'style', id: b.id, patch })
  }

  const wasLinks = new Map(before.connectors.map(c => [c.id, c]))
  for (const c of after.connectors) {
    const old = wasLinks.get(c.id)
    if (!old || !sameConnector(old, c)) steps.push({ op: 'connect', connector: c })
  }
  return steps
}

/**
 * The display copy after one step. `text` is the text shown so far, so a step
 * that types can call this once per frame.
 */
export function applyStep(c: Canvas, step: Step, text?: string): Canvas {
  switch (step.op) {
    case 'delete':
      return {
        ...c,
        shapes: c.shapes.filter(s => s.id !== step.id),
        connectors: c.connectors.filter(k => k.from !== step.id && k.to !== step.id),
      }
    case 'unlink':
      return { ...c, connectors: c.connectors.filter(k => k.id !== step.id) }
    case 'add':
      return { ...c, shapes: [...c.shapes.filter(s => s.id !== step.shape.id), { ...step.shape, text: text ?? step.shape.text }] }
    case 'move':
      return { ...c, shapes: c.shapes.map(s => (s.id === step.id ? { ...s, x: step.x, y: step.y, w: step.w, h: step.h } : s)) }
    case 'text':
      return { ...c, shapes: c.shapes.map(s => (s.id === step.id ? { ...s, text: text ?? step.to } : s)) }
    case 'style':
      return { ...c, shapes: c.shapes.map(s => (s.id === step.id ? { ...s, ...step.patch } : s)) }
    case 'connect':
      return { ...c, connectors: [...c.connectors.filter(k => k.id !== step.connector.id), step.connector] }
  }
}

/** What a typing step shows at *t* (0..1): keeps a shared start, then types the rest. */
export function typedAt(from: string, to: string, t: number): string {
  let keep = 0
  while (keep < from.length && keep < to.length && from[keep] === to[keep]) keep++
  const erase = from.length - keep
  const write = to.length - keep
  const total = erase + write
  if (total === 0) return to
  const n = Math.round(t * total)
  return n <= erase ? from.slice(0, from.length - n) : to.slice(0, keep + n - erase)
}

/** Typing speed: about 40 characters a second, never more than 1.5 s for one text. */
export const typeMs = (chars: number) => Math.min(chars * 26, 1500)

export const FLY_MS = 420
export const GAP_MS = 90

/** The natural length of a step, before pacing. */
export function estimate(step: Step): number {
  switch (step.op) {
    case 'add': return FLY_MS + 420 + 220 + (step.shape.text ? 260 + typeMs(step.shape.text.length) : 0)
    case 'text': return FLY_MS + typeMs(Math.abs(step.to.length - step.from.length) + 4)
    case 'move': return FLY_MS + 900
    case 'style': return FLY_MS + 350
    case 'connect': return FLY_MS + 700
    case 'delete': return FLY_MS + 320
    case 'unlink': return 120
  }
}

/** The whole change plays in at most this long; a short one keeps its natural length. */
export const BUDGET_MS = 15000
/**
 * Pacing aims a little under the ceiling: an added camera move and the camera's
 * minimum speed are only known once they happen.
 */
export const TARGET_MS = 13800

/** How fast the steps still to come must run to finish inside the budget (1 is natural speed). */
export function paceFor(spentMs: number, remainingMs: number): number {
  if (remainingMs <= 0) return 1
  return Math.max(0.05, Math.min(1, (TARGET_MS - spentMs) / remainingMs))
}

// ---- the camera ---------------------------------------------------------------

/** The part of the board the floating controls leave free, in canvas px. */
export interface SafeArea { l: number; t: number; r: number; b: number }

export const MIN_ZOOM = 0.2
export const MAX_ZOOM = 1.4

export const easeInOut = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2)

/** The zoom that fits *box* inside the safe area, with a margin. */
export function fitZoom(box: Box, area: SafeArea, pad = 24): number {
  const z = Math.min((area.r - area.l - 2 * pad) / Math.max(box.w, 1), (area.b - area.t - 2 * pad) / Math.max(box.h, 1))
  return Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, z))
}

/** The view that puts canvas point *p* in the middle of the safe area at *zoom*. */
export function viewCentredOn(p: Pt, zoom: number, area: SafeArea): View {
  return { zoom, x: (area.l + area.r) / 2 - p.x * zoom, y: (area.t + area.b) / 2 - p.y * zoom }
}

export function onScreen(box: Box, v: View, area: SafeArea): boolean {
  const x1 = box.x * v.zoom + v.x, y1 = box.y * v.zoom + v.y
  const x2 = (box.x + box.w) * v.zoom + v.x, y2 = (box.y + box.h) * v.zoom + v.y
  return x1 >= area.l - 1 && y1 >= area.t - 1 && x2 <= area.r + 1 && y2 <= area.b + 1
}

/**
 * The view that brings *box* into the safe area: a pan, zooming out only when it
 * would not fit at the zoom the person chose. Null when it is already in view.
 */
export function viewToShow(box: Box, v: View, area: SafeArea): View | null {
  if (onScreen(box, v, area)) return null
  return viewCentredOn(centre(box), Math.min(v.zoom, fitZoom(box, area)), area)
}

/**
 * A camera move from *a* to *b*: slow, fast, slow, on a log zoom scale so every
 * doubling takes as long. A far jump dips out a little mid-way, so the person sees
 * where the view is going. Returns the move's natural length and its view at *e*.
 */
export function cameraMove(a: View, b: View, area: SafeArea): { ms: number; at: (e: number) => View } {
  const cx = (area.l + area.r) / 2, cy = (area.t + area.b) / 2
  const ca = { x: (cx - a.x) / a.zoom, y: (cy - a.y) / a.zoom }
  const cb = { x: (cx - b.x) / b.zoom, y: (cy - b.y) / b.zoom }
  const la = Math.log(a.zoom), lb = Math.log(b.zoom)
  const width = Math.max(area.r - area.l, 1)
  const d = Math.hypot(cb.x - ca.x, cb.y - ca.y) * Math.min(a.zoom, b.zoom) / width
  const dip = d > 0.5 ? Math.min(0.6, (d - 0.5) * 0.45) : 0
  const ms = 650 + 550 * Math.min(1, d / 1.4) + 260 * Math.abs(lb - la)
  return {
    ms,
    at: e => {
      const zoom = Math.exp(la + (lb - la) * e - dip * Math.sin(Math.PI * e))
      const p = { x: ca.x + (cb.x - ca.x) * e, y: ca.y + (cb.y - ca.y) * e }
      return { zoom, x: cx - p.x * zoom, y: cy - p.y * zoom }
    },
  }
}

/**
 * The opening view: everything the change touches, fitted into the safe area but
 * never closer than 100%, so the person sees the whole change before it starts.
 * Null when it is already in view.
 */
export function openingView(steps: Step[], before: Canvas, after: Canvas, v: View, area: SafeArea): View | null {
  let box: Box | null = null
  for (const step of steps) {
    const b = stepBox(step, step.op === 'delete' ? before : after)
    if (b) box = box ? union(box, b) : b
  }
  if (!box || onScreen(box, v, area)) return null
  return viewCentredOn(centre(box), Math.min(1, fitZoom(box, area)), area)
}

/** Where a step happens on the board, for the camera and the cursor. */
export function stepBox(step: Step, c: Canvas): Box | null {
  const find = (id: string) => c.shapes.find(s => s.id === id)
  switch (step.op) {
    case 'add': return step.shape
    case 'move': {
      const s = find(step.id)
      return s ? union(s, step) : step
    }
    case 'connect': {
      // A free line has no shape at one end or either, and no box to point the camera at.
      const { from, to } = step.connector
      const a = from ? find(from) : undefined, b = to ? find(to) : undefined
      return a && b ? union(a, b) : null
    }
    case 'unlink': return null
    default: return find(step.id) ?? null
  }
}

export function union(a: Box, b: Box): Box {
  const x = Math.min(a.x, b.x), y = Math.min(a.y, b.y)
  return { x, y, w: Math.max(a.x + a.w, b.x + b.w) - x, h: Math.max(a.y + a.h, b.y + b.h) - y }
}
