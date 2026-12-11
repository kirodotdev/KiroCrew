/**
 * The row's motions as numbers only: the paths every moving value follows, the row's one
 * layout function, and the cross-fade of a card's two faces. `rowMotion` reads the page once
 * when a motion starts and writes what these return on every frame, so every card of a frame
 * is placed from the same numbers, and the rules below are tested here without a page.
 *
 * The rules are the owner's approved mock's (`index-wip-r4.html`, REGRESSIONS.md R1 and R2):
 * - One layout per frame (`rowPack`, `phonePack`): one card (the anchor) follows its own path
 *   and every other card stands one row gap from its neighbour, so no two cards ever overlap
 *   and every gap is the row's gap in every frame.
 * - A card larger than a small card is never cut by the row: where it would cross the row's
 *   end it is narrowed there, never below a small card's width.
 * - A motion that takes over one in flight starts from where each value is and how fast it
 *   moves, and never turns round or passes its end (`path`'s `mono` rule).
 * - The content cross-fades smoothly, no frame stepping more than a quarter; the old layer goes
 *   faster; both are done by 70% of the motion; a shrinking card never shows its bare plate.
 * - A box's width and height go on one progress (`boxHeight`), and its content is scaled to
 *   cover the box (`coverScale`): never squashed, never beside a bare strip, cut only by the
 *   box's own frame.
 */
import { cubicBezier } from 'framer-motion'
import { SMALL_H } from './constants'

const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v))
const lerp = (a: number, b: number, p: number) => a + (b - a) * p
/** Eased at both ends, so a fade's first and last frames step by little. */
export const sm = (x: number) => { const c = clamp(x, 0, 1); return c * c * (3 - 2 * c) }
const win = (p: number, a: number, b: number) => (p <= a ? 0 : p >= b ? 1 : (p - a) / (b - a))
/** The switch's curve (the mock's `EASE_SW`), for a path that starts still. */
const easeSwitch = cubicBezier(0.25, 0.1, 0.25, 1)
/** The speed a taken-over path carries, as a share of its length: slope 1 at its start, 0 and flat at its end. */
const HV = (x: number) => { const c = clamp(x, 0, 1); return c * (1 - c) * (1 - c) }

// ── Paths ──

/** One value moving from where it is to *to* over *ms*, starting at the speed it had. */
export interface Path {
  t0: number
  ms: number
  from: number
  to: number
  /** Its speed at the start, in units per ms, after `mono`. */
  v: number
  /** The curve of a path that starts at rest (the switch's unless given). */
  ease?: (u: number) => number
}

/**
 * The speed a new path keeps of *v*: x(u) = from + D·HAND(u) + v·ms·HV(u) is monotone and stays
 * inside [from, to] exactly when 0 <= v·ms <= 3·D, so a speed away from the end is dropped and one
 * toward it is capped at 3·D (the mock's `mono` and `phMono`).
 */
export function mono(v: number, D: number, ms: number): number {
  const m = v * ms
  if (!(m * D > 0)) return 0
  return Math.abs(m) > 3 * Math.abs(D) ? (3 * D) / ms : v
}

/** A path from *from* to *to*, taking over speed *v* (0 for a value at rest). */
export function path(t0: number, ms: number, from: number, to: number, v = 0, ease?: (u: number) => number): Path {
  return { t0, ms, from, to, v: ms > 0 ? mono(v, to - from, ms) : 0, ease }
}

/** The value at time *t*. A path that carries speed starts on the smooth step (it turns from that speed), one at rest on the switch's curve. */
export function at(p: Path, t: number): number {
  if (p.ms <= 0) return p.to
  const u = clamp((t - p.t0) / p.ms, 0, 1)
  const q = p.v !== 0 ? sm(u) : (p.ease ?? easeSwitch)(u)
  return p.from + (p.to - p.from) * q + p.v * p.ms * HV(u)
}

/** Its speed at time *t*, in units per ms (taken over a millisecond). */
export function speed(p: Path, t: number): number {
  if (p.ms <= 0 || t >= p.t0 + p.ms) return 0
  return at(p, t + 0.5) - at(p, t - 0.5)
}

/** How far along *p* is at *t*, 0 to 1. */
export const progress = (p: Path, t: number) => (p.ms > 0 ? clamp((t - p.t0) / p.ms, 0, 1) : 1)

// ── The row's layout ──

/** A card of the row in one frame, in row order. */
export interface RowItem {
  /** Its width this frame. */
  w: number
  /** The anchor's left edge (read only for the anchor). */
  l?: number
  /** A small card's width: no narrowing goes below it. */
  wT?: number
  /** Narrowed where it would cross the row's ends (a closing card larger than a small card). */
  trim?: boolean
  /** The open card beside the anchor: narrowed at the row's end it may reach, `lim` on the right and `limL` on the left. */
  nb?: boolean
  lim?: number
  limL?: number
}

/**
 * Every card's left edge and width from the anchor *a*: to its right x[i] = x[i-1] + w[i-1] + gap,
 * to its left x[i] = x[i+1] - gap - w[i]. *A* is the row's shown part. A card it narrows keeps its
 * new width for the cards after it, so the gap stays the row's gap (the mock's `rowPack`).
 */
export function rowPack(it: readonly RowItem[], a: number, gap: number, A: { l: number; r: number }): { x: number[]; w: number[] } {
  const n = it.length, x = new Array<number>(n), w = it.map(q => q.w)
  x[a] = it[a].l ?? 0
  for (let i = a + 1; i < n; i++) {
    x[i] = x[i - 1] + w[i - 1] + gap
    const q = it[i], wT = q.wT ?? 0
    if (q.trim && w[i] > wT && x[i] + w[i] > A.r) w[i] = Math.max(wT, A.r - x[i])
    else if (q.nb && q.lim != null && w[i] > wT && x[i] + w[i] > q.lim) w[i] = Math.max(wT, q.lim - x[i])
  }
  for (let i = a - 1; i >= 0; i--) {
    const q = it[i], wT = q.wT ?? 0, xr = x[i + 1] - gap
    if (q.trim && w[i] > wT && xr - w[i] < A.l) w[i] = Math.max(wT, xr - A.l)
    else if (q.nb && q.limL != null && w[i] > wT && xr - w[i] < q.limL) w[i] = Math.max(wT, xr - q.limL)
    x[i] = xr - w[i]
  }
  return { x, w }
}

/**
 * The phone's row while a card is open: every card is the open card's width *w* drawn at a scale
 * *s* about its bottom centre; the anchor's centre is its own and every other centre is one gap
 * from its neighbour's drawn edge (the mock's `phPack`). Returns each centre.
 */
export function phonePack(it: readonly { w: number; s: number; c?: number }[], a: number, gap: number): number[] {
  const n = it.length, c = new Array<number>(n), dw = it.map(q => q.w * q.s)
  c[a] = it[a].c ?? 0
  for (let i = a + 1; i < n; i++) c[i] = c[i - 1] + (dw[i - 1] + dw[i]) / 2 + gap
  for (let i = a - 1; i >= 0; i--) c[i] = c[i + 1] - (dw[i + 1] + dw[i]) / 2 - gap
  return c
}

/**
 * The scroll at which a slot *l* to *l + w* (in the row's content) shows whole in a row
 * *view* wide, from *scroll*: it moves only as far as it must (the mock's `layoutDock` reveal).
 */
export function revealScroll(scroll: number, l: number, w: number, view: number, max: number): number {
  let s = scroll
  const left = l - s, right = left + w
  if (left < 0) s += left
  else if (right > view + 0.5) s += Math.min(right - view, left)
  return clamp(s, 0, Math.max(0, max))
}

// ── A card's look ──

/** The old layer's fade: the shortest that steps no 16 ms frame by more than a quarter. */
export const OLD_OUT_MS = 128
/** Where the new layer has fully come, as a part of the motion's time. */
export const NEW_IN_OPEN = 0.6
export const NEW_IN_CLOSE = 0.7
/** The most of its bare plate a shrinking card may show: (1 - content) x (1 - face). */
export const BARE_MAX = 0.08
/** The most an opacity moves in one 60 Hz frame (rule M). */
export const FADE_STEP = 0.25

/** A card's two faces at *t* (0 to 1 of its own motion) on their own clocks, from the levels *content0*, *face0* it had. */
export function crossFade(opening: boolean, ms: number, content0: number, face0: number, t: number): { content: number; face: number } {
  const out = sm(win(t, 0, Math.min(1, OLD_OUT_MS / Math.max(ms, 1))))
  if (opening) return { content: lerp(content0, 1, sm(win(t, 0, NEW_IN_OPEN))), face: lerp(face0, 0, out) }
  return { content: lerp(content0, 0, out), face: lerp(face0, 1, sm(win(t, 0, NEW_IN_CLOSE))) }
}

/**
 * The look drawn this frame, from the one drawn *dt* ms before (*prev*, null on a motion's first
 * frame): no opacity moves more than `FADE_STEP` a 60 Hz frame, and a closing card's small face
 * rises as its content leaves, so the card never shows more than `BARE_MAX` of its bare plate;
 * the content waits for the face where the face cannot rise faster.
 */
export function look(opening: boolean, ms: number, content0: number, face0: number, t: number, prev: { content: number; face: number } | null, dt: number): { content: number; face: number } {
  const raw = crossFade(opening, ms, content0, face0, t)
  if (opening) return { content: stepped(prev?.content ?? null, raw.content, dt), face: stepped(prev?.face ?? null, raw.face, dt) }
  const cover = 1 - BARE_MAX / Math.max(1 - raw.content, BARE_MAX)
  const face = stepped(prev?.face ?? null, Math.max(raw.face, cover), dt)
  const need = 1 - BARE_MAX / Math.max(1 - face, BARE_MAX)
  return { content: stepped(prev?.content ?? null, Math.max(raw.content, Math.min(prev?.content ?? content0, need)), dt), face }
}

/** An opacity moved toward *want* by at most `FADE_STEP` per frame of *dt* ms since *was*. */
export function stepped(was: number | null, want: number, dt: number): number {
  if (was == null) return want
  const mx = FADE_STEP * Math.max(1, Math.round(dt / (1000 / 60)))
  return clamp(want, was - mx, was + mx)
}

/** The box's height at size *v* (0 small, 1 open): on the width's own progress, from a small card's to *H*. */
export function boxHeight(v: number, H: number): number {
  return lerp(SMALL_H, H, v)
}

/** The content's scale in a *w* x *h* box when it is *W* x *H* open: it covers the box, so it is never squashed and no bare strip shows. */
export function coverScale(w: number, h: number, W: number, H: number): number {
  return Math.max(w / W, h / Math.max(H, 1))
}

/** How far open a width is, 0 small and 1 open. */
export const opennessOf = (w: number, w0: number, W: number) => (W - w0 > 0.5 ? clamp((w - w0) / (W - w0), 0, 1) : 1)
