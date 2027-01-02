import { useMemo } from 'react'

import { rowOfMessage } from '../../../chat-core/transcript/rowKeys'
import { useStableMessageKey, type MessageKeyFn } from '../../../chat-core/transcript/useStableMessageKey'
import { useAppSelector, useAppStore, type AppDispatch } from '../../../store'
import { closeHistoryWindow, historyWindowOf, openHistoryWindow, switchInFlight, type HistoryTarget, type OpenHistoryResult } from '../../../store/chatSlice'
import type { ChatMessage } from '../../../types'
import { groupDisplayItems, supersededSuccessorIdx } from '../groupDisplayItems'
import type { DisplayItem } from '../types'

/**
 * The row a jump to `messages[idx]` should land on. A superseded steer is not
 * drawn; the server names the row that ran in its place (`meta.supersededBy`,
 * `superseded_steer._retire_superseded_steer_row`), so a pin, quote or link saved
 * before the drain lands there. Returns `idx` when the row is not superseded or
 * its successor is not in `messages`, which is exactly when the row is still
 * drawn (`isHiddenSupersededSteer`).
 */
export function drawnSuccessorIdx(messages: ChatMessage[], idx: number): number {
  // The same rule that hides the row, so a jump lands exactly where the row
  // is no longer drawn and nowhere else.
  const at = supersededSuccessorIdx(messages, idx)
  return at >= 0 ? at : idx
}

/** Where the message a jump names sits in `messages`, by the rule the gateway finds it by: the
 *  row with the `mid` and the `ts`, else the newest with the `mid`, whose time can be the
 *  sender's own in a saved pin. Only a jump without a mid goes by `ts`, which twins can share. */
export function indexOfMessage(messages: ChatMessage[], ts: string | undefined, mid?: string): number {
  const exact = messages.findIndex(m => m.ts === ts && (!mid || m.meta?.mid === mid))
  return exact >= 0 || !mid ? exact : messages.findLastIndex(m => m.meta?.mid === mid)
}

/** The display row of `items`, which were grouped from `messages`, that shows `target`, or -1. */
export function rowThatDraws(items: readonly DisplayItem[], messages: ChatMessage[], target: HistoryTarget, msgKey: MessageKeyFn): number {
  const at = indexOfMessage(messages, target.ts, target.mid)
  return at < 0 ? -1 : rowOfMessage(items, messages[drawnSuccessorIdx(messages, at)], msgKey)
}

/** A jump to a message that is not in the rows on screen. */
export interface FarJump {
  /** False while the chat is still being opened: its list is about to be replaced. */
  ready: boolean
  /** Old rows are on screen in place of the live list. */
  inHistory: boolean
  /** Counts how often another list replaced the rows on screen. A jump that
   *  brought its own list arrives at once: no rows lie between there and here. */
  entry: number
  /** Asks the server once for the rows around a message and draws them. `cancel`
   *  ends the request, so its rows never replace the list. */
  ask: (target: HistoryTarget) => { answer: Promise<OpenHistoryResult['kind']>; cancel: () => void }
  /** Draws the live list again, at one of its rows. False, and nothing changes,
   *  when no live row shows the message. */
  backTo: (target: HistoryTarget) => boolean
}

/** The chat's two ways to a message no row on screen shows: the rows around it from
 *  the server, or the live list while an older window covers it. */
export function useFarJump({ dispatch, activeSlot, inHistory, entry }: {
  dispatch: AppDispatch
  activeSlot: string | null
  inHistory: boolean
  entry: number
}): FarJump {
  const store = useAppStore()
  const msgKey = useStableMessageKey()
  const ready = useAppSelector(s => !switchInFlight(s.chat))
  return useMemo(() => {
    const draws = (target: HistoryTarget) => (rows: ChatMessage[]): boolean =>
      rowThatDraws(groupDisplayItems(rows, { backgroundTasks: true }).turns, rows, target, msgKey) >= 0
    return {
      ready,
      inHistory,
      entry,
      ask: target => {
        const request = dispatch(openHistoryWindow({ slot: activeSlot ?? '', target, draws: draws(target) }))
        const answer = request.unwrap().then(({ kind }) => {
          // The caller pages back from the live list's first row.
          if (kind === 'unsupported' && historyWindowOf(store.getState().chat)) dispatch(closeHistoryWindow())
          return kind
        })
        return { answer, cancel: () => request.abort() }
      },
      backTo: target => {
        if (!draws(target)(store.getState().chat.messages)) return false
        dispatch(closeHistoryWindow(target))
        return true
      },
    }
  }, [dispatch, store, activeSlot, ready, inHistory, entry, msgKey])
}
