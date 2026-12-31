/**
 * Going from an open card to the one beside it: a finger on a phone, the Left and Right keys.
 *
 * A finger that moves sideways on the open card takes the row (`RowMotion.grab`) and the row follows
 * it. Let go past the line, or with a flick, the card it was pulled towards opens; else the row goes
 * back. At the first and the last card the row gives, and comes back. The finger is never taken from:
 * - an up or down scroll of the card (its direction is read first, and `touch-action: pan-y` leaves
 *   that one to the browser);
 * - anything in the card that scrolls sideways itself;
 * - the browser's own back swipe, which starts at the screen's edge.
 * A swipe is never a press: the click a browser may still send after it is stopped, so no answer goes.
 */
import type { RowHost, RowMotion } from './rowMotion'

/** The way a finger goes is read once it has moved this far; it is sideways when that is this much more than its up or down. */
export const LOCK_PX = 8
export const SIDEWAYS = 1.2
/** The browser's back swipe starts within this much of the screen's side. */
const EDGE_PX = 24
/** Let go past this share of the way to the next card, it opens. */
export const PASS_SHARE = 0.3
/** Or moving at least this fast, in px per ms, however short a way it has gone sideways. */
export const FLICK = 0.35
const FLICK_PX = LOCK_PX
/** A finger that has not moved for this long before it lets go stands still. */
export const STILL_MS = 60
/** Past the first or the last card the row follows this much of the finger, less the further it goes. */
const END_GIVE = 0.45
/** A held key's switches start at least this far apart (`KeySteps`). */
export const STEP_MS = 240

/** How far the row goes for a finger *dx* away where no card stands that way, on a screen *vw* wide. */
export function endGive(dx: number, vw: number): number {
  const d = Math.abs(dx) * END_GIVE
  return Math.sign(dx) * (d / (1 + (2 * d) / vw))
}

/** Where a row let go *off* from its place, moving at *v*, goes: 1 to the next card, -1 to the one before, 0 back. */
export function swipeEnds(off: number, v: number, pitch: number): -1 | 0 | 1 {
  const flick = Math.abs(v) >= FLICK && Math.abs(off) >= FLICK_PX
  // A flick back towards the card takes the row back, however far it had gone.
  if (flick) return v * off > 0 ? (off < 0 ? 1 : -1) : 0
  return Math.abs(off) >= pitch * PASS_SHARE ? (off < 0 ? 1 : -1) : 0
}

/** The speed a finger lets go with: *v*, its last move's at *t*, or none once it has stood still or the page took it. */
export const speedAt = (end: PointerEvent, t: number, v: number) => (end.type === 'pointerup' && end.timeStamp - t <= STILL_MS ? v : 0)

/** Whether something between *el* and *stop* scrolls sideways itself. */
export function scrollsSideways(el: Element | null, stop: Element): boolean {
  for (let e = el; e && e !== stop; e = e.parentElement) {
    if (e.scrollWidth > e.clientWidth + 1 && /auto|scroll/.test(getComputedStyle(e).overflowX)) return true
  }
  return false
}

export interface SwipeRow {
  driver: RowMotion
  host: () => RowHost | null
  /** Whether a card stands that way of the open one. */
  has: (way: -1 | 1) => boolean
  /** Open the card that way. */
  go: (way: -1 | 1) => void
  /** The row goes back under the open card. */
  back: (m: ReturnType<RowMotion['letGo']>) => void
}

/** One swipe that may start with the press *e* on the open card, or on one beside it: in quick swipes the finger lands on a card still leaving. */
export function swipeCard(e: PointerEvent, row: SwipeRow): void {
  const card = (e.target as Element).closest('[data-testid=decision-card]')
  if (!card || !e.isPrimary || e.pointerType === 'mouse') return
  const vw = window.innerWidth, x0 = e.clientX, y0 = e.clientY, id = e.pointerId
  if (x0 < EDGE_PX || x0 > vw - EDGE_PX || scrollsSideways(e.target as Element, card)) return
  let state: 'read' | 'row' | 'off' = 'read'
  // The row is drawn from where the finger took it (*from*), so it never jumps; the swipe is read from
  // where the finger set out (*start*), so one a browser reports in a single move counts whole.
  let from = x0, start = x0, v = 0, last = { x: x0, t: e.timeStamp }
  const noClick = (c: Event) => { c.preventDefault(); c.stopPropagation() }
  const move = (m: PointerEvent) => {
    if (m.pointerId !== id || state === 'off') return
    const dx = m.clientX - x0, dy = m.clientY - y0
    if (state === 'read') {
      if (Math.hypot(dx, dy) < LOCK_PX) return
      if (Math.abs(dx) < SIDEWAYS * Math.abs(dy)) { state = 'off'; return }
      const h = row.host()
      // Still opening: the finger takes the row once the card stands in it.
      if (!h || !row.driver.grab(h)) { start = m.clientX; return }
      state = 'row'
      from = m.clientX
      card.setPointerCapture?.(id)
      window.addEventListener('click', noClick, true)
    }
    const dt = m.timeStamp - last.t
    if (dt > 0) { v = 0.4 * v + 0.6 * ((m.clientX - last.x) / dt); last = { x: m.clientX, t: m.timeStamp } }
    const h = row.host()
    if (!h) return
    const d = m.clientX - from
    // One card a swipe (`pull`), so the row never shows past the card beside.
    row.driver.pull(h, row.has(d < 0 ? 1 : -1) ? d : endGive(d, vw))
  }
  const end = (m: PointerEvent) => {
    if (m.pointerId !== id) return
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', end)
    window.removeEventListener('pointercancel', end)
    if (state !== 'row') return
    // The click of this same press comes before the next task.
    setTimeout(() => window.removeEventListener('click', noClick, true), 50)
    const h = row.host(), d = m.clientX - start
    const way = h && m.type === 'pointerup' ? swipeEnds(d, speedAt(m, last.t, v), row.driver.stepTo(h, d < 0 ? 1 : -1)) : 0
    if (way && row.has(way)) { row.go(way); return }
    if (h) row.back(row.driver.letGo(h))
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', end)
  window.addEventListener('pointercancel', end)
}

/** What takes the Left and Right keys itself: a text field, the answers (a radio group), a slider, a menu. */
const ownsArrows = (el: Element | null) => !!el?.closest?.('input, textarea, select, [contenteditable=true], [role=radiogroup], [role=slider], [role=menu], [role=tablist]')

/** The way a key goes from the open card, or 0. */
export function keyWay(e: Pick<KeyboardEvent, 'key' | 'altKey' | 'ctrlKey' | 'metaKey' | 'shiftKey' | 'defaultPrevented' | 'target'>): -1 | 0 | 1 {
  if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return 0
  const way = e.key === 'ArrowRight' ? 1 : e.key === 'ArrowLeft' ? -1 : 0
  return way && !ownsArrows(e.target as Element | null) ? way : 0
}

/** Steps asked for by a key: each press goes at once, on from where the row is; a *held* key's next step waits for `STEP_MS`. */
export class KeySteps {
  private at = -Infinity
  private timer: ReturnType<typeof setTimeout> | null = null

  ask(way: -1 | 1, go: (way: -1 | 1) => void, held = false): void {
    if (this.timer) clearTimeout(this.timer)
    const wait = held ? this.at + STEP_MS - performance.now() : 0
    const run = () => { this.timer = null; this.at = performance.now(); go(way) }
    if (wait <= 0) run()
    else this.timer = setTimeout(run, wait)
  }

  stop(): void { if (this.timer) clearTimeout(this.timer); this.timer = null }
}

/** Drops the way back to its snap a row let go is on, while it is. */
const gliding = new WeakMap<HTMLElement, () => void>()

/**
 * A finger on the count moves a phone's resting row as one on the cards does: the count is part of
 * the row to the hand. On release the row goes on to a card's start.
 */
export function pullRow(e: PointerEvent, strip: HTMLElement, reduced: boolean): void {
  if (!e.isPrimary || e.pointerType === 'mouse' || strip.scrollWidth <= strip.clientWidth) return
  const id = e.pointerId, x0 = e.clientX, y0 = e.clientY, s0 = strip.scrollLeft
  let on = false, last = { x: x0, t: e.timeStamp }, v = 0
  // A second pull before the last one's snap is back finds none on the element: it keeps the first one's.
  const snapWas = strip.dataset.snap ?? strip.style.scrollSnapType
  const move = (m: PointerEvent) => {
    if (m.pointerId !== id) return
    const dx = m.clientX - x0
    if (!on) {
      if (Math.hypot(dx, m.clientY - y0) < LOCK_PX) return
      if (Math.abs(dx) < SIDEWAYS * Math.abs(m.clientY - y0)) { stop(); return }
      on = true
      // The last pull's end never gives the snap back under this one.
      gliding.get(strip)?.()
      strip.dataset.snap = snapWas
      strip.style.scrollSnapType = 'none'
    }
    const dt = m.timeStamp - last.t
    if (dt > 0) { v = 0.4 * v + 0.6 * ((m.clientX - last.x) / dt); last = { x: m.clientX, t: m.timeStamp } }
    strip.scrollLeft = s0 - dx
  }
  const stop = () => {
    window.removeEventListener('pointermove', move)
    window.removeEventListener('pointerup', end)
    window.removeEventListener('pointercancel', end)
  }
  const end = (m: PointerEvent) => {
    if (m.pointerId !== id) return
    stop()
    if (!on) return
    const slots = [...strip.querySelectorAll<HTMLElement>('[data-testid=decision-card-slot]')]
    const step = slots.length > 1 ? slots[1].offsetLeft - slots[0].offsetLeft : strip.clientWidth
    const max = strip.scrollWidth - strip.clientWidth, want = strip.scrollLeft - speedAt(m, last.t, v) * 160
    const to = Math.max(0, Math.min(max, Math.round(want / step) * step))
    // A card opened meanwhile holds the row still: the tray gives the snap back when it closes.
    const snap = () => {
      gliding.get(strip)?.()
      if (strip.dataset.snap === undefined) return
      delete strip.dataset.snap
      if (strip.style.overflowX !== 'hidden') strip.style.scrollSnapType = snapWas
    }
    if (reduced || Math.abs(to - strip.scrollLeft) < 1) { strip.scrollLeft = to; snap(); return }
    strip.addEventListener('scrollend', snap)
    // A browser without `scrollend` takes its snap back a moment after the scroll.
    const late = setTimeout(snap, 700)
    gliding.set(strip, () => { gliding.delete(strip); clearTimeout(late); strip.removeEventListener('scrollend', snap) })
    strip.scrollTo({ left: to, behavior: 'smooth' })
  }
  window.addEventListener('pointermove', move)
  window.addEventListener('pointerup', end)
  window.addEventListener('pointercancel', end)
}
