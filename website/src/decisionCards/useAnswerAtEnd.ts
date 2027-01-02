/**
 * A chat that stands at its end goes to its end when one of its decision cards is answered,
 * as it does for a message sent from its own box: the answered card is the row that comes next.
 *
 * The transcript's follow alone does not bring it there. It can let go of a reader who never
 * scrolled, as a turn starts, and the sent message's own scroll takes hold of it again.
 *
 * A reader who scrolled up stays where they read, however little it was: the card is answered
 * over the page, not in the chat. So a follow that is off counts as the reader's own while an
 * upward scroll or a drag came after it last held. The function returned tells of the reader's
 * scroll that the scroller does not hear itself. Settings -> Chat's "scroll on send" switches
 * this off too.
 */
import { useCallback, useEffect, useLayoutEffect, useRef, type RefObject } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import type { VirtualTranscriptHandle } from '../app-sdk/ChatMessageList'
import { SCROLL_SETTLE_MS } from '../hooks/virtualizer/FollowController'
import { loadChatConfig } from '../pages/chat/ChatSettings'
import { attachUserScrollIntent } from '../utils/searchScroll'
import { ANSWER_KEY, type AnswerVars } from './useDecisionCards'

export function useAnswerAtEnd({ slot, isAtBottom, scrollerRef, listRef }: {
  slot: string
  /** As of the last scroll: text that grows under a reader who stands still does not change it. */
  isAtBottom: boolean
  scrollerRef: RefObject<HTMLElement | null>
  listRef: RefObject<Pick<VirtualTranscriptHandle, 'getFollow' | 'scrollToBottom'> | null>
}): () => void {
  const cache = useQueryClient().getMutationCache()
  const atEnd = useRef(isAtBottom)
  useLayoutEffect(() => { atEnd.current = isAtBottom })
  /** When the reader last scrolled up by hand, while the chat has not followed since. */
  const left = useRef<number | null>(null)
  const heard = useRef<{ el: HTMLElement | null; off: () => void }>({ el: null, off: () => {} })
  // Every render: the scroller comes with the chat's first rows.
  useEffect(() => {
    const el = scrollerRef.current
    if (heard.current.el === el) return
    heard.current.off()
    left.current = null
    if (!el) { heard.current = { el, off: () => {} }; return }
    const input = attachUserScrollIntent(el, dir => { if (dir === 'up') left.current = performance.now() })
    // A held pointer names no direction (a scrollbar's thumb, a text selection): what it did shows in the scroll.
    let held = false, frame = 0
    const press = () => { held = true }
    // A browser may tell no release of a scrollbar's thumb; the next move with no button down does.
    const release = (e: PointerEvent) => { if (e.type !== 'pointermove' || e.buttons === 0) held = false }
    const onScroll = () => {
      const byHand = held
      cancelAnimationFrame(frame)
      // In the next frame, once the transcript has judged this scroll.
      frame = requestAnimationFrame(() => {
        const follows = listRef.current?.getFollow()
        if (byHand && !follows) left.current = performance.now()
        // The input comes before the scroll it makes, so follow still holds for a moment after it.
        else if (follows && left.current !== null && performance.now() - left.current > SCROLL_SETTLE_MS) left.current = null
      })
    }
    el.addEventListener('scroll', onScroll, { passive: true })
    el.addEventListener('pointerdown', press, { passive: true })
    const releases = ['pointerup', 'pointercancel', 'pointermove'] as const
    for (const r of releases) window.addEventListener(r, release, { passive: true, capture: true })
    heard.current = {
      el,
      off: () => {
        input()
        cancelAnimationFrame(frame)
        el.removeEventListener('scroll', onScroll)
        el.removeEventListener('pointerdown', press)
        for (const r of releases) window.removeEventListener(r, release, { capture: true })
      },
    }
  })
  useEffect(() => () => { heard.current.off(); heard.current = { el: null, off: () => {} } }, [])
  useEffect(() => {
    left.current = null
    return cache.subscribe(e => {
      // `pending` is the press itself: an answer's later tries are its own and are not told here.
      if (e.type !== 'updated' || e.action.type !== 'pending' || e.mutation.options.mutationKey?.[0] !== ANSWER_KEY[0]) return
      if ((e.mutation.state.variables as AnswerVars).card.slot !== slot || !loadChatConfig().scrollOnSend) return
      const list = listRef.current
      if (list && atEnd.current && (left.current === null || list.getFollow())) list.scrollToBottom()
    })
  }, [cache, slot, listRef])
  return useCallback(() => { left.current = performance.now() }, [])
}
