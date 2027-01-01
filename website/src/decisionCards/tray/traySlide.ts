/**
 * The tray going to the place it rests at when that place moved under it: a card came, so it is wider,
 * and its left edge goes on from where it was drawn. It is drawn by its pin, its offset from that place,
 * which the row's own motions read and take over (`rowMotion`).
 */
import { at, pathTo, type Path } from './motionFrame'
import { readPage } from './openFit'
import { computerPace } from './pace'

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
    // Only a computer's tray goes so (a phone's fills its area): with the row's cards, as the sidebar does.
    const { ms, curve } = computerPace(true)
    this.run = pathTo(performance.now(), ms, pin, 0, 0, curve)
    drawPin(tray, pin)
    // Counted from its first frame, as the browser counts the cards' own way (`RowShift`).
    let first = true
    const step = () => {
      const T = performance.now(), r = this.run
      if (!r) return
      if (first) { r.t0 = T; first = false }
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
