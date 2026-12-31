/**
 * The height of the dock's area at the window's bottom edge, and how it comes and goes.
 *
 * The area stands over the page, so nothing in the page moves for it. Its height grows and
 * shrinks over the dock's own motion, frame by frame, and is the clock that the dock's arrival,
 * its exit and its way to its icon are drawn on:
 *
 * - The area's height (`section`) goes from the room it gave to the room its content
 *   (`inner`) takes now, on one curve. The content stands on the area's bottom edge.
 * - Appearing and going (`slide`), the content is moved down by the part of its height the
 *   area does not give yet, so its top stays on the room's top: the dock rises and sinks, the
 *   area's bottom edge cutting what is below it.
 * - Minimizing to its icon and back (`fly`), the dock is drawn over the page (`iconFlight`), so
 *   the room only opens or closes and the content does not move with it.
 * - A dock that is going keeps its element until its exit ends: `leave` names the height that
 *   goes with it, so the room starts to close on the exit's first frame, not after its last. The
 *   last card's withdraw is that exit too (`LAST_WITHDRAW`): the room closes as it starts.
 *
 * One clock (`requestAnimationFrame` and `performance.now`, injectable for tests). Reduced
 * motion takes every change at once.
 */
import { cubicBezier } from 'framer-motion'
import { DOCK_IN_MS, EASE_DOCK_IN, EASE_TRAY_OUT, TRAY_OUT_MS, WITHDRAW_MS } from './constants'
import { computerPace, type PaceOf } from './pace'

export type ReserveMode = 'slide' | 'fly'

export interface ReserveClock {
  now: () => number
  raf: (cb: () => void) => number
  cancel: (id: number) => void
}

const browserClock: ReserveClock = {
  now: () => performance.now(),
  raf: cb => requestAnimationFrame(() => cb()),
  cancel: id => cancelAnimationFrame(id),
}

const easeOut = cubicBezier(...EASE_TRAY_OUT)
const easeIn = cubicBezier(...EASE_DOCK_IN)

interface Run { from: number; to: number; t0: number; ms: number; ease: (u: number) => number; mode: ReserveMode }

/** How long a change of the room takes and on which curve. */
export interface ReserveTiming { ms: number; ease: (u: number) => number }

/** How long a change of the room takes and on which curve: growing is the dock's arrival, shrinking its exit. To its icon and back it goes on the dock's own way there (*fly*). */
export function reserveTiming(mode: ReserveMode, grows: boolean, fly: PaceOf = computerPace): ReserveTiming {
  if (mode === 'fly') { const { ms, curve } = fly(grows); return { ms, ease: curve } }
  return grows ? { ms: DOCK_IN_MS, ease: easeIn } : { ms: TRAY_OUT_MS, ease: easeOut }
}

/**
 * The room as the tray's last card is withdrawn: it closes over that withdraw (`WITHDRAW_MS`),
 * from its first frame, on the arrival's even curve, and the tray fades on the same progress
 * (`withdrawLastFrame`), so no frame shows a held room with the tray already gone.
 */
export const LAST_WITHDRAW: ReserveTiming = { ms: WITHDRAW_MS, ease: easeIn }

export class DockReserve {
  private section: HTMLElement | null = null
  private inner: HTMLElement | null = null
  /** The content's own height as last measured, and the part of it that is going (`leave`). */
  private natural = 0
  private going = 0
  /** The room the area gives now (null: its own height, nothing held). */
  private room: number | null = null
  private run: Run | null = null
  private raf = 0
  private measured = false
  /** The time and curve of the dock's way to its icon and back, in the page's layout as it is. */
  fly: PaceOf = computerPace

  constructor(private readonly clock: ReserveClock = browserClock, private reduced = false) {}

  attach(section: HTMLElement, inner: HTMLElement): void {
    this.section = section
    this.inner = inner
  }

  setReduced(reduced: boolean): void { this.reduced = reduced }

  /** The room the area gives at this moment, in px. */
  get shown(): number { return this.room ?? Math.max(0, this.natural - this.going) }

  /**
   * The content's height is *h* now. The first reading is the room as it stands (a page that
   * loads with the dock shown does not grow it again); every later one moves the room to it.
   */
  measure(h: number, mode: ReserveMode): void {
    const before = this.shown
    // Whatever was going has gone once the content no longer holds it.
    if (this.going > 0 && h <= this.natural - this.going + 0.5) this.going = 0
    this.natural = h
    if (!this.measured) { this.measured = true; this.room = null; this.draw(); return }
    this.retarget(before, mode)
  }

  /**
   * *px* of the content is going (the dock's exit has begun): the room closes over it now, on
   * *timing* when the exit has its own (the last card's withdraw, which fades the tray on it).
   */
  leave(px: number, timing?: ReserveTiming): void {
    const before = this.shown
    this.going = Math.max(0, Math.min(px, this.natural))
    this.retarget(before, 'slide', timing)
  }

  /** Nothing of the content is going any more (its exit ended, or it came back). */
  stay(): void {
    if (!this.going) return
    const before = this.shown
    this.going = 0
    this.retarget(before, 'slide')
  }

  stop(): void {
    if (this.raf) this.clock.cancel(this.raf)
    this.raf = 0
    this.run = null
  }

  private retarget(from: number, mode: ReserveMode, timing?: ReserveTiming): void {
    const to = Math.max(0, this.natural - this.going)
    if (Math.abs(to - (this.run?.to ?? from)) < 0.5 && (this.run || Math.abs(to - from) < 0.5)) {
      if (!this.run) { this.room = this.going ? to : null; this.draw() }
      return
    }
    const { ms, ease } = timing ?? reserveTiming(mode, to > from, this.fly)
    if (this.reduced || ms <= 0) {
      this.stop()
      this.room = this.going ? to : null
      this.draw()
      return
    }
    // Taken over from where it is drawn: the room never steps.
    this.run = { from, to, t0: this.clock.now(), ms, ease, mode }
    this.room = from
    this.draw()
    if (!this.raf) this.raf = this.clock.raf(() => this.tick())
  }

  private tick(): void {
    this.raf = 0
    const r = this.run
    if (!r) return
    const u = Math.min(1, Math.max(0, (this.clock.now() - r.t0) / r.ms))
    this.room = r.from + (r.to - r.from) * r.ease(u)
    if (u >= 1) {
      this.run = null
      // At its end the area takes its own height again, unless part of the content is still going.
      this.room = this.going ? r.to : null
    }
    this.draw()
    if (this.run) this.raf = this.clock.raf(() => this.tick())
  }

  /** The area's height and the content's drop for the room now. */
  private draw(): void {
    const s = this.section, c = this.inner
    if (!s || !c) return
    const h = this.room == null ? '' : `${this.room.toFixed(2)}px`
    if (s.style.height !== h) s.style.height = h
    // Only while the dock slides in or out: on its way to its icon it is drawn over the page.
    const drop = this.run?.mode === 'slide' || (this.room != null && this.going > 0) ? Math.max(0, this.natural - (this.room ?? this.natural)) : 0
    const tf = drop > 0.01 ? `translateY(${drop.toFixed(2)}px)` : ''
    if (c.style.transform !== tf) c.style.transform = tf
    // The area's bottom edge cuts the part of the dock moved below it (never its top or sides: an
    // open card stands above the row). On the content, not the area: the page's dimming is the area's.
    const clip = tf ? `inset(-100vh -100vw ${drop.toFixed(2)}px -100vw)` : ''
    if (c.style.clipPath !== clip) c.style.clipPath = clip
  }
}
