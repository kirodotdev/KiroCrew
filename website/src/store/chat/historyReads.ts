/** The reads behind the history window (`historyWindow.ts`): the rows around a jump
 *  target, the next rows above the window and the next rows below it.
 *
 *  A read past an edge asks for one row the window already holds, and its rows are
 *  joined only when that row comes back where the window has it. When it does not,
 *  the chat was rewound or rotated under the window: the window opens again around
 *  the row on screen, or the live list takes over when that row is gone too. */
import { createAsyncThunk, type ActionReducerMapBuilder } from '@reduxjs/toolkit'
import { api } from '../../api/client'
import { apiErrorCode } from '../../api/apiError'
import { asFrontRead } from '../../api/readGate'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import { whenScrollQuiet } from '../../lib/scrollQuiet'
import { withDeadline } from '../../lib/withDeadline'
import type { ChatMessage } from '../../types'
import {
  HISTORY_WINDOW_ROWS, closeWindow, findServerRow, historyWindowOf, isSameRow, isServerRow, landNewer, landOlder, meetsLive, openWindow, rowRef,
  type AroundPage, type HistoryTarget, type NewerLanding, type OlderLanding, type ReadingRow,
} from './historyWindow'
import { OLDER_PAGE_DEADLINE_MS, OLDER_PAGE_LIMIT, abortActiveOlderFetch, claimOlderFetchAbort, isSupersededPagingRejection, releaseOlderFetchAbort } from './paging'
import type { ChatState } from './state'
import { isDurableRow } from './transcript'
import { filterMessages } from './wire'

/** One run of saved rows and the server positions it spans: `start` of its first
 *  row, `end` one past its last. */
interface SavedRows { rows: ChatMessage[]; start: number; end: number }

/** The saved rows of an answer. Two kinds of row can come with them, and each takes a
 *  position: the reply in flight, after the last saved row, and an approval nobody has
 *  answered, where it was asked for. The live list and the composer show those. */
function savedRowsOf(d: { messages?: ChatMessage[]; next_before?: number }): SavedRows {
  const all = d.messages ?? []
  const first = d.next_before ?? 0
  return {
    rows: filterMessages(all.filter(isDurableRow)),
    start: first + Math.max(0, all.findIndex(isDurableRow)),
    end: first + all.findLastIndex(isDurableRow) + 1,
  }
}

/** An answer has every position from `first` up to `reach`, approvals among them. */
interface Page extends SavedRows { first: number; reach: number; hasOlder: boolean; atEnd: boolean }

async function readPage(slot: string, limit: number, before: number, signal: AbortSignal): Promise<Page> {
  const d = await asFrontRead(() => api.chatSlotDetail(slot, limit, before, signal))
  const total = d.total ?? before
  return { ...savedRowsOf(d), first: d.next_before ?? 0, reach: Math.min(before, total), hasOlder: !!d.has_more, atEnd: before >= total }
}

/** The nearest saved rows above position `before`, at most `want` of them: a page can hold
 *  approvals alone. Null when the chat has no such position any more. */
async function readNearestAbove(slot: string, before: number, want: number, signal: AbortSignal): Promise<Page | null> {
  for (let reach = before; ;) {
    const page = await readPage(slot, want, reach, signal)
    if (page.reach !== reach || page.first === reach) return null
    if (page.rows.length || !page.hasOlder) return page
    reach = page.first
  }
}

/** Is `edge` the last saved row of `page`, at `index`? */
const endsAt = (page: Page | null, edge: ChatMessage, index: number): boolean => {
  const last = page?.rows.at(-1)
  return !!last && page?.end === index + 1 && isSameRow(last, edge)
}

/** At most `want` rows above `edge`, which sits at `index`; null when it does not. */
async function readAbove(slot: string, edge: ChatMessage, index: number, want: number, signal: AbortSignal): Promise<Page | null> {
  const page = await readPage(slot, want + 1, index + 1, signal)
  if (!endsAt(page, edge, index)) return null
  if (page.rows.length > 1 || !page.hasOlder) return { ...page, rows: page.rows.slice(0, -1) }
  // No saved row fits one page with the edge, so those above it come without it.
  return readNearestAbove(slot, index, want, signal)
}

/** At most `want` rows below `edge`, the last row before position `from`; null when it is not
 *  there. A page over the byte budget is cut at its old end, which is the end that has to meet
 *  the edge. While rows are missing there, no more are asked for than came. */
async function readBelow(slot: string, edge: ChatMessage, from: number, want: number, signal: AbortSignal): Promise<Page | null> {
  // `approvals`: so many positions below the edge hold no saved row, as the reads so far showed.
  for (let count = want, approvals = 0; ;) {
    const page = await readPage(slot, count + 1, from + count, signal)
    const at = findServerRow(page.rows, edge, from - 1 - page.start)
    const rows = page.rows.slice(at + 1)
    if (at < 0 && page.first < from) return null
    if (page.first > from + approvals) {
      count = Math.max(approvals + 1, Math.min(page.first - from, page.reach - page.first - 1))
    } else if (rows.length || page.atEnd) {
      // The edge did not fit. An answered approval moves every row below it, so ask once more
      // whether the edge is the saved row above these.
      if (at < 0 && !endsAt(await readNearestAbove(slot, page.first, approvals + 1, signal), edge, from - 1)) return null
      return { ...page, rows }
    } else {
      approvals = count
      count += 1
    }
  }
}

// The newer page in flight. An open ends it: the window it continues is about to go.
let newerRead: AbortController | null = null
/** Test seam: no newer page in flight, as at load. */
function __resetHistoryReadsForTests(): void {
  newerRead = null
}
registerModuleStateReset(__resetHistoryReadsForTests)

const chatOf = (getState: () => unknown): ChatState => (getState() as { chat: ChatState }).chat

const throwIfAborted = (signal: AbortSignal): void => {
  if (signal.aborted) throw new DOMException('Aborted', 'AbortError')
}

/** Is the list that a read began under still the drawn one? A reader who went to the live end
 *  has left it, and an answer that comes then changes nothing. */
function sameList(getState: () => unknown): () => boolean {
  const n = chatOf(getState).historyEntry?.n
  return () => chatOf(getState).historyEntry?.n === n
}

/** `missing`: the chat has no such row, or the row draws nothing. `unsupported`:
 *  this gateway cannot read around a row, so the caller pages back to it. `gone`: the
 *  reader left the list that was drawn when it was asked. */
export type OpenHistoryResult = ({ kind: 'page' } & AroundPage) | { kind: 'missing' } | { kind: 'unsupported' } | { kind: 'gone' }

/** `draws` says whether the transcript would show anything for the target in these
 *  rows. Without it a row that draws nothing would replace the list for no gain. */
interface OpenHistoryRequest { slot: string; target: HistoryTarget; draws?: (rows: ChatMessage[]) => boolean }

/** Reads the rows around `target` in one request and draws them.
 *
 *  It holds the one older-page handle, so what ends a page walk ends it too: a
 *  switch, a reader who scrolls away, and the next jump. `abort()` on the returned
 *  promise ends this request alone. */
export const openHistoryWindow = createAsyncThunk<OpenHistoryResult, OpenHistoryRequest>(
  'chat/openHistoryWindow',
  async ({ slot, target, draws }, { getState, signal: ended }) => {
    abortActiveOlderFetch()
    newerRead?.abort()
    const stillDrawn = sameList(getState)
    const controller = new AbortController()
    const abort = () => controller.abort()
    ended.addEventListener('abort', abort, { once: true })
    claimOlderFetchAbort(abort)
    try {
      const d = await withDeadline(OLDER_PAGE_DEADLINE_MS, controller.signal,
        signal => asFrontRead(() => api.chatSlotAround(slot, target, HISTORY_WINDOW_ROWS, signal)))
      if (!stillDrawn()) return { kind: 'gone' }
      if (typeof d.around_index !== 'number') return { kind: 'unsupported' }
      const { rows, start, end } = savedRowsOf(d)
      if (draws && !draws(rows)) return { kind: 'missing' }
      return { kind: 'page', slot, target, rows, firstIndex: start, endIndex: end, hasOlder: !!d.has_more }
    } catch (e) {
      if (apiErrorCode(e) === 'message_not_found') return { kind: stillDrawn() ? 'missing' : 'gone' }
      throw e
    } finally {
      releaseOlderFetchAbort(abort)
    }
  },
)

/** The rows past an edge do not continue the window. Opens it again at the row on
 *  screen; `left` when that row is gone too. A request that fails keeps the window. */
async function reopen(slot: string, readingRow: ReadingRow | undefined, dispatch: (action: ReturnType<typeof openHistoryWindow>) => ReturnType<ReturnType<typeof openHistoryWindow>>): Promise<'left' | null> {
  const target = readingRow?.()
  const opened = target && await dispatch(openHistoryWindow({ slot, target })).unwrap()
  return opened?.kind === 'page' || opened?.kind === 'gone' ? null : 'left'
}

/** The next page above the window, by the landing rules of `loadOlderMessages`. */
export const loadOlderHistory = createAsyncThunk<OlderLanding | 'left' | null, ReadingRow | undefined>(
  'chat/loadOlderHistory',
  async (readingRow, { getState, dispatch, rejectWithValue }) => {
    const w = historyWindowOf(chatOf(getState))
    const edge = w?.rows.find(isServerRow)
    if (!w || !edge) return null
    const stillDrawn = sameList(getState)
    const controller = new AbortController()
    const abort = () => controller.abort()
    claimOlderFetchAbort(abort)
    try {
      const page = await withDeadline(OLDER_PAGE_DEADLINE_MS, controller.signal,
        signal => readAbove(w.slotKey, edge, w.firstIndex, OLDER_PAGE_LIMIT, signal))
      await whenScrollQuiet(controller.signal)
      throwIfAborted(controller.signal)
      if (!page) return stillDrawn() ? await reopen(w.slotKey, readingRow, dispatch) : null
      return { slot: w.slotKey, from: w.firstIndex, edge: rowRef(edge), rows: page.rows, firstIndex: page.start, hasOlder: page.hasOlder }
    } catch (e) {
      if (isSupersededPagingRejection(e)) throw e
      return rejectWithValue(w.slotKey)
    } finally {
      releaseOlderFetchAbort(abort)
    }
  },
  {
    condition: (_, { getState }) => {
      const w = historyWindowOf(chatOf(getState))
      return !!w && w.hasOlder && w.olderRead === null
    },
  },
)

/** The next page below the window, or the join when its rows reach the live list
 *  already. It lands by the rules of a page above: a landing also gives the rows that
 *  were never measured a new estimate, so the scroller may have to follow the reader's
 *  row, and that must not happen in a fling. */
export const loadNewerHistory = createAsyncThunk<NewerLanding | 'left' | null, ReadingRow | undefined>(
  'chat/loadNewerHistory',
  async (readingRow, { getState, dispatch, rejectWithValue }) => {
    const w = historyWindowOf(chatOf(getState))
    const edge = w?.rows.findLast(isServerRow)
    if (!w || !edge) return null
    const stillDrawn = sameList(getState)
    const controller = new AbortController()
    newerRead = controller
    try {
      const page = meetsLive(chatOf(getState))
        ? { rows: [], end: w.endIndex, atEnd: false }
        : await withDeadline(OLDER_PAGE_DEADLINE_MS, controller.signal,
          signal => readBelow(w.slotKey, edge, w.endIndex, OLDER_PAGE_LIMIT, signal))
      await whenScrollQuiet(controller.signal)
      throwIfAborted(controller.signal)
      if (!page) return stillDrawn() ? await reopen(w.slotKey, readingRow, dispatch) : null
      return { slot: w.slotKey, from: w.endIndex, edge: rowRef(edge), rows: page.rows, endIndex: page.end, atEnd: page.atEnd }
    } catch (e) {
      if (isSupersededPagingRejection(e)) throw e
      return rejectWithValue(w.slotKey)
    } finally {
      if (newerRead === controller) newerRead = null
    }
  },
  {
    condition: (_, { getState }) => historyWindowOf(chatOf(getState))?.newerRead === null,
  },
)

/** Ends the read `requestId` started. A window that replaced the one it was for has
 *  its own reads. */
function settleRead(state: ChatState, side: 'olderRead' | 'newerRead', requestId: string): boolean {
  const w = historyWindowOf(state)
  if (w?.[side] !== requestId) return false
  w[side] = null
  return true
}

export function addHistoryWindowCases(builder: ActionReducerMapBuilder<ChatState>): void {
  builder
    .addCase(openHistoryWindow.fulfilled, (state, { payload }) => { if (payload.kind === 'page') openWindow(state, payload) })
    .addCase(loadOlderHistory.pending, (state, { meta }) => {
      const w = historyWindowOf(state)
      if (w) { w.olderRead = meta.requestId; w.olderError = false }
    })
    .addCase(loadOlderHistory.fulfilled, (state, { meta, payload }) => {
      settleRead(state, 'olderRead', meta.requestId)
      if (payload === 'left') closeWindow(state)
      else if (payload) landOlder(state, payload)
    })
    .addCase(loadOlderHistory.rejected, (state, { meta, payload }) => {
      const w = historyWindowOf(state)
      // A page that was given up (motion, a switch, a jump) carries no payload.
      if (settleRead(state, 'olderRead', meta.requestId) && w && payload) w.olderError = true
    })
    .addCase(loadNewerHistory.pending, (state, { meta }) => {
      const w = historyWindowOf(state)
      if (w) w.newerRead = meta.requestId
    })
    .addCase(loadNewerHistory.fulfilled, (state, { meta, payload }) => {
      const w = historyWindowOf(state)
      if (settleRead(state, 'newerRead', meta.requestId) && w) w.newerError = false
      if (payload === 'left') closeWindow(state)
      else if (payload) landNewer(state, payload)
    })
    .addCase(loadNewerHistory.rejected, (state, { meta, payload }) => {
      const w = historyWindowOf(state)
      if (settleRead(state, 'newerRead', meta.requestId) && w && payload) w.newerError = true
    })
}
