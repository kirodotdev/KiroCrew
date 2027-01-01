/**
 * What the row shows when a card comes. At its start it stays there, so a new first card is seen; scrolled
 * away, what is in view stays where it is. Left to itself the browser's snap holds on to the card that
 * was first, and the new one lands out of view.
 */
import { SHIFT_MS } from './constants'
import { rowChange } from './rowShift'

/** The row as it stood before a card came: its scroll, and each card's place in it, by card id. */
export interface RowView { left: number; slots: ReadonlyMap<string, { at: number; w: number }> }

const slotsOf = (strip: HTMLElement) => [...strip.querySelectorAll<HTMLElement>('[data-testid=decision-card-slot]')]

export function rowView(strip: HTMLElement): RowView {
  return { left: strip.scrollLeft, slots: new Map(slotsOf(strip).map(s => [s.dataset.cardId ?? '', { at: s.offsetLeft, w: s.offsetWidth }])) }
}

/** The row's cards or their order changed since *was*: its scroll is set, before it is drawn. */
export function keepView(was: RowView, strip: HTMLElement): void {
  const slots = slotsOf(strip), first = [...was.slots.values()][0]
  if (!first) return
  // Only while cards travel. After one that left the row snaps at once: held off, it would jump to its snap later.
  const { came, turned } = rowChange(was.slots, slots)
  if (came || turned) loosen(strip)
  let to = 0
  if (was.left > 1) {
    // The first card that was in view, whole or cut by the row's left edge, and is still here.
    const now = new Map(slots.map(s => [s.dataset.cardId ?? '', s.offsetLeft]))
    const seen = [...was.slots].find(([id, s]) => now.has(id) && s.at + s.w - first.at > was.left)
    if (!seen) return
    to = was.left + now.get(seen[0])! - seen[1].at
  }
  if (Math.abs(strip.scrollLeft - to) > 0.5) strip.scrollLeft = to
}

/** How long the row's cards travel to their new places (`RowShift`), and a few frames more. */
const LOOSE_MS = SHIFT_MS + 60
const loose = new WeakMap<HTMLElement, ReturnType<typeof setTimeout>>()

/**
 * The row does not snap (`data-loose`, `tray.css`) while its cards travel: a snap reads a card where it is
 * drawn on its way, and would take the row there.
 */
function loosen(strip: HTMLElement): void {
  clearTimeout(loose.get(strip))
  strip.setAttribute('data-loose', '')
  loose.set(strip, setTimeout(() => strip.removeAttribute('data-loose'), LOOSE_MS))
}

/** The row is quiet once nothing has pressed or scrolled it for this long; a tap's click comes well within it. */
const QUIET_MS = 120

/** Whether a hand is on the tray or its row still moves. A card that comes then waits at the row's far end. */
export class RowQuiet {
  /** Told when the row is quiet again. */
  onQuiet: (() => void) | null = null
  private down = new Map<number, () => void>()
  private timer: ReturnType<typeof setTimeout> | null = null

  get busy(): boolean { return this.down.size > 0 || this.timer !== null }

  press(down: PointerEvent): void {
    const id = down.pointerId, on = down.target
    if (this.down.has(id)) return
    // A finger the browser takes over to scroll the row ends as a pointer (`pointercancel`) and stays down as a touch.
    const touch = down.pointerType === 'touch' && on !== null
    const up = (e: PointerEvent) => { if (e.pointerId === id && !(touch && e.type === 'pointercancel')) end() }
    const lift = (e: Event) => { if (!(e as TouchEvent).targetTouches?.length) end() }
    // The release may never be told: the page was left with the hand on it, or a new first finger is down.
    const left = () => { if (document.visibilityState === 'hidden') end() }
    const next = (e: PointerEvent) => { if (e.pointerId === id || (touch && e.pointerType === 'touch' && e.isPrimary)) end() }
    const heard = new AbortController(), how = { capture: true, signal: heard.signal }
    const end = () => { off(); this.moved() }
    const off = () => { this.down.delete(id); heard.abort() }
    this.down.set(id, off)
    window.addEventListener('pointerup', up, how)
    window.addEventListener('pointercancel', up, how)
    window.addEventListener('pointerdown', next, how)
    window.addEventListener('blur', e => { if (e.target === e.currentTarget) end() }, how)
    window.addEventListener('pagehide', end, how)
    document.addEventListener('visibilitychange', left, how)
    // On what it touched, which hears of it also once off the page.
    if (touch) { on.addEventListener('touchend', lift, how); on.addEventListener('touchcancel', lift, how) }
  }

  moved(): void {
    if (this.timer) clearTimeout(this.timer)
    this.timer = setTimeout(() => { this.timer = null; if (!this.busy) this.onQuiet?.() }, QUIET_MS)
  }

  stop(): void {
    for (const off of [...this.down.values()]) off()
    if (this.timer) clearTimeout(this.timer)
    this.timer = null
  }
}
