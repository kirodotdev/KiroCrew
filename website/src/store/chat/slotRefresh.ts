/** Re-reading a slot's transcript without switching to it: `refreshSlot` for
 *  the open pane (reconnect, turn end, variant switch) and `warmSlotCache` for
 *  a background pane, each with the reducer that merges its count-matched page
 *  onto what the tab already holds. */
import { createAsyncThunk, isDraft, original, type ActionReducerMapBuilder, type Reducer } from '@reduxjs/toolkit'
import type { ChatMessage } from '../../types'
import { mergePreservedPastes } from '../../utils/pasteTokens'
import type { ChatState } from './state'
import { asBackgroundRead } from '../../api/readGate'
import { withDeadline } from '../../lib/withDeadline'
import { fetchSlotDetail, isUnsafeKey, safeKey, type SlotQueueItem } from './wire'
import { publishCrewItems } from './crewApiItems'
import { deduplicateByMid, endsInRunningCall, finalizeAllStreaming, finalizeTrailingStreaming, floorForGen, hasUnidentifiedDurableRow, idAnchorsOneRow, isDurableRow, mergePreservedClientTs, midOccurrences, olderHeadAbovePage, pageRegressesSupersededSteer, preserveSettledMcpOauth, preserveSettledStopState, preserveSettledUpsertRows, queueAfterSupersededDrain, raiseChunkSeq, reuseUnchangedRows, rowIdentities, serverRowCount, snapshotChunkGen, snapshotChunkSeq, tailNotInPage, transcriptTsMs, tsEpoch, withoutFinalizedFold } from './transcript'
import { OLDER_PAGE_DEADLINE_MS, PANE_HYDRATE_LIMIT, REFRESH_LIMIT_CEILING, SLOT_DETAIL_MAX_LIMIT, countMatchedFetchLimit, pagingCursorAfterKeptHead, slotCoverageShortfall } from './paging'
import { mergePreservedThinking, reinsertThinkingOrphans } from './thinking'
import {
  applyWarmRunState,
  bumpRunEpoch,
  historyReportsRunning,
  recordEndedTurn,
} from './runState'
import { retainServerTotal, seedContextUsage, setPagingCursor, writeSlotPage } from './slotCache'
import { hydrateQueuedBubbles } from './queue'
import { keepPendingCoordinatorApprovals } from './coordinatorApprovals'
import { persistedSendIds, pruneDeliveredAttempts } from './sendAttempts'
import { walkWindowBackTo } from './windowWalk'
import { recordSlotRead } from '../../dev/slotReadCounts'
import { settleToolLogFromRows, settleUnreturnedToolCalls } from './activity'
import { liftUnconfirmed, pageWarnedSends, reinsertUnconfirmed, rowsLandedDuringFetch } from './slotSwitch'

/** The two row kinds a person decides on and the client stamps locally: a tool
 *  permission and an MCP server's elicitation. Both are held out of a refreshed
 *  page and re-seated from the client's own copies, so a decision taken between
 *  the server snapshot and the refresh is never lost, and the answered card
 *  never vanishes. An elicitation is keyed by its row `mid` when it has one: an
 *  ACP request id is connection-scoped and a backend may reuse it. */
export function isDecidedRow(m: { role?: string }): boolean {
  return m.role === 'permission' || m.role === 'elicitation'
}
export function decidedRowKey(m: { role?: string; meta?: Record<string, unknown> }): string | undefined {
  const aid = m.meta?.approval_id
  if (typeof aid !== 'string' || !aid) return undefined
  const mid = m.meta?.mid
  return m.role === 'elicitation' && typeof mid === 'string' && mid ? `elicitation:${mid}` : `${m.role}:${aid}`
}

const refreshFields = [
  'activeSlot', 'messages', 'slotRunning', 'slotState', 'slotStopping',
  'pendingTurnSlot', 'lastChunkSeq', 'lastChunkGen', 'slotSwitchRequestId',
  'slotSwitchTarget', 'slotHasMore', 'slotOldestIndex', 'slotCursorKey', 'slotOlderError',
] as const satisfies readonly (keyof ChatState)[]

/** Observe each reduction so transitions back to the original values still
 *  invalidate recovery. Unrelated activity must not starve transcript repair. */
export function withRefreshRevision(reducer: Reducer<ChatState>): Reducer<ChatState> {
  return (before, action) => {
    const after = reducer(before, action)
    if (!before || before === after) return after
    const key = before.activeSlot === null ? null : safeKey(before.activeSlot)
    const changed = refreshFields.some(field => before[field] !== after[field]) ||
      (key !== null && (
        before.thinkingOrphans?.[key] !== after.thinkingOrphans?.[key] ||
        before.runEpoch?.[key] !== after.runEpoch?.[key] ||
        before.slotServerTotal?.[key] !== after.slotServerTotal?.[key]
      ))
    return changed ? { ...after, recoveryRevision: (before.recoveryRevision ?? 0) + 1 } : after
  }
}

/** Every row identity (`rowIdentities`) in *rows*. */
function identitiesOf(rows: readonly ChatMessage[]): string[] {
  const ids: string[] = []
  for (const m of rows) ids.push(...rowIdentities(m))
  return ids
}

/** The user rows sent while a refresh's page was in flight that the rebuilt
 *  transcript does not carry, in send order. `refreshSlot.fulfilled` keeps
 *  them, as `switchSlot.fulfilled` keeps its `liveSends`: the page was read
 *  before the send, so rebuilding the view from it alone would drop the user's
 *  message.
 *
 *  A send lands at the bottom, so only rows below the last row that was on
 *  screen at dispatch qualify: older history paged in during the round trip is
 *  prepended above it and carries `sendId`s the baseline never saw. Rows the
 *  rebuilt transcript already holds (the page, the kept older head, the queued
 *  bubbles) are left out too, and so is a send the page lists in its `queue`:
 *  the queued bubble it hydrates is that send. */
function liveSendsSince(
  rows: readonly ChatMessage[], idsAtDispatch: readonly string[] | undefined, rebuilt: ChatMessage[],
  pageQueue: readonly SlotQueueItem[],
): ChatMessage[] {
  if (!idsAtDispatch) return []
  const before = new Set(idsAtDispatch)
  let from = rows.length
  while (from > 0 && !rowIdentities(rows[from - 1]).some(id => before.has(id))) from -= 1
  const queued = new Set(pageQueue.map(q => q.sendId).filter(Boolean))
  return tailNotInPage(
    rows.slice(from).filter(m => m.role === 'user' && typeof m.meta?.sendId === 'string' && m.meta.sendId
      && !before.has(`send:${m.meta.sendId}`) && !queued.has(m.meta.sendId)),
    rebuilt,
  )
}

/** The tab's own in-flight reply when a running page was read before some of
 *  its chunks landed, so rebuilding the view from the page would drop text the
 *  replay floor (`floor`) keeps from ever streaming in again. `replace` says the
 *  page carries an older fold of the reply, which the client row stands in for.
 *  Otherwise the page has no streaming row, and `rows` are added: the client row,
 *  after any segment of the same turn the server flushed after reading the page.
 *
 *  A page streaming row at or past the floor already holds every chunk the tab
 *  has. One behind the floor is an older fold: first of a segment the tab has
 *  since finalized and the page lacks (a tool boundary raced the fetch), which
 *  is replaced by that segment, the turn's later segments and the client row;
 *  else of the client row itself when that extends it, which replaces it alone.
 *  The segment is looked for first because a short fold can be a prefix of both.
 *  It is left alone when neither matches. A page without
 *  a streaming row vouches for the reply when it carries an `assistant` row past
 *  the last row both hold: the server flushed the text. A segment already in
 *  the rebuilt view (`shown`: the page plus any older head kept above it) is
 *  never returned, so it cannot be inserted twice. */
function racedStreamingRows(
  before: readonly ChatMessage[], page: readonly ChatMessage[], shown: ChatMessage[], floor: number | undefined,
): { rows: ChatMessage[]; replace: boolean } | undefined {
  const at = before.findLastIndex(m => m.role === 'streaming')
  const row = before[at]
  if (!row || rowIdentities(row).length > 0 || !row.content) return undefined
  const pageIds = new Set(identitiesOf(page))
  const pageStream = page.findLast(m => m.role === 'streaming')
  if (pageStream) {
    const seq = pageStream.seq
    if (floor === undefined || typeof seq !== 'number' || seq >= floor) return undefined
    const segments = tailNotInPage(turnSegments(before.slice(0, at)), shown)
    const foldAt = segments.findIndex(m => m.content.startsWith(pageStream.content))
    if (foldAt >= 0) return { rows: [...segments.slice(foldAt), row], replace: true }
    if (row.content.length > pageStream.content.length && row.content.startsWith(pageStream.content)) {
      return { rows: [row], replace: true }
    }
    return undefined
  }
  let anchor = at - 1
  while (anchor >= 0 && !rowIdentities(before[anchor]).some(id => pageIds.has(id))) anchor -= 1
  if (anchor < 0) return undefined
  const anchorAt = page.findIndex(m => rowIdentities(m).some(id => rowIdentities(before[anchor]).includes(id)))
  const pageFlushedReply = page.slice(anchorAt + 1).some(m => m.role === 'assistant')
  if (pageFlushedReply) return undefined
  return { rows: [...tailNotInPage(turnSegments(before.slice(anchor + 1, at)), shown), row], replace: false }
}

/** The finalized assistant segments after the last user or inject row. */
function turnSegments(rows: readonly ChatMessage[]): ChatMessage[] {
  const turnStart = rows.findLastIndex(m => m.role === 'user' || m.role === 'inject')
  return rows.slice(turnStart + 1).filter(m => m.role === 'assistant' && rowIdentities(m).length > 0)
}

/** What both re-reads of a chat take. `endsLate`: every page ends at `OLDER_PAGE_DEADLINE_MS`,
 *  and one that has not come by then rejects with a `TimeoutError`. Only for a caller that asks
 *  again itself: for any other, a late answer is better than none. */
interface RereadArg { key: string; reachTs?: string; endsLate?: boolean }

function readPage(key: string, limit: number, opts: { crewApi?: boolean }, endsLate: boolean | undefined): ReturnType<typeof fetchSlotDetail> {
  return endsLate
    ? withDeadline(OLDER_PAGE_DEADLINE_MS, undefined, signal => fetchSlotDetail(key, limit, { ...opts, signal }))
    : fetchSlotDetail(key, limit, opts)
}

/** Re-fetch messages for a slot without changing activeSlot. Only applies if still active. */
let refreshSeqCounter = 0
const nextRefreshSeq = (): number => ++refreshSeqCounter

export const refreshSlot = createAsyncThunk<
  (Awaited<ReturnType<typeof fetchSlotDetail>> & { refreshSeq: number; liveFrameSeqAtDispatch: number; idsAtDispatch: string[]; pageWarned?: string[] }) | null,
  string | RereadArg & { onlyIfUnchanged?: boolean },
  { fulfilledMeta: { recoveryRevision?: number } }
>(
  'chat/refreshSlot',
  async (arg, { getState, fulfillWithValue }) => {
    const key = typeof arg === 'string' ? arg : arg.key
    const onlyIfUnchanged = typeof arg !== 'string' && arg.onlyIfUnchanged
    const reachTs = typeof arg !== 'string' ? arg.reachTs : undefined
    const endsLate = typeof arg !== 'string' && arg.endsLate
    const state = (getState() as { chat: ChatState }).chat
    if (state.activeSlot !== key) return fulfillWithValue(null, {})
    // Sampled before the first await: the walk below declines when a live frame
    // reduced into the view at any point since (see `liveFrameSeq`).
    const liveAtStart = state.liveFrameSeq ?? 0
    // Dispatch order, captured before any await (see `refreshAppliedSeq`).
    const refreshSeq = nextRefreshSeq()
    // The rows on screen when the fetch went out: a user row below all of them
    // whose `sendId` is not among these was sent while the page was in flight,
    // so the page cannot carry it (see `liveSendsSince`). By id, not by row
    // index, because rows can be added or removed during the round trip.
    const idsAtDispatch = identitiesOf(state.messages)
    const finish = (page: Awaited<ReturnType<typeof fetchSlotDetail>> | null) =>
      fulfillWithValue(page ? { ...page, refreshSeq, liveFrameSeqAtDispatch: liveAtStart, idsAtDispatch, pageWarned: pageWarnedSends(key) } : null,
        onlyIfUnchanged ? { recoveryRevision: state.recoveryRevision ?? 0 } : {})
    const isStale = () => onlyIfUnchanged &&
      ((getState() as { chat: ChatState }).chat.recoveryRevision ?? 0) !== (state.recoveryRevision ?? 0)
    // COUNT-MATCHED bound, not a fixed one. The recurring refresh (reconnect,
    // chat_done, variant switch) REPLACES `messages` wholesale, so a fixed
    // bound would delete scrollback the user paged in. Asking for at least as
    // many rows as the view already HOLDS cannot shrink it, since the handler's
    // slice is the most-recent-N. PANE_HYDRATE_LIMIT is the FLOOR (a floor cannot
    // truncate) so a near-empty slot still asks for a sensible page instead of
    // one row; REFRESH_LIMIT_CEILING is the handler's own clamp, and a view held
    // past it is reached by `walkWindowBackTo` below, one page at a time, so no
    // count the view can reach ever turns this into a read of the whole
    // transcript.
    //
    // An EMPTY view asks for the floor: there is no scrollback to protect, and the
    // page's cursor is what `loadOlderMessages` pages back from (a reconnect after
    // `clearMessages`, a refresh racing slot activation).
    //
    // Only rows the SERVER transcript carries can be counted against a limit the
    // HANDLER applies to server rows. `state.messages` also holds client-only rows
    // -- a `thinking` block, a `permission` card, a `queued` bubble -- and counting
    // those inflates the request past the view's own span, which drags the page
    // BELOW the view's oldest row. `meta.mid` is the server's own per-row stamp,
    // the same server-row notion `serverRowCount` and the reducer's
    // `priorServerRows` are built on.
    const view = state.messages
    /* `countMatchedFetchLimit` is the rule this shares with the background warm.
     * Where it declines -- nothing identified, a count past the ceiling, or a
     * floor that over-requests into unidentified history -- the warm reads one
     * clamp-sized page and walks older; this path instead clamps to the floor/ceiling and lets the page
     * checks below decide. The one thing a decline changes here is whether
     * `spansView` may be trusted: on a window the floor over-requested from a view
     * it cannot fully identify, the page's range can reach above an unidentified
     * row, so containing the oldest IDENTIFIED row does not prove it spans the
     * view. That page walks older instead. `overlapsView` needs no such gate: the
     * head it keeps is a slice ABOVE the anchor, unidentified rows included. */
    const matched = countMatchedFetchLimit({
      rows: view,
      floor: PANE_HYDRATE_LIMIT,
      ceiling: REFRESH_LIMIT_CEILING,
    })
    const held = view.filter(
      m => isDurableRow(m) && typeof m.meta?.mid === 'string' && m.meta.mid.length > 0,
    ).length
    const want = matched ?? Math.min(Math.max(held, PANE_HYDRATE_LIMIT), REFRESH_LIMIT_CEILING)
    const spanIsTrustworthy = !(want > held && hasUnidentifiedDurableRow(view))
    recordSlotRead(key)
    const page = await readPage(key, want, { crewApi: true }, endsLate)
    /* Is this page safe to hand a reducer that REPLACES the transcript with it?
     * It is, on any one of three counts -- and each is a different relationship
     * between the page's range and the view's, not a restatement:
     *
     *   1. the page reaches the START of history (`!hasMore`), so it covers the
     *      view whatever the identities are;
     *   2. the page CONTAINS the view's oldest row, so it spans everything the
     *      view holds -- the floor's over-request lands here, and a superset can
     *      lose nothing;
     *   3. the page's own oldest row is IN the view, so the ranges overlap and
     *      `olderHeadAbovePage` can cut a head to keep above it.
     *
     * None of the three: the server gained at least `held` rows during the gap, so
     * page and view are FULLY DISJOINT and the reducer -- correctly declining to
     * guess a cut it has no identity for -- would drop every loaded row. Walk the
     * window older until it anchors (`walkWindowBackTo`): the rows fetched are the
     * ones the server gained plus one overlapping page, in exactly the case a slice
     * cannot be stitched. That keeps the alternative off the table: splicing a
     * disjoint page onto the view publishes a transcript with a silent hole in it.
     */
    /* Counts, not membership. A `Set.has` / `Array.some` answers "SOME row carries
     * this id", and a caller-repeated `meta.mid` makes that true while pointing at
     * a DIFFERENT occurrence than the one meant -- so the page reads as safe and
     * the reducer then cuts at the wrong row and drops visible history. Both tests
     * below therefore go through the one anchor invariant. */
    /* Validate against the view as it is NOW, not the snapshot the limit was sized
     * from. `view` was read before the await, and `loadOlderMessages` can resolve
     * inside it: the rows it prepends are exactly the scrollback a wrong decision
     * strands, and they can also make an anchor that was unique in the old view
     * AMBIGUOUS in the new one. Judging a page against a view that no longer exists
     * is how it gets accepted and then cut wrong.
     *
     * The limit itself is not re-derived -- the request is already in flight and a
     * page that is now too small simply fails the checks below and walks older,
     * which is the safe direction. Re-reading is only about the DECISION.
     *
     * A slot switch during the await makes the whole answer moot, so it declines the
     * same way the pre-fetch check does. */
    const after = (getState() as { chat: ChatState }).chat
    if (after.activeSlot !== key || isStale()) return finish(null)
    const viewNow = after.messages
    const serverRowsNow = viewNow.filter(
      m => isDurableRow(m) && typeof m.meta?.mid === 'string' && m.meta.mid.length > 0,
    )
    const viewCounts = midOccurrences(viewNow)
    const pageCounts = midOccurrences(page.messages)
    const anchors = (id: unknown): boolean =>
      idAnchorsOneRow(id, viewNow, page.messages, viewCounts, pageCounts, { requireTs: true })
    /* `serverRowsNow` can be empty even though the pre-fetch `held` was positive --
     * a `clearMessages` landing in the await empties the view -- so the oldest-row
     * anchor is guarded rather than indexed blind. */
    const spansView = spanIsTrustworthy && serverRowsNow.length > 0 && anchors(serverRowsNow[0].meta?.mid)
    const overlapsView = anchors(page.messages[0]?.meta?.mid)
    /* A caller that changed how ONE held row is served (`reachTs`: a host allowed
     * or revoked from that reply's link card) needs that row inside the page. An
     * overlap alone keeps it in the verbatim head above the cut, still showing what
     * it showed before the change (#17023). The row is resolved to its `meta.mid`
     * only when exactly one durable row carries that ts: `ts` is not an identity,
     * and an ambiguous or unidentified match falls back to the plain refresh. */
    const reachMid = reachMidForTs(viewNow, reachTs)
    const pageHoldsReach = !reachMid || page.messages.some(m => m.meta?.mid === reachMid)
    if (!page.hasMore || spansView || (overlapsView && pageHoldsReach)) return finish(page)
    const countAs = import.meta.env.DEV
      ? `refresh:${refreshWalkReason({ overlapsView, pageHoldsReach, spanIsTrustworthy, viewNow, serverRowsNow, page: page.messages, viewCounts, pageCounts })}`
      : undefined
    const walked = await walkWindowBackTo(key, page, viewNow, reachMid, countAs, undefined, endsLate)
    /* The walk adds up to `WINDOW_WALK_MAX_PAGES` more awaits, and every row it
     * returns is no newer than the FIRST page. A live chunk or a new row that
     * reduces in that window is in the view but not in the walked payload, and
     * the fulfilled reducer rebuilds `messages` from the payload -- so accepting
     * it would erase streamed text the user already saw. Decline instead: the
     * view keeps its live rows, and the end-of-turn refresh reconciles it once
     * nothing is streaming.
     *
     * The test is the live-frame counter, not the array's shape. Shape tests fail
     * both ways: array identity trips on any nested write (an approval retiring
     * mid-walk) and would drop the rows a reconnect exists to recover, while a
     * tail check misses a chunk landing on a streaming row that queued bubbles
     * sit below. Every live frame passes through `applyActiveFrame`, which
     * counts it, so the counter answers exactly the question asked. */
    const settled = (getState() as { chat: ChatState }).chat
    if (settled.activeSlot !== key || isStale()) return finish(null)
    if ((settled.liveFrameSeq ?? 0) !== liveAtStart) return finish(null)
    return finish(walked)
  },
)

/** Dev-build only (`slotReadCounts`): the first condition, in this order, that
 *  sent a refresh into its walk. Built from the checks the thunk already ran;
 *  `unidentified-floor` uses the walk's own anchor rule (no `requireTs`). */
function refreshWalkReason(c: {
  overlapsView: boolean
  pageHoldsReach: boolean
  spanIsTrustworthy: boolean
  viewNow: ChatMessage[]
  serverRowsNow: ChatMessage[]
  page: ChatMessage[]
  viewCounts: Map<string, number>
  pageCounts: Map<string, number>
}): string {
  if (c.overlapsView && !c.pageHoldsReach) return 'reach-missing'
  if (c.serverRowsNow.length === 0) return 'no-identity'
  const viewOldest = c.serverRowsNow[0].meta?.mid
  if (!c.spanIsTrustworthy && idAnchorsOneRow(viewOldest, c.viewNow, c.page, c.viewCounts, c.pageCounts)) {
    return 'unidentified-floor'
  }
  const ambiguous = (id: unknown): boolean => {
    if (typeof id !== 'string' || id.length === 0) return false
    if ((c.viewCounts.get(id) ?? 0) > 1 || (c.pageCounts.get(id) ?? 0) > 1) return true
    const inView = c.viewNow.find(m => m.meta?.mid === id)?.ts
    const inPage = c.page.find(m => m.meta?.mid === id)?.ts
    return !!inView && !!inPage && inView !== inPage
  }
  return ambiguous(viewOldest) || ambiguous(c.page[0]?.meta?.mid) ? 'ambiguous-mid' : 'disjoint'
}

/** The `meta.mid` of the one durable row in `view` whose `ts` is `ts`, or
 *  undefined when none or more than one row carries it, or the row has no mid. */
function reachMidForTs(view: ChatMessage[], ts: string | undefined): string | undefined {
  if (!ts) return undefined
  const hits = view.filter(m => isDurableRow(m) && m.ts === ts)
  const mid = hits.length === 1 ? hits[0].meta?.mid : undefined
  return typeof mid === 'string' && mid.length > 0 ? mid : undefined
}

let warmSeqCounter = 0
const nextWarmSeq = (): number => ++warmSeqCounter

/** Warm the per-slot message cache for a *background* slot once its turn
 *  finishes, so switching to it renders the completed answer instantly from
 *  cache instead of waiting for the on-switch fetch round-trip. Guarded to
 *  non-active slots; the fulfilled reducer writes only slotMessages[key] and
 *  never touches the active `messages`, so a background completion can't churn
 *  the view the user is currently looking at. Session-grid panes also rely on
 *  this to reconcile a background pane's optimistic/streamed/echoed messages to
 *  the server's canonical history at end-of-turn (replaces the earlier
 *  reconcileSlot thunk, which did the same job). */
export const warmSlotCache = createAsyncThunk(
  'chat/warmSlotCache',
  async (arg: string | RereadArg, { getState }) => {
    const key = typeof arg === 'string' ? arg : arg.key
    const reachTs = typeof arg === 'string' ? undefined : arg.reachTs
    const endsLate = typeof arg !== 'string' && arg.endsLate
    const state = (getState() as { chat: ChatState }).chat
    if (state.activeSlot === key) return null
    // Captured BEFORE the fetch: two warms for one slot resolve in any order,
    // and the later-dispatched response is the newer view of the transcript.
    const warmSeq = nextWarmSeq()
    // Also captured BEFORE the fetch: the run entry's receipt tick. The
    // fulfilled reducer writes run state only while this still matches, so an
    // ordered live frame that reduces in between (a `_done`, a new turn's
    // first chunk) wins over the snapshot that predates it (see
    // `ChatState.slotRun`).
    const runTickAtDispatch = state.slotRun?.[safeKey(key)]?.tick ?? 0
    /* A populated cache is COUNT-MATCHED, by the same rule and the same owner
     * `refreshSlot` uses: ask for the span this pane already holds, never for the
     * whole chained transcript.
     *
     * Why this path must not ask unbounded whenever it holds anything: every
     * WebSocket reconnect warms each mounted pane, so one reconnect requests the
     * ENTIRE history of every session on screen at once. The handler answers each by
     * reading that session's whole corpus off disk, running its regex redaction
     * battery across it and serializing the result -- Python work holding the GIL on
     * one worker thread, so a handful of multi-MB sessions stalls every other request
     * and every WS frame queued behind them. This limit is the only cap on that work,
     * and the pane's own span is the honest size for it.
     *
     * A bounded page is safe for this reducer: `warmSlotCache.fulfilled` keeps any
     * older head sitting above the page's first row (`olderHeadAbovePage`), so a
     * window narrower than the pane's scrollback merges with it instead of replacing
     * it. A cache the bound cannot prove safe -- `countMatchedFetchLimit` answers
     * `undefined` there -- reads one clamp-sized page and walks older (below).
     *
     * A STREAMING slot is no exception. The handler collapses chunk runs BEFORE it
     * slices. Its one folded streaming row carries no durable identity, so a
     * populated running cache asks for one extra row: the page still covers the same
     * number of durable rows instead of reporting a deterministic one-row shortfall.
     * The bounded read also leaves a comparable `total` behind for the next switch's
     * coverage check. Exempting streaming would apply the unbounded shape to the
     * panes most likely to be mid-turn when a socket drops. */
    const cache = state.slotMessages?.[safeKey(key)] ?? []
    const running = (state.slotRun[safeKey(key)]?.state ?? 'idle') !== 'idle'
    /* One guard this path needs beyond the shared rule, because it is the only one of
     * the three with no post-fetch validation in front of its reducer: a durable row
     * with no readable instant is invisible to BOTH safety nets. It can carry a `mid`,
     * so the count-matched bound admits it, and `slotCoverageShortfall` cannot place it
     * in time, so the coverage check below reports it as nothing to cover -- a window
     * that misses it then replaces the cache with no shortfall ever raised. Legacy
     * history written before the backend stamped a timestamp is the real case, and it
     * always walks older (below). `refreshSlot` does not need this: it validates the
     * page it got against the view and retries, so an unplaceable row costs it a round
     * trip rather than a row. */
    const unplaceable = cache.some(m => isDurableRow(m) && transcriptTsMs(m.ts) === null)
    /* The count-matched rule with no ceiling, so a cache held PAST the handler's
     * clamp is told apart from one the rule declines for want of identity. The
     * capped rule answers `undefined` for both; only the second needs the
     * walk regardless of coverage. A cache past the clamp asks for exactly one clamp-sized
     * page and reaches the rest with `walkWindowBackTo` below, the way
     * `refreshSlot` and `switchSlot` do -- before this, every background turn end
     * and every reconnect re-read the whole transcript of any pane holding more
     * than one page. */
    const uncapped = cache.length === 0 || unplaceable
      ? undefined
      : countMatchedFetchLimit({
        rows: cache,
        floor: PANE_HYDRATE_LIMIT,
        ceiling: Number.POSITIVE_INFINITY,
        span: 'placeable',
      })
    const matchedLimit = cache.length === 0
      ? PANE_HYDRATE_LIMIT
      : uncapped !== undefined && uncapped > SLOT_DETAIL_MAX_LIMIT
        ? SLOT_DETAIL_MAX_LIMIT
        : uncapped
    const limit = running && cache.length > 0 && matchedLimit !== undefined
      ? Math.min(SLOT_DETAIL_MAX_LIMIT, matchedLimit + 1)
      : matchedLimit
    /* No bound the rule can prove (a durable row with no readable instant, or one
     * with no identity) used to read the whole chained transcript here. It reads
     * the newest clamp-sized page instead and always walks older, below: the walk
     * anchors on `meta.mid`, which needs no timestamp, and it is capped, so what
     * the legacy rows cost is a bounded number of pages, never the whole history.
     * shortcut: rows with neither a mid nor a timestamp cannot anchor, so the walk
     * ends at its page cap and the reducer replaces; the older rows are one
     * page-back away, upgrade when such history stops existing. */
    const legacyUnbounded = limit === undefined
    const pageLimit = limit ?? SLOT_DETAIL_MAX_LIMIT
    recordSlotRead(key)
    // Nobody opens a chat through this read, so a page load's first screen does not wait on it.
    const first = await asBackgroundRead(() => readPage(key, pageLimit, {}, endsLate))
    /* Coverage, MEASURED against the rows this pane holds -- the same check
     * `switchSlot` runs after its bounded read, for the same reason: the window
     * extends BACKWARD from the newest row, so a pane parked on a head it paged into
     * holds rows a newest-N window never reaches however exactly that window is sized
     * to the cache's count, and this reducer replaces rather than merges when nothing
     * anchors. A cache past the clamp always reports a shortfall here: its rows
     * above the newest page are outside it by construction.
     *
     * An observed hole is closed by extending the window OLDER until its oldest row
     * anchors a cached row (`walkWindowBackTo`); the reducer then keeps the cache
     * above that anchor (`olderHeadAbovePage`). Every request on this path is
     * bounded, so the totals all count the same collapsed corpus and the walk's
     * own `total` is the comparable one. */
    // Allow / Undo must re-serve the affected reply, not keep its stale copy
    // above an otherwise overlapping page. Use the active refresh's identity rule.
    const reachMid = reachMidForTs(cache, reachTs)
    const missesReach = reachMid && !first.messages.some(m => m.meta?.mid === reachMid)
    if (legacyUnbounded || missesReach || slotCoverageShortfall({ cached: cache, window: first.messages }) > 0) {
      const countAs = import.meta.env.DEV
        ? `warm:${unplaceable ? 'no-ts'
          : legacyUnbounded
            ? cache.some(m => isDurableRow(m) && typeof m.meta?.mid === 'string' && m.meta.mid.length > 0) ? 'unidentified-floor' : 'no-identity'
            : missesReach ? 'reach-missing' : 'shortfall'}`
        : undefined
      const walked = await walkWindowBackTo(key, first, cache, reachMid, countAs, undefined, endsLate)
      /* A hole the walk cannot close: the window anchors the cache, yet the cache
       * holds a row at or after that anchor which the window lacks. Walking older
       * cannot reach a row that is NEWER than the window's start -- either a
       * rewind or rewrite removed it, or this response predates a sibling's. The
       * unbounded retry this replaces settled that with a fresh read; one fresh
       * read of the same bounded page settles it the same way, and the reducer's
       * ordered comparable-total check then decides whether rows were removed.
       * Only when the walk took no page (its rows are the first page's own array):
       * a walk that did ends on its own re-read of the newest page. */
      const paged = walked.messages !== first.messages
      if (!paged) {
        const prior = cache.filter(m => m.role !== 'thinking')
        const { cutIdx } = olderHeadAbovePage(prior, first.messages)
        if (cutIdx >= 0 && slotCoverageShortfall({ cached: prior.slice(cutIdx), window: first.messages }) > 0) {
          const fresh = await readPage(key, pageLimit, {}, endsLate)
          return { ...fresh, warmSeq, runTickAtDispatch }
        }
      }
      /* A walk that paged older yet still does not anchor the cache spent its page
       * cap. Its window is disjoint from the cache, and the
       * reducer's disjoint branches would splice the two -- a transcript with the
       * rows between them silently missing. The reducer is told to replace
       * instead: the rows above the window leave this pane, one page-back away,
       * the cost `walkWindowBackTo` documents for the other two readers. */
      const priorRows = cache.filter(m => m.role !== 'thinking')
      /* The walk also stops on a SUPERSET -- a window holding the cache's oldest
       * row -- whose own oldest row is older than the cache, so `cutIdx` misses it
       * too. That window covers the cache, so it is not disjoint, and the reducer's
       * rescue of rows newer than the page (a just-sent row, a client streaming
       * copy) must still run. Same anchor set and test as the walk itself. */
      const anchorRows = priorRows.filter(m => !isDecidedRow(m))
      const coversCache = !walked.hasMore || idAnchorsOneRow(
        anchorRows[0]?.meta?.mid, anchorRows, walked.messages,
        midOccurrences(anchorRows), midOccurrences(walked.messages))
      const walkUnanchored = paged && !coversCache
        && olderHeadAbovePage(priorRows, walked.messages).cutIdx < 0
      return { ...walked, warmSeq, runTickAtDispatch,
        ...(walkUnanchored ? { walkUnanchored: true, cacheAtDispatch: cache } : {}) }
    }
    return { ...first, warmSeq, runTickAtDispatch }
  },
)

/** A transcript array as the store held it when the reducer started: the
 *  draft's base when Immer drafted it, which is what `reuseUnchangedRows` must
 *  hand back to keep row identity. */
const plainRows = (rows: ChatMessage[] | undefined): readonly ChatMessage[] =>
  (rows && isDraft(rows) ? original(rows) : rows) ?? []

export function addSlotRefreshCases(builder: ActionReducerMapBuilder<ChatState>): void {
  builder
    .addCase(refreshSlot.fulfilled, (state, action) => {
      if (!action.payload) return
      // Payload creation and fulfillment dispatch are separate microtasks.
      // Check the revision here before any recovery write.
      if (action.meta?.recoveryRevision !== undefined &&
          (state.recoveryRevision ?? 0) !== action.meta.recoveryRevision) return
      const { key, messages, hasMore, queue, nextBefore, pageWarned } = action.payload
      if (isUnsafeKey(key)) return
      if (state.activeSlot !== key) return  // user switched away
      // An older refresh settling after a newer one already applied describes a
      // transcript that one replaced -- drop it (see `refreshAppliedSeq`).
      const refreshSeq = (action.payload as { refreshSeq?: number }).refreshSeq
      if (typeof refreshSeq === 'number') {
        const applied = (state.refreshAppliedSeq ??= {})
        if ((applied[safeKey(key)] ?? 0) > refreshSeq) return
        applied[safeKey(key)] = refreshSeq
      }
      if (action.meta?.recoveryRevision !== undefined) state.lastRecoveryRequestId = action.meta.requestId
      const reportedRunning = action.payload.running
      const running = historyReportsRunning(state, key, reportedRunning, action.payload)
      // A page that still reports a turn running after this tab recorded that
      // turn's end was captured BEFORE the end, so it is older than what the
      // tab already shows, the same as an older refresh settling after a newer
      // one (`refreshAppliedSeq` above). It is not applied at all. The refresh
      // the recorded end dispatches (`chat_done`'s, or the one the idle `slots`
      // row dispatches when it ends the turn without a `_done`, see
      // `useSlotListSync`) is captured after the end and carries every row this
      // page carries.
      const endedTurnHistory = reportedRunning && !running
      if (endedTurnHistory) return
      // This page loads the pane a failed open left empty (see `slotOpenFailed`).
      if (state.slotOpenFailed === key) state.slotOpenFailed = null
      if (state.switchSlotGone?.kind === 'failed' && state.switchSlotGone.key === key) state.switchSlotGone = null
      // A queue hand-off emits no `chat_done` for the turn it ends, so the guard
      // above cannot see a page captured before a requeued steer's drain. Such a
      // page still shows the steer's old row un-retired and lacks the drained
      // turn's own row; it is older than this tab in the same way. Its queue
      // still counts: an entry whose `queue_push` this tab missed is listed
      // only there. So the queue merges in, without the drained steer's entry.
      if (pageRegressesSupersededSteer(state.messages, messages)) {
        state.messages = hydrateQueuedBubbles(state.messages, queueAfterSupersededDrain(state.messages, messages, queue), true)
        return
      }
      if (!reportedRunning) recordEndedTurn(state, key, action.payload)
      // The rows on screen before this refresh, as plain store objects, so the
      // rebuilt transcript can hand back the ones the page repeats unchanged.
      // Every pass below that only READS the prior view reads these rather than
      // `state.messages`: each row read through the Immer draft becomes a draft
      // of its own, so walking a view of thousands of rows drafted every one,
      // and the kept head above the page then reached `reuseUnchangedRows` as
      // drafts that compare to their originals field by field instead of by
      // identity. Nothing before this point writes `state.messages`.
      const rowsBeforeRefresh = plainRows(state.messages)
      // A persisted row carrying a send's id proves that send was delivered.
      pruneDeliveredAttempts(state, key, persistedSendIds(messages))
      retainServerTotal(state, key, action.payload.total, running, undefined, action.payload.boundedRead)
      // Merge permission messages: prefer state perms (have frontend resolved flags)
      // but include API perms for any we don't have locally (e.g. arrived while disconnected)
      const statePerms = new Map<string, typeof state.messages[0]>()
      for (const m of rowsBeforeRefresh) {
        const k = isDecidedRow(m) ? decidedRowKey(m) : undefined
        if (k) statePerms.set(k, m)
      }
      const apiPerms = messages.filter(isDecidedRow)
      const apiKeys = new Set<string>()
      for (const m of apiPerms) {
        const k = decidedRowKey(m)
        if (!k) continue
        apiKeys.add(k)
        if (!statePerms.has(k)) statePerms.set(k, m)
      }
      // A PENDING elicitation card, or a card that outlives its turn, that the
      // server page no longer lists is over:
      // the gateway keeps an open ask in its bounded tail and drops it only
      // once answered or expired, so a local copy still showing buttons (this
      // tab missed the answer while disconnected) is retired as `stale`, the
      // same no-outcome retirement a permission card takes -- never left
      // actionable to 404 on every click. An answered local copy is kept as it
      // is; the tail omits those by design. Only a card the page's own window
      // reaches is judged: one older than the page's first row is not in
      // evidence either way. And only when no live frame reduced into this
      // view after the fetch was dispatched: a card delivered over the stream
      // during the round trip is newer than the snapshot, so its absence from
      // the page is not evidence it ended.
      // A card newer than the page's last row is past the snapshot's window
      // too, live frame counted or not, so it is not judged either.
      const noLiveFrameSince = (state.liveFrameSeq ?? 0) === action.payload.liveFrameSeqAtDispatch
      const pageTs = messages.map(m => transcriptTsMs(m.ts == null ? '' : String(m.ts))).filter((t): t is number => t !== null)
      const pageOldest = pageTs.length ? Math.min(...pageTs) : Infinity
      const pageNewest = pageTs.length ? Math.max(...pageTs) : -Infinity
      if (noLiveFrameSince) for (const [k, m] of statePerms) {
        if ((m.role !== 'elicitation' && m.meta?.outlives_turn !== '1') || m.meta?.resolved || apiKeys.has(k)) continue
        const at = transcriptTsMs(m.ts == null ? '' : String(m.ts))
        if (at !== null && at >= pageOldest && at <= pageNewest) statePerms.set(k, { ...m, meta: { ...m.meta, resolved: 'stale' } })
      }
      // Sort key from a transcript ts via the ONE shared parser (#6004).
      // `?? 0` keeps unreadable/absent ts sorting first, as before. The
      // comparator only needs a monotonic key, so the parser's native epoch
      // ms works directly (the old local copy returned epoch seconds —
      // scaling every readable key by 1000 preserves the order for every
      // reachable timestamp).
      const tsNum = (v: unknown): number => {
        const s = v == null ? '' : String(v)
        return transcriptTsMs(s) ?? 0
      }
      /* This page is now COUNT-MATCHED (see refreshSlot), not the whole
       * transcript, so the window it returns can SLIDE: when the server gained
       * rows while this client was away -- which is precisely the reconnect this
       * refresh exists to recover from -- the most-recent-N slice begins NEWER
       * than the transcript's own oldest loaded row, and assigning it wholesale
       * would delete that scrollback. Matching the count keeps the row COUNT, not
       * the row IDENTITIES.
       *
       * So keep any prior head sitting above the page's first row, through the
       * one shared cut `switchSlot`/`warmSlotCache` use, so a third reducer
       * cannot re-derive it and diverge. `thinking` is held out (no
       * identity, broadcast-only) and re-placed by `mergePreservedThinking`
       * below; `permission` is held out because `statePerms` re-injects the
       * client's own copies with their resolved flags, and keeping them here too
       * would seat each card twice. Identity is `meta.mid` only, so an
       * unidentified page declines the cut rather than guessing -- the same
       * boundary the two existing head-keeping reducers already stand on.
       */
      // A bubble its page strip offers (`pageWarned`) and a send the page confirms stay out of the head.
      const lifted = liftUnconfirmed(rowsBeforeRefresh, messages, queue, m => !!pageWarned?.includes(m.meta?.sendId as string))
      const priorServerRows = lifted.rows.filter(m => m.role !== 'thinking' && !isDecidedRow(m))
      const { olderHead } = olderHeadAbovePage(priorServerRows, messages)
      /* The cursor is a row OFFSET, so a kept head shifts it down by its own
       * server-row count. Both boundary cases (head proves completeness / the two
       * counts disagree) are owned by `pagingCursorAfterKeptHead`, not clamped. */
      const keptCursor = pagingCursorAfterKeptHead(
        hasMore, nextBefore, serverRowCount(olderHead))
      const merged = [...olderHead, ...messages.filter(m => !isDecidedRow(m)), ...statePerms.values()]
      const mergedWithPastes = mergePreservedPastes(rowsBeforeRefresh, merged)
      // Only sort if permissions were re-injected (they need positional merge).
      // Backend messages arrive in order; sorting with mixed ts formats reorders them.
      const sorted = statePerms.size > 0
        ? mergedWithPastes.sort((a, b) => tsNum(a.ts) - tsNum(b.ts))
        : mergedWithPastes
      // Reasoning is client-only (never persisted server-side); re-insert it so
      // a finished turn's thinking block survives this refresh.
      // Coverage from the PURE fetched page (`messages`): `sorted` carries
      // re-injected preserved permission cards, which must not vouch for
      // history the snapshot never covered.
      /* `windowComplete` defaults to TRUE, which was accurate while this fetch was
       * unbounded and is a claim a count-matched page cannot make. It gates the
       * `ambiguous()` skip, so an over-claim lets a text-anchored block seat on a
       * duplicate answer inside the window while its real anchor sits above it.
       * Same value as the `reinsertThinkingOrphans` call below and as
       * `switchSlot.fulfilled` -- the retained head is part of the loaded window,
       * so raw `hasMore` would park reasoning whose anchor is already on screen. */
      state.messages = preserveSettledStopState(rowsBeforeRefresh, deduplicateByMid(preserveSettledUpsertRows(rowsBeforeRefresh, preserveSettledMcpOauth(rowsBeforeRefresh, mergePreservedThinking(rowsBeforeRefresh, mergePreservedClientTs(rowsBeforeRefresh, sorted), messages, !keptCursor.hasMore)))))
      // A refresh rebuilds `messages` wholesale, so parked reasoning has to be re-seated
      // here too — otherwise it stays invisible until the next slot switch.
      // (Re-seating only ADDS client-only thinking rows, which by contract
      // never carry a server-minted mid, so the deduplicateByMid pass above
      // stays authoritative for the rebuilt history.)
      const parkedOnRefresh = (state.thinkingOrphans ??= {})
      // `windowComplete` describes the LOADED window, not the fetch: `messages`
      // now carries the retained head, so a raw `hasMore` would park reasoning
      // whose anchor is already on screen.
      const seatedOnRefresh = reinsertThinkingOrphans(state.messages, parkedOnRefresh[safeKey(key)] ?? [], !keptCursor.hasMore)
      state.messages = seatedOnRefresh.list
      parkedOnRefresh[safeKey(key)] = seatedOnRefresh.remaining
      // Re-hydrate queued bubbles through the SAME shared path as
      // switchSlot/warmSlotCache. The merge above is rebuilt from server
      // history + preserved perms/thinking and carries no `queued` bubbles, so
      // without this a refresh (e.g. the one fired on chat_done) would vanish a
      // user's pending queued messages. Routing all three slot-detail reducers
      // through hydrateQueuedBubbles is what stops them drifting apart again.
      state.messages = hydrateQueuedBubbles(state.messages, queue)
      /* A send made while this page was in flight is in neither half of it:
       * the page was read before the send. Keep those user rows (after the
       * page, ahead of any queued bubbles, in send order, and above every kept
       * row that followed them on screen: a permission card the send's turn
       * raised must stay below its send, or the approval bar, which reads only
       * below the last user row, goes blank under a turn waiting on it), and
       * keep the run state the send established: the page's `running: false` describes the
       * slot before the turn the send opened, and taking it would idle the
       * slot under that turn -- "user row last, slot idle" is the shape the
       * composer offers Resume on. Same guard as `switchSlot.fulfilled`'s
       * `pagePredatesLiveSend`; a page that caught the send, or reports
       * running, is current and lands as before. */
      const liveSends = liveSendsSince(rowsBeforeRefresh, action.payload.idsAtDispatch, state.messages, queue)
      if (liveSends.length) {
        let end = state.messages.length
        while (end > 0 && state.messages[end - 1].role === 'queued') end -= 1
        // Live reasoning carries only its client-minted `clientTs`, so that is
        // its key here; a permission card is keyed as `statePerms` keys it.
        const keysOf = (m: ChatMessage): string[] => {
          const keys = rowIdentities(m)
          const decided = isDecidedRow(m) ? decidedRowKey(m) : undefined
          if (decided) keys.push(decided)
          const clientTs = m.meta?.clientTs
          if (typeof clientTs === 'string' && clientTs) keys.push(`client:${clientTs}`)
          return keys
        }
        for (const send of liveSends) {
          const below = new Set(rowsBeforeRefresh.slice(rowsBeforeRefresh.indexOf(send) + 1).flatMap(keysOf))
          let at = state.messages.findIndex((m, i) => i < end && keysOf(m).some(k => below.has(k)))
          if (at < 0) at = end
          state.messages.splice(at, 0, send)
          end += 1
        }
      }
      // The lifted bubbles whose send the page lacks go back in place.
      state.messages = reinsertUnconfirmed(state.messages, lifted.held, rowsBeforeRefresh, queue)
      // The segment, tool and card rows a live frame added after the page was read
      // (see `rowsLandedDuringFetch`). One proves an idle page was read before the
      // turn that wrote it, as a live send does (`switchSlot.fulfilled` reads it
      // so), and that turn's reply is the tab's own as on a running page.
      const landedDuringRead = rowsLandedDuringFetch(rowsBeforeRefresh, action.payload.idsAtDispatch, state.messages)
      const raced = running || landedDuringRead.length > 0
        ? racedStreamingRows(rowsBeforeRefresh, messages, state.messages, floorForGen(state.lastChunkSeq, state.lastChunkGen, snapshotChunkGen(messages)))
        : undefined
      if (raced?.replace) {
        const streamAt = state.messages.findLastIndex(m => m.role === 'streaming')
        if (streamAt >= 0) state.messages.splice(streamAt, 1, ...raced.rows)
      } else if (raced) {
        let at = state.messages.length
        while (at > 0 && state.messages[at - 1].role === 'queued') at -= 1
        const rowAt = rowsBeforeRefresh.indexOf(raced.rows[raced.rows.length - 1])
        for (const send of liveSends) {
          if (rowsBeforeRefresh.indexOf(send) <= rowAt) continue
          const ids = rowIdentities(send)
          const sendAt = state.messages.findIndex(m => rowIdentities(m).some(id => ids.includes(id)))
          if (sendAt >= 0) at = Math.min(at, sendAt)
        }
        state.messages.splice(at, 0, ...raced.rows)
      }
      // Each one `raced` has not put back goes after the nearest row above it on
      // screen that the rebuilt view holds, and past any page row the view never
      // held (one the tab missed), since a live row is newer than the whole page.
      // So a tool card keeps its place between its segment and the reply; one with no
      // such row goes last, above the queue.
      const liveRows = tailNotInPage(landedDuringRead, state.messages)
      // A live segment finalizes the text the page still folds into its streaming
      // row. `raced` has already replaced that row, or the page had none and the
      // only streaming row is the tab's own reply.
      if (!raced && liveRows.some(m => m.role === 'assistant')) state.messages = state.messages.filter(m => m.role !== 'streaming')
      const viewIds = new Set(identitiesOf(rowsBeforeRefresh))
      for (const row of liveRows) {
        const rowAt = rowsBeforeRefresh.indexOf(row)
        let at = -1
        for (let prev = rowAt - 1; prev >= 0 && at < 0; prev -= 1) {
          // The reply streaming right above the row (a stop card pressed under it)
          // has no identity; the rebuilt view's own streaming row stands for it.
          if (prev === rowAt - 1 && rowsBeforeRefresh[prev].role === 'streaming') {
            at = state.messages.findLastIndex(m => m.role === 'streaming')
            continue
          }
          const ids = rowIdentities(rowsBeforeRefresh[prev])
          if (ids.length) at = state.messages.findIndex(m => rowIdentities(m).some(id => ids.includes(id)))
        }
        if (at < 0) {
          at = state.messages.length
          while (at > 0 && state.messages[at - 1].role === 'queued') at -= 1
        } else {
          at += 1
          while (at < state.messages.length && state.messages[at].role !== 'queued') {
            const ids = rowIdentities(state.messages[at])
            if (!ids.length || ids.some(id => viewIds.has(id))) break
            at += 1
          }
        }
        state.messages.splice(at, 0, row)
      }
      const pagePredatesLiveSend = !running && (liveSends.length > 0 || landedDuringRead.length > 0)
      // The active slot's server snapshot flipping to running is a turn
      // start (see `ChatState.runEpoch`), as it is in
      // syncSlotRunningFromServer; the hand-back in `enterActiveSlot` reads
      // the epoch to tell a turn that ran on screen from a slot that saw
      // nothing.
      if (running && !state.slotRunning) bumpRunEpoch(state, key)
      if (!pagePredatesLiveSend) {
        state.slotRunning = running
        state.slotStopping = action.payload.stopping ?? false
      }
      /* A snapshot that says the slot is NOT running settles the stream state
       * too, not only `slotRunning`. A turn that dies with the gateway sends no
       * `_done`, so the tab that watched it stream still holds
       * `slotState === 'streaming'` when the socket reconnects. Left there,
       * `selectComposerBusy` keeps the composer on Stop and the Resume button
       * for the restart's interruption row never renders, though the row and
       * its card did arrive. The live-frame counter guards the one case where
       * the snapshot is stale: a frame of a NEW turn reduced after this fetch
       * was dispatched, which owns the stream state from then on
       * (`noLiveFrameSince`, read above). */
      if (!running && !pagePredatesLiveSend && (action.meta?.recoveryRevision !== undefined || noLiveFrameSince)) {
        state.slotState = 'idle'
        state.slotStopping = false
        finalizeTrailingStreaming(state.messages)
        // This is the turn's end for this tab (no `_done` reached it), and an
        // idle `slots` row that lands later finds the chat idle and settles
        // nothing (`settleEndedActiveTurn`), so the calls it left settle here.
        settleUnreturnedToolCalls(state.toolLog, action.payload.readStartedAt)
      }
      // Last write to `messages` in this reducer: every helper above may copy or
      // edit rows in place, and a reused row is frozen store state. Most turn
      // ends repeat every row but the last turn's, so the turn grouper and the
      // memoised rows re-render that turn alone.
      state.messages = reuseUnchangedRows(rowsBeforeRefresh, state.messages)
      publishCrewItems(state, action.payload.crewItems, reportedRunning)
      if (!pagePredatesLiveSend) state.pendingTurnSlot = null
      // Same seeding as switchSlot: this refresh is the reconnect recovery,
      // and the frames that raced it are exactly the ones it must not let
      // through a second time (the duplicated leading fragment).
      // A snapshot of a slot that is NOT running says no stream is in flight:
      // the floor is cleared, so a lost `_done` cannot leave the closed
      // turn's seq in place to swallow the next turn's opening chunks.
      if (running) {
        const snapGen = snapshotChunkGen(messages)
        state.lastChunkSeq = raiseChunkSeq(floorForGen(state.lastChunkSeq, state.lastChunkGen, snapGen), snapshotChunkSeq(messages))
        if (snapGen !== undefined) state.lastChunkGen = snapGen
      } else if (!pagePredatesLiveSend) {
        // A page that predates a live send has no say on that turn's stream:
        // the floor its chunks raised stays.
        state.lastChunkSeq = undefined
      }
      setPagingCursor(state, keptCursor.hasMore, keptCursor.nextBefore)
      seedContextUsage(state, key, action.payload.context)
      settleToolLogFromRows(state.toolLog, messages, action.payload.readStartedAt)
      // A view that opened mid-call read `tool_running` from its page and has no tool-log entry. A snapshot
      // whose rows show no call still running hands the quiet back to the model, as the call's own result does.
      if (state.slotState === 'tool_running' && !state.toolLog.some(e => e.type === 'tool')
        && !endsInRunningCall(state.messages)) state.slotState = 'streaming'
    })
    .addCase(warmSlotCache.fulfilled, (state, action) => {
      if (!action.payload) return
      const { key, messages: fetchedMessages, queue, hasMore, total, warmSeq } = action.payload
      // Set when the thunk's window walk paged older without anchoring the cache.
      const walkUnanchored = (action.payload as { walkUnanchored?: boolean }).walkUnanchored === true
      if (isUnsafeKey(key)) return
      // Slot became active between dispatch and fulfilment — switchSlot now
      // owns its messages, so leave the cache for it to manage.
      if (state.activeSlot === key) return
      // A persisted row carrying a send's id proves that send was delivered.
      pruneDeliveredAttempts(state, key, persistedSendIds(fetchedMessages))
      // Same stale-page rule as `refreshSlot.fulfilled`, against this pane's
      // cache: a warm captured before a requeued steer drained is older than it.
      // Its queue merges in, as for a refresh.
      const warmCache = state.slotMessages?.[safeKey(key)] ?? []
      if (pageRegressesSupersededSteer(warmCache, fetchedMessages)) {
        if (warmCache.length) {
          const merged = hydrateQueuedBubbles(warmCache, queueAfterSupersededDrain(warmCache, fetchedMessages, queue), true)
          // The merge moves only queued rows, so the bounded page's last row
          // keeps its identity; re-index it rather than drop the bound. The
          // paging markers stay as they are (`hasMore` undefined).
          const bounded = state.slotPaneBounded?.[safeKey(key)]
          const lastBounded = bounded !== undefined && bounded > 0 ? warmCache[bounded - 1] : undefined
          const at = lastBounded ? merged.indexOf(lastBounded) : -1
          writeSlotPage(state, key, merged, undefined, at >= 0 ? at + 1 : undefined)
        }
        return
      }
      const reportedRunning = action.payload.running
      const running = historyReportsRunning(state, key, reportedRunning, action.payload)
      const endedTurnHistory = reportedRunning && !running
      // Keep an ended turn's fetched stream from becoming the append target for
      // a successor. Copy first so reducer application never mutates the action.
      const messages = endedTurnHistory
        ? fetchedMessages.map(message => ({ ...message }))
        : fetchedMessages
      if (endedTurnHistory) finalizeAllStreaming(messages)
      if (!state.slotMessages) state.slotMessages = {}
      if (!state.slotPaneHasMore) state.slotPaneHasMore = {}
      // Preserve permission flags resolved client-side but not yet reflected
      // in the refetched history (a grid pane can resolve an approval between
      // the server snapshot and this warm), then collapse the pane's
      // optimistic/streamed/echoed messages to the canonical history.
      // An elicitation's decision travels with the answer that was sent
      // (`meta.answer`, written by the resolution frame), so both are kept.
      const localResolved = new Map<string, { resolved: unknown; answer?: unknown }>()
      for (const m of (state.slotMessages[key] || [])) {
        const k = isDecidedRow(m) && m.meta?.resolved ? decidedRowKey(m) : undefined
        if (k) localResolved.set(k, { resolved: m.meta!.resolved, ...(m.meta!.answer !== undefined ? { answer: m.meta!.answer } : {}) })
      }
      // The backend never stores `meta.pastes`, so re-collapse the pane's sent pastes first.
      const hydrated = mergePreservedPastes(warmCache, messages).map(m => {
        const k = isDecidedRow(m) ? decidedRowKey(m) : undefined
        const local = k ? localResolved.get(k) : undefined
        return local ? { ...m, meta: { ...m.meta, ...local } } : m
      })
      // Hydrate queued bubbles through the single shared path
      // (hydrateQueuedBubbles). Without this, warming a background slot's cache
      // dropped its pending queued bubbles, so switching to that slot rendered
      // the completed history minus anything the user had queued behind the
      // in-flight turn (the bubbles only reappeared on a later full fetch).
      // Routing every slot-detail reducer through the one helper is what keeps
      // this from silently diverging from switchSlot/refreshSlot again.
      const warmed = hydrateQueuedBubbles(hydrated, queue)
      // A bounded warm replacing the array wholesale deletes scrollback under a
      // reader, so keep any older head that sits above the warm's first row.
      // The server queue is authoritative for every pane, so a branch that
      // keeps prior rows must not keep the stale queued ones alongside it.
      const priorAll = hydrateQueuedBubbles(state.slotMessages[safeKey(key)] ?? [], queue)
      // Reasoning is broadcast-only and never persisted, so it is not a SERVER
      // row and must not drive this reconciliation: it carries no identity, so
      // the rescue below would keep it under "decline, not guess" and append a
      // second copy of a block the helper re-places at the end. Held out here
      // and restored by that helper, which appends any block it cannot anchor,
      // so holding it out cannot lose one. An unconfirmed send's rows are client-only too and go back
      // through `reinsertUnconfirmed`. While the turn is pending only confirmed ones leave; the rest go
      // through the merge with the other prior rows.
      const priorRun = state.slotRun[safeKey(key)]
      const { rows: prior, held } = liftUnconfirmed(priorAll.filter(m => m.role !== 'thinking'), warmed, queue, () => !priorRun?.pendingTurn)
      // Identity is meta.mid only: two rows can share a ts, so a ts match can
      // cut at the wrong row and drop one. No mid means decline, not guess.
      const { cutIdx, olderHead } = olderHeadAbovePage(prior, warmed)
      // Disjoint-and-behind means a disconnect, not legacy rows: a strict ts
      // ORDER test on PARSED instants (not raw strings, not an identity match).
      const priorNewestTs = tsEpoch(prior[prior.length - 1]?.ts)
      const warmOldestTs = tsEpoch(warmed[0]?.ts)
      const longerPrior = cutIdx < 0 && prior.length > warmed.length
      const priorEndsBeforePage = longerPrior
        && priorNewestTs !== null && warmOldestTs !== null && priorNewestTs < warmOldestTs
      // No identity to cut on (legacy rows carry no mid), so replacing would drop
      // scrollback the pane already loaded -- keep the longer array instead.
      const keptPrior = longerPrior && !priorEndsBeforePage
      // Anchor on the newest prior row the warm still represents; rows after it
      // are newer than the page. The warm's own newest row can carry no identity.
      const warmIds = new Set<string>()
      for (const m of warmed) for (const id of rowIdentities(m)) warmIds.add(id)
      let anchorIdx = -1
      for (let i = prior.length - 1; i >= 0; i--) {
        if (rowIdentities(prior[i]).some(id => warmIds.has(id))) { anchorIdx = i; break }
      }
      // A fall in the server's own count means history was truncated between
      // that fetch and this one, so a row this pane still holds after the
      // anchor was DISCARDED rather than merely missed by an early page. No
      // retained count means no delta to read, so decline and keep the rescue.
      const priorTotal = state.slotServerTotal?.[safeKey(key)]
      // A count from a response that PREDATES the one which set the baseline is
      // stale, not a truncation. Unknown order still suppresses -- decline, not guess.
      const priorSeq = state.slotServerTotalSeq?.[safeKey(key)]
      const staleTotal = typeof warmSeq === 'number' && typeof priorSeq === 'number'
        && warmSeq < priorSeq
      // Bounded pages and their coverage walks report the same collapsed corpus
      // count. Compare and retain the payload's total directly; boundedRead still
      // governs whether a running snapshot can establish a retained baseline.
      const serverShrank = typeof priorTotal === 'number' && typeof total === 'number'
        && total < priorTotal && !staleTotal
      const anchorIds = anchorIdx >= 0 ? rowIdentities(prior[anchorIdx]) : []
      const warmAnchorIdx = warmed.findIndex(m => rowIdentities(m).some(id => anchorIds.includes(id)))
      // A `streaming` row is minted client-side by the first chunk and carries
      // no identity — and stays identity-less when a snapshot idles the slot
      // and finalizes it to `assistant` (syncSlotRunningFromServer), because
      // only the server's own assistant frame brings the `mid`. The rescue
      // keeps identity-less rows as "newer than the page". This one is not
      // when the page carries the same reply AT LEAST as far as the client
      // has it: the page's row IS that row, and keeping the copy renders the
      // reply twice — after a reconnect mid-turn, live chunks would then append
      // to the stale copy ("0..19 | 0..5 | 20..") until the end-of-turn warm;
      // after a turn that ended offline, the stale copy would sit under the
      // final reply for good. "At least as far" is proven, never assumed: a
      // final `assistant` row (no streaming row left on the page) folds every
      // chunk of the reply, and a page streaming row supersedes a client
      // streaming row only when its `seq` is at or past the client's replay
      // floor (same generation). A client copy the page cannot vouch for — a
      // chunk raced the fetch, the page carries no `seq`, the page has no reply
      // row past the anchor yet, or a client-finalized copy meets a page that
      // still says streaming — is kept: decline, not guess. Kept copies keep
      // the pre-existing behavior (the end-of-turn warm reconciles them).
      const fetchedAnchorIdx = fetchedMessages.findIndex(m => rowIdentities(m).some(id => anchorIds.includes(id)))
      const pageTail = fetchedAnchorIdx >= 0 ? fetchedMessages.slice(fetchedAnchorIdx + 1) : fetchedMessages
      const pageStreamSeq = snapshotChunkSeq(fetchedMessages)
      const pageFinalReply = !fetchedMessages.some(m => m.role === 'streaming') && pageTail.some(m => m.role === 'assistant')
      const clientSeq = floorForGen(priorRun?.lastChunkSeq, priorRun?.lastChunkGen, snapshotChunkGen(fetchedMessages))
      const pageStreamCoversClient = pageStreamSeq !== undefined
        && (clientSeq === undefined || pageStreamSeq >= clientSeq)
      const supersededByPage = (m: ChatMessage) => rowIdentities(m).length === 0 && (
        (m.role === 'streaming' && (pageFinalReply || pageStreamCoversClient))
        || (m.role === 'assistant' && pageFinalReply))
      // The page's reply row answers the page's LAST turn, so only the copy
      // that sits before the next turn boundary in the prior tail can be a
      // copy of it. A user or inject row past the anchor starts a turn the
      // page predates (a send that landed while the fetch was in flight): that
      // turn's live streaming row is not on the page at all and is kept
      // whole, whatever the page says about the earlier reply.
      const tail = prior.slice(anchorIdx + 1)
      const nextTurnAt = tail.findIndex(m => m.role === 'user' || m.role === 'inject')
      const beforeNextTurn = new Set(tail.slice(0, nextTurnAt >= 0 ? nextTurnAt : tail.length))
      const rescuable = anchorIdx >= 0 && !serverShrank && !walkUnanchored
        ? tailNotInPage(tail, warmed).filter(m => !(beforeNextTurn.has(m) && supersededByPage(m)))
        : []
      // A rewrite REPLACES a reply, so the count holds while the post-anchor rows
      // differ. Equal tail LENGTH is what separates that from a real newer row.
      const sameCountRewrite = rescuable.length > 0 && warmAnchorIdx >= 0 && !staleTotal
        && typeof priorTotal === 'number' && typeof total === 'number' && total === priorTotal
        && prior.length - anchorIdx === warmed.length - warmAnchorIdx
      const newerTail = sameCountRewrite ? [] : rescuable
      // A confirmed shrink means those rows were REMOVED, so the disjoint branches
      // below would restore them. It sits after the head: `cutIdx > 0` vs `< 0`.
      // An unanchored walk replaces too: either disjoint branch would publish the
      // gap between cache and walked window as contiguous history.
      // The page's streaming row can fold a reply segment the tab finalized
      // after the read (a tool boundary raced the fetch). The finalized segment
      // is rescued below, so that fold is dropped rather than shown beside it.
      const page = withoutFinalizedFold(warmed, newerTail)
      const base = olderHead.length
        ? [...olderHead, ...page]
        : serverShrank || walkUnanchored
          ? page
          : priorEndsBeforePage
            ? [...prior, ...tailNotInPage(page, prior)]
            : keptPrior ? prior : page
      // The rescued tail recovers prior rows the base DROPPED, so a base already
      // carrying all of prior must not append it again -- that duplicates rows.
      const keepsAllPrior = keptPrior || priorEndsBeforePage
      const mergedRaw = reinsertUnconfirmed(newerTail.length && !keepsAllPrior ? [...base, ...newerTail] : base, held, priorAll, queue)
      // A queued row has no identity, so both merge branches keep one the warm
      // already re-added; collapsing once dedupes it and restores queued-last.
      // A pending coordinator card lives only in this cache (see
      // `coordinatorApprovals`), so the page cannot carry it. `boundedLen`
      // below finds the page's last row by reference, so a kept card seated
      // above that row still leaves the marker on it.
      const merged = keepPendingCoordinatorApprovals(priorAll, hydrateQueuedBubbles(mergedRaw, queue))
      // Restore the preserved reasoning onto the reconciled list. A slot the
      // user switched AWAY from mid-turn holds its blocks only in this cache
      // (switchSlot.pending caches `state.messages` wholesale) and this warm is
      // driven by that slot's own chat_done, so rebuilding from server history
      // -- which never holds a thinking row -- dropped every block instead of
      // only misplacing the later ones.
      // Coverage from the PURE fetched page (`hydrated` — the payload rows,
      // before hydrateQueuedBubbles re-attaches client queued bubbles):
      // `merged` can carry rescued prior-cache rows and queued bubbles, which
      // must not vouch for history the snapshot never covered.
      const revived = mergePreservedThinking(priorAll, merged, hydrated)
      // Omitting boundedLen DELETES the marker, while omitting hasMore keeps the
      // OLD value -- and its presence is what stops a late hydrate prepending.
      const warmIsPrefix = base === page
      // The marker is an INDEX INTO the array written, and reviving inserts rows
      // above it, so it is re-derived against `revived` rather than taken as
      // `warmed.length`. The helper pushes incoming rows by reference, so the
      // warm's own last row locates the boundary; a miss falls back to the
      // unrevived length rather than guessing.
      // Queued bubbles are not server page rows and the collapse above moves
      // them past the tail, so the boundary tracks the page's own last row.
      const pageRows = page.filter(m => m.role !== 'queued')
      const boundaryIdx = pageRows.length ? revived.indexOf(pageRows[pageRows.length - 1]) : -1
      const boundedLen = boundaryIdx >= 0 ? boundaryIdx + 1 : pageRows.length
      // An unanchored walk may replace only the cache it read. Immer changes the
      // array identity for appends, nested row edits, and replacement pages alike.
      // A changed cache keeps its rows AND paging markers until the next warm.
      const cacheAtFulfil = state.slotMessages[safeKey(key)]
      const cacheUnchanged = (isDraft(cacheAtFulfil) ? original(cacheAtFulfil) : cacheAtFulfil)
        === action.payload.cacheAtDispatch
      if (!walkUnanchored || cacheUnchanged) {
        // Row reuse keeps every position, so `boundedLen` still indexes the
        // page's last row in the array written.
        writeSlotPage(state, key, reuseUnchangedRows(plainRows(cacheAtFulfil), preserveSettledUpsertRows(plainRows(cacheAtFulfil), revived)), warmIsPrefix ? hasMore : undefined,
          warmIsPrefix && hasMore ? boundedLen : undefined,
          action.payload.nextBefore)
      }
      retainServerTotal(state, key, total, reportedRunning, warmSeq, action.payload.boundedRead)
      // The run-state write is ORDERED against the live frame writers by the
      // entry's receipt tick (`ChatState.slotRun`). The warm is a
      // point-in-time snapshot, and the frame writers (chunk -> streaming,
      // _done -> idle) are ordered, so the question is whether any of them
      // ran between the snapshot and this reducer. The reconnect caller
      // dispatches this warm only after `ws.onopen`, so every frame the tab
      // missed while the socket was down is OLDER than the snapshot by
      // construction; the only frames that can be newer are the ones this
      // tab applied after the thunk captured `runTickAtDispatch`, and each
      // of those bumped the tick. An unchanged tick therefore makes the
      // snapshot the newest view of the run state in BOTH directions:
      //   - `running: false` idles the entry: the turn ended while the socket
      //     was down (idempotent with the `_done` frame, the turn-done
      //     caller's belt-and-braces contract);
      //   - `running: true` promotes an idle entry to streaming: the turn
      //     STARTED while the socket was down, and without this write the
      //     pane read idle -- composer unlocked, no indicator -- until its
      //     first post-reconnect frame, minutes in a quiet phase.
      // A changed tick means an ordered writer won and the snapshot is
      // stale: a `_done` that idled the pane before a `running: true`
      // snapshot reduced is kept (a promotion there resurrected a finished
      // pane, wedging its composer locked with no healer inside the
      // reconnect suppression window), and so is a new turn's first chunk
      // that landed before a `running: false` snapshot reduced. The thunk
      // always stamps the tick (an absent entry reads 0), so a payload
      // without one is not a production shape and is treated as stale.
      // Warm against warm is a separate order: two warms for one slot
      // resolve in any order and neither consumes the tick, so the one with
      // the higher `warmSeq` is the newer snapshot whichever lands first --
      // an older warm landing after a newer one's verdict declines
      // (`runWarmSeq`), and a newer one landing after an older one's still
      // applies.
      const runAtFulfil = state.slotRun[safeKey(key)]
      const olderThanApplied = typeof warmSeq === 'number' && (runAtFulfil?.runWarmSeq ?? 0) >= warmSeq
      const ordered = !olderThanApplied && (runAtFulfil?.tick ?? 0) === action.payload.runTickAtDispatch
      if (!running) {
        if (ordered) {
          if (!reportedRunning) recordEndedTurn(state, key, action.payload)
          const run = (state.slotRun[safeKey(key)] ??= { state: 'idle' })
          applyWarmRunState(run, 'idle', warmSeq)
          run.lastChunkSeq = undefined
          // Deliberately NOT synced into the failed-switch origin snapshot:
          // this write comes from an HTTP snapshot, not a live frame, and
          // the origin snapshot is fed only by the ORDERED frame writers in
          // applyNonActiveFrame so a fulfillment landing mid-switch cannot
          // mark a mid-turn origin idle and have the restore unlock its
          // composer.
        }
      } else {
        if (ordered) {
          const run = (state.slotRun[safeKey(key)] ??= { state: 'idle' })
          // Promote only FROM idle: a busier ordered state (tool_running,
          // compacting) already says the turn is live and is not downgraded
          // to streaming. The verdict is recorded either way so an older
          // warm cannot land after it.
          if (run.state === 'idle') {
            // The FIRST busy signal after idle counts a turn start, as a
            // chunk does (see `ChatState.runEpoch`).
            bumpRunEpoch(state, key)
            applyWarmRunState(run, 'streaming', warmSeq)
            // Not synced into the origin snapshot, for the reason given on
            // the idle write above.
          } else {
            applyWarmRunState(run, null, warmSeq)
          }
        }
        // A running pane's warm carries the newest chunk seq its streaming
        // row stands for; raise (never lower) the background replay floor so
        // a live chunk that raced this warm is not applied a second time.
        // The floor is monotonic, so it needs no tick guard.
        const seeded = snapshotChunkSeq(messages)
        if (seeded !== undefined) {
          const run = (state.slotRun[safeKey(key)] ??= { state: 'idle' })
          const snapGen = snapshotChunkGen(messages)
          run.lastChunkSeq = raiseChunkSeq(floorForGen(run.lastChunkSeq, run.lastChunkGen, snapGen), seeded)
          if (snapGen !== undefined) run.lastChunkGen = snapGen
        }
      }
      seedContextUsage(state, key, action.payload.context)
      // A mounted background pane's tool log misses a `tool_result` sent while
      // the socket was down, as the active one does.
      settleToolLogFromRows(state.slotActivity[key]?.toolLog, fetchedMessages, action.payload.readStartedAt)
    })
}
