/**
 * Where the tray stands on a phone while its keyboard comes and goes.
 *
 * The page hears of a keyboard in one step, and each browser tells it differently: iOS covers the
 * window's bottom and leaves the window as tall as it was, Android's makes the window itself shorter.
 * Either way the tray's own place moves in one frame. This draws it on its way there instead: the
 * area's bottom edge goes from where it is seen to its place, on the curve the cards open on.
 *
 * A press that opens a card puts the keyboard away, and the page is told so only once it has gone.
 * `leave` says it at the press, so what opens goes to the place it will have, in one way.
 */
import { at, pathTo, speed, type Path } from './motionFrame'
import { drawsFrame, type Pace } from './pace'

const now = () => performance.now()
/** A keyboard shorter than this is a browser's own bar. */
export const KEYBOARD_PX = 80
/** The inputs no keyboard is for. */
const keyless = ['button', 'checkbox', 'radio', 'range', 'submit', 'reset', 'file', 'color']
/** A click later than this after the finger came down is another press. */
const PRESS_MS = 1000
/** A browser's bars take less of the window than this as they come and go; a keyboard that makes the window shorter takes more. */
const BARS_PX = 140
export const isText = (el: Element | null) => (el instanceof HTMLInputElement
  ? !keyless.includes(el.type)
  : el?.matches('textarea,[contenteditable=""],[contenteditable="true"]') === true)
const inText = () => isText(document.activeElement)

export class TrayStand {
  private pressed = -Infinity
  private el: HTMLElement | null = null
  private raf = 0
  private y: Path | null = null
  /** Where its bottom edge is laid out, and how far from there it is drawn. */
  private laid = 0
  private shift = 0
  /** The window's height with no keyboard, at the width it has. */
  private full = { w: 0, h: 0 }
  /** A keyboard put away here, that the page has not yet been told has gone. */
  going = false

  /** The window's height as it is once the keyboard has gone. */
  get height(): number { return this.going ? Math.max(this.full.h, window.innerHeight) : window.innerHeight }
  /** The window an open card took its height from; no width while none is open. */
  private opened = { w: 0, h: 0 }
  /** A card opened, or the next one did: it keeps the window of the first. */
  opens(): void { if (!this.opened.w) this.opened = { w: window.innerWidth, h: this.height } }
  closes(): void { this.opened = { w: 0, h: 0 } }
  /** The window's height for an open card: as it was when the card opened while only the browser's bars come and go, so the card does not grow under a finger. A turned phone starts anew. */
  get openHeight(): number {
    const h = this.height, o = this.opened
    if (!o.w) return h
    if (o.w !== window.innerWidth) this.opened = { w: window.innerWidth, h }
    return Math.abs(h - this.opened.h) < BARS_PX ? this.opened.h : h
  }
  /** Where its bottom edge comes to rest. */
  get rests(): number { return this.y?.to ?? this.laid }
  /**
   * How far from there the page shows it: as last drawn, so it is one number for as long as a frame is worked on. By the
   * clock it was another at every read, and a render that lays the open card out by it asked for one more without end.
   */
  get off(): number { return this.y ? this.laid + this.shift - this.y.to : 0 }
  /** How far from there it is at this moment, for what is drawn along with it frame by frame. Never for a render. */
  get offNow(): number { return this.y ? at(this.y, now()) - this.y.to : 0 }

  /** The window's height is read: only one with no keyboard in it counts. */
  noteHeight(): void {
    const w = window.innerWidth, h = window.innerHeight
    if (w !== this.full.w) this.full = { w, h: inText() ? Math.max(h, 0) : h }
    else if (h > this.full.h || !inText()) this.full.h = this.going ? Math.max(h, this.full.h) : h
  }

  /**
   * A finger is down: whether a keyboard is up now over *lift* px. Before the press is one (`leave`) the browser has
   * given the focus to what is under the finger, and nothing tells of the keyboard any more.
   */
  press(lift: number): boolean {
    const up = inText() && (lift >= KEYBOARD_PX || this.full.h - window.innerHeight >= KEYBOARD_PX)
    this.pressed = up ? now() : -Infinity
    return up
  }

  /** The owner's press opens a card: it puts the keyboard away, if one is up over *lift* px. True when it does. */
  leave(lift: number): boolean {
    const was = now() - this.pressed < PRESS_MS
    if (!this.press(lift) && !was) return false
    this.pressed = -Infinity
    this.going = true
    if (inText()) (document.activeElement as HTMLElement).blur()
    return true
  }

  /** How much of the window's height the keyboard takes now: what it covers (*lift*) and what the window lost to it. */
  taken(lift: number): number { return lift + Math.max(0, this.full.h - window.innerHeight) }

  /** The field was left, with a keyboard up over *lift* px: it goes, and the page is told so later. True when one was up. */
  left(lift: number): boolean {
    if (this.going || this.taken(lift) < KEYBOARD_PX) return false
    this.going = true
    return true
  }

  /** Whether the keyboard put away has gone by now: nothing covers the window (*lift*), and it is as tall as it was. */
  gone(lift: number): boolean { return lift < 1 && window.innerHeight >= this.full.h - 1 }

  /** *el*'s place was laid out again: from where it is drawn it goes there, or stands there at once (*pace* null, or the first time). */
  place(el: HTMLElement | null, pace: Pace | null): void {
    if (el !== this.el) { this.stop(); this.el = el }
    if (!el) return
    const T = now(), first = !this.y, seen = this.y ? at(this.y, T) : 0, v = this.y ? speed(this.y, T) : 0
    this.laid = el.getBoundingClientRect().bottom - this.shift
    const to = this.laid + this.height - window.innerHeight
    if (first || !pace) this.y = pathTo(T, 0, to, to)
    else if (Math.abs(to - (this.y as Path).to) > 0.5) this.y = pathTo(T + (pace.wait ?? 0), pace.ms, seen, to, v, pace.curve)
    this.draw()
  }

  /** It is off the page, or on its way with a flight: it stands where it is laid out. */
  stop(): void {
    cancelAnimationFrame(this.raf)
    this.raf = 0
    this.y = null
    this.shift = 0
    if (this.el) this.el.style.translate = ''
  }

  private draw(): void {
    cancelAnimationFrame(this.raf)
    this.raf = 0
    const y = this.y, el = this.el
    if (!y || !el) return
    const T = now()
    this.shift = at(y, T) - this.laid
    if (Math.abs(this.shift) < 0.05) this.shift = 0
    el.style.translate = this.shift ? `0px ${this.shift.toFixed(2)}px` : ''
    if (T < y.t0 + y.ms) this.raf = requestAnimationFrame(frame => { drawsFrame(frame); this.draw() })
  }
}
