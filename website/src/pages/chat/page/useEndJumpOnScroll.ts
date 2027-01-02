import { useCallback, useEffect, useRef } from 'react'

import { attachUserScrollIntent } from '../../../utils/searchScroll'

/**
 * How far the reader's own scroll input must travel, within one gesture, to end
 * a waiting jump. Below it the input is a nudge (trackpad jitter, a touch that
 * moves a few px, a resting finger) and the jump goes on. A wheel notch, a trackpad scroll that moves the
 * page, and a deliberate swipe or flick each travel more than that within
 * their first few events.
 */
export const JUMP_CANCEL_SCROLL_PX = 48
/** Input this far apart starts a new gesture, so slow drift never adds up. A
 *  new touch starts one too: two short drags are two gestures. */
export const JUMP_CANCEL_GESTURE_GAP_MS = 400

/** Every key pressed in one of these types or moves the caret, and scrolls nothing. */
const KEY_TARGET_FIELDS = 'input, textarea, select, [contenteditable=""], [contenteditable="true"], [contenteditable="plaintext-only"], [role="textbox"]'
/** Space on one of these presses it and scrolls nothing; Page Down still scrolls. */
const KEY_TARGET_BUTTONS = 'button, [href], [role="button"]'
const keyScrollsNothing = (e: KeyboardEvent): boolean => {
  if (!(e.target instanceof Element)) return false
  if (e.target.closest(KEY_TARGET_FIELDS)) return true
  return (e.key === ' ' || e.key === 'Spacebar') && !!e.target.closest(KEY_TARGET_BUTTONS)
}

/**
 * One gesture's scroll travel toward ending a waiting jump. `feed(px)` adds
 * one input's travel and says whether the jump should end; an input with no
 * size (a scroll key, a scrollbar grab, a line-mode wheel) is deliberate and
 * ends it at once. `reset()` forgets the gesture.
 */
function useNudgeGate() {
  const gate = useRef({ sum: 0, at: 0 })
  const feed = useCallback((px: number | undefined): boolean => {
    if (px === undefined) return true
    const now = Date.now()
    const g = gate.current
    if (now - g.at > JUMP_CANCEL_GESTURE_GAP_MS) g.sum = 0
    g.at = now
    g.sum += Math.abs(px)
    return g.sum >= JUMP_CANCEL_SCROLL_PX
  }, [])
  const reset = useCallback(() => { gate.current = { sum: 0, at: 0 } }, [])
  return { feed, reset }
}

/**
 * While a jump to a message waits on older pages (`active`), the reader's own
 * scroll on the transcript ends it (`end`) once it is more than a nudge
 * (`JUMP_CANCEL_SCROLL_PX` within one gesture). Only input with a direction
 * counts (a wheel, a touch drag, a scroll key, a scrollbar grab): a tap on a row
 * moves nothing and leaves the jump alone. A scroll the jump itself writes
 * fires no such input, so it never ends its own jump. `scroller` is the live
 * element (`useTranscriptWidth`'s `scroller`), not a ref: a chat restored in a
 * new pane (Split View closed) mounts a new scroller while the jump still
 * waits, and the listeners move to it.
 */
export function useEndJumpOnScroll(active: boolean, scroller: HTMLElement | null, end: () => void): void {
  const { feed, reset } = useNudgeGate()
  useEffect(() => {
    if (!active) return
    reset()
    // Two inputs reach the shared intent reporter but move no scroll, so they
    // must not end the jump: Ctrl+wheel, the browser's zoom gesture (trackpad
    // pinch-zoom arrives as the same event), which the pinned card leaves alone
    // too; and a key a control in a row takes for itself (Space on a button,
    // any key in a field). The reporter passes no
    // event, so the last input's kind is read here, in the capture phase, before
    // that reporter runs. A new touch also starts a new gesture's count.
    let skip = false
    const onWheel = (e: WheelEvent) => { skip = e.ctrlKey }
    const onKey = (e: KeyboardEvent) => { skip = keyScrollsNothing(e) }
    const onPointer = () => { skip = false }
    const onTouch = () => { skip = false; reset() }
    const opts = { capture: true, passive: true }
    window.addEventListener('wheel', onWheel, opts)
    window.addEventListener('keydown', onKey, opts)
    window.addEventListener('pointerdown', onPointer, opts)
    window.addEventListener('touchstart', onTouch, opts)
    const detach = attachUserScrollIntent(scroller ?? undefined, (dir, px) => { if (dir && !skip && feed(px)) end() })
    return () => {
      detach()
      window.removeEventListener('wheel', onWheel, opts)
      window.removeEventListener('keydown', onKey, opts)
      window.removeEventListener('pointerdown', onPointer, opts)
      window.removeEventListener('touchstart', onTouch, opts)
    }
  }, [active, end, scroller, feed, reset])
}

/**
 * The pinned card is a sibling of the scroller, so a wheel, a swipe or a fling
 * over it reaches the transcript only as deltas the card forwards (`scrollBy`),
 * never as scroller input. Those are the reader's own scroll too: while a jump
 * waits (`active`), deltas past the same nudge threshold end it before the one
 * that crosses it is applied.
 */
export function useReaderScrollBy(active: boolean, scrollBy: (dy: number) => boolean, end: () => void): (dy: number) => boolean {
  const { feed, reset } = useNudgeGate()
  // Read through a ref: the card re-binds its touch tracking whenever this
  // callback changes, so ending the jump mid-swipe must not give it a new
  // identity, or the rest of that swipe would move nothing.
  const live = useRef({ active, end })
  live.current = { active, end }
  // A new wait starts a new count, and so does each new touch on the card.
  useEffect(() => {
    if (!active) return
    reset()
    const opts = { capture: true, passive: true }
    window.addEventListener('touchstart', reset, opts)
    return () => window.removeEventListener('touchstart', reset, opts)
  }, [active, reset])
  // Returns whether the transcript moved, as `scrollBy` does, so a fling the
  // card drives still stops at an edge.
  return useCallback((dy: number) => {
    if (live.current.active && dy !== 0 && feed(dy)) live.current.end()
    return scrollBy(dy)
  }, [scrollBy, feed])
}
