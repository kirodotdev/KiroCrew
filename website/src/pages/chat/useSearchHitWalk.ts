import { useCallback, useEffect, useRef, useState } from 'react'
import type { ChatMessage } from '../../types'

/** The message a history search hit names: by `mid` when it has one, else by `ts`. */
export interface SearchHitTarget {
  ts?: string
  mid?: string
}

/** True when *messages* holds the row *target* names. A mid in hand never
 *  falls back to ts, which can take a same-tick twin. */
export function holdsSearchHit(messages: readonly ChatMessage[], target: SearchHitTarget): boolean {
  if (target.mid) return messages.some(m => (m.meta as Record<string, unknown> | undefined)?.mid === target.mid)
  return !!target.ts && messages.some(m => m.ts === target.ts)
}

export interface SearchHitWalkOptions {
  /** Every row the surface holds, folded ones included. */
  messages: readonly ChatMessage[]
  /** The surface's own older-history walk; `load` is null where it cannot page. */
  older: { hasMore: boolean; loading: boolean; failed: boolean; load: (() => void) | null }
  /** Land a held row (the surface's quote-jump path, which unfolds and rings it). */
  land: (target: SearchHitTarget) => void
  /** Nothing older is left and the row never turned up, or a page failed. */
  miss: (why: 'gone' | 'failed') => void
  /** A new value (another chat in the same surface) drops a walk in progress. */
  resetKey?: string
}

/**
 * "Show in chat" on a surface outside the main chat (a bot's chat pane): land
 * the hit when its row is held, else page older history in, one page at a
 * time, until the row arrives, the history runs out or a page fails. Like the
 * main chat's pin jump it has no page cap: the reader asked for this row, and
 * the history itself bounds the walk. `walking` is true while pages load.
 */
export function useSearchHitWalk({ messages, older, land, miss, resetKey }: SearchHitWalkOptions) {
  // Tagged with the chat it was asked in: a walk the reader started in one
  // chat never lands in the next, even in the commit that switches them.
  const [pending, setTarget] = useState<{ hit: SearchHitTarget; key: string | undefined } | null>(null)
  const target = pending && pending.key === resetKey ? pending.hit : null
  // A page this walk asked for, so a failure left by an earlier load does not
  // end a walk before it ran.
  const asked = useRef(false)
  const live = useRef({ land, miss, load: older.load })
  live.current = { land, miss, load: older.load }
  useEffect(() => { setTarget(null); asked.current = false }, [resetKey])

  const keyRef = useRef(resetKey)
  keyRef.current = resetKey
  const showHit = useCallback((hit: SearchHitTarget) => {
    asked.current = false
    setTarget({ hit: { ts: hit.ts, mid: hit.mid }, key: keyRef.current })
  }, [])

  const { hasMore, loading, failed, load } = older
  useEffect(() => {
    if (!target) return
    if (holdsSearchHit(messages, target)) {
      setTarget(null)
      live.current.land(target)
      return
    }
    if (loading) return
    if (asked.current && failed) {
      setTarget(null)
      live.current.miss('failed')
      return
    }
    if (!hasMore || !load) {
      setTarget(null)
      live.current.miss('gone')
      return
    }
    asked.current = true
    live.current.load?.()
  }, [target, messages, hasMore, loading, failed, load])

  return { showHit, walking: target !== null }
}
