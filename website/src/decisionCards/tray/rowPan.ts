/**
 * The row of a computer or a wide tablet moved sideways by hand while a card stands open: by a trackpad,
 * a wheel with Shift, or a finger on it. The open card goes with its place and stops at the row's end
 * (`stickLeft`), over the small cards that go on under it. It stays open, with its answer and its words.
 *
 * The row does not scroll by itself then (`overflow-x: hidden`): what the browser scrolls it draws before the
 * page is told, and the open card, which stands over the row, would follow a frame late.
 */
import { animate } from 'framer-motion'
import { ROW_BLEED_PX } from './constants'
import { LOCK_PX, SIDEWAYS, scrollsSideways, speedAt } from './cardSwipe'

/** A wheel that counts in lines turns this many px a line. */
const LINE_PX = 16
/** How far a finger's speed carries the row once it lets go, in ms of that speed, and how long that takes. */
const GLIDE_WAY_MS = 160
const GLIDE_S = 0.45

/** Where a card *w* wide whose place is at *slot* stands in the row's box: there, or at the end it would pass. *past*: how far it reaches past the right end at rest. */
export function stickLeft(row: { left: number; right: number }, slot: number, w: number, past = 0): number {
  const lo = row.left + ROW_BLEED_PX
  return Math.min(Math.max(slot, lo), Math.max(lo, row.right - ROW_BLEED_PX - w + past))
}

/** Move the row *dx* px under the open card on *slot*, which closes to there. */
export function scrollRow(strip: HTMLElement, slot: HTMLElement, dx: number): void {
  strip.scrollLeft += dx
  slot.dataset.scroll = String(strip.scrollLeft)
}

/** How far a turn of the wheel goes sideways: a trackpad's own, or an upright wheel's with Shift. 0 for one that goes up or down. */
export function sideways(e: Pick<WheelEvent, 'deltaX' | 'deltaY' | 'deltaMode' | 'shiftKey'>): number {
  const px = e.deltaMode === 1 ? LINE_PX : 1
  if (Math.abs(e.deltaX) > Math.abs(e.deltaY)) return e.deltaX * px
  return e.shiftKey ? e.deltaY * px : 0
}

/** The row on its way after a finger let it go. */
let glide: { stop: () => void } | null = null
const stopGlide = () => { glide?.stop(); glide = null }

/** A turn of the wheel over the row with the card on *slot* open. While the row *moves* by itself it takes none. */
export function wheelOpen(e: WheelEvent, strip: HTMLElement, slot: HTMLElement, moves: boolean): void {
  const dx = sideways(e)
  if (!dx || strip.scrollWidth <= strip.clientWidth || scrollsSideways(e.target as Element, strip)) return
  // Nor does the browser: it would go a page back.
  e.preventDefault()
  stopGlide()
  if (!moves) scrollRow(strip, slot, dx)
}

/** A finger that goes sideways on the row, the open card (on *slot*) included. *still*: whether the row stands, that card open. */
export function panOpen(e: PointerEvent, strip: HTMLElement, slot: HTMLElement, reduced: boolean, still: () => boolean): void {
  stopGlide()
  if (!e.isPrimary || e.pointerType === 'mouse' || !strip.contains(e.target as Node) || strip.scrollWidth <= strip.clientWidth || scrollsSideways(e.target as Element, strip)) return
  const id = e.pointerId, x0 = e.clientX, y0 = e.clientY
  let on = false, v = 0, last = { x: x0, t: e.timeStamp }
  const noClick = (c: Event) => { c.preventDefault(); c.stopPropagation() }
  const heard = new AbortController(), how = { signal: heard.signal }
  window.addEventListener('pointermove', m => {
    if (m.pointerId !== id) return
    if (!on) {
      const dx = Math.abs(m.clientX - x0), dy = Math.abs(m.clientY - y0)
      if (Math.hypot(dx, dy) < LOCK_PX) return
      if (dx < SIDEWAYS * dy) { heard.abort(); return }
      on = true
      // It is no press on what it came down on.
      window.addEventListener('click', noClick, true)
    }
    const dt = m.timeStamp - last.t
    if (dt > 0) v = 0.4 * v + 0.6 * ((m.clientX - last.x) / dt)
    if (still()) scrollRow(strip, slot, last.x - m.clientX)
    last = { x: m.clientX, t: m.timeStamp }
  }, how)
  const end = (m: PointerEvent) => {
    if (m.pointerId !== id) return
    heard.abort()
    if (!on) return
    // The click of this same press comes before the next task.
    setTimeout(() => window.removeEventListener('click', noClick, true), 50)
    const far = -speedAt(m, last.t, v) * GLIDE_WAY_MS
    if (reduced || Math.abs(far) < 1) return
    let was = 0
    glide = animate(0, far, { duration: GLIDE_S, ease: 'easeOut', onUpdate: at => { if (!still()) { stopGlide(); return } scrollRow(strip, slot, at - was); was = at } })
  }
  window.addEventListener('pointerup', end, how)
  window.addEventListener('pointercancel', end, how)
}

/** Whether a click is on the title of the open card *id*, and not the end of a selection there. */
export function onTitle(e: MouseEvent, id: string): boolean {
  const title = (e.target as Element).closest('[data-testid=decision-card-title]')
  return !!title && title.closest<HTMLElement>('[data-testid=decision-card]')?.dataset.cardId === id && !window.getSelection()?.toString()
}
