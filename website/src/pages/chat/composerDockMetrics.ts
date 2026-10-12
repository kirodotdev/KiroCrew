import { useCallback, useRef, useState, type RefObject } from 'react'
import { flushSync } from 'react-dom'
import { isHiddenBox } from '../../utils/hiddenBox'

/**
 * The composer dock that floats over the bottom of a transcript scroller (the
 * iOS toolbar layout): the scroller runs the full height of its pane, the
 * conversation scrolls UNDER the glass, and the scroller pays for the covered
 * strip with `paddingBottom: dockH + DOCK_CLEARANCE_PX`, measured from the dock
 * by the hook below. Shared by the main chat (`ChatPage.tsx`), the pane
 * (`components/ChatPane.tsx`: split panes and a crewmate's chat) and the crew
 * window (`pages/chat/crew-window/CrewChatWindow.tsx`), so every host places
 * the last line against the glass by the same measurement
 * (`docs/decisions/2026-10-02-chat-transcript-scrolls-under-the-composer-glass.md`).
 */

/**
 * Breathing room, in px, between the composer dock's top edge and the last line of
 * the transcript, on top of the dock's own measured height.
 *
 * The transcript scroller runs the full height of the pane and the dock floats
 * over its bottom edge (iOS toolbar layout), so the scroller's `paddingBottom` is
 * `dockH + this`: exactly the strip the dock covers, plus this margin, so the last
 * line stops clear of the glass instead of under it. There is no opaque fade band
 * between the two — the transcript scrolls under the glass and the material's own
 * blur and tint are what keep the dock legible over it. A px value and not `vh`
 * on purpose: as `2vh` the clearance tracked the viewport and the margin was one
 * pixel on a phone. ChatPage.dockClearance.test.tsx pins the wiring.
 */
export const DOCK_CLEARANCE_PX = 16

/** Top-down layout: the pane height, in px, the dock leaves uncovered under
 *  itself. The scroller's `DOCK_CLEARANCE_PX`, 40px for the jump pill that
 *  hangs under the dock (`top-full mt-2`, the same 40px the bottom layout's
 *  `-top-10` gives it), and 4rem of conversation, the room `DOCK_CARD_MAX_H`
 *  also keeps. */
export const TOP_DOWN_TRANSCRIPT_RESERVE_PX = DOCK_CLEARANCE_PX + 40 + 64

/** Top-down layout: the dock hangs from `top` and grows downward, so its
 *  `max-height` is the pane height left under that offset, less
 *  `TOP_DOWN_TRANSCRIPT_RESERVE_PX`, so an expanded queue scrolls inside the
 *  dock and the pane keeps a strip of transcript and the jump pill. The cap
 *  never goes under the composer: `TOP_DOWN_DOCK_MIN_H` is the dock's
 *  `min-height`, which wins over `max-height`. A percentage on an absolutely
 *  positioned box resolves against the pane (its containing block), not
 *  against the dock's own content. */
export const topDownDockMaxHeight = (top: number) => `calc(100% - ${top + TOP_DOWN_TRANSCRIPT_RESERVE_PX}px)`

/** Top-down layout: the dock's `top`. When the pane is shorter than its top
 *  plus the dock floor, the dock rises so its bottom edge and Send stay inside
 *  the pane, as the bottom layout keeps them (its dock is `bottom-0`). The
 *  floor is the dock's own `--chat-dock-floor`, which does not depend on `top`,
 *  so there is no measure loop. Before the first measurement the `0px` fallback
 *  leaves `top` as given. */
export function topDownDockTop(top: number): string {
  const room = `calc(100% - var(${CHAT_DOCK_FLOOR_VAR}, 0px))`
  return `min(${top}px, ${room})`
}

/** Top-down layout: the input area's children that do not shrink at the cap
 *  (the composer row, and a pane's crew chip row), summed by
 *  `useComposerDockMetrics` and published on the dock root. The box that does
 *  shrink, the cards above the composer, carries `DOCK_PRECARDS_ATTR` and is
 *  left out. As the dock's `min-height`, the sum keeps the composer inside the
 *  measured box, so `dockH`, the scroller's padding and the jump pill under
 *  the dock all clear it, however short the pane. Unset (before the first
 *  measurement, and in the bottom layout) the `var()` is invalid and the
 *  property falls back to its initial value, no floor. */
export const CHAT_DOCK_FLOOR_VAR = '--chat-dock-floor'
export const DOCK_PRECARDS_ATTR = 'data-dock-precards'
export const TOP_DOWN_DOCK_MIN_H = `var(${CHAT_DOCK_FLOOR_VAR})`

/**
 * A callback ref that marks a `dock-inert` scroll box while it overflows
 * (`data-overflowing`, read by the `.dock-inert` rule in liquid-glass.css). The
 * box passes input through, which also drops its own scrollbar as a hit
 * target, so the mark gives the scrollbar back for exactly that stretch.
 * Observes the box AND its children: a box held at the dock's cap keeps its
 * height while its content grows, so only a child resizing, or a child
 * mounting or unmounting, says that it crossed into overflow. `on` false (the
 * bottom layout, where the box is not a scroll box) attaches nothing and
 * leaves no mark.
 */
export function useDockOverflowMark(on: boolean) {
  const stopRef = useRef<(() => void) | null>(null)
  return useCallback((el: HTMLElement | null) => {
    stopRef.current?.()
    stopRef.current = null
    if (!el) return
    if (!on || typeof ResizeObserver === 'undefined') { delete el.dataset.overflowing; return }
    stopRef.current = attachDockOverflowMark(el)
  }, [on])
}

/** The observers behind `useDockOverflowMark`, for a host that owns its own
 *  callback ref (the chat page's status band). Needs `ResizeObserver`; returns
 *  the function that stops both observers. */
export function attachDockOverflowMark(el: HTMLElement): () => void {
  const mark = () => { el.dataset.overflowing = el.scrollHeight > el.clientHeight ? 'true' : 'false' }
  const ro = new ResizeObserver(mark)
  ro.observe(el)
  for (const child of Array.from(el.children)) ro.observe(child)
  const mo = typeof MutationObserver === 'undefined' ? null : new MutationObserver(records => {
    for (const r of records) {
      for (const n of Array.from(r.addedNodes)) if (n instanceof Element) ro.observe(n)
      for (const n of Array.from(r.removedNodes)) if (n instanceof Element) ro.unobserve(n)
    }
    // A removed child resizes nothing that is still observed.
    mark()
  })
  mo?.observe(el, { childList: true })
  return () => { ro.disconnect(); mo?.disconnect() }
}

/**
 * A card in the dock that has to leave the conversation in view, and stay
 * inside a short pane (one half of a stacked split), marks itself with
 * `DOCK_CARD_ATTR` and takes
 * `DOCK_CARD_MAX_H`. The hook below publishes the two numbers that cap reads,
 * as CSS variables on the dock root: the pane's height, and the height of
 * everything in the dock other than the card. The cap is the smaller of two
 * heights: half the window, and what the pane has left after the rest of the
 * dock and 4rem kept for the conversation. In a pane as tall as the window the
 * first one binds, so the card leaves the conversation in view; in a short
 * pane the second does. Where no dock root sets the variables, the second
 * falls back to the small viewport height and a composer of 7rem.
 * It stays a literal so Tailwind reads it from source.
 *
 * shortcut: the card never goes under 6rem, the room its buttons and one line
 * need. When the rest of the dock alone leaves less than that, the dock is
 * taller than the pane; fixing that means capping the dock itself in every host.
 */
export const CHAT_PANE_HEIGHT_VAR = '--chat-pane-h'
export const CHAT_DOCK_REST_VAR = '--chat-dock-rest'
export const DOCK_CARD_ATTR = 'data-dock-card'
export const DOCK_CARD_MAX_H = 'max-h-[max(6rem,min(50svh,calc(var(--chat-pane-h,100svh)_-_var(--chat-dock-rest,7rem)_-_4rem)))]'

/**
 * The dock's measured height and scrollbar gutter, plus the composer box ref
 * (the quote flight's target). It sets `CHAT_PANE_HEIGHT_VAR` and
 * `CHAT_DOCK_REST_VAR` on the dock root from the same measurement, and in the
 * top-down layout (`topDown`) also `CHAT_DOCK_FLOOR_VAR`, read from the input
 * area (`inputAreaRef`). The bottom layout sets no floor and watches nothing
 * more.
 */
export function useComposerDockMetrics(scrollerRef: RefObject<HTMLDivElement | null>, topDown = false) {
  const inputAreaRef = useRef<HTMLDivElement>(null)
  // The composer dock floats over the bottom of the transcript scroller, so the
  // scroller has to be told how much of its bottom edge is covered. Measured
  // rather than summed from parts: the dock's height is whatever the status
  // stack, the follow-up chips, the approval bar and the composer's own growth
  // add up to at this instant, and every one of those changes independently.
  // A callback ref, not a mount effect: the dock lives inside the pane's
  // conditional branch, so a `[]` effect can run before it exists and never
  // look again. The ref fires in the commit phase each time the box mounts or
  // unmounts, and its synchronous setState lands before paint — the first
  // painted frame already carries the right padding, where an effect-timed
  // measurement paints one frame with the last line under the glass, then jumps.
  const [dockH, setDockH] = useState(0)
  // The scroller reserves a `scrollbar-gutter: stable` column on its right, and
  // its rows are centred in the content box that EXCLUDES that column. The dock
  // is inset by the same width, so its column lines up with the transcript's and
  // the thumb stays uncovered down to the pane's bottom edge. Measured, not the
  // 6px the stylesheet asks for: an engine that ignores `::-webkit-scrollbar`
  // reserves its own width.
  const [dockGutter, setDockGutter] = useState(0)
  const dockObserverRef = useRef<ResizeObserver | null>(null)
  const floorMutationRef = useRef<MutationObserver | null>(null)
  const dockFrameRef = useRef(0)
  const scrollerFrameRef = useRef(0)
  const dockRef = useCallback((el: HTMLDivElement | null) => {
    dockObserverRef.current?.disconnect()
    dockObserverRef.current = null
    floorMutationRef.current?.disconnect()
    floorMutationRef.current = null
    cancelAnimationFrame(dockFrameRef.current)
    cancelAnimationFrame(scrollerFrameRef.current)
    if (!el) { setDockH(0); setDockGutter(0); return }
    // A switch back to the bottom layout leaves no top-down floor behind.
    if (!topDown) el.style.removeProperty(CHAT_DOCK_FLOOR_VAR)
    // The card the observer watches, found at measure time: a card that swaps
    // height with a sibling in one frame leaves the dock's own box unchanged.
    let watchedCard: Element | null = null
    // Top-down: the input area's children the observer watches. At the cap a
    // growing composer leaves the dock's box unchanged, so only the child
    // itself says that the floor moved.
    let watchedRows = new Set<Element>()
    let watchedArea: Element | null = null
    // The scroller the observer watches, found at measure time: the top-down
    // layout mounts the dock before the scroller (ComposerFocusOrder), so the
    // scroller's ref is still empty when this callback runs.
    let watchedScroller: Element | null = null
    // The variables as last handed to a frame, so an unchanged measurement writes nothing.
    let published = ''
    const measure = () => {
      setDockH(el.offsetHeight)
      const sc = scrollerRef.current
      setDockGutter(sc ? Math.max(0, sc.offsetWidth - sc.clientWidth) : 0)
      // The pane is the smaller of the scroller and the box the dock floats
      // in: a dock taller than the pane pads the scroller's own box past the
      // pane. That box is read and not watched, because observing an ancestor
      // from inside a delivery makes the browser report a resize-loop error.
      const heights = [sc?.clientHeight ?? 0, el.offsetParent?.clientHeight ?? 0].filter(h => h > 0)
      const pane = heights.length ? `${Math.min(...heights)}px` : ''
      const card = el.querySelector<HTMLElement>(`[${DOCK_CARD_ATTR}]`)
      const rest = `${Math.max(0, el.offsetHeight - (card?.offsetHeight ?? 0))}px`
      // Top-down: what the input area cannot give up at the cap.
      const area = topDown ? inputAreaRef.current : null
      const rows = area ? Array.from(area.children).filter(c => !c.hasAttribute(DOCK_PRECARDS_ATTR)) : []
      const floor = area ? `${rows.reduce((h, c) => h + (c instanceof HTMLElement ? c.offsetHeight : 0), 0)}px` : ''
      const key = topDown ? `${pane} ${rest} ${floor}` : `${pane} ${rest}`
      if (key !== published) {
        published = key
        // Written on the next frame, never inside the observer's callback: the
        // write resizes the card and the dock this observer watches, and the
        // browser reports the second delivery it then owes in one frame as a
        // resize-loop error.
        cancelAnimationFrame(dockFrameRef.current)
        dockFrameRef.current = requestAnimationFrame(() => {
          if (pane) el.style.setProperty(CHAT_PANE_HEIGHT_VAR, pane)
          else el.style.removeProperty(CHAT_PANE_HEIGHT_VAR)
          el.style.setProperty(CHAT_DOCK_REST_VAR, rest)
          if (floor) el.style.setProperty(CHAT_DOCK_FLOOR_VAR, floor)
          else if (topDown) el.style.removeProperty(CHAT_DOCK_FLOOR_VAR)
        })
      }
      if (card !== watchedCard) {
        if (watchedCard) dockObserverRef.current?.unobserve(watchedCard)
        if (card) dockObserverRef.current?.observe(card)
        watchedCard = card
      }
      // The scroller and the rows are recorded before `observe()`: an observer
      // that delivers from inside `observe()` runs `measure` again, and that run
      // must find them already watched.
      if (sc !== watchedScroller) {
        const prevScroller = watchedScroller
        watchedScroller = sc
        if (prevScroller) dockObserverRef.current?.unobserve(prevScroller)
        // Observed in the next frame, outside this delivery: the scroller is
        // not deeper than the dock, and a delivery skips a target it starts
        // to watch at that depth, which makes the browser report a
        // resize-loop error.
        cancelAnimationFrame(scrollerFrameRef.current)
        if (sc) scrollerFrameRef.current = requestAnimationFrame(() => dockObserverRef.current?.observe(sc))
      }
      if (topDown) {
        const next = new Set<Element>(rows)
        const prevRows = watchedRows
        watchedRows = next
        for (const c of prevRows) if (!next.has(c)) dockObserverRef.current?.unobserve(c)
        for (const c of next) if (!prevRows.has(c)) dockObserverRef.current?.observe(c)
        // A row that mounts or unmounts at the cap resizes nothing watched.
        if (area !== watchedArea) {
          floorMutationRef.current?.disconnect()
          floorMutationRef.current = null
          if (area && typeof MutationObserver !== 'undefined') {
            // Hidden, as for the resize observer below: nothing is read.
            floorMutationRef.current = new MutationObserver(() => { if (!isHiddenBox(el)) measure() })
            floorMutationRef.current.observe(area, { childList: true })
          }
          watchedArea = area
        }
      }
    }
    if (typeof ResizeObserver === 'undefined') { measure(); return }
    // The first measurement comes from the observer's first delivery, which
    // runs after the frame's layout and before its paint. Reading
    // `offsetHeight` here instead would force a layout of the whole page
    // inside the commit that mounts the dock (opening a session). `flushSync`
    // commits that first measurement before the paint, so the first painted
    // frame still carries the right padding.
    let first = true
    const ro = new ResizeObserver(() => {
      // Nothing is read while the page is hidden: the transcript, the dock and a
      // capped card come back with the sizes they had.
      if (isHiddenBox(el)) return
      if (first) { first = false; flushSync(measure); return }
      measure()
    })
    // Set before the first delivery, which is when `measure` starts watching a card.
    dockObserverRef.current = ro
    ro.observe(el)
    // The gutter is the scroller's own reserved column, so watch the scroller
    // too: an engine with overlay scrollbars changes that width without the
    // dock resizing. A scroller that mounts after the dock is picked up by the
    // first measurement (`watchedScroller`).
    watchedScroller = scrollerRef.current
    if (watchedScroller) ro.observe(watchedScroller)
  }, [scrollerRef, topDown])
  return { inputAreaRef, dockH, dockGutter, dockRef }
}
