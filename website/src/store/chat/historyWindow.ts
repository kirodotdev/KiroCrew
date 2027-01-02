/** The history window: a second run of rows for the chat on screen, drawn in
 *  place of the live list while the reader is far from the live end.
 *
 *  `state.messages` always ends at the live end, and every live reducer relies on
 *  that. A reader who jumps to an old message needs rows that do not reach it. Those
 *  rows are kept here, so the live list and its reducers stay as they are: the
 *  composer, run state, approvals, title and queue read the live list, and only the
 *  transcript draws the window.
 *
 *  What holds while a window is set:
 *   - `rows` is one unbroken run of the chat in server order, and both ends are
 *     addressed by server position. Reasoning, which the server does not keep, sits
 *     between them and takes no position.
 *   - There are rows below it. A window whose rows meet the live list is joined
 *     to it and gone (`joinWithLive`), so no "has newer rows" flag exists.
 *   - It belongs to the active chat: `withHistoryWindow` drops it as soon as
 *     another chat is active.
 *
 *  This module owns the state and its transitions; `historyReads.ts` owns the
 *  reads that feed them. */
import { createNextState, type PayloadAction, type Reducer } from '@reduxjs/toolkit'
import type { ChatMessage } from '../../types'
import { mergePreservedPastes } from '../../utils/pasteTokens'
import { setPagingCursor } from './slotCache'
import type { ChatState } from './state'
import { type ParkedThinking, mergePreservedThinking, reinsertThinkingOrphans } from './thinking'
import { isDurableRow, plainRows, unconfirmedSendOf } from './transcript'
import { safeKey } from './wire'

/** Rows asked for around a jump target. */
export const HISTORY_WINDOW_ROWS = 200

/** A row named without holding it: by its id, else by its timestamp. */
interface RowRef { mid?: string; ts?: string }

/** The row a list is entered at. `top` is its distance from the top of the
 *  viewport; without one it is centred, as any jump target. */
export type HistoryTarget = RowRef & { top?: number }

/** Asks the transcript for the first row on screen and where it sits. A chat that
 *  changed under the window opens again there. */
export type ReadingRow = () => HistoryTarget | null

export interface HistoryWindow {
  slotKey: string
  rows: ChatMessage[]
  /** Server position of the first server row. */
  firstIndex: number
  /** One past the server position of the last server row. */
  endIndex: number
  hasOlder: boolean
  /** Request id of the older page in flight, and of the newer one. */
  olderRead: string | null
  newerRead: string | null
  olderError: boolean
  /** The rows below could not be read. It stands until they land, also while they are
   *  asked for again, so that the bar which says it stays in its place. */
  newerError: boolean
}

/** Counts how often the drawn list of this chat was REPLACED by another one: a
 *  window that opened, or the way back to the live list. The transcript enters
 *  such a list anew, at `target` or at its end. A page that lands and a join keep
 *  the rows on screen, so they do not count. */
export interface HistoryEntry { slotKey: string; n: number; target: HistoryTarget | null }

/** Is this a row the server has a position for? */
export const isServerRow = (m: ChatMessage): boolean => isDurableRow(m) && !unconfirmedSendOf(m)

const midOf = (m: ChatMessage): string | undefined => {
  const mid = m.meta?.mid
  return typeof mid === 'string' && mid ? mid : undefined
}

export const rowRef = (m: ChatMessage): RowRef => ({ mid: midOf(m), ts: m.ts })

const names = (ref: RowRef) => (m: ChatMessage): boolean => (ref.mid ? midOf(m) === ref.mid : !!ref.ts && m.ts === ref.ts)

/** Are these two copies of one row? An id is not unique by itself (a client can
 *  supply one), so two rows that share it and disagree on the time are not. A row
 *  written before ids existed is known by its role and time. */
export function isSameRow(a: ChatMessage, b: ChatMessage): boolean {
  const mid = midOf(a)
  if (mid !== midOf(b)) return false
  if (mid) return !a.ts || !b.ts || a.ts === b.ts
  return a.role === b.role && a.ts === b.ts && (!!a.ts || a.content === b.content)
}

/** Where `row` sits in `rows`: `position` server rows down when that is the row,
 *  else at the one row that carries its id. -1 when neither names it. */
export function findServerRow(rows: readonly ChatMessage[], row: ChatMessage, position?: number): number {
  if (position !== undefined && position >= 0) {
    let above = position
    const at = rows.findIndex(m => isServerRow(m) && above-- === 0)
    if (at >= 0 && isSameRow(rows[at], row)) return at
  }
  const mid = midOf(row)
  if (!mid) return -1
  const at = rows.findIndex(m => midOf(m) === mid)
  if (at < 0 || !isSameRow(rows[at], row)) return -1
  return rows.findLastIndex(m => midOf(m) === mid) === at ? at : -1
}

/** The window of the chat on screen, or null while the live list is drawn. */
export function historyWindowOf(state: ChatState): HistoryWindow | null {
  const w = state.historyWindow
  return w && w.slotKey === state.activeSlot ? w : null
}

/** The rows the transcript draws. */
export const drawnMessages = (state: ChatState): ChatMessage[] => historyWindowOf(state)?.rows ?? state.messages

/** How far back the drawn rows go, under the names the live cursor uses. */
export function drawnPaging(state: ChatState): {
  slotHasMore: boolean; slotOldestIndex: number; cursorIsForActiveSlot: boolean; loadingOlder: boolean; slotOlderError: boolean
} {
  const w = historyWindowOf(state)
  if (!w) {
    return {
      slotHasMore: state.slotHasMore, slotOldestIndex: state.slotOldestIndex,
      cursorIsForActiveSlot: state.slotCursorKey === state.activeSlot,
      loadingOlder: state.loadingOlder, slotOlderError: state.slotOlderError,
    }
  }
  return { slotHasMore: w.hasOlder, slotOldestIndex: w.firstIndex, cursorIsForActiveSlot: true, loadingOlder: w.olderRead !== null, slotOlderError: w.olderError }
}

/** A switch into this chat still owns its list and its cursor: neither is
 *  replaced under it. */
export const switchInFlight = (state: ChatState): boolean => state.slotSwitchRequestId !== null && state.slotSwitchTarget === state.activeSlot

/** A list and how far back it goes. */
type RowSpan = Pick<HistoryWindow, 'rows' | 'firstIndex' | 'hasOlder'>

/** Old rows and the live list as one list, or null when the two do not meet: the live
 *  list in place of their end, or the live list alone when it goes back further. */
function joinWithLive(state: ChatState, old: RowSpan): RowSpan | null {
  const live = { rows: plainRows(state.messages), firstIndex: state.slotOldestIndex, hasOlder: state.slotHasMore }
  const meet = (upper: RowSpan, lower: RowSpan): number => {
    const head = lower.rows.find(isServerRow)
    return head ? findServerRow(upper.rows, head, lower.firstIndex - upper.firstIndex) : -1
  }
  const at = meet(old, live)
  if (at >= 0) return { ...old, rows: [...old.rows.slice(0, at), ...live.rows] }
  return meet(live, old) >= 0 ? live : null
}

/** Do the window's rows reach into the live list already? */
export function meetsLive(state: ChatState): boolean {
  const w = historyWindowOf(state)
  return !!w && joinWithLive(state, w) !== null
}

/** Rows of `page` that `held` does not already carry. */
function notHeld(page: readonly ChatMessage[], held: readonly ChatMessage[]): ChatMessage[] {
  const ids = new Set(held.map(midOf).filter(Boolean))
  return page.filter(m => !ids.has(midOf(m)) || !held.some(h => isSameRow(h, m)))
}

/** Keeps the reasoning in `rows`, which leave the screen. Only this browser holds it,
 *  so it waits in `thinkingOrphans` again for the rows it belongs to. */
function parkReasoning(state: ChatState, slot: string, rows: readonly ChatMessage[]): void {
  if (!rows.some(m => m.role === 'thinking')) return
  const sink: Array<ParkedThinking<ChatMessage>> = []
  mergePreservedThinking(rows, [], rows.filter(isDurableRow), false, sink)
  const k = safeKey(slot)
  const parked = (state.thinkingOrphans ??= {})
  parked[k] = [...(parked[k] ?? []), ...sink]
}

/** `rows` with the parked reasoning whose rows are in them back in place. */
function seatReasoning(state: ChatState, slot: string, rows: ChatMessage[], complete: boolean): ChatMessage[] {
  const k = safeKey(slot)
  const parked = state.thinkingOrphans?.[k]
  if (!parked?.length) return rows
  const seated = reinsertThinkingOrphans(rows, parked, complete)
  state.thinkingOrphans[k] = seated.remaining
  return seated.list
}

function enterList(state: ChatState, slot: string, target: HistoryTarget | null): void {
  const prior = state.historyEntry
  state.historyEntry = { slotKey: slot, n: (prior?.slotKey === slot ? prior.n : 0) + 1, target }
}

/** The live list takes over, with `rows` (which end in it) as the list. */
function takeOver(state: ChatState, slot: string, { rows, firstIndex, hasOlder }: RowSpan): void {
  state.messages = seatReasoning(state, slot, rows, !hasOlder)
  state.historyWindow = null
  setPagingCursor(state, hasOlder, firstIndex)
}

/** Drops the window; what only it held waits for its rows. */
function dropWindow(state: ChatState): void {
  const w = state.historyWindow
  if (!w) return
  parkReasoning(state, w.slotKey, plainRows(w.rows))
  state.historyWindow = null
}

/** Shows the live list again, entered at `target` or at its end. With the live
 *  list on screen this only forgets the row it was entered at. */
export function closeWindow(state: ChatState, target: HistoryTarget | null = null): void {
  const w = historyWindowOf(state)
  if (!w) {
    if (state.historyEntry?.target) state.historyEntry.target = null
    return
  }
  dropWindow(state)
  enterList(state, w.slotKey, target)
  // A switch in flight rebuilds the list, and seats what waits, when it lands.
  if (!switchInFlight(state)) state.messages = seatReasoning(state, w.slotKey, state.messages, !state.slotHasMore)
}

/** The rows around a jump target, as the server answered them. */
export interface AroundPage { slot: string; rows: ChatMessage[]; firstIndex: number; endIndex: number; hasOlder: boolean; target: HistoryTarget }

/** Draws the rows around a jump target. Rows that reach the live list extend it. */
export function openWindow(state: ChatState, page: AroundPage): void {
  if (page.slot !== state.activeSlot || state.slotCursorKey !== page.slot || switchInFlight(state)) return
  const replacesWindow = !!historyWindowOf(state)
  dropWindow(state)
  const rows = mergePreservedPastes(plainRows(state.messages), page.rows)
  const joined = joinWithLive(state, { rows, firstIndex: page.firstIndex, hasOlder: page.hasOlder })
  if (joined) {
    takeOver(state, page.slot, joined)
    if (!replacesWindow) return
  } else {
    state.historyWindow = {
      slotKey: page.slot, rows: seatReasoning(state, page.slot, rows, false), firstIndex: page.firstIndex, endIndex: page.endIndex,
      hasOlder: page.hasOlder, olderRead: null, newerRead: null, olderError: false, newerError: false,
    }
  }
  enterList(state, page.slot, page.target)
}

/** The window a page was read for, or null when it is not the one drawn any more:
 *  `edge` names the row the page continues from and `from` is where the read
 *  found the window's end. */
function continues(state: ChatState, page: { slot: string; from: number; edge: RowRef }, side: 'firstIndex' | 'endIndex'): HistoryWindow | null {
  const w = historyWindowOf(state)
  if (!w || w.slotKey !== page.slot || w[side] !== page.from) return null
  const rows = plainRows(w.rows)
  const edge = side === 'firstIndex' ? rows.find(isServerRow) : rows.findLast(isServerRow)
  return edge && names(page.edge)(edge) ? w : null
}

/** A page of rows above the window. */
export interface OlderLanding { slot: string; from: number; edge: RowRef; rows: ChatMessage[]; firstIndex: number; hasOlder: boolean }

export function landOlder(state: ChatState, page: OlderLanding): void {
  const w = continues(state, page, 'firstIndex')
  if (!w) return
  const held = plainRows(w.rows)
  w.rows = seatReasoning(state, page.slot, [...notHeld(mergePreservedPastes(held, page.rows), held), ...held], false)
  w.firstIndex = page.firstIndex
  w.hasOlder = page.hasOlder
}

/** A page of rows below the window. `atEnd`: the chat has no row below the page. */
export interface NewerLanding { slot: string; from: number; edge: RowRef; rows: ChatMessage[]; endIndex: number; atEnd: boolean }

export function landNewer(state: ChatState, page: NewerLanding): void {
  const w = continues(state, page, 'endIndex')
  // A switch into this chat reads the live list again, and takes each row it finds there
  // and not in its answer for a new one. So no old row joins that list meanwhile: the
  // reader's next move asks for this page again.
  if (!w || switchInFlight(state)) return
  const held = plainRows(w.rows)
  const rows = [...held, ...notHeld(mergePreservedPastes(held, page.rows), held)]
  const joined = joinWithLive(state, { rows, firstIndex: w.firstIndex, hasOlder: w.hasOlder })
  if (joined) { takeOver(state, page.slot, joined); return }
  // The reader is at the end of the chat and its rows are not the live list's.
  if (page.atEnd) { closeWindow(state); return }
  w.rows = seatReasoning(state, page.slot, rows, false)
  w.endIndex = page.endIndex
}

/** What an edit made from the window replaces, kept so that a refused one can put it back. */
type HeldChat = Pick<ChatState, 'messages' | 'slotHasMore' | 'slotOldestIndex'> & { historyWindow: HistoryWindow }

/** The window and the live list behind it, or null while the live list is drawn. */
export function heldChat(state: ChatState): HeldChat | null {
  const w = historyWindowOf(state)
  if (!w) return null
  const { messages, slotHasMore, slotOldestIndex } = state
  return { messages, slotHasMore, slotOldestIndex, historyWindow: w }
}

/** Makes the window's rows the live list, for a chat that is about to end at one of
 *  them: no row below the window is left then. Returns the live rows they replaced. */
export function adoptWindow(state: ChatState): ChatMessage[] {
  const w = historyWindowOf(state)
  if (!w) return []
  const replaced = plainRows(state.messages)
  state.messages = w.rows
  state.historyWindow = null
  setPagingCursor(state, w.hasOlder, w.firstIndex)
  return replaced
}

/** Applies a change the server made to a saved row to the copy in the window.
 *  `hit` finds the row on plain rows first: a frame for a row outside the window,
 *  which is nearly every one, then costs no draft. */
export function patchWindowRows(state: ChatState, slot: string, hit: (m: ChatMessage) => boolean, apply: (rows: ChatMessage[]) => void): void {
  const w = historyWindowOf(state)
  if (w && w.slotKey === slot && plainRows(w.rows).some(hit)) apply(w.rows)
}

export const historyWindowReducers = {
  /** Back to the live list: to one of its rows, or to its end. */
  closeHistoryWindow(state: ChatState, action: PayloadAction<HistoryTarget | undefined>) { closeWindow(state, action.payload) },
  /** Puts back what an edit made from the window replaced: the gateway refused it. */
  restoreHeldChat(state: ChatState, { payload: held }: PayloadAction<HeldChat>) {
    if (held.historyWindow.slotKey !== state.activeSlot || switchInFlight(state)) return
    state.messages = held.messages
    state.historyWindow = { ...held.historyWindow, olderRead: null, newerRead: null }
    setPagingCursor(state, held.slotHasMore, held.slotOldestIndex)
  },
}

/** Drops what belongs to a chat that is no longer the active one. Every way to
 *  leave a chat (a switch, a new chat, a close, a resume) moves `activeSlot`, so
 *  one check after the reducers covers them all. */
export function withHistoryWindow(reducer: Reducer<ChatState>): Reducer<ChatState> {
  return (before, action) => {
    const after = reducer(before, action)
    const left = (of: { slotKey: string } | null | undefined): boolean => !!of && of.slotKey !== after.activeSlot
    if (!left(after.historyWindow) && !left(after.historyEntry)) return after
    return createNextState(after, draft => {
      dropWindow(draft)
      draft.historyEntry = null
    })
  }
}
