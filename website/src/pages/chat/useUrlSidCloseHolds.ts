/**
 * The close bookkeeping the chat page's URL readers and writer consult: where
 * the session `?sid=` names stands in its own close, and which closed keys a
 * history entry may now be rewritten away from.
 */
import { useCallback, useEffect, useRef } from 'react'
import { useAppSelector, useAppStore } from '../../store'
import type { ChatSlot } from '../../types'

/** Read a URL-derived key from the close-hold record without traversing its prototype. */
export function closeHoldForUrl<T>(closing: Record<string, T>, key: string | null): T | undefined {
  return key && Object.prototype.hasOwnProperty.call(closing, key) ? closing[key] : undefined
}

export function useUrlSidCloseHolds(searchParams: URLSearchParams, slots: ChatSlot[]) {
  // Where the session the URL names stands in its own close: 'in-flight' while
  // our DELETE is unanswered, 'confirmed' once the server popped it, 'none'
  // otherwise (live, never closed here, or a close that failed and released).
  const urlSidKey = searchParams.get('sid') || searchParams.get('slot')
  const urlSidClose = useAppSelector(s => {
    const closing = s.dashboard.closingSlots ?? {}
    const hold = closeHoldForUrl(closing, urlSidKey)
    if (!hold) return 'none'
    return hold.inFlightUntil !== null ? 'in-flight' : 'confirmed'
  })
  const urlSidRemoved = useAppSelector(s => !!closeHoldForUrl(
    s.dashboard.durablyRemoved ?? {},
    urlSidKey,
  ))
  // Confirmed holds are bounded, so remember every key this mount observed in
  // that phase. Primitive selector results stay stable across unrelated store
  // updates while exposing both the confirmed and retained hold populations.
  const confirmedCloseKeys = useAppSelector(s => Object.entries(s.dashboard.closingSlots ?? {})
    .filter(([, hold]) => hold.inFlightUntil === null)
    .map(([key]) => key)
    .sort()
    .join('\u0000'))
  const allHoldKeys = useAppSelector(s => Object.keys(s.dashboard.closingSlots ?? {})
    .sort()
    .join('\u0000'))
  // A closed key's entry may be rewritten from the first list after its hold retired.
  // Every event of every session brings a list, so the count is followed no further
  // than that one: each comparison below answers the same, and later lists do not
  // render the page.
  const store = useAppStore()
  const lastRetiredRef = useRef(-1)
  const slotsGeneration = useAppSelector(s => Math.min(s.dashboard.slotsGeneration ?? 0, lastRetiredRef.current + 1))
  const confirmedClosedRef = useRef<Map<string, { retiredAtGen: number | null }>>(new Map())
  useEffect(() => {
    const held = new Set(allHoldKeys ? allHoldKeys.split('\u0000') : [])
    if (confirmedCloseKeys) {
      for (const key of confirmedCloseKeys.split('\u0000')) {
        if (!confirmedClosedRef.current.has(key)) confirmedClosedRef.current.set(key, { retiredAtGen: null })
      }
    }
    for (const [key, close] of confirmedClosedRef.current) {
      if (held.has(key)) {
        close.retiredAtGen = null
      } else if (close.retiredAtGen === null) {
        close.retiredAtGen = lastRetiredRef.current = store.getState().dashboard.slotsGeneration ?? 0
      }
    }
  }, [confirmedCloseKeys, allHoldKeys, slotsGeneration, store])
  // A resume or fork under a closed key makes it live again: forget it, so a
  // later list that omits the live session cannot get its entry rewritten.
  useEffect(() => {
    for (const s of slots) confirmedClosedRef.current.delete(s.key)
  }, [slots])
  const rewriteEligible = useCallback((key: string) => {
    if (key === urlSidKey && urlSidRemoved) return true
    const close = confirmedClosedRef.current.get(key)
    return close?.retiredAtGen !== null && close?.retiredAtGen !== undefined
      && slotsGeneration > close.retiredAtGen
  }, [slotsGeneration, urlSidKey, urlSidRemoved])
  return { urlSidClose, urlSidRemoved, slotsGeneration, confirmedClosedRef, rewriteEligible }
}
