/** Switching the active pane to a slot: the `switchSlot` thunk (a bounded,
 *  coverage-checked slot-detail read), its pending / fulfilled / rejected
 *  reducers (the atomic handover, the merge onto the cached transcript, and the
 *  unwind to the pre-switch selection when the target is gone), and the
 *  pane-level notice a failed user gesture raises. */
import { createAction, createAsyncThunk, type ActionReducerMapBuilder } from '@reduxjs/toolkit'
import type { RootState } from '../index'
import type { ChatMessage } from '../../types'
import { emitSlotRead, newerTs, newestServerRowTs } from '../../lib/slotReadRelay'
import { isStopEvent } from '../../lib/stopEvent'
import { requestMessageJump } from '../../lib/pendingMessageJump'
import { devLog, inspectorOn } from '../../dev/scrollInspector'
import { armConfirmedCloseHold, markSlotRead, confirmOrphanUnread, removeSlotOptimistic, selectSlotListRestoring } from '../dashboardSlice'
import { slotLastTsOf } from '../slotLastTs'
import { mergePreservedPastes } from '../../utils/pasteTokens'
import { errMessage, isMissingSlotError, type StatusRejection } from '../../utils/thunkError'
import { i18nT } from '../../i18n/t'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { recentErrors, recordError, redactSecrets, type ErrorReport } from '../../utils/errorReport'
import { chatSlotDetailPath } from '../../api/chatSlotPaths'
import { asFrontRead } from '../../api/readGate'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
import type { ChatState } from './state'
import { fetchSlotDetail, isUnsafeKey, normalizeSlotDetail, safeKey, type SlotQueueItem } from './wire'
import { publishCrewItems } from './crewApiItems'
import { deduplicateByMid, endsInRunningCall, finalizePageStreaming, floorForGen, isDurableRow, olderHeadAbovePage, pageAnswersLocalPrompt, pageRegressesSupersededSteer, rowIdentities, preserveSettledMcpOauth, preserveSettledStopState, preserveSettledUpsertRows, queueAfterSupersededDrain, raiseChunkSeq, sameTranscript, serverRowCount, snapshotChunkGen, snapshotChunkSeq, tailNotInPage, transcriptTsMs, unconfirmedSendOf } from './transcript'
import { abortActiveOlderFetch, pagingCursorAfterKeptHead, slotCoverageShortfall, slotSwitchFetchLimit } from './paging'
import { mergePreservedThinking, reinsertThinkingOrphans, type ThinkingAnchor } from './thinking'
import { cardOutlivesTurn, keepPendingCoordinatorApprovals } from './coordinatorApprovals'
import { endBootChat, isBootChat } from './bootChat'
import {
  bumpRunEpoch,
  enterActiveSlot,
  historyReportsRunning,
  pushHistory,
  recordEndedTurn,
  withoutKey,
} from './runState'
import { closeWindow } from './historyWindow'
import { parkActiveTranscript, retainServerTotal, seedContextUsage, setPagingCursor, writeSlotPage } from './slotCache'
import { hydrateQueuedBubbles } from './queue'
import { loadSlotActivity, settleToolLogFromRows } from './activity'
import { walkWindowBackTo } from './windowWalk'
import { persistedSendIds, pruneDeliveredAttempts } from './sendAttempts'
import { deliveryWarningsFor } from '../../utils/deliveryWarning'

/** `switchSlot`'s argument. The plain-string spelling is the overwhelmingly
 *  common one; the object form exists for caller classes that must opt out of a
 *  default or opt into a surface:
 *
 *  - `keepTargetOnMissing`: the ONE caller class that must NOT have a 404
 *    unwound — a switch into a slot the caller just created (e.g. the error
 *    handoff), where a 404 is a create/fetch race on a slot that exists and
 *    the seeded composer must stay visible. Handling it as a per-call option
 *    keeps the decision inside the reducer's atomic unwind instead of a caller
 *    patching half the state back afterwards -- the exact #6260 failure class
 *    this fix removes.
 *  - `announceOnMissing`: a USER-FACING gesture on a reference to a listed
 *    session — the sidebar rows, the command palette recents, the command
 *    bar's session picker, the notification panel's go-to-chat buttons, the
 *    keyboard session jump. On a 404 the thunk then says
 *    why the gesture did nothing and evicts the gone entry synchronously via
 *    `removeSlotOptimistic` (#6372) — but only when the selection escapes the
 *    gone key (the rejected reducer restores a differing `slotSwitchOrigin`);
 *    evicting the session the user was already in would leave `activeSlot`
 *    naming a row the sidebar no longer lists. It is opt-IN because the remaining
 *    caller classes self-handle their 404 — the side-chat re-bind and
 *    worktree-open paths render their own in-page error, creation and
 *    recovery paths (an app's own page, cold-boot restore, the
 *    Slack-token reconnect) silently fall back to a fresh session — so
 *    announcing there would double-report or contradict a successful
 *    recovery.
 *  - `automatic`: the chat page's own auto-select after it lost the active
 *    chat. The move counts in `activeSlotAutoMoves`, so a pending fork still
 *    opens its child (see `forkMayOpen`).
 *  - `requestSeq`: a fork opening its child, with the fork's origin `seq`.
 *    The move counts in `activeSlotRequestMoves`, so a request clicked after
 *    the fork still opens, and one clicked before it does not take the view
 *    back (see `forkMayOpen`).
 *  - `pick`: the person asked for this switch from an in-app session link or
 *    the desktop menu (`shell/nav/openInAppPath.ts`), an open forwarded from a
 *    popout (`shell/appShell.tsx`), or the hub's pane-open
 *    (`lib/crewDeepLink.ts`). It counts in `ChatState.pickedOpens`, which
 *    `noLaterPick` reads, but records no `userOpen`, so it reads no cron note.
 *  - `gesture`: the user opened this session themselves, by a click, a key or
 *    a palette pick in this window. Only then does the switch record
 *    `ChatState.userOpen`, which reads that chat's cron notes (#23564).
 *    Opt-IN and separate from `announceOnMissing`: some announced switches
 *    are the page's own (a late `?sid=` recovery, a forwarded nav intent), and
 *    those must never count as the user having looked.
 *  - `leaveSplit`: this open must replace Split View with the requested
 *    session, because the grid may not contain it.
 *  - `quietOnMissing`: with `announceOnMissing`, a 404 raises no notice and
 *    evicts nothing, because the caller checks the closed-session history
 *    itself (an in-app session link). Other failures are still announced.
 *  - `opensTab`: an open from outside the chat page (the Command Bar) that
 *    gets its own session tab when "Open Sessions in Their Own Tab" is on, as
 *    a sidebar click does. Recorded as `ChatState.lastOwnTabOpen`.
 *  - `identity`: the conversation meant. A key that holds another one now is
 *    missing, as a 404. */
export type SwitchSlotArg = string | { key: string; keepTargetOnMissing?: boolean; announceOnMissing?: boolean; automatic?: boolean; requestSeq?: number; pick?: boolean; gesture?: boolean; leaveSplit?: boolean; quietOnMissing?: boolean; opensTab?: boolean; identity?: string }

/** The slot key of a `switchSlot` argument, in either spelling. Non-object
 *  values pass through untouched: a hand-rolled test dispatch can omit
 *  `meta.arg` entirely (see the fulfilled reducer's requestId note), and the
 *  reducers' pre-existing tolerance of that must survive this indirection. */
const switchSlotKey = (arg: SwitchSlotArg): string => typeof arg === 'object' && arg !== null ? arg.key : arg

/** Whether a switchSlot settlement belongs to a request a later switch
 *  superseded. The live claim cannot answer this once the later switch has
 *  settled and nulled it, and the thunk never aborts an earlier read of the
 *  same slot: that read can land after the newer one, carrying a page captured
 *  before everything the pane now shows. `slotSwitchLatestRequestId` survives
 *  settlement for exactly this. A hand-rolled dispatch without a requestId is
 *  never superseded. */
const supersededSwitch = (state: ChatState, requestId: string | undefined): boolean => {
  const latest = state.slotSwitchLatestRequestId
  return typeof requestId === 'string' && typeof latest === 'string' && requestId !== latest
}

/** The structured report behind a localized switch failure, so the pane notice's
 *  "ask the agent" hand-off carries the request and the real error, not just the
 *  sentence the user read.
 *
 *  Two sources, in order:
 *
 *  1. The transport journal. A non-2xx passed through `apiFailure`, which
 *     recorded status, endpoint, backend `code` and body under the exact
 *     message the `ApiError` carries. Matched on message AND this request's
 *     endpoint, not `findReport`'s message-only lookup: two sessions failing
 *     with the same words ("Failed to fetch", "HTTP 502") are two requests,
 *     and the message-only match hands the second one the FIRST one's
 *     endpoint — a prompt then names a session the user did not click.
 *  2. Recorded HERE, when the journal has nothing. A fetch that REJECTED
 *     (`TypeError: Failed to fetch` on a dropped connection, a body that was
 *     not JSON) never reached `apiFailure`, so nothing journaled it — and the
 *     notice's hand-off then shipped a prompt with only the localized
 *     "could not be opened" line: no route, no endpoint, no underlying error,
 *     which is exactly the dead end the journal exists to prevent.
 *
 *     The entry keeps the journal's own key contract: `message` is the sentence
 *     the notice SHOWS (`switchSlotNoticeCopy`), and the raw error — class and
 *     text, `TypeError: Failed to fetch` — travels in `detail`. Recording the
 *     raw text as the message would make this entry the newest `"Failed to
 *     fetch"` in a journal every other surface still searches by message alone,
 *     so a different surface's Ask-agent prompt would name a session-open
 *     request it never made. Wrong context is worse than the empty prompt this
 *     replaces. The endpoint comes from `chatSlotDetailPath`, the same owner
 *     the request itself uses. A status-less report has no `status` — the
 *     prompt says what failed without inventing an HTTP code for a request
 *     that got none.
 *
 *  Returns a spread-friendly shape so journal-less reducer fixtures and the
 *  serialized rejection contract stay untouched. */
const switchSlotFailureReport = (
  error: unknown,
  key: string,
  shown: { kind: 'gone' | 'failed'; name: string },
): { report?: ErrorReport } => {
  const raw = errMessage(error)
  const endpoint = chatSlotDetailPath(key)
  // Same key normalization `findReport` applies (the journal stores redacted
  // messages), newest first. Transport-rejection entries (`code` network /
  // timeout) are skipped: those share the browser's one `Failed to fetch`
  // message across every endpoint, so a journal match on one is not evidence it
  // is THIS request's — the notice must record its own entry carrying the
  // localized sentence as the message and the raw error in `detail`, exactly as
  // the journal-less path below does. (A transport rejection is still available
  // to the hand-off through the report pinned on the error, but that entry's
  // message is the bare `Failed to fetch`, not the sentence the pane shows.)
  const needle = redactSecrets(raw).trim()
  const found = needle
    ? recentErrors().find(r =>
        r.endpoint === endpoint
        && r.code !== 'network' && r.code !== 'timeout'
        && r.message.trim() === needle)
    : undefined
  if (found) return { report: found }
  const status = (error as { status?: unknown } | null)?.status
  const cls = (error as { name?: unknown } | null)?.name
  const detail = typeof cls === 'string' && cls && cls !== raw ? (raw ? `${cls}: ${raw}` : cls) : raw
  return {
    report: recordError({
      source: 'api',
      message: switchSlotNoticeCopy(shown.kind, shown.name),
      status: typeof status === 'number' ? status : undefined,
      endpoint,
      detail: detail || undefined,
    }),
  }
}

/** The sentence the pane notice shows for a `switchSlotGone` record. ONE owner
 *  for ChatPage (which re-resolves it on a locale switch) and the journal entry
 *  `switchSlotFailureReport` records under it — the journal is keyed by the
 *  message as the UI shows it, so the two must be the same words. */
export function switchSlotNoticeCopy(kind: 'gone' | 'failed' | 'closed', name: string): string {
  if (kind === 'closed') return i18nT('store.chatSlice.session_closed_find_in_older_sessions')
  if (kind === 'failed') {
    return name
      ? i18nT('store.chatSlice.session_open_error_named', { name })
      : i18nT('store.chatSlice.session_open_error')
  }
  return name
    ? i18nT('store.chatSlice.session_gone_open_failed_named', { name })
    : i18nT('store.chatSlice.session_gone_open_failed')
}

/** See `switchSlotGone` on ChatState. Set by `switchSlot`'s catch for an
 *  `announceOnMissing` caller whose target 404ed, and by the chat page's
 *  Back/Forward reader for a session this tab saw closed. */
export const setSwitchSlotGone = createAction<{ name: string; kind: 'gone' | 'failed' | 'closed'; key?: string; reason?: string; report?: ErrorReport }>('chat/setSwitchSlotGone')
export const clearSwitchSlotGone = createAction('chat/clearSwitchSlotGone')

/** The name a switch-failure notice gives a session: the one its Sessions row shows. */
function slotNoticeName(state: RootState, key: string): string | undefined {
  const slot = state.dashboard?.slots?.find(s => s.key === key)
  return slot ? sessionDisplayTitle(slot) : undefined
}

/** Rows that reached the view by a live frame while a switch's or a refresh's page
 *  was in flight:
 *  server rows (`meta.mid`) whose identity the view did not hold when the read
 *  began (`idsAtDispatch`), that the page does not carry, in view order. A page is
 *  read at one instant, so a segment or tool row the gateway pushed after that read
 *  is in the view and not on the page; replacing the view with the page alone drops
 *  it until the turn's end refresh. User rows are left to `liveSends` unless `users`
 *  asks for them, and a row the view held at dispatch is left out, so a row the
 *  server since dropped cannot ride along. As in `liveSendsSince`, only rows below
 *  the last row that was on screen at dispatch qualify: a live frame lands at the
 *  bottom, and older rows another read wrote into the view meanwhile sit above that
 *  row. */
export function rowsLandedDuringFetch(
  view: readonly ChatMessage[], idsAtDispatch: readonly string[] | undefined, page: readonly ChatMessage[], users = false,
): ChatMessage[] {
  if (!idsAtDispatch) return []
  const before = new Set(idsAtDispatch)
  let from = view.length
  // A queued bubble is not that row: it sits below the reply a segment finalizes.
  while (from > 0 && (view[from - 1].role === 'queued' || !rowIdentities(view[from - 1]).some(id => before.has(id)))) from -= 1
  const pageStops = new Set(page.map(stopEventId).filter(Boolean))
  return tailNotInPage(
    view.slice(from).filter(m => isDurableRow(m) && (users || m.role !== 'user')
      && typeof m.meta?.mid === 'string' && m.meta.mid && !before.has(`mid:${m.meta.mid}`)
      && carriesOverPage(m, pageStops)),
    page as ChatMessage[],
  )
}

/** The page's delivery-warning records for `slot`, which a slot read takes when its page lands: the
 *  reducer keeps only a row on screen then, so a Remove during the read wins. */
export const pageWarnedSends = (slot: string): string[] =>
  deliveryWarningsFor(slot).filter(r => r.surface === 'page').map(r => r.sendId)

const confirmedSendIds = (rows: readonly ChatMessage[], pageQueue: readonly SlotQueueItem[] | undefined): ReadonlySet<unknown> =>
  new Set([...persistedSendIds(rows), ...(pageQueue ?? []).map(q => q.sendId)].filter(Boolean))

/** `rows` without the client-only rows (`unconfirmedSendOf`) of a send `page` or `pageQueue` confirms, or
 *  that `keep` takes, so no merge reads them as server rows. `held` lists them for `reinsertUnconfirmed`. */
export function liftUnconfirmed(
  rows: readonly ChatMessage[], page: readonly ChatMessage[], pageQueue: readonly SlotQueueItem[] | undefined,
  keep: (m: ChatMessage) => boolean,
): { rows: ChatMessage[]; held: ChatMessage[] } {
  const confirmed = confirmedSendIds(page, pageQueue)
  const held = rows.filter(m => !!unconfirmedSendOf(m) && (confirmed.has(unconfirmedSendOf(m)) || keep(m)))
  return { rows: rows.filter(m => !held.includes(m)), held }
}

/** `view` with each `held` row back in place (`placeAboveUnseen`) unless `view` or `pageQueue` carries its send,
 *  and a notice only with its bubble. A copy of a carried send that reached `view` another way goes. */
export function reinsertUnconfirmed(
  view: ChatMessage[], held: ChatMessage[], before: readonly ChatMessage[], pageQueue: readonly SlotQueueItem[] | undefined,
): ChatMessage[] {
  const confirmed = confirmedSendIds(view, pageQueue)
  const rest = view.filter(m => !held.includes(m) || !confirmed.has(unconfirmedSendOf(m)))
  const open = held.filter(m => !confirmed.has(unconfirmedSendOf(m)))
  const bubbles = new Set([...open, ...rest].filter(m => m.role === 'user').map(unconfirmedSendOf))
  const back = tailNotInPage(open.filter(m => bubbles.has(unconfirmedSendOf(m))), rest)
  return back.length ? placeAboveUnseen(rest, back, before) : rest
}

/** `view` with each of `sends` (rows of `before`, in view order) back right below the nearest
 *  row above it in `before` that `view` holds, so ahead of every row the tab never showed: one
 *  the gateway wrote since (a card the approval bar reads below the last user row) stays below
 *  it. With nothing durable above it, first; with only rows that carry no id (legacy; a send's notice is matched by reference) or that
 *  `view` does not hold, ahead of the first row written after it, else of the queued bubbles. A new array: `view` can be the page. */
function placeAboveUnseen(view: readonly ChatMessage[], sends: readonly ChatMessage[], before: readonly ChatMessage[]): ChatMessage[] {
  const next = [...view]
  for (const send of sends) {
    let at = -1
    for (let i = before.indexOf(send) - 1; i >= 0 && at < 0; i--) {
      // A row an earlier pass seated, or another send's notice (no id), is held by reference.
      const ids = rowIdentities(before[i])
      const same = sends.includes(before[i]) || unconfirmedSendOf(before[i]) ? next.indexOf(before[i]) : -1
      const held = same >= 0 ? same : ids.length ? next.findIndex(m => rowIdentities(m).some(id => ids.includes(id))) : -1
      if (held >= 0) at = held + 1
    }
    if (at < 0 && !before.slice(0, before.indexOf(send)).some(isDurableRow)) at = 0
    const sentAt = at < 0 ? transcriptTsMs(send.ts) : null
    if (sentAt !== null) at = next.findIndex(m => (transcriptTsMs(m.ts) ?? -Infinity) > sentAt)
    if (at < 0) {
      at = next.length
      while (at > 0 && next[at - 1].role === 'queued') at -= 1
    }
    next.splice(at, 0, send)
  }
  return next
}

/** The backend's upsert key of a stop card (`meta.id`), which its page copy keeps. */
function stopEventId(m: ChatMessage): string | undefined {
  const id = isStopEvent(m) ? (m.meta as { id?: unknown } | undefined)?.id : undefined
  return typeof id === 'string' && id ? id : undefined
}

/** Whether a live row may be kept beside the page, which must be able to show whether
 *  it already holds that row. The page rebuilds the meta of a row with a JSON `cls` from
 *  that `cls` alone, keeping `meta.mid` only on permission, elicitation and inject rows
 *  (`chat_utils_display`), so `tailNotInPage` cannot match such a row. A stop card is
 *  matched by its `meta.id` instead; any other such row is left to the page, which
 *  shows it once the turn ends. */
function carriesOverPage(m: ChatMessage, pageStops: ReadonlySet<string | undefined>): boolean {
  if (m.role === 'inject' || !(m.cls ?? '').trimStart().startsWith('{')) return true
  const stop = stopEventId(m)
  return !!stop && !pageStops.has(stop)
}

/** The page read of the newest switch, when the gateway may not have brought that chat back yet.
 *  It is then held and asked again (`api/sessionLoading`), and five of those take every place a
 *  chat can open in (`api/readGate`). The page of a switch that a later one replaced is thrown
 *  away (`supersededSwitch`), so the later one ends that read. */
let openRead: AbortController | null = null
registerModuleStateReset(() => { openRead = null })

export const switchSlot = createAsyncThunk<
  Awaited<ReturnType<typeof fetchSlotDetail>> & { idsAtDispatch?: string[]; pageWarned?: string[] },
  SwitchSlotArg,
  { rejectValue: StatusRejection }
>(
  'chat/switchSlot',
  async (arg, { dispatch, getState, rejectWithValue, requestId }) => {
    const key = switchSlotKey(arg)
    // Row-identity snapshot for the 404 eviction below. The authoritative slot
    // writers (`sseSlots`, `fetchSlots.fulfilled`) rebuild `dashboard.slots`
    // with fresh objects on every frame, so this reference doubles as a
    // request-scoped token: if ANY frame lands between this dispatch and the
    // catch — including one delivering a same-key replacement session — the
    // identity check below fails and the eviction is skipped. The stale row
    // then lingers exactly as it did pre-change, and the next frame owns it.
    const rowAtDispatch = (getState() as RootState).dashboard?.slots?.find(s => s.key === key)
    // Safe unconditionally: this fetch resets the pane's messages and cursor, so
    // any older page still in flight is superseded even when the key is unchanged.
    abortActiveOlderFetch()
    openRead?.abort()
    const reading = openRead = rowAtDispatch && selectSlotListRestoring(getState() as RootState) ? new AbortController() : null
    // A reply marked unread in this chat is where the reader meant to come
    // back to: ask the chat page to land on it. Read before `markSlotRead`,
    // which forgets the mark, because opening the chat is the read.
    //
    // Coming back means from another chat. Two switches are not that, and
    // leave the mark where the reader put it: one to the chat that is already
    // open (the chat page mounting again; `pending` saved it as the origin),
    // and the document putting back the chat it was reloaded on (`bootChat`),
    // which comes from no chat at all. `gesture` and `pick` say the reader
    // asked for this chat, which a put-back never is. Any other first open is
    // a return: a load on a page with no chat (Settings, say) has none to put
    // back.
    const atDispatch = getState() as RootState
    const markedReply = atDispatch.dashboard?.unreadFrom?.[key]
    const from = atDispatch.chat?.slotSwitchOrigin
    const asked = typeof arg === 'object' && arg !== null && (arg.gesture === true || arg.pick === true)
    const putBack = isBootChat(key) && !from && !asked
    const keepsMark = !!markedReply && (from?.key === key || putBack)
    if (markedReply && !keepsMark) requestMessageJump({ slotKey: key, ...markedReply })
    if (!keepsMark) dispatch(markSlotRead(key))
    void dispatch(confirmOrphanUnread(key))
    // Opening a session is the canonical read gesture: relay it so every
    // other open dashboard window retires this slot's unread bubble too —
    // but only AFTER the transcript fetch succeeds (see the emits by the
    // return paths below). A failed load displays no transcript, and a
    // pre-fetch relay would clear sibling badges for messages this window
    // never showed. Watermark = the slot's server-minted last_ts when
    // known, read AT EMIT TIME — after the fetch — so messages that arrived
    // while the transcript loaded (a reconnect window) are covered by the
    // relayed watermark instead of a stale pre-fetch capture. When none is
    // known the relay goes out with NO watermark — receivers then keep any
    // badge that recorded a watermark of its own (covering nothing is the
    // conservative default). Client time is never minted here: windows
    // disagreeing about the same message would strand badges against valid
    // relays. Optional-chained like the slotRun guard below: a partial
    // preloaded test state can omit the dashboard slice, and throwing here
    // would abort the switch fetch itself.
    const _newestSlotTs = () => slotLastTsOf((getState() as RootState).dashboard, key)
    // Bounded to the page size so opening a long session costs one page, not the
    // whole chained transcript; `loadOlderMessages` walks back from the cursor
    // this fetch returns, and a window that misses rows this tab already holds
    // is extended older by `walkWindowBackTo` before it replaces the view.
    try {
      // EVERY switch is bounded, including into a slot mid-turn: ask for what
      // this tab already holds (never fewer than one page) and let the coverage
      // check below prove the window overlaps the cache. A bounded page is a
      // WINDOW and unseen growth can push it clear of a small cache, but that is
      // verified after the response rather than pre-purchased with a wider one --
      // see slotSwitchFetchLimit, and the shrink contract in
      // chatSlice.boundedRefetchShrink.test.ts that the pair has to satisfy.
      // Measured 6.2MB/~1s unbounded against 0.7MB/57ms bounded.
      const state = (getState() as { chat: ChatState }).chat
      const cachedRows = state.slotMessages?.[safeKey(key)] ?? []
      const cached = cachedRows.length
      // The view as `pending` left it: what a live frame can add to is judged against this.
      const idsAtDispatch = state.messages.flatMap(rowIdentities)
      const limit = slotSwitchFetchLimit({ cached })
      // Inside `asFrontRead`: the person is waiting on this page, so it takes the
      // next free place among the reads (api/readGate).
      const identity = typeof arg === 'object' && arg !== null ? arg.identity : undefined
      const first = await asFrontRead(() => fetchSlotDetail(key, limit, { crewApi: true, ...(reading ? { signal: reading.signal } : {}), ...(identity ? { identity } : {}) }))
      endBootChat()
      // Coverage, MEASURED from the rows the window returned against the rows this
      // tab already holds. The older count-based check had to assume a hole whenever
      // it had no earlier server total to subtract -- true on every first visit to a
      // slot -- and closed that assumed hole with an UNBOUNDED read, which is how a
      // 110-message tab became 2,645 (the whole transcript) on a slot whose window
      // already covered its cache exactly. See slotCoverageShortfall.
      const shortfall = slotCoverageShortfall({ cached: cachedRows, window: first.messages })
      if (shortfall > 0) {
        // A hole was OBSERVED between the cache and the window, not merely assumed
        // for want of an earlier total. Close it by extending the window OLDER
        // until it anchors a cached row -- `switchSlot.fulfilled` then keeps the
        // cache above that anchor (`olderHeadAbovePage`), so replacing the view
        // with the walked window deletes nothing. The shortfall count itself
        // stays the conservative multiset it is: it cannot tell "above the
        // anchor" from "in a hole", and does not have to -- the walk answers that.
        // Carry the bounded read's count forward: it is the baseline the next
        // switch compares against.
        if (inspectorOn()) {
          devLog('SWITCH', `short=${shortfall} lim=${limit ?? '-'} cached=${cached} total=${first.total ?? '?'}`)
        }
        const walked = await walkWindowBackTo(key, first, cachedRows, undefined, undefined, identity)
        // Emit only while this request still owns the slot switch: a rapid
        // A->B switch leaves A's fetch resolving after B took over, and A's
        // transcript never rendered — relaying its read would clear sibling
        // badges for messages nobody displayed. `pending` assigns activeSlot
        // atomically before this thunk body runs, so a superseded request
        // observes someone else's key here.
        if ((getState() as { chat: ChatState }).chat.activeSlot === key) emitSlotRead(key, newerTs(_newestSlotTs(), newestServerRowTs(walked.messages)))
        return { ...walked, comparableTotal: first.total, idsAtDispatch, pageWarned: pageWarnedSends(key) }
      }
      if ((getState() as { chat: ChatState }).chat.activeSlot === key) emitSlotRead(key, newerTs(_newestSlotTs(), newestServerRowTs(first.messages)))
      return { ...first, idsAtDispatch, pageWarned: pageWarnedSends(key) }
    } catch (e) {
      // Replaced, not failed: an empty page, which `fulfilled` leaves alone like any other of a replaced switch.
      if (reading?.signal.aborted) return { ...normalizeSlotDetail(key, {}, true), readStartedAt: Date.now() }
      // A thrown error crosses the thunk boundary as `miniSerializeError(e)`,
      // which keeps string fields only -- `ApiError.status` (a number) never
      // reaches the consumer, which left `isMissingSlotError` matching prose
      // (#6199). Reject with a structured payload instead: `unwrap()` throws a
      // `rejectWithValue` payload verbatim, status intact. The check is
      // STRUCTURAL rather than `instanceof ApiError` because store tests
      // replace the `../api/client` module wholesale, and an `instanceof`
      // against a class the mock does not export throws inside this very
      // handler (see utils/agentSwitchFeedback.ts for the precedent).
      const status = (e as { status?: unknown } | null)?.status
      if (typeof status === 'number') {
        const payload: StatusRejection = { status, message: errMessage(e) }
        // A 404 means the target is GONE — classified on the STRUCTURED payload
        // with the same `isMissingSlotError` the rejected reducer applies, so
        // the two ends of this thunk cannot disagree about what a 404 is. The
        // reducer restores the pre-switch selection but cannot dispatch, which
        // made the recovery SILENT: nothing told the user why the click did
        // nothing, and the dead entry stayed listed until the next
        // authoritative refresh, inviting the same wordless bounce again
        // (#6372). For an `announceOnMissing` caller — a user-facing gesture on
        // a listed session, see SwitchSlotArg for why it is opt-in — surface
        // both halves here, BEFORE rejecting so the payload reaches
        // `.unwrap()` consumers and the reducer unchanged.
        // The eviction is `removeSlotOptimistic`: the 404 is exactly the
        // server-confirmed deletion that reducer asks its callers for, it
        // drops the row and its unread state synchronously with no network
        // round-trip, and the next authoritative slots write reconciles either
        // way.
        const announce = typeof arg === 'object' && arg !== null && arg.announceOnMissing === true
        if (typeof arg === 'object' && arg !== null && arg.quietOnMissing === true && isMissingSlotError(payload)) {
          return rejectWithValue(payload)
        }
        if (announce && isMissingSlotError(payload)) {
          // Read BEFORE the eviction below removes the row. Optional-chained
          // like the other dashboard reads in this thunk: a partial preloaded
          // test state can omit the slice.
          const name = slotNoticeName(getState() as RootState, key)
          const chat = (getState() as RootState).chat
          // The announcement is ESCAPES-ONLY: re-activating the session the
          // user is already in (the live-claimed origin names the gone key)
          // stays silent, the pre-change behavior for exactly that gesture.
          // The intent's scenario is a click on a LISTED (other) session; a
          // notice over the still-open pane ships three contradicting signals
          // (deleted-notice, kept row, composer inviting input). Gated on the
          // live claim: a stale 404 that lost its claim to a newer gesture
          // cannot trust `slotSwitchOrigin` (the newer `pending` overwrote it).
          const reactivation = chat.slotSwitchRequestId === requestId && chat.slotSwitchOrigin !== null && chat.slotSwitchOrigin.key === key
          if (!reactivation) {
            // The page-level acknowledgment: ChatPage renders this
            // through its pane ErrorNotice above the composer (the
            // errors-use-error-notice surface), with the agent hand-off on. The
            // NAME is stored, not the sentence, so the copy re-resolves on a
            // locale switch. Cleared by the next `switchSlot.pending` or the
            // notice's own dismiss.
            dispatch(setSwitchSlotGone({
              name: name ?? '',
              kind: 'gone',
              ...switchSlotFailureReport(e, key, { kind: 'gone', name: name ?? '' }),
            }))
          }
          // Evict only when the selection will ESCAPE the evicted key. The
          // rejected reducer restores `slotSwitchOrigin` only when it differs
          // from the target (chat's `deleteSlot` states the invariant: the
          // active slot must already name a surviving peer by the time a slot
          // leaves the list). When the gone session IS the origin — the user
          // re-activated the session they were already in — no restore runs,
          // so evicting here would leave `activeSlot` naming a key no sidebar
          // row lists: the pane stays open, the header chips render blank
          // (`currentSlot` is undefined), and nothing heals it because an
          // authoritative write will not re-add a deleted slot. Keeping the
          // row for that one case is the pre-change behaviour, the notice
          // still explains the failure, and the next authoritative slots
          // frame retires the row once the user navigates away.
          // `keepTargetOnMissing` keeps the selection ON the target by the
          // reducer's own contract, so the selection never escapes there.
          const keepTarget = typeof arg === 'object' && arg !== null && arg.keepTargetOnMissing === true
          const escapes = !keepTarget && chat.slotSwitchOrigin !== null && chat.slotSwitchOrigin.key !== key
          // Freshness conditions on the DESTRUCTIVE half only (the notice above
          // stays: it truthfully explains the dead click even when stale).
          // (1) The row must still be the OBJECT captured at dispatch (see
          // `rowAtDispatch`): any authoritative frame that changed row `key` in
          // ANY way — a replacement session included — breaks the identity and
          // disarms the eviction. `applySlots` reuses a row's identity only
          // when it is jsonEqual, and a genuinely recreated session cannot be
          // byte-identical (its message count and last_ts differ from the dead
          // one's), so identity is honest about content freshness.
          // (2) This switch must still be the LIVE one: `pending` stored this
          // thunk's requestId in `slotSwitchRequestId` and any newer switch
          // overwrote it, so a stale 404 that lost a race to a newer gesture —
          // a successful same-key re-open included — cannot evict.
          const rowNow = (getState() as RootState).dashboard?.slots?.find(s => s.key === key)
          if (escapes && rowAtDispatch !== undefined && rowNow === rowAtDispatch && chat.slotSwitchRequestId === requestId) {
            dispatch(armConfirmedCloseHold(key))
            dispatch(removeSlotOptimistic(key))
          }
        } else if (typeof arg === 'object' && arg !== null && arg.announceOnMissing === true) {
          // A non-404 failure on the SAME user gesture (a 5xx, a proxy error)
          // is just as silent by default: the rejected reducer keeps the
          // target selected with an empty pane (the transient-failure branch),
          // and nothing says why the transcript did not load. Announced
          // callers get the same pane ErrorNotice with failure copy — no
          // eviction (the session exists) and no new affordance: the row and
          // composer already invite the natural retry. Gated on the live
          // claim, UNLIKE the gone notice above: "was deleted" stays true
          // whenever the 404 lands, but "could not be opened" describes THIS
          // attempt — a superseded rejection reporting it would overwrite the
          // notice belonging to the user's current gesture with one about a
          // click they already moved past.
          if ((getState() as RootState).chat.slotSwitchRequestId === requestId) {
            const name = slotNoticeName(getState() as RootState, key)
            dispatch(setSwitchSlotGone({
              name: name ?? '',
              kind: 'failed',
              key,
              reason: redactSecrets(errMessage(e)).trim(),
              ...switchSlotFailureReport(e, key, { kind: 'failed', name: name ?? '' }),
            }))
          }
        }
        return rejectWithValue(payload)
      }
      // Status-less errors (a transport failure, a thrown TypeError) cross the
      // boundary as miniSerializeError. The same announced-gesture contract
      // applies: say the open failed where the user is looking — gated on the
      // live claim like the numeric branch above, so a superseded rejection
      // cannot overwrite the current gesture's notice.
      if (typeof arg === 'object' && arg !== null && arg.announceOnMissing === true
          && (getState() as RootState).chat.slotSwitchRequestId === requestId) {
        const name = slotNoticeName(getState() as RootState, key)
        dispatch(setSwitchSlotGone({
          name: name ?? '',
          kind: 'failed',
          key,
          reason: redactSecrets(errMessage(e)).trim(),
          ...switchSlotFailureReport(e, key, { kind: 'failed', name: name ?? '' }),
        }))
      }
      throw e
    }
  },
)

export function addSlotSwitchCases(builder: ActionReducerMapBuilder<ChatState>): void {
  builder
    .addCase(setSwitchSlotGone, (state, action) => { state.switchSlotGone = action.payload })
    .addCase(clearSwitchSlotGone, (state) => { state.switchSlotGone = null })
    .addCase(switchSlot.pending, (state, action) => {
      // A new USER gesture supersedes the previous gone-notice — and only a
      // user gesture: `announceOnMissing` is exactly the user-facing-gesture
      // marker (see SwitchSlotArg). Programmatic switches (route sync, the
      // rejected restore's follow-ups, creation flows) must not eat a notice
      // the user has not seen.
      if (typeof action.meta.arg === 'object' && action.meta.arg !== null && action.meta.arg.announceOnMissing === true) state.switchSlotGone = null
      const target = switchSlotKey(action.meta.arg)
      // Picking the chat on screen takes back a closed one still opening over it
      // (`selectOpeningSession`): its answer then only lists that session.
      if (target === state.activeSlot && typeof action.meta.arg === 'object' && (action.meta.arg?.gesture === true || action.meta.arg?.pick === true)) state.lastResumeRequestId = null
      delete state.crewItemsOverlay
      // Must precede the reassignment below: true while the active slot's own
      // switch is in flight, i.e. while `slotHasMore` is still the old chat's.
      const viewIsProvisional = state.slotSwitchRequestId !== null && state.slotSwitchTarget === state.activeSlot
      // Remember the outgoing selection BEFORE the cursor is voided below, so
      // `rejected` can restore it when the target turns out to be gone (#6309).
      // A PROVISIONAL view (its own switch never settled) is not a selection
      // worth restoring -- falling back to a half-loaded slot re-creates the
      // empty-pane failure -- so the previous settled origin is kept instead:
      // a rapid A→B→C chain whose C 404s falls back to A. The cursor is
      // captured only when it still describes the outgoing slot; otherwise
      // null keeps the restore honest about never having had one.
      if (!viewIsProvisional) {
        state.slotSwitchOrigin = state.activeSlot === null ? null : {
          key: state.activeSlot,
          cursor: state.slotCursorKey === state.activeSlot
            ? { hasMore: state.slotHasMore, nextBefore: state.slotOldestIndex, olderError: state.slotOlderError }
            : null,
          run: { state: state.slotState, running: state.slotRunning, stopping: state.slotStopping },
          sidePanelReopenSlot: state.sidePanelReopenSlot,
        }
      }
      // Cache the outgoing slot's messages before the switch fields below are
      // re-keyed (see parkActiveTranscript).
      parkActiveTranscript(state)
      // This fetch replaces the cursor, so it is stale from here until it lands
      // -- including a same-key switch, where the key alone still looks valid.
      state.slotCursorKey = null
      state.slotSwitchRequestId = action.meta?.requestId ?? null
      state.slotSwitchLatestRequestId = state.slotSwitchRequestId
      state.slotSwitchTarget = target
      // Save current slot's activity
      if (state.activeSlot) {
        state.slotActivity[state.activeSlot] = { toolLog: state.toolLog, subagents: state.subagents, activityTab: state.activityTab, activityOpen: state.activityOpen }
      }
      // Always strip target from history: activeSlot ∉ slotHistory
      state.slotHistory = withoutKey(state.slotHistory, target)
      // A PROVISIONAL outgoing view is pushed too: the MRU records where the
      // user aimed, not what finished loading (pinned by the navigation-stack
      // suite), and an MRU jump dispatches a fresh switchSlot that loads the
      // slot regardless. Only a GONE key must stay off the stack, which the
      // rejected-restore below owns.
      if (state.activeSlot && state.activeSlot !== target) {
        state.slotHistory = pushHistory(state.slotHistory, state.activeSlot)
      }
      // Restore target slot's activity (or empty)
      loadSlotActivity(state, target)
      // The replay floor is per slot (each slot numbers its own chunks). Park
      // the outgoing slot's floor on its background run entry (raise, never
      // lower, so a frame that moved it past an earlier snapshot is not
      // undone) and take over the target's, which its background frames
      // maintain: carrying A's higher floor into a running B would drop B's
      // opening chunks as replays.
      const runs = (state.slotRun ??= {})
      const outgoingSlot = state.activeSlot
      if (outgoingSlot !== null && outgoingSlot !== target && !isUnsafeKey(outgoingSlot)) {
        const outgoing = (runs[safeKey(outgoingSlot)] ??= { state: 'idle' })
        outgoing.lastChunkSeq = raiseChunkSeq(floorForGen(outgoing.lastChunkSeq, outgoing.lastChunkGen, state.lastChunkGen), state.lastChunkSeq)
        if (state.lastChunkGen !== undefined) outgoing.lastChunkGen = state.lastChunkGen
      }
      // Move `activeSlot` NOW -- before the mirrors below are re-seeded for
      // the target -- so the hand-back inside reads the mirror while it still
      // describes the outgoing slot. WS events for the new slot are accepted
      // from here on.
      const switchArg = typeof action.meta.arg === 'object' && action.meta.arg !== null ? action.meta.arg : null
      const openedBy = typeof switchArg?.requestSeq === 'number' ? switchArg.requestSeq : null
      enterActiveSlot(state, target, switchArg?.automatic === true ? true : openedBy !== null ? 'request' : false)
      if (openedBy !== null) state.activatedRequestSeq = Math.max(state.activatedRequestSeq ?? 0, openedBy)
      // The user's open is recorded when it starts, so a leave while its
      // transcript is still loading drops it as well (#24080).
      if (switchArg?.gesture === true) state.userOpen = { key: target, seq: (state.userOpen?.seq ?? 0) + 1, landed: false }
      if (switchArg?.pick === true) state.pickedOpens = (state.pickedOpens ?? 0) + 1
      if (switchArg?.opensTab === true && target !== outgoingSlot) state.lastOwnTabOpen = { slot: target, requestId: action.meta.requestId }
      if (switchArg?.leaveSplit === true) state.leaveSplitSeq = (state.leaveSplitSeq ?? 0) + 1
      if (target !== outgoingSlot) {
        state.lastChunkSeq = runs[safeKey(target)]?.lastChunkSeq
        state.lastChunkGen = runs[safeKey(target)]?.lastChunkGen
        // The run mirrors describe the slot ON SCREEN, and from this reducer
        // on that is the target: `activeSlot` moved above and the cached
        // transcript is restored with it, so a mirror still carrying the
        // outgoing slot's run state hands every reader of it -- the
        // transcript's fold, the composer's busy rule, the Stop affordance --
        // the wrong session until `fulfilled` lands. Take the target's keyed
        // entry, which its background frames maintained while it was not
        // active; `fulfilled` overwrites this from the server, and
        // `rejected` restores the origin snapshot captured above, before this
        // write. A turn that started in the background but has not yet sent
        // its first frame reads idle here, exactly as its pane did while it
        // was in the background (the keyed entry is promoted only by ordered
        // frames or a tick-ordered warm; see warmSlotCache.fulfilled). A send
        // made here before the user left and not yet confirmed still runs:
        // `enterActiveSlot` brought its mark back.
        const incoming = runs[safeKey(target)]?.state ?? 'idle'
        state.slotState = incoming
        state.slotRunning = incoming !== 'idle' || state.pendingTurnSlot === target
        state.slotStopping = incoming === 'stopping'
      }
      // Restore cached messages if available (instant switch), otherwise show loading.
      // The older-history error belongs to the outgoing chat and ownership moves
      // here, so it must clear now rather than when the fetch settles.
      state.slotOlderError = false
      const cachedMsgs = state.slotMessages[target]
      if (cachedMsgs) {
        state.messages = cachedMsgs
        state.slotLoading = false
      } else {
        state.messages = []
        state.slotLoading = true
      }
      state._wsChunkedDuringFetch = false
      // Everything past this length is appended while the fetch is in flight.
      // An unconfirmed send is live too: its bubble came back with the cache,
      // and a page read before the server stored it lacks the row.
      const unconfirmedSend = state.pendingTurnSlot === target ? state.messages.findLastIndex(m => m.role === 'user') : -1
      state._switchLiveFrom = unconfirmedSend >= 0 ? unconfirmedSend : state.messages.length
    })
    .addCase(switchSlot.fulfilled, (state, action) => {
      // A later switch owns the pane: its own fulfilment, or the cache its
      // `pending` restored, already set the view this older page predates.
      // Applied, a page from a turn this tab has seen end finalizes the live
      // turn that followed it. The claim below is never this request's: it is
      // null or the newest request's.
      if (supersededSwitch(state, action.meta?.requestId)) return
      // Before the guards below, so an early return still ends this claim. Keyed
      // on requestId, which a hand-rolled dispatch may omit, so read it safely.
      if (state.slotSwitchRequestId !== null && state.slotSwitchRequestId === action.meta?.requestId) { state.slotSwitchRequestId = null; state.slotSwitchTarget = null; state.slotSwitchOrigin = null }
      const { key, messages: fetchedMessages, hasMore, queue, nextBefore } = action.payload
      if (isUnsafeKey(key)) return
      if (state.activeSlot !== key) return  // user switched away during fetch
      if (state.slotOpenFailed === key) state.slotOpenFailed = null
      if (state.switchSlotGone?.kind === 'failed' && state.switchSlotGone.key === key) state.switchSlotGone = null
      // The user's open of this session has landed (see `ChatState.userOpen`):
      // only its own gesture load, never a plain switch that superseded it.
      const openArg = action.meta?.arg
      if (typeof openArg === 'object' && openArg !== null && openArg.gesture === true && state.userOpen?.key === key) {
        state.userOpen.landed = true
      }
      // A persisted row carrying a send's id proves that send was delivered.
      pruneDeliveredAttempts(state, key, persistedSendIds(fetchedMessages))
      // A page from before a requeued steer drained would undo its retirement;
      // the view `pending` restored is newer (see `pageRegressesSupersededSteer`).
      // When that view holds the page's first row, keep it, and install the
      // paging cursor this fetch owns: `pending` cleared it and nothing else
      // sets it, so returning without it leaves the pane unable to page older.
      // A view that does not reach the page's first row is older than the page,
      // so the page applies, and `preserveSettledUpsertRows` below keeps the old
      // row `superseded`.
      const regressesSteer = pageRegressesSupersededSteer(state.messages, fetchedMessages)
      if (regressesSteer) {
        const kept = olderHeadAbovePage(state.messages.filter(m => m.role !== 'thinking'), fetchedMessages)
        if (kept.cutIdx >= 0) {
          const cursor = pagingCursorAfterKeptHead(hasMore, nextBefore, serverRowCount(kept.olderHead))
          setPagingCursor(state, cursor.hasMore, cursor.nextBefore)
          // The page's queue still merges in, as for a refresh.
          state.messages = hydrateQueuedBubbles(state.messages, queueAfterSupersededDrain(state.messages, fetchedMessages, queue), true)
          return
        }
      }
      const reportedRunning = action.payload.running
      const running = historyReportsRunning(state, key, reportedRunning, action.payload)
      const endedTurnHistory = reportedRunning && !running
      // A page captured before this turn ended, copied so the writes below
      // never land in the action. Its rows keep their roles through the merge,
      // which drops the page's streaming rows wherever it re-attaches a newer
      // local reply; the ones it keeps are finalized after it.
      const messages = endedTurnHistory
        ? fetchedMessages.map(message => ({ ...message }))
        : fetchedMessages
      if (!reportedRunning) recordEndedTurn(state, key, action.payload)
      // A payload carrying `comparableTotal` came from the coverage walk: the
      // carried count is the first bounded read's settled one, and only that
      // may become the baseline.
      const comparable = (action.payload as { comparableTotal?: number }).comparableTotal
      retainServerTotal(state, key, comparable ?? action.payload.total, running,
        undefined, comparable !== undefined || action.payload.boundedRead)
      // Mark stale permissions as resolved so ApprovalBar ignores them
      if (!running) {
        for (const m of messages) {
          if (m.role === 'permission' && !m.meta?.resolved && !cardOutlivesTurn(m)) m.meta = { ...m.meta, resolved: 'stale' }
        }
      }
      // If WS already delivered newer streaming content, append it to fetched messages
      const lastLocal = state.messages[state.messages.length - 1]
      const preserved = mergePreservedPastes(state.messages, messages)
      // Does the fetched history already contain the local trailing reply?
      // The server row id answers it exactly, so when the local reply HAS one
      // that is the only test — falling back to content as well would let a
      // stale snapshot row with identical text (a different row, different id)
      // match and drop the newest reply. Content equality is only for a reply
      // that has no id yet: streamed in this session and never reloaded, so the
      // server history cannot hold it under a different id anyway.
      //
      // Preferring the id also survives the redaction asymmetry: this endpoint
      // redacts on emit (chat_utils._prepare_messages) while the streamed copy
      // is raw, so one row legitimately arrives with different bytes.
      const localMid = lastLocal?.meta?.mid
      const serverHasLastLocal = !!lastLocal && (
        typeof localMid === 'string' && !!localMid
          ? preserved.some(m => m.role === 'assistant' && m.meta?.mid === localMid)
          : preserved.some(m => m.role === 'assistant' && m.content === lastLocal.content)
      )
      // Hold the pre-fetch array so the assignment below can be skipped when
      // the fetched history turns out to be redundant (see sameTranscript).
      const existing = state.messages
      // The user's own sends that landed while this fetch was in flight. A
      // deep link opens a slot (`pending`, composer live) and the fetch for
      // its page is still out when the user sends: the optimistic bubble -- or
      // its echo, which has already given it the server `mid` -- sits in
      // `existing` past the `pending` baseline, and the page, read BEFORE the
      // send, does not carry it. Replacing wholesale would drop the user's
      // message from the view until the end-of-turn refresh. Keep exactly
      // those rows: live (past the baseline), the user's (a `sendId` only a
      // send mints), not already on the page by identity (`tailNotInPage`),
      // so a cached row the server since dropped cannot ride along and a page
      // that already caught the send cannot double it. The trailing reply has
      // its own re-attach below; these go in front of it, in send order.
      const liveFrom = Math.min(state._switchLiveFrom ?? existing.length, existing.length)
      const liveSends = tailNotInPage(
        existing.slice(liveFrom).filter(m => m.role === 'user' && typeof m.meta?.sendId === 'string' && m.meta.sendId),
        preserved,
      )
      // The segment, tool and card rows a live frame added after the page was read.
      // They sit with the sends, in view order, ahead of the trailing reply, which
      // the branches below re-attach themselves.
      const liveRows = rowsLandedDuringFetch(existing, action.payload.idsAtDispatch, preserved)
        .filter(m => m !== lastLocal || m.role !== 'assistant')
      // shortcut: a queued bubble or stop card that lands below the live reply during the fetch makes
      // it not the trailing row, so the chunks it took during the fetch are not kept.
      // Finding the reply above the queue instead must not re-attach a stale partial
      // from an earlier turn in any re-attach branch below.
      const liveTail = liveRows.length ? existing.filter(m => liveSends.includes(m) || liveRows.includes(m)) : liveSends
      // A page streaming row at or past the replay floor already folds every
      // chunk this tab applied. The tab's own trailing streaming row can hold
      // less: an open with no cached copy starts it at the first chunk after
      // the open, and a cached copy stops growing while its chat is off screen.
      // That row keeps its place (reasoning sits above it) and takes the page
      // row's text, as in `hydrateSlotMessages` (#38617).
      if (lastLocal?.role === 'streaming') {
        const pageSeq = snapshotChunkSeq(messages)
        const floor = floorForGen(state.lastChunkSeq, state.lastChunkGen, snapshotChunkGen(messages))
        const pageRow = pageSeq !== undefined && (floor === undefined || pageSeq >= floor)
          ? messages.findLast(m => m.role === 'streaming')
          : undefined
        if (pageRow) {
          lastLocal.content = pageRow.content
          lastLocal.rawText = pageRow.content
        }
      }
      // A cached partial the tab never saw end: its chat was off screen when the
      // turn finished, and the socket that would have carried the rest was down.
      // It has no row identity (only the server's own reply frame brings a
      // `mid`), and a slots snapshot that idled the slot may already have
      // finalized it to `assistant`. When the server reports the slot idle, no
      // chunk arrived during this fetch, and the page already answers the
      // prompt the partial replies to, the page is the newer record of that
      // turn. Re-attaching the partial below would append the frozen fragment
      // after the page's finished reply.
      const staleLocalPartial = !!lastLocal
        && (lastLocal.role === 'streaming' || lastLocal.role === 'assistant')
        && rowIdentities(lastLocal).length === 0
        && !reportedRunning
        && !state._wsChunkedDuringFetch
        && pageAnswersLocalPrompt(state.messages, preserved)
      let next: ChatMessage[]
      if (
        state._wsChunkedDuringFetch
        && lastLocal?.role === 'streaming'
        && lastLocal.content.length > 0
      ) {
        // WS chunks arrived during fetch — use fetched history + local streaming
        next = [...preserved.filter(m => m.role !== 'streaming'), ...liveTail, lastLocal]
      } else if (
        lastLocal
        && (lastLocal.role === 'assistant' || lastLocal.role === 'streaming')
        && !!lastLocal.content && lastLocal.content.length > 0
        && !serverHasLastLocal
        && !staleLocalPartial
      ) {
        // The HTTP fetch resolved with a history that predates the reply we
        // already finalized locally (via applyNonActiveFrame while this slot
        // was backgrounded). Blindly replacing with the server response here
        // is the "switch away and back drops the latest response" regression.
        // Keep the server history but re-attach the local trailing reply.
        // Guarded by serverHasLastLocal above (row id, else exact content) so
        // we never duplicate a reply the server already returned, and never
        // drop a genuinely newer one: a different row has a different id, and
        // the content fallback stays EXACT rather than fuzzy.
        //
        // Only finalize a still-'streaming' partial to 'assistant' when the
        // turn is NOT still running. If the slot is still streaming
        // (running=true — e.g. switching back to a background slot whose
        // reply is mid-flight), coercing to 'assistant' freezes the partial:
        // the resuming `chunk` handler finds no trailing 'streaming' message
        // and pushes a NEW one, splitting the single reply across two bubbles
        // until chat_done heals it. Keep it 'streaming' so the stream resumes
        // into the same bubble.
        const finalized: ChatMessage = (lastLocal.role === 'streaming' && !running)
          ? { ...lastLocal, role: 'assistant' }
          : lastLocal
        next = [...preserved.filter(m => m.role !== 'streaming'), ...liveTail, finalized]
      } else {
        // A live segment finalizes the text the page still folds into its streaming row.
        const base = liveRows.some(m => m.role === 'assistant') ? preserved.filter(m => m.role !== 'streaming') : preserved
        next = liveTail.length ? [...base, ...liveTail] : preserved
      }
      // None of the ended turn's live segments may stay the append target for
      // the next turn. Finalized after the merge, not before it: a fetched
      // partial finalized first reads as a reply, passes the streaming filter
      // above beside the newer local reply, and the reply renders twice.
      if (endedTurnHistory) next = finalizePageStreaming(next, preserved)
      /* switchSlot fetches a BOUNDED page (OLDER_PAGE_LIMIT), and `pending`
       * restored this slot's cached transcript into `state.messages`, so
       * assigning the page wholesale collapsed a window the reader had paged in
       * to the newest page -- recoverable only by re-paging. Keep any prior head
       * that sits above the page's first row, through the one shared cut
       * `warmSlotCache` uses, so the two cannot diverge again.
       *
       * `thinking` is held out of the cut (no identity, broadcast-only) and
       * re-placed by `mergePreservedThinking` below. Stale queued rows kept in
       * the head are collapsed by the `hydrateQueuedBubbles` call below, which
       * strips every queued row before re-adding the authoritative server set.
       */
      // A bubble its page strip offers (`pageWarned`) and a send the page confirms stay out of the head.
      // A settled one goes back in place, outside `liveSends` and `pagePredatesLiveSend`: its run is over.
      const lifted = liftUnconfirmed(existing, fetchedMessages, queue, m => !!action.payload.pageWarned?.includes(m.meta?.sendId as string))
      const { olderHead } = olderHeadAbovePage(lifted.rows.filter(m => m.role !== 'thinking'), preserved)
      if (olderHead.length) next = [...olderHead, ...next]
      next = reinsertUnconfirmed(next, lifted.held, existing, queue)
      // The page's run verdict. An idle page that does not carry a send made
      // while it was in flight (`liveSends`) was read BEFORE that send: it
      // describes the slot as it was before the turn the send opened, so its
      // `running: false` is stale, not an observation. Taking it idled the
      // slot (`slotRunning`, `pendingTurnSlot`) under a turn the server was
      // already running; nothing re-asserted the run until its first chunk,
      // and for those seconds the transcript read "user row last, slot
      // idle" -- the shape `selectTurnInterrupted` offers Resume on, so the
      // composer swapped its placeholder for the interrupted-turn one while
      // the reply was on its way. Keep the local run state the send (or a
      // live `slots` frame) established; a page that caught the send, or
      // one that reports running, is current and lands as before. A server
      // row a live frame added (`liveRows`) proves the same: the idle page
      // was read before the turn that wrote it.
      //
      // The active slot's server snapshot flipping to running is a turn
      // start (see `ChatState.runEpoch`), as it is in
      // syncSlotRunningFromServer; the hand-back in `enterActiveSlot` reads
      // the epoch to tell a turn that ran on screen from a slot that saw
      // nothing.
      const pagePredatesLiveSend = !running && (liveSends.length > 0 || liveRows.length > 0)
      if (!pagePredatesLiveSend) {
        // The footer's stall watch reads `tool_running` to leave a call alone.
        state.slotState = !running ? 'idle' : endsInRunningCall(next) ? 'tool_running' : 'streaming'
        if (running && !state.slotRunning) bumpRunEpoch(state, key)
        state.slotRunning = running
        state.slotStopping = action.payload.stopping ?? false
        state.pendingTurnSlot = null
      }
      // Seed the replay guard from the PURE fetched page: its trailing
      // streaming row carries the newest chunk seq the server folded into
      // it, so a live chunk racing this snapshot is dropped, not re-appended.
      // Seqs are the slot's and never restart, so a snapshot from an earlier
      // turn can only sit at or below the live floor (raise, never lower). A
      // page this tab knows was captured before its turn ended seeds it too:
      // the floor survives a turn end, as `_done` leaves it, so a redelivered
      // chunk of the ended turn cannot reopen its reply. A snapshot of a slot
      // that is NOT running says no stream is in flight: the floor is
      // cleared, so a gateway restart (which does restart the counter) cannot
      // leave a stale floor over the next turn's chunks. A
      // page that predates a live send has no say on that stream either: the
      // floor its chunks raised stays.
      if (reportedRunning) {
        const snapGen = snapshotChunkGen(messages)
        state.lastChunkSeq = raiseChunkSeq(floorForGen(state.lastChunkSeq, state.lastChunkGen, snapGen), snapshotChunkSeq(messages))
        if (snapGen !== undefined) state.lastChunkGen = snapGen
      } else if (!pagePredatesLiveSend) {
        state.lastChunkSeq = undefined
      }
      /* The cursor is a row OFFSET, not the array's first row, so keeping a head
       * above the page without shifting it made the next "load earlier" re-fetch
       * exactly the rows just kept. `loadOlderMessages` dedupes them, so the
       * cost is a DEAD CLICK rather than duplicate rows -- still a defect, and
       * the same dead-click shape this affordance is meant to avoid.
       *
       * The shift itself has two boundaries a clamp would conflate, one of which
       * makes that dead click PERMANENT; `pagingCursorAfterKeptHead` owns both.
       */
      const keptCursor = pagingCursorAfterKeptHead(
        hasMore, nextBefore, serverRowCount(olderHead))
      setPagingCursor(state, keptCursor.hasMore, keptCursor.nextBefore)
      // Hydrate queued messages from the backend queue field through the
      // single shared path (hydrateQueuedBubbles) so this reducer cannot drift
      // from warmSlotCache/refreshSlot. It strips any WS-delivered queued
      // bubbles first (a queue_push may have arrived during the fetch) so the
      // server queue set stays canonical and non-duplicated.
      // Thinking blocks are client-only (never persisted server-side); re-insert
      // them so a switchSlot refresh does not discard the collapsible reasoning
      // trace. Without this, switching tabs and back drops all thinking blocks.
      // Coverage from the PURE fetched page (`messages`): `next` carries the
      // re-attached finalized `lastLocal` reply, which must not vouch for
      // history the snapshot never covered.
      /* Both helpers take `windowComplete` about the LOADED window, not the fetch:
       * `mergePreservedThinking` parks a text-anchored block "until its anchor pages
       * in" and `reinsertThinkingOrphans` needs a complete window to trust a
       * text anchor. `next` carries the retained head, so the loaded window is
       * wider than the page -- and once the head saturates the cursor NOTHING can page
       * in, so raw `hasMore` would park the reasoning permanently.
       */
      const windowComplete = !keptCursor.hasMore
      const orphaned: Array<{ msg: ChatMessage; anchor: ThinkingAnchor }> = []
      next = mergePreservedThinking(existing, next, messages, windowComplete, orphaned)
      // A reopen may load the anchor of a block parked by an earlier bounded reopen.
      // `??= {}` because a rehydrated state from a build without this field has none.
      const parked = (state.thinkingOrphans ??= {})
      const reseated = reinsertThinkingOrphans(next, parked[safeKey(key)] ?? [], windowComplete)
      next = reseated.list
      parked[safeKey(key)] = [...reseated.remaining, ...orphaned]
      // A page that regresses a superseded steer was read before the drain
      // popped that steer's queue entry, so its queue can still list the entry
      // as waiting; drawn, the text would show a second time as a card whose
      // Cancel and Edit act on nothing. That entry is dropped. The rest of the
      // page's queue merges with the queued rows the view holds, which may be
      // newer than the page.
      next = regressesSteer
        ? hydrateQueuedBubbles([...next, ...existing.filter(m => m.role === 'queued' && !next.includes(m))], queueAfterSupersededDrain(existing, fetchedMessages, queue), true)
        : hydrateQueuedBubbles(next, queue)
      next = preserveSettledMcpOauth(existing, next)
      next = preserveSettledUpsertRows(existing, next)
      // A pending coordinator card lives only in this tab (see
      // `coordinatorApprovals`), so the page cannot carry it.
      next = keepPendingCoordinatorApprovals(existing, next)
      next = deduplicateByMid(next)
      next = preserveSettledStopState(existing, next)
      // Switching back to an already-loaded slot re-fetches a history that is
      // usually identical; skipping the write keeps every existing reference.
      if (!sameTranscript(existing, next)) state.messages = next
      publishCrewItems(state, action.payload.crewItems, reportedRunning)
      // Update cache and clear loading state. This is the active view, so the
      // marker is slotHasMore -- writing the array alone left a stale flag.
      writeSlotPage(state, key, state.messages, hasMore, undefined,
        state.slotCursorKey === key ? state.slotOldestIndex : undefined)
      state.slotLoading = false
      seedContextUsage(state, key, action.payload.context)
      // `pending` restored this slot's cached tool log, which missed any
      // `tool_result` sent while the socket was down.
      settleToolLogFromRows(state.toolLog, fetchedMessages, action.payload.readStartedAt)
    })
    .addCase(switchSlot.rejected, (state, action) => {
      // As in `fulfilled`: a later switch owns the pane, so an older read of
      // the same slot failing after it must not empty the transcript and run
      // state that switch put on screen (the transient branch below).
      if (supersededSwitch(state, action.meta?.requestId)) return
      // Only the CURRENT claim may unwind: a stale rejection (a newer switch
      // already took the requestId) must not fight the switch in flight.
      const target = switchSlotKey(action.meta.arg)
      const claimed = state.slotSwitchRequestId !== null && state.slotSwitchRequestId === action.meta?.requestId
      const origin = claimed ? state.slotSwitchOrigin : null
      if (claimed) { state.slotSwitchRequestId = null; state.slotSwitchTarget = null; state.slotSwitchOrigin = null }
      if (state.activeSlot !== target) return
      // A caller that just CREATED the target may opt out of the unwind: its
      // 404 is a create/fetch race on a slot that exists, and bouncing away
      // would hide the composer state seeded there (see SwitchSlotArg).
      const keepTarget = typeof action.meta.arg !== 'string' && action.meta.arg.keepTargetOnMissing === true
      // A 404 means the target is GONE (isMissingSlotError is authoritative on
      // a numeric status, #6199): keeping it selected would leave the store on
      // a slot that cannot exist, and the global shortcuts aiming at it. Put
      // the selection back where it was (#6309). Any other failure is treated
      // as transient below: the target is real, so keeping it selected with an
      // empty pane lets a retry succeed.
      if (!keepTarget && origin && origin.key !== target && isMissingSlotError(action.payload ?? action.error)) {
        // The floor is per slot: park whatever the target accrued on its run
        // entry and take the origin's back from where `pending` parked it.
        const runs = (state.slotRun ??= {})
        if (!isUnsafeKey(target)) {
          const gone = (runs[safeKey(target)] ??= { state: 'idle' })
          gone.lastChunkSeq = raiseChunkSeq(floorForGen(gone.lastChunkSeq, gone.lastChunkGen, state.lastChunkGen), state.lastChunkSeq)
          if (state.lastChunkGen !== undefined) gone.lastChunkGen = state.lastChunkGen
        }
        state.lastChunkSeq = runs[safeKey(origin.key)]?.lastChunkSeq
        state.lastChunkGen = runs[safeKey(origin.key)]?.lastChunkGen
        state.activeSlot = origin.key
        // Re-hydrate the cached page when one exists, [] otherwise. The cache
        // can be older than the pane was (a cleared or transiently-failed pane
        // caches nothing but does not evict a prior entry) -- the older page
        // is still the closest honest answer, and the next refresh heals it.
        state.messages = state.slotMessages[safeKey(origin.key)] ?? []
        state.slotLoading = false
        // `pending` pushed the origin onto the MRU; take it back out so the
        // `activeSlot ∉ slotHistory` invariant holds again. Net effect of the
        // whole failed switch on the MRU: nothing, except the gone target
        // stays stripped -- restoring a deleted key onto the stack is the
        // regression #6260 shipped and this reducer exists to avoid.
        state.slotHistory = withoutKey(state.slotHistory, origin.key)
        // Swap the origin's cached activity back in (pending loaded the target's).
        loadSlotActivity(state, origin.key)
        // The held-off side panel's reopen: `enterActiveSlot` moved it to the
        // gone target. If the field still names the target, the origin's value
        // from before the switch comes back. If the hold lifted during the
        // read, the lift used that reopen on the gone target, so the origin's
        // saved reopen opens the origin's panel now. A toggle or the setting
        // turning off during the read cleared the saved value (see
        // `toggleActivity` and `setSidePanelAlwaysOpen`). Not covered: a hold
        // that starts, or lifts and comes back, during the read can leave the
        // origin's panel closed when the hold lifts. It never opens a panel.
        if (state.sidePanelReopenSlot === target) state.sidePanelReopenSlot = origin.sidePanelReopenSlot
        else if (state.sidePanelAlwaysOpen && origin.sidePanelReopenSlot === origin.key) state.activityOpen = true
        // Run mirror: the snapshot applies verbatim. It was captured at
        // pending and kept CURRENT by `syncOriginRun` at every non-active
        // run write, so a transition mid-flight is already in it -- and a
        // same-value round trip (queued turn completing: idle over idle)
        // downgraded `running` at event time, which no after-the-fact
        // comparison of `slotRun` could have detected.
        state.slotState = origin.run.state
        state.slotRunning = origin.run.running
        state.slotStopping = origin.run.stopping
        // The local-turn guard: a send the origin made before leaving was
        // awaiting server confirmation, and `pending` parked its mark on the
        // origin's run entry. A still-unconfirmed send gets it back. If that
        // turn ENDED while the origin was non-active, the background write
        // that idled it already dropped the mark: left standing it would hide
        // Continue and make syncSlotRunningFromServer ignore idle snapshots
        // for this slot indefinitely.
        const parked = isUnsafeKey(origin.key) ? undefined : runs[safeKey(origin.key)]
        state.pendingTurnSlot = parked?.pendingTurn ? origin.key : null
        if (parked) delete parked.pendingTurn
        // Re-key the paging cursor when the captured one described the origin;
        // no valid cursor existed otherwise, and guessing pages the wrong chat.
        if (origin.cursor) {
          setPagingCursor(state, origin.cursor.hasMore, origin.cursor.nextBefore)
          // setPagingCursor clears the flag for a fresh fetch; this is a
          // RESTORE, so the origin's real retry-bar state comes back instead.
          state.slotOlderError = origin.cursor.olderError
        }
        return
      }
      // The run mirrors stay as they are: they describe the selected chat's
      // run, which `pending` seeded and live frames keep current, so a turn
      // still running there keeps its Stop. The transcript `pending` restored
      // from this tab's cache, and any live row that reached it since, stays
      // on screen with that cache's cursor: a failed read is no evidence those
      // rows are wrong, and emptying the pane showed a whole chat as blank
      // until a retry landed. A 404 still clears it: that chat is gone.
      state.slotOpenFailed = target
      if (state.messages.length > 0 && !isUnsafeKey(target) && !isMissingSlotError(action.payload ?? action.error)) {
        // The kept rows keep the cursor their cache's marker describes. Rows
        // that were only ever live-appended have no described head, so no
        // cursor is installed: a guessed "whole history" would be parked as
        // this chat's marker and hide its older rows from every pane.
        const k = safeKey(target)
        const hasMore = state.slotPaneHasMore?.[k]
        if (hasMore !== undefined) setPagingCursor(state, hasMore, state.slotPaneNextBefore?.[k] ?? 0)
        else state.slotOlderError = false
      } else {
        closeWindow(state)
        state.messages = []
        setPagingCursor(state, false, 0)
      }
      state.slotLoading = false
    })
}
