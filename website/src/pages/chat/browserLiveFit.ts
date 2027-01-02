import { useLayoutEffect, useState, type CSSProperties, type RefObject } from 'react'

import type { FrameSize } from '../../hooks/useBrowserLive.input'
import { coveredHeight, visibleHeight } from '../../utils/keyboardCover'
import { overlayInset, overlayScope, topOverlays } from './browserLiveClearance'

/**
 * Fit the live-browser frame inside the part of the chat the person can see.
 *
 * The frame box takes the frame's own aspect ratio, is as wide as the chat
 * column, and is never taller than the transcript's visible height minus the
 * card's own chrome (header, notices, loop line) and minus the part of the
 * transcript the title row and the pinned-prompt banner cover
 * (`browserLiveClearance.overlayInset`) or the scroller's own top padding keeps
 * clear, whichever is larger, so the grown card's header is never under that banner.
 * When the height cap bites, the box narrows to keep the ratio and centres, so the whole page shows at
 * once with no inner or outer scroll. The canvas inside still draws with
 * `object-fit: contain`, so takeover input keeps mapping from the drawn rect
 * (`drawnRect` in `useBrowserLive.input`) whatever the box ends up being.
 */

/** Before the first frame: the 16:10 the card always used. */
export const DEFAULT_FRAME: FrameSize = { w: 16, h: 10 }
/** The shortest frame worth showing; below this the card scrolls instead. */
export const MIN_FRAME_PX = 160
/** How far content under the card may shrink the frame: a smaller picture cannot be read,
 *  and the card would not fit above a long reply at that size either. */
export const MIN_FRAME_SHARE = 0.6
/** Room left above and below the card inside the transcript. */
export const FIT_MARGIN_PX = 16
/** The CSS fallback when no scrolling ancestor can be measured. */
export const FALLBACK_MAX_HEIGHT = 'calc(100dvh - 280px)'

/** The frame box's inline style for a frame size and a height cap. */
export function frameBoxStyle(frame: FrameSize | null, maxHeight: number | null): CSSProperties {
  const f = frame && frame.w > 0 && frame.h > 0 ? frame : DEFAULT_FRAME
  const ratio = f.w / f.h
  const cap = maxHeight === null ? FALLBACK_MAX_HEIGHT : `${maxHeight}px`
  return {
    aspectRatio: `${f.w} / ${f.h}`,
    // Width-bound to the column, then narrowed so height = width / ratio <= cap.
    width: '100%',
    maxWidth: `calc(${cap} * ${ratio.toFixed(6)})`,
    maxHeight: cap,
    marginInline: 'auto',
  }
}

/** The chat's scroller, laid out or not: a card can mount in a hidden pane, and its fit
 *  is read once the pane shows. */
function scrollParent(el: HTMLElement | null): HTMLElement | null {
  let n = el?.parentElement ?? null
  while (n) {
    const oy = getComputedStyle(n).overflowY
    if (oy === 'auto' || oy === 'scroll') return n
    n = n.parentElement
  }
  return null
}

/**
 * How much of the scroller's content lies under `card`, in px: the rows after it, down
 * to the lowest of the scroller's own children, plus the scroller's bottom padding (the
 * strip the composer dock covers, and its clearance). 0 when nothing is under it.
 *
 * The card's bottom is read from its row (`LiveCardRow`, whose last child it is), never
 * from the card: the card's layout spring transforms it while it moves, a rect holds
 * that transform, and a cap taken from it would move the card again.
 */
export function contentBelow(scroller: HTMLElement, card: HTMLElement): number {
  const row = card.parentElement ?? card
  const cardBottom = row.getBoundingClientRect().bottom - (Number.parseFloat(getComputedStyle(row).paddingBottom) || 0)
  let end = cardBottom
  for (const child of Array.from(scroller.children)) end = Math.max(end, child.getBoundingClientRect().bottom)
  const pad = Number.parseFloat(getComputedStyle(scroller).paddingBottom) || 0
  return Math.max(0, Math.ceil(end - cardBottom + pad))
}

/** What `useFrameFit` leaves room for besides the card's own chrome. */
export interface FrameFitOptions {
  /** Also the content under the card (`contentBelow`), down to `MIN_FRAME_SHARE` of the
   *  height the frame has with nothing there. Until then the whole card shows above the
   *  rows that follow it while the chat follows its tail, and a header sticky at
   *  `topInset` covers none of the frame; past it the card scrolls away with the chat. */
  fitBelow?: boolean
  /** Whether the card draws its root this render (default true). A card that draws
   *  nothing for a while and then its root again is measured on the new root. */
  shown?: boolean
}

/** The frame box's height cap, and where a sticky header stops under the overlay. */
export interface FrameFit {
  /** The most the frame box's height may be, or null when nothing can be measured. Never
   *  below `MIN_FRAME_PX`, nor below `MIN_FRAME_SHARE` of its height with nothing under
   *  the card: with less room than that the card scrolls. */
  maxHeight: number | null
  /** The `top` (px) a header sticky in the chat's scroller takes to stop right under the
   *  transcript's top overlay. Sticky counts from inside the scroller's top padding, so
   *  this is how far the overlay reaches past that padding, 0 when it does not. */
  topInset: number
}

/** What `fitFrame` decides from, in px. All but `overlay` are layout sizes, which an
 *  animation of the card does not move. */
export interface FitReading {
  /** The scroller's visible height; 0 while it is not laid out. */
  view: number
  /** The scroller's top padding: the room a host keeps for a band of its own over the
   *  transcript (a crewmate's name row, which is no marked overlay). */
  padding: number
  /** How far the transcript's top overlay reaches into the scroller (`overlayInset`). */
  overlay: number
  /** `overlay` plus the gap a card keeps from it; 0 with no overlay. */
  overlayClear: number
  /** The content the frame leaves room for under the card (`contentBelow`), or 0. */
  below: number
  /** The card's own height without the frame box: header, notices, caption. */
  chrome: number
}

const UNMEASURED: FrameFit = { maxHeight: null, topInset: 0 }

/** The fit for one reading. "No room left", however far past none, is the floor; only a
 *  scroller with no height is unmeasured. The more is under the card the lower the cap,
 *  down to the floor, and never higher again. */
export function fitFrame(r: FitReading): FrameFit {
  if (!(r.view > 0)) return UNMEASURED
  const full = r.view - Math.max(r.overlayClear, r.padding) - r.chrome - FIT_MARGIN_PX
  const maxHeight = Math.max(MIN_FRAME_PX, Math.floor(MIN_FRAME_SHARE * full), Math.floor(full - r.below))
  return { maxHeight, topInset: Math.max(0, r.overlay - r.padding) }
}

function readFit(scroller: HTMLElement, card: HTMLElement, box: HTMLElement, fitBelow: boolean): FitReading {
  return {
    view: visibleHeight(scroller),
    padding: Number.parseFloat(getComputedStyle(scroller).paddingTop) || 0,
    overlay: overlayInset(scroller, 0),
    overlayClear: overlayInset(scroller),
    below: fitBelow ? Math.max(0, contentBelow(scroller, card) - coveredHeight(scroller)) : 0,
    // Layout heights: a rect would hold the card's layout spring (see `contentBelow`).
    chrome: card.offsetHeight - box.offsetHeight,
  }
}

/**
 * The frame box's height cap and the sticky header's `top`, kept current as the transcript
 * or the card resizes (a phone rotating, the composer growing, a notice appearing)
 * and as it scrolls. `cardRef` is the card's root; `boxRef` the frame box inside it.
 * With `fitBelow` the cap also leaves room for the content under the card, re-fit as
 * that content grows or shrinks.
 */
export function useFrameFit(cardRef: RefObject<HTMLElement>, boxRef: RefObject<HTMLElement>, options: FrameFitOptions = {}): FrameFit {
  const [fit, setFit] = useState<FrameFit>(UNMEASURED)
  const fitBelow = options.fitBelow === true
  const shown = options.shown !== false
  useLayoutEffect(() => {
    const card = cardRef.current
    const box = boxRef.current
    if (!card || !box) return
    const scroller = scrollParent(card)
    if (!scroller) return
    const measure = () => {
      const { maxHeight, topInset } = fitFrame(readFit(scroller, card, box, fitBelow))
      setFit(prev => (prev.maxHeight === maxHeight && prev.topInset === topInset ? prev : { maxHeight, topInset }))
    }
    measure()
    // The pinned-prompt banner comes and goes as the transcript scrolls (it pins
    // the prompt that has scrolled out of view), so a scroll re-fits too, once a frame.
    let raf = 0
    const nextFrame = () => {
      // The newest ask wins: cancel the frame asked for before, ask again.
      cancelAnimationFrame(raf)
      raf = requestAnimationFrame(() => { raf = 0; measure() })
    }
    scroller.addEventListener('scroll', nextFrame, { passive: true })
    const ro = typeof ResizeObserver === 'function' ? new ResizeObserver(measure) : null
    ro?.observe(scroller)
    ro?.observe(card)
    // The banner grows and shrinks (a longer prompt, its fold): re-fit with it.
    for (const el of topOverlays(overlayScope(scroller))) ro?.observe(el)
    // The rows under the card grow as the turn streams, and come and go: re-fit with them.
    const watchRows = () => { for (const child of Array.from(scroller.children)) ro?.observe(child) }
    const rows = fitBelow ? new MutationObserver(() => { watchRows(); nextFrame() }) : null
    if (fitBelow) watchRows()
    rows?.observe(scroller, { childList: true })
    return () => {
      scroller.removeEventListener('scroll', nextFrame)
      cancelAnimationFrame(raf)
      ro?.disconnect()
      rows?.disconnect()
    }
  }, [cardRef, boxRef, fitBelow, shown])
  return fit
}

/** The frame box's height cap alone (`useFrameFit`). */
export function useFrameMaxHeight(cardRef: RefObject<HTMLElement>, boxRef: RefObject<HTMLElement>): number | null {
  return useFrameFit(cardRef, boxRef).maxHeight
}
