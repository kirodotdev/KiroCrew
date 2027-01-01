/**
 * The open chat's one reply marked unread, for the chat page and a Bot's chat:
 * which reply it is, and the toggle a reply's Mark as unread / Mark as read
 * entry calls.
 *
 * Kept out of the transcript renderers so they stay free of the store, like
 * the pin and quote handlers the page hands them.
 */
import { useCallback } from 'react'
import { store, useAppDispatch, useAppSelector } from '../../store'
import { markSlotUnreadFrom } from '../../store/dashboardSlice'
import type { UnreadFrom } from '../../store/dashboard/unread'
import { markSlotReadHere } from '../../hooks/useSessionActions'

/** Whether the row with this `ts` and `mid` is the reply *marked* names. The
 *  `mid` decides when both sides have one, since two rows can share a tick. */
export function isMarkedReply(marked: UnreadFrom | undefined, ts: string, mid: string | undefined): boolean {
  if (!marked) return false
  return marked.mid && mid ? marked.mid === mid : marked.ts === ts
}

export interface ReplyUnreadMark {
  /** The reply this chat's Mark as unread points at, if any (`unreadFrom`). */
  markedReply: UnreadFrom | undefined
  /** Marks the reply unread, or reads the chat when it is the marked reply. */
  toggleUnreadReply: (ts: string, mid?: string) => void
}

export function useReplyUnreadMark(activeSlot: string | null | undefined): ReplyUnreadMark {
  const dispatch = useAppDispatch()
  // The store keeps the entry by reference, so the page re-renders only when
  // the mark itself changes.
  const markedReply = useAppSelector(s => (activeSlot ? s.dashboard.unreadFrom?.[activeSlot] : undefined))
  const toggleUnreadReply = useCallback((ts: string, mid?: string) => {
    if (!activeSlot) return
    // Read at click time: the marked reply's entry reads Mark as read.
    if (isMarkedReply(store.getState().dashboard.unreadFrom?.[activeSlot], ts, mid)) markSlotReadHere(dispatch, activeSlot)
    else dispatch(markSlotUnreadFrom({ slot: activeSlot, ts, mid }))
  }, [activeSlot, dispatch])
  return { markedReply, toggleUnreadReply }
}
