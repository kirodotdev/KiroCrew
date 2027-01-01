import type { CSSProperties } from 'react'
import { EDGE_FADE_PX, ROW_BLEED_PX } from './constants'
import { drawLiftShadows, dropLiftShadows } from './liftShadows'
import { FADE_TRANSITION, endCut, fadeImage } from './trayPaint'

/**
 * The row's end fades, as a mask on a box around the row (`rowMaskBox`): a cut end's bleed is
 * hidden and the next `EDGE_FADE_PX` fade in, over everything the row clips (a cut card's Bot
 * above it, the ring and shadow a card draws outside its box), so the tray's own plate shows
 * there whatever its colour and translucency. Each end eases through `--tray-fade-l` /
 * `--tray-fade-r` (registered in index.css).
 *
 * A mask hides everything outside its element's box, and a card lifted over the row (open,
 * opening, closing, holding its done face) stands above it, so the box reaches past the row on
 * every side as far as such a card and its shadow can (`MASK_ABOVE` over the open card's room,
 * `MASK_SIDE` beside it and what it reaches past a short row (`openFit`), the whole page's width on a phone, whose open card is centred on the
 * page, and `MASK_BELOW`). The reach beside an end shows what that end does: all of it while
 * the end is not cut, none while it is. A lifted card is drawn whole through the ends, as it
 * stands above their fades (`liftHoles`), trimmed only where it trims itself, and the cards it
 * passes stay faded under it. Its ring and shadow, which fall on those cards, are drawn outside
 * the mask (`liftShadows`), so the fades never cut them. A phone's row of open faces is drawn
 * whole too, so while one stands in it there is nothing to fade and no mask (`drawRowMask`).
 */
export const MASK_ABOVE = 64
export const MASK_SIDE = 64
export const MASK_BELOW = 56

/** The box around the row that carries its mask: laid out as the row is, reaching past it. */
export function rowMaskBox(fade: { l: boolean; r: boolean }, room: number, side: number = MASK_SIDE): CSSProperties {
  const top = Math.ceil(room) + MASK_ABOVE
  return {
    ['--mask-side' as string]: `${side}px`,
    ['--tray-fade-l' as string]: fade.l ? 1 : 0, ['--tray-fade-r' as string]: fade.r ? 1 : 0,
    transition: FADE_TRANSITION,
    padding: `${top}px ${side}px ${MASK_BELOW}px`, margin: `-${top}px -${side}px -${MASK_BELOW}px`,
    // Its reach takes no taps: the page above and the tray's controls beside stay in reach.
    pointerEvents: 'none',
  }
}

/** Where a lifted card is drawn, from the mask box's top-left corner: *w* wide, *h* down to its bottom. */
export interface Hole { x: number; w: number; h: number }

/**
 * The mask with *holes*, for a box reaching *side* past the row: each a band from the box's top to
 * the card's bottom, over the ends' fade.
 */
export function rowMask(holes: readonly Hole[], side: number = MASK_SIDE): { image: string; size: string; position: string } {
  // The row stands a bleed past the box's content on each side (its negative margins), so the
  // row's bleed ends where the box's content does, *side* in from the box's edge.
  const a = side - ROW_BLEED_PX + ROW_BLEED_PX, b = a + EDGE_FADE_PX
  const fade = fadeImage(endCut('--tray-fade-l'), endCut('--tray-fade-r'), a, b)
  const px = (v: number) => `${v.toFixed(2)}px`
  return {
    image: [...holes.map(() => 'linear-gradient(black, black)'), fade].join(', '),
    size: [...holes.map(h => `${px(h.w)} ${px(h.h)}`), '100% 100%'].join(', '),
    position: [...holes.map(h => `${px(h.x)} 0px`), '0px 0px'].join(', '),
  }
}

/** The px of an `inset(top right bottom left)` clip, or null. */
function insetOf(clip: string): number[] | null {
  const m = /^inset\(([^)]*)\)/.exec(clip)
  if (!m) return null
  const v = m[1].trim().split(/\s+/).map(parseFloat)
  return v.length === 4 && v.every(Number.isFinite) ? v : null
}

/** A card lifted over the row this frame: its cover drawn at *R* on the page, shown from *l* to *r* (its own clip's cut). */
export interface Lift { card: HTMLElement; cover: HTMLElement | null; R: DOMRect; l: number; r: number }

const cardsOf = (strip: HTMLElement) => [...strip.querySelectorAll<HTMLElement>('[data-testid=decision-card]')]

/** Whether the row draws *c* laid out on its own, out of the resting row: told by what is written on it, with nothing of the page read. */
const laidOnItsOwn = ({ style: s }: HTMLElement) => s.position === 'absolute' && s.visibility !== 'hidden' && s.opacity !== '0'

/**
 * The cards of a wide page lifted over *strip* (laid out on their own, above the resting cards), each where its
 * cover is drawn this frame, cut where its own clip cuts it (at the row's end it passes), lowest
 * first: the higher z-index above, the later card above at the same one, as the row paints them.
 * Only a card standing above the row (open, opening, closing, holding its done face) is one; a
 * card a withdrawal narrows stays under the fades, as a resting card does.
 */
export function liftedCards(strip: HTMLElement): Lift[] {
  const out: { k: Lift; z: number; i: number }[] = []
  for (const c of cardsOf(strip)) {
    const st = c.style, z = parseInt(st.zIndex, 10) || 0
    if (!laidOnItsOwn(c) || z < 2) continue
    const cover = c.querySelector<HTMLElement>('[data-card-cover]')
    const R = (cover ?? c).getBoundingClientRect()
    let l = R.left, r = R.right
    const cut = insetOf(st.clipPath)
    if (cut) {
      const C = c.getBoundingClientRect()
      l = Math.max(l, C.left + cut[3])
      r = Math.min(r, C.right - cut[1])
    }
    if (r > l) out.push({ k: { card: c, cover, R, l, r }, z, i: out.length })
  }
  return out.sort((a, b) => a.z - b.z || a.i - b.i).map(o => o.k)
}

/** Where each of *lifts* is drawn through the fades, from the mask box's top-left corner *B*: with the ring
 * around it (`liftShadows`), as a hole of its own size may be put on the screen's pixels short of its edge. */
export function liftHoles(B: DOMRect, lifts: readonly Lift[]): Hole[] {
  return lifts.map(k => ({ x: k.l - 1 - B.left, w: k.r - k.l + 2, h: k.R.bottom + 1 - B.top }))
}

const drawn = new WeakMap<HTMLElement, string>()

/** No mask on *box* and no shadows over it, until `drawRowMask` draws one: its cards fly off over the page (`realCard`) or are a phone's open faces, each with its own ring and shadow. */
export function noRowMask(box: HTMLElement): void {
  dropLiftShadows(box)
  if (drawn.get(box) === 'none') return
  drawn.set(box, 'none')
  for (const pre of ['', '-webkit-']) box.style.setProperty(`${pre}mask-image`, 'none')
}

/**
 * Draw *box*'s mask for the cards lifted over *strip* now, written only when it changed, and their
 * shadows over the row, outside the mask (`drawLiftShadows`). A *phone*'s row of open faces takes
 * neither: every card in it is drawn whole, and a mask that follows them has each card under it
 * painted again in every frame it moves, whatever layer the card has (`tray.css`). Nor is its
 * layout read: this runs right after the row is written, so a read would lay the page out again.
 */
export function drawRowMask(box: HTMLElement, strip: HTMLElement, phone = false): void {
  if (phone && cardsOf(strip).some(laidOnItsOwn)) { noRowMask(box); return }
  const lifts = phone ? [] : liftedCards(strip)
  const B = box.getBoundingClientRect()
  const side = parseFloat(box.style.getPropertyValue('--mask-side')) || MASK_SIDE
  drawLiftShadows(box, B, lifts, side)
  const m = rowMask(liftHoles(B, lifts), side)
  const key = `${m.image}|${m.size}|${m.position}`
  if (drawn.get(box) === key) return
  drawn.set(box, key)
  const s = box.style
  for (const pre of ['', '-webkit-']) {
    s.setProperty(`${pre}mask-image`, m.image)
    s.setProperty(`${pre}mask-size`, m.size)
    s.setProperty(`${pre}mask-position`, m.position)
    s.setProperty(`${pre}mask-repeat`, 'no-repeat')
  }
}
