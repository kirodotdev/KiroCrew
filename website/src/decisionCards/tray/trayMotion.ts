/**
 * The tray's own motions besides the row's open, close and switch (`rowMotion`): the row
 * closing the place an answered card left (`slideOut`); one frame of a withdrawn card
 * (`withdrawFrame`, `withdrawLastFrame`: its frame collapses sideways, never scales) and of an open
 * card held in place while the row changes under it (`holdOpen`), which the row's clock draws
 * (`rowMotion`); the tray's pin; and the parts every motion
 * shares: a card back at rest (`rest`), its two faces (`faces`) and its one title on the open
 * heading (`titleOnHeading`). A card the row's motion moves is drawn by `cardFrame`.
 */
import { animate } from 'framer-motion'
import { EASE_GROW, GAP, RIDER, SLIDE_MS, SMALL_H, TRAY_PAD } from './constants'
import { win } from './flightPath'
import { textLines } from './motionFrame'
import { openGeometry, pinOffset, readPage } from './openFit'
import type { Pace } from './pace'
import './tray.css'

export interface CardParts {
  tray: HTMLElement
  strip: HTMLElement
  slot: HTMLElement
  card: HTMLElement
  small: HTMLElement | null
  large: HTMLElement | null
  rider: HTMLElement | null
  /** The one title a person sees in every state (`TrayCard`'s shared title). */
  title: HTMLElement | null
  /** The card's background, ring and shadow, and the layer its content is cut by (`cardFrame`). */
  cover?: HTMLElement | null
  layer?: HTMLElement | null
  /** The bin's red line round it, drawn with the card only while it shows (`data-lit`). */
  asked?: HTMLElement | null
}

const clamp = (v: number, a: number, b: number) => Math.max(a, Math.min(b, v))
const lerp = (a: number, b: number, p: number) => a + (b - a) * p

export interface Motion { stop: () => void; finished: Promise<void> }

const DONE: Motion = { stop: () => {}, finished: Promise.resolve() }

function run(ms: number, reduced: boolean, draw: (p: number) => void, end: () => void, ease: readonly number[] | 'linear' = EASE_GROW): Motion {
  if (reduced) {
    draw(1)
    end()
    return DONE
  }
  draw(0)
  let stopped = false
  const a = animate(0, 1, { duration: ms / 1000, ease: ease === 'linear' ? 'linear' : [...ease] as [number, number, number, number], onUpdate: draw })
  const finished = a.then(() => { if (!stopped) end() })
  return { stop: () => { stopped = true; a.stop() }, finished: Promise.resolve(finished) }
}

/** The tray's offset from its centred place, so its left edge stays at *left* (clamped to the area). */
export function pinTray(tray: HTMLElement, left: number | null): void {
  const page = readPage(tray, false)
  const offset = left == null ? 0 : pinOffset(left - (page.trayLeft - page.pin), openGeometry(page, null))
  tray.dataset.pin = String(offset)
  tray.style.transform = offset ? `translateX(${offset.toFixed(2)}px)` : ''
}

/** Where on the page a lifted card *w* wide stands on its slot, kept inside the tray. */
function leftOnSlot(T: DOMRect, slotLeft: number, w: number): number {
  const lo = T.left + TRAY_PAD.left, hi = T.right - TRAY_PAD.right - w
  return hi >= lo ? clamp(slotLeft, lo, hi) : T.left + (T.width - w) / 2
}

/**
 * Put a lifted card on its slot: *w* wide, *h* tall, bottom on the row's bottom, inside
 * the tray; with *at*, at that page x instead.
 */
export function placeOnSlot(p: CardParts, w: number, h: number, at?: number): void {
  const T = p.tray.getBoundingClientRect(), S = p.slot.getBoundingClientRect()
  // The card is placed in its offset parent's box (the row's frame), the tray only bounds it.
  const C = ((p.card.offsetParent as HTMLElement | null) ?? p.tray).getBoundingClientRect()
  const l = (at ?? leftOnSlot(T, S.left, w)) - C.left
  Object.assign(p.card.style, {
    position: 'absolute', left: `${l.toFixed(2)}px`, top: `${(S.bottom - C.top - h).toFixed(2)}px`,
    width: `${w.toFixed(2)}px`, height: `${h.toFixed(2)}px`, zIndex: '2',
  })
}

/** Back in the row with nothing the motions set left on it. */
export function rest(p: CardParts): void {
  for (const k of ['position', 'left', 'top', 'width', 'height', 'zIndex', 'visibility', 'opacity', 'transform', 'transformOrigin', 'clipPath', 'pointerEvents'] as const) p.card.style[k] = ''
  if (p.small) for (const k of ['left', 'right', 'width', 'height', 'bottom', 'transform', 'pointerEvents'] as const) p.small.style[k] = ''
  if (p.large) for (const k of ['top', 'bottom', 'transformOrigin'] as const) p.large.style[k] = ''
  for (const e of [p.small, p.large, p.title, p.rider]) if (e) e.style.translate = ''
  // What a motion drew the card's box with (`cardFrame`): the cover's scale and the content's cut.
  if (p.cover) for (const k of ['transform', 'transformOrigin', 'borderRadius', 'boxShadow'] as const) p.cover.style[k] = ''
  if (p.layer) p.layer.style.clipPath = ''
  if (p.asked) p.asked.style.top = p.asked.style.right = p.asked.style.borderRadius = ''
  if (p.rider) for (const k of ['transform', 'transformOrigin'] as const) p.rider.style[k] = ''
  laterLines(p, null)
  delete p.card.dataset.leaving
  delete p.card.dataset.cut
  p.card.style.removeProperty(LEAVE_TEXT_VAR)
  p.card.style.removeProperty(BESIDE_VAR)
  p.card.inert = false
  if (p.title) for (const k of TITLE_KEYS) p.title.style[k] = ''
  // The resting width is the slot's own (`data-w`): a cleared width would collapse it.
  p.slot.style.width = p.slot.dataset.w ? `${p.slot.dataset.w}px` : ''
  p.slot.style.marginRight = ''
}

/**
 * A card whose leave was called off (it came back into the gateway's list): every style a
 * leave set on it goes, its faces and rider back to the resting card's.
 */
export function backInRow(p: CardParts): void {
  rest(p)
  if (p.small) p.small.style.opacity = ''
  if (p.large) p.large.style.opacity = '0'
  if (p.rider) {
    Object.assign(p.rider.style, { width: `${RIDER.size}px`, height: `${RIDER.size}px`, left: `${RIDER.left}px`, top: `${RIDER.top}px`, opacity: '', transform: '', transformOrigin: '' })
  }
}

/** The tray as it rests: no fade or sink a leave left on it. */
export function trayAtRest(tray: HTMLElement): void {
  tray.style.opacity = ''
  tray.style.translate = ''
}

const TITLE_KEYS = ['left', 'top', 'width', 'fontSize', 'lineHeight', 'whiteSpace', 'textOverflow', 'opacity', 'transform', 'transformOrigin', 'clipPath', 'maskImage'] as const

/**
 * A closing card's heading that wraps: its own later lines (the open face's heading, under the
 * one title) are drawn while the open face fades, so they leave with it while the title, laid out
 * on one line for the close, draws the first line. *lh* is the heading's line height; null puts
 * the heading back as the face draws it (unseen under the title).
 */
export function laterLines(p: CardParts, lh: number | null, color = ''): void {
  const h = p.large?.querySelector<HTMLElement>('[data-title-slot]')
  if (!h) return
  if (lh == null) { for (const k of ['opacity', 'clipPath', 'color'] as const) h.style[k] = ''; return }
  Object.assign(h.style, { opacity: '1', clipPath: `inset(${lh.toFixed(2)}px 0px 0px 0px)`, color })
}

/** Where a title sits in the card's box and how it is set: the small one's, or the open heading's. */
export interface TitleBox { l: number; t: number; w: number; fs: number; lh: number; first: number; lines: number }

/** Its place and set; *first* is how wide its first line is drawn (its whole width when it does not wrap). */
function titleBox(el: HTMLElement): TitleBox {
  const cs = getComputedStyle(el), fs = parseFloat(cs.fontSize) || 12
  const range = document.createRange()
  range.selectNodeContents(el)
  const lh = parseFloat(cs.lineHeight) || fs * 1.25
  // The rects are drawn sizes: the open face is scaled while the card is small, and the
  // other fields are layout sizes, so the first line is taken back to layout size.
  const drawn = el.getBoundingClientRect().width / (el.offsetWidth || 1) || 1
  const text = textLines([...range.getClientRects()], lh * drawn)
  const first = text.lines ? text.first / drawn : el.offsetWidth
  return { l: el.offsetLeft, t: el.offsetTop, w: el.offsetWidth, fs, lh, first, lines: text.lines || 1 }
}

/**
 * The two places of the card's one title: at rest and open. The small face fills the
 * card at whatever size it has now, so its title's width is taken back to the resting
 * width *w0*.
 */
export function titleEnds(p: CardParts, w0: number): [TitleBox, TitleBox] | null {
  const a = p.small?.querySelector<HTMLElement>('[data-title-slot]'), b = p.large?.querySelector<HTMLElement>('[data-title-slot]')
  if (!p.title || !a || !b) return null
  const small = titleBox(a)
  // The small title's width on a small card: measured against the small face's own width, which
  // is the card's at rest and a small card's while the card opens or stands open.
  small.w = Math.max(0, a.offsetWidth - ((p.small?.offsetWidth ?? p.card.offsetWidth) - w0))
  return [small, titleBox(b)]
}

/**
 * How much of a closing card's title shows (`cardFrame`) at size *fs* and *k* (from `TITLE_SEAM`
 * on), in px at that size.
 * Eased in from the seam, so the frames either side of it have the same box, toward the
 * heading's first line at this size (not the heading's box: past the text the box shows
 * nothing). It is never wider than that line, so a heading that wraps shows the same text on one
 * line as on its first line once it wraps, and it holds the whole line once the card is
 * `TITLE_WHOLE_AT` of its open size (`titleWholeK`): the title's size follows the card's, so the
 * title reaches the heading's size only on the motion's last, slowest frames, and a box that
 * widened on toward k = 1 cut the first line on the frames where the card already stood open.
 */
export function movingTitleWidth(a: Pick<TitleBox, 'w' | 'fs'>, b: Pick<TitleBox, 'first' | 'fs'> & { lines?: number }, fs: number, k: number): number {
  const grown = (a.w * fs) / a.fs
  // Text set at another size is not exactly that much wider (glyphs are fitted to whole pixels
  // at each size), so the box keeps some room past the line rather than cut its last letters by
  // a few px: half an em when the heading is one line (nothing comes after it), a fifth of an em
  // when it wraps (less than the space before the next line's first word).
  const line = (b.first * fs) / b.fs + ((b.lines ?? 2) < 2 ? fs / 2 : fs / 5)
  return Math.max(grown, grown + (line - grown) * win(k, TITLE_SEAM, titleWholeK(a.fs, b.fs)) ** 2)
}

/** How open (its size over its open size) a card is when its moving title shows its whole first line. */
export const TITLE_WHOLE_AT = 0.88

/**
 * The *k* at which the moving title holds the heading's whole first line. The title is drawn at
 * the heading's size times the card's scale, so k is (scale x heading size - small size) over
 * (heading size - small size); this is that k at `TITLE_WHOLE_AT`, kept between the seam and
 * `TITLE_WRAP`.
 */
export function titleWholeK(smallFs: number, headFs: number): number {
  const k = (TITLE_WHOLE_AT * headFs - smallFs) / Math.max(headFs - smallFs, 0.01)
  return Math.min(TITLE_WRAP, Math.max(TITLE_SEAM + 0.1, k))
}

/** Where the moving title's box starts to widen from the small title's (`movingTitleWidth`). */
export const TITLE_SEAM = 0.2
/** From here to open, a heading that wraps shows its later lines. */
export const TITLE_WRAP = 0.85

/** The card's one title standing on the open heading: the heading's place, width and size, wrapping as it wraps. */
export function titleOnHeading(p: CardParts, ends: [TitleBox, TitleBox] | null): void {
  if (!p.title || !ends) return
  const b = ends[1]
  Object.assign(p.title.style, {
    left: `${b.l.toFixed(3)}px`, top: `${b.t.toFixed(3)}px`, width: `${b.w.toFixed(2)}px`, fontSize: `${b.fs.toFixed(3)}px`, lineHeight: `${b.lh.toFixed(3)}px`,
    whiteSpace: 'normal', textOverflow: 'clip', transform: '', transformOrigin: '', clipPath: '', maskImage: '',
  })
}

/** The open card's title set on its heading as the heading is now laid out (after the page changed). */
export function settleTitle(p: CardParts, w0: number): void {
  titleOnHeading(p, titleEnds(p, w0))
}

/** A card's two faces and its rider laid out as they stand still (a moving card's are drawn by `cardFrame`). */
export function faces(p: CardParts, w: number, W: number, smallOp: number, largeOp: number, k: number, scale = w / W): void {
  if (p.small) p.small.style.opacity = smallOp.toFixed(3)
  if (p.large) {
    p.large.style.opacity = largeOp.toFixed(3)
    p.large.style.transform = `scale(${scale.toFixed(4)})`
  }
  if (p.rider) {
    const size = lerp(RIDER.size, RIDER.openSize, k)
    Object.assign(p.rider.style, {
      width: `${size}px`, height: `${size}px`, left: `${lerp(RIDER.left, RIDER.openLeft, k)}px`, top: `${lerp(RIDER.top, RIDER.openTop, k)}px`,
      transform: '', transformOrigin: '',
    })
  }
}

/**
 * The row closes the place an answered card left: the slot and the gap after it shrink
 * to nothing together, so the cards on its right move with its right edge and no gap
 * opens, while the tray slides from where it was pinned to its centred place. On a computer it goes at the sidebar's *pace*.
 */
export function slideOut(tray: HTMLElement, slot: HTMLElement, reduced: boolean, done: () => void, pace?: Pace, keep?: () => void): Motion {
  const W0 = slot.getBoundingClientRect().width
  const pin0 = Number(tray.dataset.pin || 0)
  return run(pace?.ms ?? SLIDE_MS, reduced, v => {
    const tot = (W0 + GAP) * (1 - v)
    slot.style.width = `${Math.max(0, tot - GAP).toFixed(2)}px`
    slot.style.marginRight = `${Math.min(0, tot - GAP).toFixed(2)}px`
    // An open card holds its place instead (*keep*): the tray stays where that puts it.
    if (keep) return keep()
    const off = lerp(pin0, 0, v)
    tray.dataset.pin = String(off)
    tray.style.transform = off ? `translateX(${off.toFixed(2)}px)` : ''
  }, done, pace?.ease)
}

/**
 * Keep the open card *p* where it is while the row changes under it: the tray moves
 * against its slot's drift, the row scrolls for what the tray cannot take, and the card
 * stands on its slot again, the same size, so only its place can change. A card the row was
 * scrolled under stands *off* its slot, at the row's end (`rowPan`): the tray, whose end that
 * is, does not move then.
 */
export function holdOpen(p: CardParts, x0: number, w: number, h: number, off?: (slot: DOMRect) => number): void {
  let dx = p.slot.getBoundingClientRect().left - x0
  if (!off && Math.abs(dx) > 0.01) pinTray(p.tray, p.tray.getBoundingClientRect().left - dx)
  dx = p.slot.getBoundingClientRect().left - x0
  if (Math.abs(dx) > 0.5 && p.strip.scrollWidth > p.strip.clientWidth) {
    const before = p.strip.scrollLeft
    p.strip.scrollLeft = before + dx
    p.slot.dataset.scroll = String(Number(p.slot.dataset.scroll ?? before) + (p.strip.scrollLeft - before))
  }
  placeOnSlot(p, w, h, off?.(p.slot.getBoundingClientRect()))
}

/**
 * A card's frame narrowed to *w* (it is *W0* wide at rest) and moved *shift* sideways: its
 * height and its content's size stay put, and the content keeps its place on the page, cut by
 * the narrowing frame (owner ruling 12-17: a withdrawn card collapses sideways, never scales).
 */
function collapseFrame(p: CardParts, W0: number, w: number, shift: number, own: boolean): void {
  if (own) p.card.style.width = `${Math.max(0, w).toFixed(2)}px`
  p.card.style.transform = Math.abs(shift) > 0.005 ? `translateX(${shift.toFixed(2)}px)` : ''
  const c = -(W0 - w) / 2
  if (p.small) Object.assign(p.small.style, { width: `${W0}px`, right: 'auto' })
  if (p.title && !p.title.style.width) p.title.style.width = `${(p.title.getBoundingClientRect().width).toFixed(2)}px`
  for (const e of [p.small, p.large, p.title]) if (e) e.style.translate = Math.abs(c) > 0.005 ? `${c.toFixed(2)}px 0px` : ''
}

/**
 * A card withdrawn from the row, at progress *e* (eased) of its leave: its frame collapses
 * sideways to nothing about the middle of the place it leaves while it fades, and the row closes
 * that place in the same frames. The slot and the gap after it shrink together (slot W0(1 - e),
 * its right margin -gap·e) and the frame sits gap·e/2 left in its slot, so the two gaps beside it
 * stay equal and every other gap is the row's: no card is drawn over another in any frame.
 */
export function withdrawFrame(p: CardParts, W0: number, gap: number, e: number): void {
  p.slot.style.width = `${(W0 * (1 - e)).toFixed(2)}px`
  p.slot.style.marginRight = `${(-gap * e).toFixed(2)}px`
  collapseFrame(p, W0, W0 * (1 - e), (-gap * e) / 2, false)
  p.card.style.opacity = leaveFade(p.card, e).toFixed(3)
}

/** The share of a leave its text takes to go when the card stands over the page above the row. */
export const LEAVE_TEXT_SHARE = 0.5
/** The card's content layer's opacity while it leaves (`TrayCard` reads it). */
export const LEAVE_TEXT_VAR = '--dc-leave-text'
/** How far a card is dimmed as one beside a phone's open card, 0 to 1 (`rowMotion` writes it, `TrayCard` and `tray.css` read it). */
export const BESIDE_VAR = '--beside'

/** Whether the card stands over the page above the row (an open card, taller than a small one). */
export const standsOver = (card: HTMLElement) => card.offsetHeight > SMALL_H + 0.5

/**
 * A leaving card's fade at its progress *e*; returns its frame's opacity. A card that stands over
 * the page above the row (the composer, the chat) lets its text go first, over its frame still
 * opaque, and only then fades the frame: no frame draws its text see-through over the page's.
 */
export function leaveFade(card: HTMLElement, e: number): number {
  const over = standsOver(card), { frame, text } = leaveFades(over, e)
  if (over) card.style.setProperty(LEAVE_TEXT_VAR, text.toFixed(3))
  return frame
}
/** That fade's two opacities, for a card that stands *over* the page or not. */
export const leaveFades = (over: boolean, e: number) => (over
  ? { frame: 1 - sm01((e - LEAVE_TEXT_SHARE) / (1 - LEAVE_TEXT_SHARE)), text: 1 - sm01(e / LEAVE_TEXT_SHARE) }
  : { frame: 1 - sm01(e), text: 1 })

/** The last card withdrawn, at progress *e*: its frame collapses sideways about its middle and fades, as the tray sinks *px* and fades with it. */
export function withdrawLastFrame(p: CardParts, W0: number, px: number, e: number, out: number = e): void {
  const w = W0 * (1 - e)
  const over = standsOver(p.card)
  collapseFrame(p, W0, w, (W0 - w) / 2, true)
  p.card.style.opacity = leaveFade(p.card, e).toFixed(3)
  // The tray goes on *out*, the progress its room under the page closes on, so the two end together;
  // under a card that stands over the page it holds until that card's text has gone.
  p.tray.style.opacity = (1 - (over ? clamp((out - LEAVE_TEXT_SHARE) / (1 - LEAVE_TEXT_SHARE), 0, 1) : out)).toFixed(3)
  p.tray.style.translate = `0 ${(px * out).toFixed(2)}px`
}

const sm01 = (x: number) => { const c = clamp(x, 0, 1); return c * c * (3 - 2 * c) }
