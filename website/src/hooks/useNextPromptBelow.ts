import { type RefObject, useEffect, useRef, useState } from 'react'

import type { ChatSection } from './useChatNavigation'
import { readingPosition, turnStepTarget } from '../pages/chat/turnStep'
import { mountedRows } from '../pages/chat/useTurnStepper'

export interface NextPromptBelowOptions {
  /** True while the transcript's turn stepper is registered and a later prompt may be below. */
  active: boolean
  /** The transcript's turns in order, the list the stepper steps through. */
  turns: readonly ChatSection[]
  /** The transcript scroll container. Rows inside it carry `data-display-index`. */
  scrollerRef: RefObject<HTMLElement | null>
  /** Distance below the scroller's top edge at which a jump lands a row, as the stepper reads it. */
  landingInset: () => number
}

/**
 * The turn Alt+Down would land on from the reading line, or null when no later
 * prompt is below it: the stepper's mounted rows against the line a jump lands
 * rows on, then its next stop down.
 *
 * One read per animation frame at most, scheduled by a passive scroll listener
 * and by a change in the turn list's shape (its length and its first and last
 * rows). A streamed token rebuilds `turns` with the same shape, so it schedules
 * nothing.
 */
export function useNextPromptBelow({ active, turns, scrollerRef, landingInset }: NextPromptBelowOptions): { id: string; label: string } | null {
  const [next, setNext] = useState<{ id: string; label: string } | null>(null)
  const latest = useRef({ turns, landingInset })
  latest.current = { turns, landingInset }
  const count = turns.length
  const first = turns[0]?.displayIdx
  const last = turns[count - 1]?.displayIdx

  useEffect(() => {
    const scroller = scrollerRef.current
    if (!active || !scroller) { setNext(null); return }
    let frame = 0
    let pending = false
    const read = () => {
      pending = false
      const { turns: list, landingInset: inset } = latest.current
      const position = list.length ? readingPosition(mountedRows(scroller), scroller.getBoundingClientRect().top + inset()) : null
      const stops = list.map(turn => turn.displayIdx)
      const target = position ? turnStepTarget(stops, position.at, position.onLine, 1) : -1
      const turn = target < 0 ? null : list[stops.indexOf(target)]
      setNext(prev => (!turn ? null : prev?.id === turn.id && prev.label === turn.label ? prev : { id: turn.id, label: turn.label }))
    }
    const schedule = () => { if (!pending) { pending = true; frame = requestAnimationFrame(read) } }
    schedule()
    scroller.addEventListener('scroll', schedule, { passive: true })
    return () => {
      scroller.removeEventListener('scroll', schedule)
      if (pending) cancelAnimationFrame(frame)
    }
  }, [active, scrollerRef, count, first, last])

  return active ? next : null
}
