import { useCallback, useEffect, useRef, type MutableRefObject } from 'react'

import { leadMessage } from '../../../chat-core/transcript/rowKeys'
import type { MessageKeyFn } from '../../../chat-core/transcript/useStableMessageKey'
import { clearScrollAnchor } from '../../../hooks/virtualizer/ScrollAnchorCache'
import { useAppSelector, useAppStore, type AppDispatch } from '../../../store'
import { closeHistoryWindow, drawnMessages, historyWindowOf, rowRef, type HistoryTarget } from '../../../store/chatSlice'
import type { ChatMessage } from '../../../types'
import type { DisplayItem } from '../types'
import { rowThatDraws } from './farJump'

interface DrawnTranscript {
  /** The rows the transcript draws. */
  messages: ChatMessage[]
  /** The page's latest-value ref of `messages`. */
  messagesRef: MutableRefObject<ChatMessage[]>
  /** The rows are a window of old ones: they do not reach the live end. */
  inHistory: boolean
  /** Counts how often another list replaced the drawn one in this chat. */
  entry: number
  /** The row the newest of those lists is entered at; null for its end. */
  target: HistoryTarget | null
}

/**
 * Which of the chat's two lists the page's transcript draws: the live list, or the
 * window of old rows that stands in for it after a jump far back (`historyWindow`
 * in the chat slice).
 *
 * Everything about the live chat (composer, run state, approvals, announcements)
 * keeps reading the live list. What reads the rows on screen reads this one.
 */
export function useDrawnTranscript({ dispatch, activeSlot, transcriptShown }: {
  dispatch: AppDispatch
  activeSlot: string | null
  /** False while Split View draws the chat's panes, which read the live list. */
  transcriptShown: boolean
}): DrawnTranscript {
  const store = useAppStore()
  const messages = useAppSelector(s => drawnMessages(s.chat))
  const inHistory = useAppSelector(s => historyWindowOf(s.chat) !== null)
  const listEntry = useAppSelector(s => s.chat.historyEntry)
  const messagesRef = useRef(messages)
  messagesRef.current = messages
  const leaveHistory = useCallback(() => {
    if (historyWindowOf(store.getState().chat)) dispatch(closeHistoryWindow())
  }, [dispatch, store])
  useEffect(() => { if (!transcriptShown) leaveHistory() }, [transcriptShown, leaveHistory])
  useEffect(() => leaveHistory, [leaveHistory])
  const entered = listEntry && listEntry.slotKey === activeSlot ? listEntry : null
  const entry = entered?.n ?? 0
  // A place in old rows is stored for a reader who leaves the chat (`useOldRowsPlace`).
  // One who goes from it to the live list of the chat they are in is done with it.
  const shownRef = useRef({ activeSlot, entry })
  useEffect(() => {
    const before = shownRef.current
    shownRef.current = { activeSlot, entry }
    if (activeSlot && transcriptShown && !inHistory && before.activeSlot === activeSlot && before.entry !== entry) clearScrollAnchor(activeSlot)
  }, [activeSlot, entry, inHistory, transcriptShown])
  return { messages, messagesRef, inHistory, entry, target: entered?.target ?? null }
}

/** "Jump to latest" for a transcript that may be drawing old rows: the live list
 *  comes back, and the virtualizer opens it at its end.
 *
 *  `followAllowed` is `autoFollowAllowed` for a caller that scrolls a moment after it
 *  asked, as the start of a turn does. A jump can land in that moment, and the answer
 *  was about the list the reader left: that scroll leaves them where the jump went. */
export function useScrollToLiveEnd({ dispatch, scrollListEnd, autoFollowAllowed, endReturnRef }: {
  dispatch: AppDispatch
  scrollListEnd: (instant?: boolean) => void
  autoFollowAllowed: () => boolean
  /** Ends the way back to the place the chat was left at (`useTranscriptPins`). */
  endReturnRef?: MutableRefObject<() => void>
}): { scrollBottom: (instant?: boolean) => void; followAllowed: () => boolean } {
  const store = useAppStore()
  const followedEntryRef = useRef<number | null>(null)
  const entryNow = useCallback(() => store.getState().chat.historyEntry?.n ?? 0, [store])
  const followAllowed = useCallback(() => {
    const allowed = autoFollowAllowed()
    followedEntryRef.current = allowed ? entryNow() : null
    return allowed
  }, [autoFollowAllowed, entryNow])
  const scrollBottom = useCallback((instant?: boolean) => {
    const followed = followedEntryRef.current
    followedEntryRef.current = null
    if (!instant && followed !== null && followed !== entryNow()) return
    if (instant) endReturnRef?.current()
    if (historyWindowOf(store.getState().chat)) dispatch(closeHistoryWindow())
    else scrollListEnd(instant)
  }, [dispatch, store, scrollListEnd, entryNow, endReturnRef])
  return { scrollBottom, followAllowed }
}

/** Names the list on screen: the slot's own, or the one that last replaced it. */
export function drawnListId(activeSlot: string | null, entry: number): string {
  const slot = activeSlot ?? '__no_slot__'
  return entry ? `${slot}#${entry}` : slot
}

/** The first row on screen and where it sits, by the message that leads it. `index` is
 *  its display row. */
export function placeOnScreen(scroller: HTMLElement | null, items: readonly DisplayItem[]): { index: number; row: HistoryTarget; top: number } | null {
  const edge = scroller?.getBoundingClientRect().top ?? 0
  for (const el of scroller?.querySelectorAll<HTMLElement>('[data-display-index]') ?? []) {
    const { top, bottom, height } = el.getBoundingClientRect()
    if (height === 0 || bottom <= edge) continue
    const index = Number(el.dataset.displayIndex)
    const lead = items[index] ? leadMessage(items[index]) : null
    return lead && { index, row: rowRef(lead), top: top - edge }
  }
  return null
}

/** That row as the target of a request. Should the chat have changed under a window of
 *  old rows, the window opens again there. */
export function rowOnScreen(scroller: HTMLElement | null, items: readonly DisplayItem[]): HistoryTarget | null {
  const place = placeOnScreen(scroller, items)
  return place && { ...place.row, top: place.top }
}

/** How the virtualizer takes the rows on screen (`useTranscriptPaging`). */
export interface TranscriptList {
  sessionId: string
  positionKey: string | null
  inHistory: boolean
  entryRow: () => { index: number; top?: number } | null
}

/** A list that replaced another one is a new list to the virtualizer, entered at
 *  the row the jump named. The place in a window of old rows is the page's to keep. */
export function transcriptList({ activeSlot, drawn, rendered, displayItems, msgKey }: {
  activeSlot: string | null
  drawn: DrawnTranscript
  rendered: { messages: ChatMessage[]; inHistory: boolean }
  displayItems: readonly DisplayItem[]
  msgKey: MessageKeyFn
}): TranscriptList {
  const { entry, target } = drawn
  return {
    sessionId: drawnListId(activeSlot, entry),
    positionKey: rendered.inHistory ? null : drawnListId(activeSlot, 0),
    inHistory: rendered.inHistory,
    entryRow: () => {
      const index = target ? rowThatDraws(displayItems, rendered.messages, target, msgKey) : -1
      return index < 0 ? null : { index, top: target?.top }
    },
  }
}
