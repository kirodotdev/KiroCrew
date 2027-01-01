/**
 * The tray under a wide row's open, close or switch, laid out once for the whole motion.
 *
 * The row's slots keep the widths they had when the motion began and the row is drawn by
 * translates (`rowMotion`), so the tray's own layout would not follow the row: it is laid out
 * once, when the motion starts, as wide as the widest it is drawn at (`holdTray`, the row's content
 * given that width), and each frame draws its width and place with transforms only (`drawTray`):
 * - its plate is drawn by two copies of it (`PlateCopy`), one standing at the tray's left edge
 *   and cut on its right by a clip, one end piece moved to the drawn right edge, so its corners
 *   stay round and its ring and shadow are the plate's own;
 * - the controls at its right end move with that edge;
 * - its left edge is moved by its translate, inside its area as `pinTray` keeps it.
 * `releaseTray` lays the tray out again as the row then stands.
 */
import { ROW_BLEED_PX, TRAY_SIDE } from './constants'
import { openGeometry, readPage, type PageRead } from './openFit'
import { stepClip } from './trayPaint'

const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v))
/** Room the held tray keeps past the wider of its two ends, for a switch whose two cards' widths do not sum to the same total on every frame. */
const SWITCH_ROOM_PX = 24

/**
 * The tray and its row as the page lays them out now: the row's view, the widest the tray may let
 * it be (*most*), and the part of it a card being opened is brought into view in (*reach*).
 */
export function rowRoom(host: { tray: HTMLElement; strip: HTMLElement }): { T: DOMRect; page: PageRead; view0: number; most: number; reach: number } {
  const T = host.tray.getBoundingClientRect(), page = readPage(host.tray, false), g = openGeometry(page, null)
  const view0 = host.strip.clientWidth
  // The row's box may be capped to a whole number of cards (`DecisionTray`'s measure). The cap
  // counts the box's two bleeds, as the view does, so it bounds the view as it is. A capped row's
  // cut ends are faded, so a card opened there is brought a bleed further in from each end.
  const cap = parseFloat(host.strip.parentElement?.style.maxWidth || '')
  const grow = view0 + Math.max(0, g.trayMax - T.width)
  const most = Math.min(Number.isFinite(cap) ? cap : Infinity, grow)
  const reach = Math.min(Number.isFinite(cap) ? cap - 2 * ROW_BLEED_PX : Infinity, grow)
  return { T, page, view0, most, reach }
}

/**
 * The tray once a motion that opens a card has run, on a wide page: the row's view then (the row
 * *total* wide, as wide as the tray may let it be) and the tray's left edge, the one it keeps
 * (*keep*, else where it stands) kept inside its area. *left0* is where it stands now. *room* is
 * the part of that view the opened card is brought into (`rowRoom`'s reach).
 */
export function trayEnd(host: { tray: HTMLElement; strip: HTMLElement }, total: number, keep: number | null): { view: number; room: number; left: number; left0: number; keep: number } {
  const { T, page, view0, most, reach } = rowRoom(host)
  const view = Math.max(0, Math.min(total, most)), room = Math.max(0, Math.min(total, reach))
  const w = T.width + (view - view0)
  const want = keep ?? T.left
  const lo = page.areaLeft + TRAY_SIDE, hi = page.areaRight - TRAY_SIDE - w
  // A tray the area cannot hold anywhere else stands where it rests, as `pinOffset` puts it.
  const resting = T.left - page.pin + (T.width - w) / 2
  return { view, room, left: hi >= lo ? clamp(want, lo, hi) : resting, left0: T.left, keep: want }
}

/** The tray as a wide row's motion holds it (`readTray`, `holdTray`). */
export interface TrayHold {
  tray: HTMLElement
  content: HTMLElement
  /** The controls at the tray's right end, and the copy of its plate. */
  ctrl: HTMLElement | null
  plate: PlateCopy | null
  /** The tray's left edge and width when the motion began, and its centre with no pin. */
  L0: number
  W0: number
  C: number
  /** The strip's left edge when the motion began. */
  S0: number
  /** The row's view then, the widest it may be, and the one the tray is laid out at for the motion. */
  view0: number
  most: number
  view: number
  /** The sides of its area the tray stays inside. */
  lo: number
  hi: number
}

/** What the held tray needs of the page, read when the motion starts. */
export function readTray(host: { tray: HTMLElement; strip: HTMLElement; content: HTMLElement }): TrayHold {
  const { T, page, view0, most } = rowRoom(host)
  const plate = [...host.tray.children].find((e): e is HTMLElement => e instanceof HTMLElement && e.dataset.trayPlate !== undefined) ?? null
  const box = host.strip.parentElement
  return {
    tray: host.tray, content: host.content,
    ctrl: box && box !== host.tray && box.nextElementSibling instanceof HTMLElement ? box.nextElementSibling : null,
    plate: plate ? new PlateCopy(plate) : null,
    L0: T.left, W0: T.width, C: T.left - page.pin + T.width / 2, S0: host.strip.getBoundingClientRect().left,
    view0, most, view: view0, lo: page.areaLeft + TRAY_SIDE, hi: page.areaRight - TRAY_SIDE,
  }
}

/** The tray's width with its row's view *view* wide. */
export const trayWidth = (h: TrayHold, view: number) => h.W0 + view - h.view0

/** Where a tray *w* wide stands with no pin: grown from its centre. */
export const restLeft = (h: TrayHold, w: number) => h.C - w / 2

/** Lay the tray out for the motion, its row's view as wide as the wider of now and *viewEnd*; it is drawn as it stands. */
export function holdTray(h: TrayHold, viewEnd: number): void {
  h.view = Math.max(h.view0, Math.min(h.most, Math.max(h.view0, viewEnd) + SWITCH_ROOM_PX))
  h.content.style.minWidth = `${h.view.toFixed(2)}px`
  h.plate?.lay(trayWidth(h, h.view))
  drawTray(h, h.L0, h.W0)
}

/** Where a tray *w* wide stands with its left edge wanted at *want*: inside its area, or where it rests when the area cannot hold it anywhere else (`pinTray`). */
export function trayLeftAt(h: TrayHold, want: number, w: number): number {
  const hi = h.hi - w
  return hi >= h.lo ? clamp(want, h.lo, hi) : restLeft(h, w)
}

/** The tray drawn *w* wide with its left edge at *left*. */
export function drawTray(h: TrayHold, left: number, w: number): void {
  const laid = trayWidth(h, h.view)
  const tx = left - restLeft(h, laid)
  h.tray.style.transform = Math.abs(tx) > 0.01 ? `translateX(${tx.toFixed(2)}px)` : ''
  // Its pin is its offset from where a tray as wide as it is drawn rests.
  h.tray.dataset.pin = String(left - restLeft(h, w))
  h.plate?.draw(w)
  if (h.ctrl) h.ctrl.style.translate = Math.abs(w - laid) > 0.01 ? `${(w - laid).toFixed(2)}px 0px` : ''
}

/** The tray laid out as its row now stands, *w* wide with its left edge at *left*: it is drawn where it was. */
export function releaseTray(h: TrayHold, left: number, w: number): void {
  h.content.style.minWidth = ''
  h.plate?.remove()
  if (h.ctrl) h.ctrl.style.translate = ''
  const pin = left - restLeft(h, w)
  h.tray.dataset.pin = String(pin)
  h.tray.style.transform = Math.abs(pin) > 0.01 ? `translateX(${pin.toFixed(2)}px)` : ''
}

/** The end piece's width: far enough past the cut that neither piece's shadow thins there. */
const END_PX = 96

/**
 * The clip of a body *W* wide for a plate drawn *w* wide: cut where the end piece starts, but a
 * pixel past it over the plate's own face, under the end piece, so no seam shows there. Its ring
 * and shadow outside the face stop at the cut, so they are not drawn twice in that pixel.
 */
export function bodyClip(W: number, w: number): string {
  const x = Math.min(W, w - END_PX / 2), over = Math.min(W, x + 1)
  const px = (v: number) => `${v.toFixed(2)}px`
  return stepClip(px(x), px(over))
}

/**
 * The tray's plate drawn at any width with transforms and one clip: a copy as wide as the held
 * tray, cut on its right, and an end piece carrying the right corners, moved to the drawn edge.
 * Both are cut where they meet, each far from its own corners there, so the plate's ring and
 * shadow run on unbroken; the plate itself is hidden meanwhile.
 */
export class PlateCopy {
  private body: HTMLElement | null = null
  private end: HTMLElement | null = null
  private W = 0
  private readonly plate: HTMLElement
  private readonly look: { background: string; boxShadow: string; borderRadius: string }

  constructor(plate: HTMLElement) {
    this.plate = plate
    const cs = getComputedStyle(plate)
    this.look = { background: cs.backgroundColor, boxShadow: cs.boxShadow, borderRadius: cs.borderRadius }
  }

  lay(W: number): void {
    this.remove()
    this.W = W
    const piece = (w: number) => {
      const e = document.createElement('div')
      e.setAttribute('aria-hidden', 'true')
      e.dataset.trayPlateCopy = ''
      Object.assign(e.style, { position: 'absolute', left: '0px', top: '0px', bottom: '0px', width: `${w.toFixed(2)}px`, pointerEvents: 'none', ...this.look })
      return e
    }
    this.body = piece(W)
    this.end = piece(END_PX)
    this.end.style.clipPath = `inset(-60px -60px -60px ${END_PX / 2}px)`
    this.plate.after(this.body, this.end)
    this.plate.style.opacity = '0'
  }

  draw(w: number): void {
    if (!this.body || !this.end) return
    this.body.style.clipPath = bodyClip(this.W, w)
    this.end.style.transform = `translateX(${(w - END_PX).toFixed(2)}px)`
  }

  remove(): void {
    this.body?.remove()
    this.end?.remove()
    this.body = null
    this.end = null
    this.plate.style.opacity = ''
  }
}
