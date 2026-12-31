import { useCallback, useRef, useState, type RefObject } from 'react'
import { flushSync } from 'react-dom'
import { HEIGHT_REST_MS, afterQuiet } from '../../utils/afterQuiet'
import { isHiddenBox } from '../../utils/hiddenBox'
import { TRANSCRIPT_BACKDROP_ATTR } from './TranscriptBackdrop'

/** The welcome screen's TranscriptBackdrop in the chat viewport the dock `el`
 *  floats in, or null (a transcript is up, or the host has no welcome hero). */
function transcriptBackdropOf(el: HTMLElement): HTMLElement | null {
  return el.closest('[data-keyboard-chat-viewport]')?.querySelector<HTMLElement>(`[${TRANSCRIPT_BACKDROP_ATTR}]`) ?? null
}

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
 * `CHAT_DOCK_REST_VAR` on the dock root from the same measurement.
 */
export function useComposerDockMetrics(scrollerRef: RefObject<HTMLDivElement | null>) {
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
  const dockFrameRef = useRef(0)
  const restedRef = useRef(afterQuiet(HEIGHT_REST_MS))
  const dockRef = useCallback((el: HTMLDivElement | null) => {
    dockObserverRef.current?.disconnect()
    dockObserverRef.current = null
    cancelAnimationFrame(dockFrameRef.current)
    restedRef.current.cancel()
    if (!el) { setDockH(0); setDockGutter(0); return }
    // The card the observer watches, found at measure time: a card that swaps
    // height with a sibling in one frame leaves the dock's own box unchanged.
    let watchedCard: Element | null = null
    // The two variables as last handed to a frame, so an unchanged measurement writes nothing.
    let published = ''
    const measure = () => {
      setDockH(el.offsetHeight)
      // With no transcript yet (the welcome screen), the gutter is the
      // backdrop's: it reserves the scroller's column so a theme's art keeps
      // its place, and the dock must stay inset by the same width or the
      // composer sits half a gutter off that art until the first message.
      const sc = scrollerRef.current ?? transcriptBackdropOf(el)
      setDockGutter(sc ? Math.max(0, sc.offsetWidth - sc.clientWidth) : 0)
      // The pane is the smaller of the scroller and the box the dock floats
      // in: a dock taller than the pane pads the scroller's own box past the
      // pane. That box is read and not watched, because observing an ancestor
      // from inside a delivery makes the browser report a resize-loop error.
      const heights = [sc?.clientHeight ?? 0, el.offsetParent?.clientHeight ?? 0].filter(h => h > 0)
      const pane = heights.length ? `${Math.min(...heights)}px` : ''
      const card = el.querySelector<HTMLElement>(`[${DOCK_CARD_ATTR}]`)
      const rest = `${Math.max(0, el.offsetHeight - (card?.offsetHeight ?? 0))}px`
      // A card that has just come reads them now, also when the last measurement is still waiting to be written.
      if (`${pane} ${rest}` !== published || (card && card !== watchedCard)) {
        published = `${pane} ${rest}`
        // Written on the next frame, never inside the observer's callback: the
        // write resizes the card and the dock this observer watches, and the
        // browser reports the second delivery it then owes in one frame as a
        // resize-loop error.
        cancelAnimationFrame(dockFrameRef.current)
        restedRef.current.cancel()
        const write = () => {
          if (pane) el.style.setProperty(CHAT_PANE_HEIGHT_VAR, pane)
          else el.style.removeProperty(CHAT_PANE_HEIGHT_VAR)
          el.style.setProperty(CHAT_DOCK_REST_VAR, rest)
        }
        // Everything in the dock inherits the two, so a write restyles all of it, and a pane
        // that opens or closes over some frames asks for one on each. With no card there to
        // read them, only the height the pane comes to rest at is written.
        if (card || !el.style.getPropertyValue(CHAT_DOCK_REST_VAR)) dockFrameRef.current = requestAnimationFrame(write)
        else restedRef.current.ask(write)
      }
      if (card !== watchedCard) {
        if (watchedCard) dockObserverRef.current?.unobserve(watchedCard)
        if (card) dockObserverRef.current?.observe(card)
        watchedCard = card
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
    // dock resizing.
    if (scrollerRef.current) ro.observe(scrollerRef.current)
    else { const backdrop = transcriptBackdropOf(el); if (backdrop) ro.observe(backdrop) }
  }, [scrollerRef])
  return { inputAreaRef, dockH, dockGutter, dockRef }
}
