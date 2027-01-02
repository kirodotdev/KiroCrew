import { useEffect, useRef, type MutableRefObject, type RefObject } from 'react'

import { saveScrollAnchor, type ScrollAnchor } from '../../../hooks/virtualizer/ScrollAnchorCache'

/** How long after a move the place is written. The write reads the place of that
 *  moment, so it covers the moves in between. */
const PLACE_SAVE_MS = 150

/**
 * Keeps the place of a reader of old rows as the reading position of the chat.
 *
 * The window of old rows goes when the chat is left, and the row on screen with it. So
 * the stored place also names the message of that row, and the chat opens a window
 * around it when the reader comes back (`useTranscriptPins`). It lives as long as the
 * page does (`ScrollAnchorCache.ts`).
 */
export function useOldRowsPlace({ activeSlot, scrollerRef, inHistory, listId, place, jumpWalkingRef }: {
  activeSlot: string | null
  scrollerRef: RefObject<HTMLDivElement>
  /** The rows on screen are a window of old ones. Nothing here runs without it. */
  inHistory: boolean
  /** Names the list on screen: a new one is a new place at once. */
  listId: string | undefined
  place: () => ScrollAnchor | null
  /** True while a jump is on its way: its row is the next place, not the one on screen. */
  jumpWalkingRef?: MutableRefObject<boolean>
}): void {
  const placeRef = useRef(place)
  placeRef.current = place
  useEffect(() => {
    const el = scrollerRef.current
    if (!inHistory || !activeSlot || !el) return
    let timer = 0
    const save = () => {
      timer = 0
      if (jumpWalkingRef?.current) { arm(); return }
      const now = placeRef.current()
      if (now) saveScrollAnchor(activeSlot, now)
    }
    const arm = () => { if (!timer) timer = window.setTimeout(save, PLACE_SAVE_MS) }
    arm()
    el.addEventListener('scroll', arm, { passive: true })
    // The press that leaves the chat comes while its rows are still on screen.
    const onPress = () => { if (timer) { window.clearTimeout(timer); save() } }
    for (const type of ['pointerdown', 'keydown']) window.addEventListener(type, onPress, true)
    return () => {
      window.clearTimeout(timer)
      el.removeEventListener('scroll', arm)
      for (const type of ['pointerdown', 'keydown']) window.removeEventListener(type, onPress, true)
    }
  }, [activeSlot, scrollerRef, inHistory, listId, jumpWalkingRef])
}
