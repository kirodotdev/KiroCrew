/**
 * The answered cards on their way out of the tray, and when each step happens.
 *
 * An answered card leaves the list at the press (`useDecisionCards`), and with it the count,
 * but the tray keeps it where it was, in three steps: it shows its done face
 * for the hold (`holdFor`), then it flies (the row closes its place from the flight's
 * first frame), then it lands. One the owner will not answer fades where it stands instead of flying. Under reduced motion there is no flight: after the hold the
 * card is simply gone. Every step runs on a timer of the page's own length, so the row is
 * right whether or not anything is drawn.
 */
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import type { DecisionCard } from '../../api/decisionCards'
import { holdFor } from './constants'

export type LeaveStage = 'done' | 'flying'

export interface Leaving {
  card: DecisionCard
  /** Where the card sat in the row when it was answered. */
  at: number
  /** The answer sent, as the card named it, and the Bot it went to. */
  answerId: string
  label: string
  /** What the answer covers, said in place of where it went. */
  receipt?: ReactNode
  /** Which chat the receipt's "this chat" is. */
  chatNote?: string
  bot: string
  stage: LeaveStage
}

export interface LeavingOptions {
  reduced: boolean
  hold?: number
  /** The card takes off: draw the flight and close its place in the row. Under reduced
   *  motion it is called too, just before the card goes, and draws nothing. It says how many ms
   *  the card is on its way; with 0 the card leaves the row at once and does not land. */
  onFly: (l: Leaving) => number
  /** The card has landed (not called under reduced motion). */
  onLand?: (l: Leaving) => void
}

export function useLeaving({ reduced, hold, onFly, onLand }: LeavingOptions) {
  const [leaving, setLeaving] = useState<readonly Leaving[]>([])
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>())
  const latest = useRef({ reduced, onFly, onLand, leaving })
  latest.current = { reduced, onFly, onLand, leaving }

  const clear = (id: string) => {
    const t = timers.current.get(id)
    if (t !== undefined) clearTimeout(t)
    timers.current.delete(id)
  }
  const remove = useCallback((id: string) => {
    clear(id)
    setLeaving(ls => ls.filter(l => l.card.card_id !== id))
  }, [])

  const fly = useCallback((id: string) => {
    const l = latest.current.leaving.find(x => x.card.card_id === id)
    if (!l || l.stage !== 'done') return
    clear(id)
    const off = (ls: readonly Leaving[]) => ls.map(x => (x.card.card_id === id ? { ...x, stage: 'flying' as const } : x))
    // At once, not with the next render: opening the next card from *onFly* sends every held card off, and this one has gone.
    latest.current.leaving = off(latest.current.leaving)
    if (latest.current.reduced) {
      latest.current.onFly(l)
      remove(id)
      return
    }
    setLeaving(off)
    const ms = latest.current.onFly(l)
    if (ms <= 0) { remove(id); return }
    timers.current.set(id, setTimeout(() => { latest.current.onLand?.(l); remove(id) }, ms))
  }, [remove])

  const start = useCallback((l: Omit<Leaving, 'stage'>, own = hold) => {
    const id = l.card.card_id
    clear(id)
    setLeaving(ls => [...ls.filter(x => x.card.card_id !== id), { ...l, stage: 'done' }])
    latest.current.leaving = [...latest.current.leaving.filter(x => x.card.card_id !== id), { ...l, stage: 'done' }]
    timers.current.set(id, setTimeout(() => fly(id), holdFor(own)))
  }, [fly, hold])

  useEffect(() => {
    const map = timers.current
    return () => {
      for (const t of map.values()) clearTimeout(t)
      map.clear()
    }
  }, [])

  // *remove* also calls a leave off: the card came back (its queued answer was cancelled), so it never lands.
  return { leaving, start, fly, stop: remove }
}
