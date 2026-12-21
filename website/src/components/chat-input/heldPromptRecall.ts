import { useCallback, useEffect, useMemo, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import type { PromptHistoryItem } from '../composerPromptHistory'
import { loadPromptHistory, promptHistoryFailed, promptHistoryReads } from '../useSentPromptHistory'

type HistoryKey = 'older' | 'newer'

/** How long a held ↑ waits for the chat's server prompts. A read still out
 *  after that has stalled: the held keys step the loaded rows' prompts, and
 *  later keys step them at once, as they do before any reply arrives. */
export const HELD_RECALL_STALL_MS = 3000

/** An ↑ waiting for the chat's server prompts: the composer text it was
 *  pressed on, and that ↑ followed by every ↑/↓ pressed since. */
export interface HeldRecall {
  text: string
  keys: HistoryKey[]
}

/** Takes a held ↑ and the keys that joined it on the list that now carries the
 *  server prompts, or on the loaded rows' prompts once the read has stalled. */
export type HeldRecallReplay = (items: readonly PromptHistoryItem[], held: HeldRecall) => void

export interface HeldPromptRecall {
  /** An ↑/↓ while an ↑ is held joins it; true when it did (consume the key). */
  join: (key: HistoryKey) => boolean
  /** On an ↑ that recalls before the chat's server prompts are read, or after
   *  their read failed: starts their read, and holds the ↑ when it is
   *  `pastLoaded` (the loaded rows hold no older entry for it). True when held
   *  (consume the key). */
  hold: (text: string, replay: HeldRecallReplay, pastLoaded: boolean) => boolean
  /** A send drops the held ↑, even one that leaves the composer text as it was. */
  drop: () => void
}

/**
 * The chat's server prompts are read on the first ↑ that recalls, not on open
 * (`useSentPromptHistory`). An ↑ the loaded rows' prompts can answer lands at
 * once; an ↑ that would walk past the oldest of them is held while the read
 * runs, with every ↑/↓ pressed meanwhile, and its replay takes all of them in
 * order once the list that carries the reply arrives, so each lands where it
 * would have on the full list. A read still out after `HELD_RECALL_STALL_MS`
 * ends the hold on the loaded rows' prompts. A failed read settles the list on
 * the loaded rows' prompts, and the next ↑ that recalls reads again and waits
 * on that read as a first ↑ does. Any change of the composer's
 * `value` drops the held ↑ (typing), and so do a send (`drop`) and a slot
 * change. A composer that keeps no list (`sentMessages` undefined) holds
 * nothing.
 */
export function useHeldPromptRecall(
  slot: string | null | undefined,
  sentMessages: readonly PromptHistoryItem[] | undefined,
  value: string,
): HeldPromptRecall {
  const queryClient = useQueryClient()
  // The settled reads of the failed list an ↑ read again on: until a list
  // with more arrives, the list is not settled. A slot change clears it: a
  // chat no composer holds drops its reply (`gcTime: 0`), and the next read
  // of that chat counts from 0 again.
  const retryRef = useRef<{ slot: string; from: number } | null>(null)
  const retry = retryRef.current
  const retryFrom = retry && retry.slot === slot ? retry.from : -1
  const settled = !slot || !sentMessages || promptHistoryReads(sentMessages) > retryFrom
  const heldRef = useRef<{ held: HeldRecall; replay: HeldRecallReplay } | null>(null)
  const stallTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const stalledRef = useRef(false)
  const settledRef = useRef(settled)
  settledRef.current = settled
  const sentMessagesRef = useRef(sentMessages)
  sentMessagesRef.current = sentMessages
  const drop = useCallback(() => {
    clearTimeout(stallTimerRef.current)
    heldRef.current = null
  }, [])
  useEffect(() => drop, [slot, value, drop])
  useEffect(() => {
    stalledRef.current = false
    retryRef.current = null
  }, [slot])
  useEffect(() => {
    const pending = heldRef.current
    if (!pending || !settled) return
    drop()
    pending.replay(sentMessages ?? [], pending.held)
  }, [settled, sentMessages, drop])
  const join = useCallback((key: HistoryKey) => {
    const pending = heldRef.current
    if (!pending) return false
    pending.held.keys.push(key)
    return true
  }, [])
  const hold = useCallback((text: string, replay: HeldRecallReplay, pastLoaded: boolean) => {
    const list = sentMessagesRef.current
    if (!slot || !list) return false
    if (settledRef.current) {
      if (!promptHistoryFailed(queryClient, slot)) return false
      retryRef.current = { slot, from: promptHistoryReads(list) }
      settledRef.current = false
      stalledRef.current = false
    }
    loadPromptHistory(queryClient, slot)
    if (!pastLoaded || stalledRef.current) return false
    heldRef.current = { held: { text, keys: ['older'] }, replay }
    clearTimeout(stallTimerRef.current)
    stallTimerRef.current = setTimeout(() => {
      const pending = heldRef.current
      heldRef.current = null
      stalledRef.current = true
      pending?.replay(sentMessagesRef.current ?? [], pending.held)
    }, HELD_RECALL_STALL_MS)
    return true
  }, [queryClient, slot])
  return useMemo(() => ({ join, hold, drop }), [join, hold, drop])
}
