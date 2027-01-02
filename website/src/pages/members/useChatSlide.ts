/**
 * The chat's half of pinning or hiding the Bot list. The chat column takes its
 * final width at once, so its text wraps at most once, and what is centred in
 * it slides from where it was by transform, on the card's own clock: duration
 * and curve are read off the card, so the two cannot drift apart.
 */
import { useCallback, useLayoutEffect, useRef, type RefObject } from 'react'
import { beginPanelSlide } from '../../utils/panelSlide'

/** Marks each centred part of the chat column: the header pill, the thread. */
export const CHAT_SLIDE = { 'data-roster-slide': '' }

const centre = (el: Element) => { const r = el.getBoundingClientRect(); return r.x + r.width / 2 }

export function useChatSlide(cardRef: RefObject<HTMLElement | null>, pinned: boolean) {
  const from = useRef<Map<Element, number> | null>(null)
  const running = useRef<Animation[]>([])
  const endSlide = useRef<(() => void) | null>(null)
  /** Call before the pin flips: remembers where each part is, mid-slide included. */
  const markFrom = useCallback(() => {
    const parts = cardRef.current?.parentElement?.querySelectorAll('[data-roster-slide]') ?? []
    from.current = new Map([...parts].filter(el => !el.closest('[inert]')).map((el) => [el, centre(el)]))
  }, [cardRef])
  useLayoutEffect(() => {
    const was = from.current
    const card = cardRef.current
    from.current = null
    if (!was || !card) return
    running.current.forEach((a) => a.cancel())
    running.current = []
    endSlide.current?.()
    endSlide.current = null
    const clock = getComputedStyle(card)
    if (clock.transitionProperty === 'none') return
    const duration = parseFloat(clock.transitionDuration) * 1000
    for (const [el, x] of was) {
      const by = x - centre(el)
      if (!duration || Math.abs(by) < 1 || !el.animate) continue
      running.current.push(el.animate([{ transform: `translateX(${by}px)` }, { transform: 'none' }], { duration, easing: clock.transitionTimingFunction }))
    }
    // As for a dragged panel: the transcript restyles every row when its width
    // settles, and that must not land in the middle of the move.
    if (!running.current.length) return
    const end = beginPanelSlide()
    endSlide.current = end
    running.current[0].onfinish = end
  }, [pinned, cardRef])
  useLayoutEffect(() => () => endSlide.current?.(), [])
  return markFrom
}
