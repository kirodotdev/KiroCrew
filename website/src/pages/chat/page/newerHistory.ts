import { useCallback, useEffect, useRef, useSyncExternalStore, type RefObject } from 'react'

import { devLog, inspectorOn } from '../../../dev/scrollInspector'
import { store, type AppDispatch } from '../../../store'
import { closeHistoryWindow, historyWindowOf, isSupersededPagingRejection, loadNewerHistory, openHistoryWindow, type ReadingRow } from '../../../store/chatSlice'
import { isEditableTarget } from '../../../utils/editableTarget'
import { OLDER_RETRY_COOLDOWN_MS, OLDER_WALK_MAX_PAGES_PER_INPUT } from '../pagination'
import type { DisplayItem } from '../types'

/** The next page is asked for while fewer screens than this are left below the
 *  reader, so it is there before they arrive. */
const NEWER_LEAD_SCREENS = 3

/** The keys that go to the end of a scroller. */
const isEndKey = (e: KeyboardEvent): boolean => e.key === 'End' || (e.key === 'ArrowDown' && e.metaKey)

/** A refresh can load the live list so far back that it reaches into the window. The two
 *  are one list then, or the chat went back to an older message in another tab. */
const liveReachesIn = (): boolean => {
  const { chat } = store.getState()
  return chat.slotOldestIndex < (historyWindowOf(chat)?.endIndex ?? 0)
}

interface NewerHistoryOptions {
  dispatch: AppDispatch
  scrollerRef: RefObject<HTMLDivElement>
  /** The rows on screen are a window of old ones. Nothing here runs without it. */
  inHistory: boolean
  /** Names the list on screen. Another one is a new place to read from. */
  listId: string | undefined
  /** The rows on screen: looked at again after each landing. */
  rows: readonly DisplayItem[]
  /** Where the reader is (`rowOnScreen`), should the chat have changed under the window. */
  readingRow: ReadingRow
}

/**
 * What lies below a window of old rows: its next page, asked for as the reader
 * comes near the end of the rows, and the live end, which the End key goes to. Also
 * reads the rows on screen again when the server would answer them differently.
 *
 * A page is asked for only on the reader's own move. It can add no height (all its
 * rows belong to one folded turn), and would then ask for the next one by itself,
 * through the whole chat. So one move buys `OLDER_WALK_MAX_PAGES_PER_INPUT` pages, as
 * it does above the rows. Opening the list counts as one move. So does a scroll down.
 *
 * Returns what the Retry of `NewerMessagesBar` does: it asks for that page at once.
 */
export function useNewerHistory({ dispatch, scrollerRef, inHistory, listId, rows, readingRow }: NewerHistoryOptions): () => void {
  const pagesSinceMoveRef = useRef(0)
  const retryAtRef = useRef(0)

  const loadIfNear = useCallback(() => {
    const el = scrollerRef.current
    const w = historyWindowOf(store.getState().chat)
    if (!w || w.newerRead !== null || !el || el.clientHeight <= 0) return
    if (el.scrollHeight - el.clientHeight - el.scrollTop > NEWER_LEAD_SCREENS * el.clientHeight) return
    if (pagesSinceMoveRef.current >= OLDER_WALK_MAX_PAGES_PER_INPUT || Date.now() < retryAtRef.current) return
    pagesSinceMoveRef.current += 1
    if (inspectorOn()) devLog('NEWER', `p${pagesSinceMoveRef.current}`)
    dispatch(loadNewerHistory(readingRow)).unwrap().catch((e: unknown) => {
      if (!isSupersededPagingRejection(e)) retryAtRef.current = Date.now() + OLDER_RETRY_COOLDOWN_MS
    })
  }, [dispatch, scrollerRef, readingRow])

  useEffect(() => {
    const el = scrollerRef.current
    if (!inHistory || !el) return
    pagesSinceMoveRef.current = 0
    retryAtRef.current = 0
    let frame = 0
    // Cancel and ask again, never wait on a pending frame: a dropped one would
    // end the loading for good.
    const look = () => {
      if (frame) cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => { frame = 0; loadIfNear() })
    }
    const onMove = () => { pagesSinceMoveRef.current = 0; look() }
    let top = el.scrollTop
    const onScroll = () => {
      const down = el.scrollTop > top
      top = el.scrollTop
      if (down) onMove()
      else look()
    }
    const onKey = (e: KeyboardEvent) => {
      // The key means the end of the chat. The browser knows only the end of these rows.
      if (isEndKey(e) && !e.defaultPrevented && !isEditableTarget(e)) {
        e.preventDefault()
        dispatch(closeHistoryWindow())
        return
      }
      onMove()
    }
    el.addEventListener('scroll', onScroll, { passive: true })
    for (const type of ['wheel', 'touchmove', 'pointerdown']) el.addEventListener(type, onMove, { passive: true })
    el.addEventListener('keydown', onKey)
    return () => {
      if (frame) cancelAnimationFrame(frame)
      el.removeEventListener('scroll', onScroll)
      for (const type of ['wheel', 'touchmove', 'pointerdown']) el.removeEventListener(type, onMove)
      el.removeEventListener('keydown', onKey)
    }
  }, [dispatch, scrollerRef, inHistory, listId, loadIfNear])

  useEffect(() => { if (inHistory) loadIfNear() }, [inHistory, listId, rows, loadIfNear])

  // The rows around the reader, asked for again. When the row on screen is gone, the live
  // end shows. A read that fails leaves the rows as they are.
  const readAgain = useCallback(() => {
    const slot = historyWindowOf(store.getState().chat)?.slotKey
    const target = readingRow()
    if (!slot || !target) return
    dispatch(openHistoryWindow({ slot, target })).unwrap().then(({ kind }) => {
      if (kind === 'missing') dispatch(closeHistoryWindow())
    }, () => {})
  }, [dispatch, readingRow])

  // "Allow for this host" on a blocked link: the server decides which links are live when
  // it serves a row.
  useEffect(() => {
    if (!inHistory) return
    const onHostsChanged = (e: Event) => {
      const { slot, messageTs } = (e as CustomEvent<{ slot?: unknown; messageTs?: unknown } | null>).detail ?? {}
      const w = historyWindowOf(store.getState().chat)
      if (w?.slotKey === slot && w?.rows.some(m => m.ts === messageTs)) readAgain()
    }
    window.addEventListener('mc:redaction-hosts-changed', onHostsChanged)
    return () => window.removeEventListener('mc:redaction-hosts-changed', onHostsChanged)
  }, [inHistory, readAgain])

  const overlaps = useSyncExternalStore(store.subscribe, liveReachesIn)
  useEffect(() => { if (overlaps) readAgain() }, [overlaps, readAgain])

  return useCallback(() => { pagesSinceMoveRef.current = 0; retryAtRef.current = 0; loadIfNear() }, [loadIfNear])
}
