/**
 * The tray going to the place it rests at when that place moved under it: a card came, so it is wider,
 * and its left edge goes on from where it was drawn. It is drawn by its pin, its offset from that place,
 * which the row's own motions read and take over (`rowMotion`).
 */
import { SWITCH_MS } from './constants'
import { at, path, type Path } from './motionFrame'
import { readPage } from './openFit'

export function drawPin(tray: HTMLElement, pin: number): void {
  tray.dataset.pin = String(pin)
  tray.style.transform = Math.abs(pin) > 0.01 ? `translateX(${pin.toFixed(2)}px)` : ''
}

/** The tray going back to the place it rests at, unless something takes it on the way (`stop`). */
export class TraySlide {
  private raf = 0
  private run: Path | null = null

  /** The tray is wider now and laid out at its place: it is drawn with its left edge still at *left*, and goes there. */
  keep(tray: HTMLElement, left: number): void {
    this.stop()
    const page = readPage(tray, false), pin = left - (page.trayLeft - page.pin)
    if (Math.abs(pin) < 0.5) { drawPin(tray, 0); return }
    this.run = path(performance.now(), SWITCH_MS, pin, 0)
    drawPin(tray, pin)
    const step = () => {
      const T = performance.now(), r = this.run
      if (!r) return
      drawPin(tray, at(r, T))
      if (T < r.t0 + r.ms) this.raf = requestAnimationFrame(step)
      else { this.run = null; drawPin(tray, 0); this.atRest?.() }
    }
    this.raf = requestAnimationFrame(step)
  }

  /** Told each time it has gone to its place. */
  atRest: (() => void) | null = null

  /** It stays where it is drawn: the row's own motion has it now. */
  stop(): void {
    cancelAnimationFrame(this.raf)
    this.raf = 0
    this.run = null
  }
}
