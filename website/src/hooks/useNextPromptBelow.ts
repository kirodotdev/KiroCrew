import { type RefObject, useLayoutEffect, useState } from 'react'

import type { ChatSection } from './useChatNavigation'
import { peekTurn, subscribeTurnStep } from '../pages/chat/turnStep'

export interface NextPromptBelowOptions {
  /** True while the transcript's turn stepper is registered and a later prompt may be below. */
  active: boolean
  /** The transcript's turns in order, the list the stepper steps through. */
  turns: readonly ChatSection[]
  /** The transcript scroll container. */
  scrollerRef: RefObject<HTMLElement | null>
}

/**
 * The turn Alt+Down would land on, or null when it has nowhere to go: the
 * registered stepper's own peek (`peekTurn(1)`), so the answer follows the turn
 * the last step landed on as well as the reading line.
 *
 * It reads once as soon as it becomes active, in a layout effect, so the answer
 * is in the same paint (the control appears in the commit that hides the rail).
 * After that, one read per animation frame at most, scheduled by a passive
 * scroll listener, by the registry's notification (a registration, a step, a forgotten landing)
 * and by a change in the turn list's shape (its length and its first and last
 * rows). A streamed token rebuilds `turns` with the same shape, so it schedules
 * nothing.
 */
export function useNextPromptBelow({ active, turns, scrollerRef }: NextPromptBelowOptions): { id: string; label: string } | null {
  const [next, setNext] = useState<{ id: string; label: string } | null>(null)
  const count = turns.length
  const first = turns[0]?.displayIdx
  const last = turns[count - 1]?.displayIdx

  useLayoutEffect(() => {
    const scroller = scrollerRef.current
    if (!active || !scroller) { setNext(null); return }
    let frame = 0
    let pending = false
    const read = () => {
      pending = false
      const turn = peekTurn(1)
      setNext(prev => (!turn ? null : prev?.id === turn.id && prev.label === turn.label ? prev : { id: turn.id, label: turn.label }))
    }
    const schedule = () => { if (!pending) { pending = true; frame = requestAnimationFrame(read) } }
    read()
    scroller.addEventListener('scroll', schedule, { passive: true })
    const unsubscribe = subscribeTurnStep(schedule)
    return () => {
      unsubscribe()
      scroller.removeEventListener('scroll', schedule)
      if (pending) cancelAnimationFrame(frame)
    }
  }, [active, scrollerRef, count, first, last])

  return active ? next : null
}
