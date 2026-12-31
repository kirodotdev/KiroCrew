/** The `chat` slice: the one `createSlice` wiring point and the module every
 *  consumer imports chat state through. The reducer families, thunks and
 *  selectors live in `store/chat/*` and are composed and re-exported here, so
 *  every action type string, action creator, thunk, selector, constant and
 *  type keeps this import path.
 *
 *  Three things stay in this file on purpose: the live `chat_message` frame
 *  reducer (both halves) with the chunk-gap marker and the question-retiring
 *  role set it applies (`test_slot_needs_input_status.py` reads that set from
 *  this file, and the marker is counted by the i18n ledger here), the thunks
 *  that dispatch this slice's own actions (`deleteSlot`, `requestStop`), and
 *  `loadOlderMessages` with its reducers, whose slot capture `chatPins.test.tsx`
 *  reads from this file. */
import { createSlice, createAsyncThunk, isDraft, original, type PayloadAction } from '@reduxjs/toolkit'
import { streamFlush, type StreamFlushPayload } from './streamFlush'
import { jsonEqual } from '../utils/structuralEqual'
import { whenScrollQuiet } from '../lib/scrollQuiet'
import { withDeadline } from '../lib/withDeadline'
import { asFrontRead } from '../api/readGate'
import { nextActiveAfterClose } from '../lib/sessionTabs'
import { api } from '../api/client'
import { abortPendingSends, settleCancelledSends } from '../chat-core/transport/sendTurn'
import { ApiError, apiErrorCode, isNotFoundError } from '../api/apiError'
import { releaseCloseHold, awaitCloseOutcome, expireCloseHold, confirmCloseHold, removeSlotOptimistic, fetchSlots, slotSurfaceKey, sseSlotPatch } from './dashboardSlice'
import { isClosedIncarnation, watchCloseOutcome } from './dashboard/closeWatch'
import { isChatPageSurface } from '../utils/channelOrigin'
import { isNoteRow } from '../lib/noteContract'
import { stopCardStoppedTurn } from '../lib/stopEvent'
import { isUntitledSession } from '../utils/sessionDisplayTitle'
import type { RootState } from './index'
import type { ChatMessage, ChatSlot, SideSnapshot, TurnIdentityFields } from '../types'
import { SOFT_STOP_DEBOUNCE_MS } from '../pages/chat/types'
import { mergePreservedPastes } from '../utils/pasteTokens'
import { forgetSlotUploadFailure } from '../utils/slotUploadFailures'
import { initialState, type ChatState } from './chat/state'
import type { AgentSwitchNotice } from '../utils/agentSwitchFeedback'
import { filterMessages, isUnsafeKey, safeKey } from './chat/wire'
import { ensureMsgId, finalizeTrailingStreaming, floorForGen, isRedeliveredMessage, mintMsgId, reconcileOptimisticEcho } from './chat/transcript'
import { OLDER_PAGE_DEADLINE_MS, OLDER_PAGE_LIMIT, OLDER_WALK_PAGE_LIMIT, abortActiveOlderFetch, claimOlderFetchAbort, isSupersededPagingRejection, releaseOlderFetchAbort } from './chat/paging'
import { reinsertThinkingOrphans } from './chat/thinking'
import { cardOutlivesTurn } from './chat/coordinatorApprovals'
import { pruneDeliveredAttempts } from './chat/sendAttempts'
import { rowSendIds } from '../utils/rowSendIds'
import {
  bumpRunEpoch,
  finalizeActiveTurn,
  recordEndedTurn,
  runStateReducers,
  setRunState,
  settleEndedBackgroundTurn,
  syncOriginRun,
  turnAlreadyEnded,
  wireTurnIdentity,
} from './chat/runState'
import { setPagingCursor, slotCacheReducers, writeSlotPage } from './chat/slotCache'
import { composerCardReducers } from './chat/composerCards'
import { messageReducers } from './chat/messages'
import { queueReducers } from './chat/queue'
import { activityReducers } from './chat/activity'
import { markParentStopped, subagentReducers } from './chat/subagents'
import { automationReducers } from './chat/automations'
import { sideReducers } from './chat/side'
import { workflowReducers } from './chat/workflows'
import { mcpAppReducers } from './chat/mcpApps'
import { addSlotListCases, evictSlotState } from './chat/slotResidue'
import { addSlotSwitchCases, liftUnconfirmed, switchSlot } from './chat/slotSwitch'
import { addSlotRefreshCases, withRefreshRevision } from './chat/slotRefresh'
import { addLifecycleCases, historyNoticeReducers } from './chat/lifecycle'
import { crewRootOf } from '../lib/crewMode'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { answersDecisionCard } from '../utils/decisionCardAnswer'

/** Frame roles that retire a slot's pending STATELESS question card.
 *
 *  Exactly one role, `user`, and the narrowness is the whole rule. The card's
 *  contract is "the user's answer arrives as the next message", so the only
 *  frame that consumes that channel is one the HUMAN sent: they answered in the
 *  composer, or said something else, and either way spent their next message.
 *
 *  `nudge` was in this set (PR #2131) on the theory that an auto-nudge cycle
 *  moves the session past the question. It does not consume the answer channel:
 *  a nudge wakes the SAME agent in the SAME conversation, so a message the user
 *  sends ten cycles later still lands on the agent that asked. Retiring on it
 *  deleted the user's only affordance for a question nobody had answered —
 *  observed on a monitored conductor session, where the card was gone by the
 *  time the user came back to it, and the server record went with it so a reload
 *  had nothing to rehydrate. An unanswered card now stays until it is answered
 *  or explicitly DISMISSED; dismissal is a server round-trip that retires the
 *  record too, and it is the control that keeps a genuinely stale card from
 *  lingering — the auto-retire was covering for a control that now exists.
 *
 *  `inject` (cron notifications, recovery resumes) and `subagent` (completion
 *  events) also start turns and are out for the same reason they always were:
 *  they interleave with a question the agent may STILL be waiting on. Extending
 *  coverage is a data edit here, not a code change (per Design Review on PR
 *  #2131), and the backend's `_QUESTION_RETIRING_ROLES` must be edited with it
 *  (parity is pinned by test_slot_needs_input_status.py). */
const QUESTION_RETIRING_ROLES = new Set(['user'])

/** Drop a slot's pending STATELESS question card (no ``ask_id``) when the user's
 *  own frame lands on that slot.
 *
 *  A stateless card's contract is "the user's answer arrives as the next
 *  message" (the agent ended its turn on it — `post_question_card`, no
 *  server-side wait). A `user` row IS that next message, so the card it was
 *  waiting for has arrived and the card is spent. Nothing else retires it —
 *  see `QUESTION_RETIRING_ROLES` for why a nudge does not.
 *
 *  Blocking cards (with `ask_id`) are exempt: their lifecycle is the
 *  `question_card_resolved` broadcast (answered / timed out / cancelled /
 *  slot stop), and a blocked wait can legitimately outlive a mid-turn steer
 *  frame — clearing on it would strand the blocked tool call with no card.
 *
 *  Stateless cards are server-owned too: the server retires the record
 *  on the same user row and broadcasts `question_card_resolved`, which
 *  `resolveQuestionCard` applies by identity. This local drop is kept as
 *  defense in depth for the frame that arrives before that broadcast, so the
 *  card never outlives the row that answered it by even one render.
 *
 *  Shared by the two hand-synced frame appliers (active `sseChatMessage` and
 *  background `applyNonActiveFrame`) so the paths cannot drift; both call it
 *  AFTER their redelivery guard so a replayed old frame cannot wipe a new
 *  card. */
const dropStaleStatelessQuestion = (state: ChatState, slot: string, role: string, meta?: Record<string, unknown> | null): void => {
  if (!QUESTION_RETIRING_ROLES.has(role) || answersDecisionCard(meta)) return
  const card = state.pendingQuestions?.[safeKey(slot)]
  if (card && !card.ask_id) {
    // Never destroy work in progress: a non-empty custom answer lives only in
    // the card's component state (QuestionCard publishes emptiness flips via
    // setQuestionDraft), so deleting the entry here would unmount the card and
    // silently discard the user's half-typed answer — precisely on monitored
    // sessions, where nudge frames land at unpredictable times. The card stays
    // until the draft is cleared, answered, or manually dismissed; staleness
    // resumes on the next turn-consuming frame after that.
    if (card.draftActive) return
    delete state.pendingQuestions[safeKey(slot)]
  }
}

/** Single-sourced "N chunk(s) missed" degradation marker. Used by the reducer's
 *  defensive non-batched path and by `batchedTextAboveFloor` for the live
 *  batched path, so the marker text and gap arithmetic cannot drift.
 *  Returns '' when the seqs are adjacent (no gap). */
export const missedChunkMarker = (prevSeq: number, curSeq: number): string => {
  const missed = curSeq - prevSeq - 1
  return missed > 0 ? `\n[${missed} chunk(s) missed]\n` : ''
}

/** One chunk inside a batched `sseChatMessage` frame: the text the hook
 *  buffered for it and the seq the WS frame carried; gap markers are derived by
 *  the reducer from the seqs, not carried in the text. */
export type BatchedChunkPart = { seq?: number; text: string }

/** The text of a batched frame that lies ABOVE a slot's chunk-seq floor, with
 *  the gap markers recomputed over the parts that survive. The reducer is the
 *  single owner of that floor (`lastChunkSeq`, raised by a snapshot's trailing
 *  streaming row and by every applied chunk); the hook only batches per
 *  animation frame and has no view of it. A part at or below the floor is text
 *  a snapshot already holds — the duplicated leading fragment seen after a
 *  reconnect or a mid-stream refresh — and is dropped; a part with no seq
 *  cannot be placed against the floor and is kept. Markers are derived HERE,
 *  from the floor and the kept seqs, rather than carried in the parts: a gap
 *  the hook saw on the wire may be exactly what the snapshot filled in, and a
 *  marker inlined at arrival would then flag a chunk that is on screen.
 *  A caller opening a NEW streaming row passes *opensRow*: the floor then
 *  belongs to text this row does not hold (an earlier turn, kept past `_done`,
 *  or an earlier segment), so a jump above it is not a hole in this reply and
 *  gaps are measured only between the frame's own parts.
 *  Returns `undefined` when nothing survives so the caller leaves the slot
 *  untouched (no run-state bump, no streaming row). */
export const batchedTextAboveFloor = (
  parts: BatchedChunkPart[],
  floor: number | undefined,
  opensRow = false,
): string | undefined => {
  const kept = parts.filter(p => p.seq === undefined || floor === undefined || p.seq > floor)
  if (kept.length === 0) return undefined
  let prev = opensRow ? undefined : floor
  let text = ''
  for (const p of kept) {
    if (p.seq !== undefined) {
      if (prev !== undefined) text += missedChunkMarker(prev, p.seq)
      prev = p.seq
    }
    text += p.text
  }
  return text
}

/** One `chat_message` frame as the WebSocket hook hands it to `sseChatMessage`. */
type ChatFrame = TurnIdentityFields & { slot: string; role: string; content: string; ts?: string; seq?: number; gen?: string; cls?: string; meta?: Record<string, unknown>; kind?: string; batched?: boolean; parts?: BatchedChunkPart[] }

/** A held row list as PLAIN store rows, for a read that only LOOKS.
 *
 *  A whole-list scan over the Immer draft mints a proxy per row it touches,
 *  and another for that row's `meta`, so the same scan costs several times
 *  what it costs over the base array -- paid again on every live frame, for
 *  every row the tab holds. The reducers that rebuild the list wholesale read
 *  it this way already; the live-frame appliers read it per scan.
 *
 *  Two rules make it safe, and both are the caller's:
 *   - Only a read whose answer cannot have changed earlier in the SAME
 *     dispatch. The base array carries no row appended, spliced or mutated
 *     through the draft since the dispatch began -- `streamFlush` lands a
 *     reasoning chunk and a content chunk for one slot in a single dispatch,
 *     so a scan over `thinking` row CONTENT must stay on the draft.
 *   - Take it at the read site. A view taken once per applier goes stale at
 *     the first write, and the thinking filter REPLACES `state.messages`.
 *
 *  Writes always go through the draft. */
const plainRows = (rows: ChatMessage[]): ChatMessage[] => (isDraft(rows) ? original(rows) ?? rows : rows)

/**
 * Path B (native session grid): apply a WS chat frame for a NON-active slot
 * into the per-slot store so a pane rendering that slot streams live. The
 * ACTIVE-slot path in sseChatMessage is intentionally left byte-identical
 * (zero blast radius on the main chat); this mirrors the slotActivity tool
 * pattern already used for tool/subagent events on non-active slots.
 */
function applyNonActiveFrame(
  state: ChatState,
  p: ChatFrame,
) {
  const { slot, role, ts, seq, gen, cls, meta, kind, batched, parts } = p
  let content = p.content
  if (isUnsafeKey(slot)) return  // never index a state map with __proto__/constructor/prototype
  const msgs = (state.slotMessages[safeKey(slot)] ??= [])
  const run = (state.slotRun[safeKey(slot)] ??= { state: 'idle' })
  const sa = (state.slotActivity[safeKey(slot)] ??= { toolLog: [], subagents: {} })

  const effectiveKind = kind ?? (meta?.kind as string | undefined)
  if (effectiveKind === 'stop_event') {
    const id = (meta?.id as string) ?? ''
    const idx = id ? msgs.findIndex(m => m.meta?.id === id) : -1
    const msg: ChatMessage = ensureMsgId({ role, content, cls: cls || '', ts, meta: { ...meta, kind: 'stop_event' }, kind: 'stop_event' })
    if (idx >= 0) msgs[idx] = msg
    else msgs.push(msg)
    if (stopCardStoppedTurn(meta)) markParentStopped(state, slot)
    return
  }
  if (role === '_segment') {
    finalizeTrailingStreaming(msgs)
    return
  }
  if (role === 'chunk') {
    // Replay floor, owned here. `run.lastChunkSeq` is raised by a snapshot's
    // trailing streaming row (switchSlot / refreshSlot / warmSlotCache) and by
    // every applied chunk. A batched frame carries each chunk's seq in `parts`;
    // only the parts above the floor are appended, and a frame with nothing
    // above it leaves the slot untouched. A direct (non-batched) chunk at or
    // below the floor is a replayed seq and is dropped whole. A frame from
    // another gateway generation replaces the floor first (floorForGen).
    run.lastChunkSeq = floorForGen(run.lastChunkSeq, run.lastChunkGen, gen)
    if (gen !== undefined) run.lastChunkGen = gen
    if (batched && parts) {
      // Plain rows: the only writer that can precede this in one dispatch is
      // `sseThinkingChunk`, which adds or extends a `thinking` row, so the
      // base array answers "is a streaming row open" exactly as the draft does.
      const opensRow = !plainRows(msgs).some(m => m.role === 'streaming')
      const kept = batchedTextAboveFloor(parts, run.lastChunkSeq, opensRow)
      if (kept === undefined) return
      content = kept
    }
    if (!batched && seq !== undefined && run.lastChunkSeq !== undefined && seq <= run.lastChunkSeq) {
      return
    }
    if (run.state === 'idle') bumpRunEpoch(state, slot)
    setRunState(run, 'streaming')
    syncOriginRun(state, slot, 'streaming')
    // Drop only the EMPTY thinking placeholder (mirror the active
    // `applyActiveFrame` path below), keeping content-bearing reasoning
    // blocks so a background pane's hydrated reasoning isn't silently deleted by
    // the next streamed chunk.
    // On the DRAFT, not `plainRows`: one `streamFlush` dispatch lands this
    // slot's reasoning chunk before its content chunk, and that chunk fills an
    // empty placeholder in place, so the base array still reads it as empty and
    // the filter would delete the reasoning that just arrived.
    if (msgs.some(m => m.role === 'thinking' && !m.content)) {
      const filtered = msgs.filter(m => !(m.role === 'thinking' && !m.content))
      msgs.length = 0
      msgs.push(...filtered)
    }
    let streamIdx = -1
    for (let i = msgs.length - 1; i >= 0; i--) { if (msgs[i].role === 'streaming') { streamIdx = i; break } }
    if (streamIdx >= 0) {
      const msg = msgs[streamIdx]
      // Share missedChunkMarker with the active path so the two cannot drift.
      // Skip on batched frames: `batchedTextAboveFloor` owns gap detection
      // across the chunks a batch merges — it walks the batch's `parts`, calls
      // `missedChunkMarker` between consecutive seqs and inlines the result into
      // the text it returns — while the frame itself carries only the batch's
      // LAST seq. Comparing consecutive batches' last-seqs HERE would therefore
      // treat the batch size as a gap and fabricate a false "[N chunk(s)
      // missed]" marker on every multi-chunk background-pane batch. Mirror the
      // active path, which guards the identical branch with `!batched`.
      if (!batched && seq !== undefined && run.lastChunkSeq !== undefined) {
        msg.content += missedChunkMarker(run.lastChunkSeq, seq)
      }
      msg.content += content
      msg.rawText = msg.content
    } else {
      msgs.push({ role: 'streaming', content, cls: 'msg msg-a', rawText: content, meta: { clientTs: mintMsgId() } })
    }
    if (seq !== undefined) run.lastChunkSeq = seq
    return
  }
  // The same server-turn rule as the active path: a late duplicate `_done` can
  // arrive after this slot was switched into the background. Leave a newer
  // cached streaming row and busy run state intact.
  if (role === '_done') {
    const identity = wireTurnIdentity(p)
    if (identity && turnAlreadyEnded(state, slot, identity)) return
    settleEndedBackgroundTurn(state, slot)
    // The replay floor survives `_done`: seqs never restart within a gateway
    // generation, so a chunk redelivered after the turn ends sits at or below
    // it and is dropped instead of opening a second bubble. A turn-starting
    // `user`/`inject` frame clears it, which covers a slot whose server
    // counter did restart (rebuilt slot, gen-less gateway).
    if (identity) recordEndedTurn(state, slot, p)
    return
  }
  if (role === 'compacting') { if (run.state === 'idle') bumpRunEpoch(state, slot); setRunState(run, 'compacting'); syncOriginRun(state, slot, 'compacting'); return }
  // Permission rows carry request_id/tool_input inside `cls` (JSON); lift it
  // here — BEFORE the guard — so the identity comparison sees the same
  // `tool_call_id` the stored row has.
  let effectiveMeta = meta
  if (role === 'permission' && !meta?.approval_id && cls) {
    try {
      const parsed = JSON.parse(cls)
      if (parsed.request_id) {
        effectiveMeta = { ...meta, approval_id: parsed.request_id, tool_input: parsed.tool_input ?? '', is_read_only: parsed.is_read_only ?? '', ...(parsed.outlives_turn ? { outlives_turn: '1' } : {}), ...(parsed.tool_call_id ? { tool_call_id: parsed.tool_call_id } : {}), ...(parsed.resolved ? { resolved: parsed.resolved } : {}) }
      }
    } catch { /* not JSON cls, ignore */ }
  }
  // Idempotent append — ONE chokepoint that dominates every branch below, which
  // is the point: each of those branches creates or mutates a row and returns,
  // so a guard placed after any of them is a guard some frame slips past.
  // Plain rows: a frame reaching this guard arrives as its own dispatch, so
  // nothing has written this slot's rows yet (see `plainRows`).
  if (isRedeliveredMessage(plainRows(msgs), effectiveMeta)) { state._redeliveredFramesDropped += 1; return }
  // A turn-consuming frame makes a pending stateless question card stale —
  // placed after the redelivery guard so a replayed frame cannot clear a
  // live card (see dropStaleStatelessQuestion).
  dropStaleStatelessQuestion(state, slot, role, effectiveMeta)
  // An inject row (cron, continue, auto-nudge) starts a turn like a user
  // message does — count it (see `ChatState.runEpoch`). A `/note` is also an
  // inject row but is PASSIVE: it starts no turn, so counting it would make a
  // Stop settlement captured a moment earlier read as stale and leave the pane
  // falsely busy (GPT round 10).
  if (role === 'inject' && !isNoteRow({ cls, meta })) {
    bumpRunEpoch(state, slot)
    if (run.state === 'idle') run.lastChunkSeq = undefined
  }
  // A change card / guide offer: placed like the tool row that proposed it.
  if (role === 'card') {
    let insertIdx = msgs.length
    if (insertIdx > 0 && msgs[insertIdx - 1]?.role === 'streaming') insertIdx--
    msgs.splice(insertIdx, 0, ensureMsgId({ role, content, cls: cls || '', ts, meta }))
    return
  }
  if (role === 'tool') {
    if (run.state === 'idle') bumpRunEpoch(state, slot)
    setRunState(run, 'tool_running')
    syncOriginRun(state, slot, 'tool_running')
    let insertIdx = msgs.length
    if (insertIdx > 0 && msgs[insertIdx - 1]?.role === 'streaming') insertIdx--
    msgs.splice(insertIdx, 0, ensureMsgId({ role, content, cls: cls || '', ts, meta }))
    return
  }
  if (role === 'thinking') {
    if (!plainRows(msgs).some(m => m.role === 'thinking')) msgs.push({ role: 'thinking', content: '', cls: '', meta: { clientTs: mintMsgId() } })
    return
  }
  if (role === 'assistant') {
    // An unwatched slot gets no chunk after a compaction; its result notice ends it.
    if (effectiveKind === 'compaction' && !meta?.notice && run.state === 'compacting') { setRunState(run, 'streaming'); syncOriginRun(state, slot, 'streaming') }
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (msgs[i].role === 'streaming') {
        msgs[i].role = 'assistant'; msgs[i].content = content; msgs[i].rawText = content; if (ts) msgs[i].ts = ts
        // Carry the frame's meta — crucially `mid`, this row's server identity.
        // The row was minted client-side by the first `chunk` and has none until
        // now; without it a later redelivery of THIS frame is unrecognisable and
        // would overwrite whatever is streaming at that moment.
        if (meta) msgs[i].meta = { ...(msgs[i].meta || {}), ...meta }
        return
      }
    }
  }
  if (role === 'user') {
    // A steered message does not start a new turn — skip the "stale permissions"
    // cleanup so the approval bar remains visible and answerable (#1667).
    if (!meta?.steer) {
      bumpRunEpoch(state, slot)
      if (run.state === 'idle') run.lastChunkSeq = undefined
      sa.toolLog = []
      // A card that outlives its turn stays: only the server settles it.
      for (const m of msgs) {
        if (m.role === 'permission' && !m.meta?.resolved && !cardOutlivesTurn(m)) { if (m.meta) m.meta.resolved = 'rejected'; else m.meta = { resolved: 'rejected' } }
      }
    }
    // Reconcile the optimistic user bubble (appendSlotMessage) rather than
    // pushing a 2nd identical one when the server echoes the user frame (#2845).
    // Uses shared helper that scans past non-matching pipelined sends (#3898).
    const echoSendId = meta?.sendId as string | undefined
    if (echoSendId && meta?.mid) {
      // A correlated echo proves delivery (see `pruneDeliveredAttempts`).
      pruneDeliveredAttempts(state, slot, rowSendIds(meta))
      // The scan reads plain rows and the match is rewritten through the draft:
      // the permission sweep above touched only `permission` rows, so no write
      // of this dispatch is one the scan's predicate reads.
      if (reconcileOptimisticEcho(msgs, echoSendId, meta as Record<string, unknown>, ts, plainRows(msgs))) return
    } else if (meta?.mid) {
      // Fallback: no sendId on the echo — use tail content match for paths
      // that don't generate a sendId (split-pane, queued promotions).
      const last = msgs[msgs.length - 1]
      if (last?.role === 'user' && last.content === content && !last.meta?.mid) {
        if (ts) last.ts = ts
        if (meta) last.meta = { ...(last.meta || {}), ...meta }
        return
      }
    }
  }
  msgs.push(ensureMsgId({ role, content, cls: cls || '', ts, meta: effectiveMeta, kind }))
}

/** The ACTIVE-slot half of `sseChatMessage`, kept apart from the background
 *  half above (`applyNonActiveFrame`) so the main chat's path is unchanged by
 *  it. */
/** Count a live frame that is about to change the ACTIVE view (see
 *  `ChatState.liveFrameSeq`). Called on each branch of `applyActiveFrame` only
 *  once that frame is known to reduce -- after the replay floor and the
 *  redelivery guard -- so a dropped replay stays a true no-op. */
function countLiveFrame(state: ChatState): void {
  state.liveFrameSeq = (state.liveFrameSeq ?? 0) + 1
}

function applyActiveFrame(state: ChatState, p: ChatFrame): void {
  const { slot, role, ts, seq, gen, cls, meta, kind, batched, parts } = p
  let content = p.content
  // stop_event — replace in place by id, or insert new
  const effectiveKind = kind ?? (meta?.kind as string | undefined)
  if (effectiveKind === 'stop_event') {
    const id = (meta?.id as string) ?? ''
    const idx = id ? state.messages.findIndex(m => m.meta?.id === id) : -1
    countLiveFrame(state)
    const msg: ChatMessage = ensureMsgId({ role, content, cls: cls || '', ts, meta: { ...meta, kind: 'stop_event' }, kind: 'stop_event' })
    if (idx >= 0) { state.messages[idx] = msg } else { state.messages.push(msg) }
    if (stopCardStoppedTurn(meta)) markParentStopped(state, slot)
    return
  }
  // WS segment — finalize streaming into assistant without resetting sequence or slot state
  if (role === '_segment') {
    countLiveFrame(state)
    finalizeTrailingStreaming(state.messages)
    return
  }
  // WS chunk — accumulate into streaming message, preserve rawText
  if (role === 'chunk') {
    // Replay floor, owned here. `state.lastChunkSeq` is raised by a
    // snapshot's trailing streaming row (switchSlot / refreshSlot) and by
    // every applied chunk. A batched frame carries each chunk's seq in
    // `parts`; only the parts above the floor are appended, and a frame with
    // nothing above it leaves the slot untouched. A direct (non-batched)
    // chunk at or below the floor is a replayed seq and is dropped whole.
    // A frame from another gateway generation replaces the floor first
    // (floorForGen).
    state.lastChunkSeq = floorForGen(state.lastChunkSeq, state.lastChunkGen, gen)
    if (gen !== undefined) state.lastChunkGen = gen
    if (batched && parts) {
      // A chunk that opens a streaming row has no text before it to have a
      // hole in; see `batchedTextAboveFloor`.
      // Plain rows, as on the background path: only `sseThinkingChunk` can
      // precede this in one dispatch, and it never opens a streaming row.
      const opensRow = !plainRows(state.messages).some(m => m.role === 'streaming')
      const kept = batchedTextAboveFloor(parts, state.lastChunkSeq, opensRow)
      if (kept === undefined) return
      content = kept
    }
    if (!batched && seq !== undefined && state.lastChunkSeq !== undefined && seq <= state.lastChunkSeq) {
      return
    }
    if (state.slotState === 'idle') bumpRunEpoch(state, slot)
    state.slotState = 'streaming'
    // A live frame proves a turn is running, even one started elsewhere
    // (Slack, cron) before any `slots` running frame lands. Without it
    // `selectContinuable` offers Resume beside Stop (#34409).
    state.slotRunning = true
    state._wsChunkedDuringFetch = true
    countLiveFrame(state)
    // Drop only the empty "Thinking…" placeholder; keep content-bearing
    // reasoning blocks (from chat_thinking) so they persist as a collapsible
    // trace directly above the streamed answer.
    // On the DRAFT, not `plainRows`: `streamFlush` lands this slot's reasoning
    // chunk in the same dispatch, just before this frame, and it fills an empty
    // placeholder in place -- the base array still reads that row as empty, so
    // the filter would delete the reasoning that just arrived.
    if (state.messages.some(m => m.role === 'thinking' && !m.content)) {
      state.messages = state.messages.filter(m => !(m.role === 'thinking' && !m.content))
    }
    let streamIdx = -1
    for (let i = state.messages.length - 1; i >= 0; i--) {
      if (state.messages[i].role === 'streaming') { streamIdx = i; break }
    }
    if (streamIdx >= 0) {
      const msg = state.messages[streamIdx]
      // Defensive non-batched gap detection. The live WS path always sets
      // `batched` — the useWebSocket flush buffer owns gap detection across
      // the chunks it merges and inlines the marker into each part's text —
      // so this branch only runs for a direct (test/legacy) non-batched
      // chunk dispatch. It shares missedChunkMarker with the buffer so the
      // two cannot drift.
      if (!batched && seq !== undefined && state.lastChunkSeq !== undefined) {
        msg.content += missedChunkMarker(state.lastChunkSeq, seq)
      }
      msg.content += content
      msg.rawText = msg.content
    } else {
      state.messages.push({ role: 'streaming', content, cls: 'msg msg-a', rawText: content, meta: { clientTs: mintMsgId() } })
    }
    if (seq !== undefined) state.lastChunkSeq = seq
    return
  }
  // WS done — finalize streaming into assistant, rawText preserved for reparse.
  // The turn step is shared with settleEndedActiveTurn. On an ordinary turn
  // the idle `slots` row already recorded this same server turn, so this
  // `_done` is a duplicate and cannot finalize a successor turn.
  if (role === '_done') {
    const identity = wireTurnIdentity(p)
    if (identity && turnAlreadyEnded(state, slot, identity)) return
    countLiveFrame(state)
    finalizeActiveTurn(state)
    // Floor kept on purpose; see the background `_done` branch.
    state.pendingTurnSlot = null
    if (identity) recordEndedTurn(state, slot, p)
    return
  }
  // Compacting — block input, show footer indicator (no visible message)
  if (role === 'compacting') {
    if (p.slot && p.slot !== state.activeSlot) return
    if (state.slotState === 'idle') bumpRunEpoch(state, slot)
    state.slotState = 'compacting'
    state.slotRunning = true
    return
  }
  // Permission messages carry request_id/tool_input in cls (JSON) — lift into
  // meta here, BEFORE the guard, so the identity comparison sees the same
  // `tool_call_id` the stored row has.
  let effectiveMeta = meta
  if (role === 'permission' && !meta?.approval_id && cls) {
    try {
      const parsed = JSON.parse(cls)
      if (parsed.request_id) {
        effectiveMeta = { ...meta, approval_id: parsed.request_id, tool_input: parsed.tool_input ?? '', is_read_only: parsed.is_read_only ?? '', ...(parsed.outlives_turn ? { outlives_turn: '1' } : {}), ...(parsed.tool_call_id ? { tool_call_id: parsed.tool_call_id } : {}), ...(parsed.resolved ? { resolved: parsed.resolved } : {}) }
      }
    } catch { /* not JSON cls, ignore */ }
  }
  // If this permission's tool was already rejected/stopped, mark it resolved immediately
  if (role === 'permission') {
    const tcid = (effectiveMeta?.tool_call_id as string) || ''
    if (tcid) {
      const entry = state.toolLog.findLast(e => e.type === 'tool' && e.tool_call_id === tcid)
      if (entry?.rejected) effectiveMeta = { ...effectiveMeta, resolved: 'rejected' }
    }
  }
  // Idempotent append — ONE chokepoint that dominates every branch below,
  // which is the point: each of those branches creates or MUTATES a row and
  // returns, so a guard placed after any of them is a guard some frame slips
  // past. The `assistant` branch is the sharpest case: it overwrites the
  // trailing `streaming` row, so a late redelivery of an OLD assistant frame
  // would clobber the live content of a NEW segment already streaming.
  // Plain rows: a frame reaching this guard arrives as its own dispatch, so
  // nothing has written the transcript yet (see `plainRows`).
  if (isRedeliveredMessage(plainRows(state.messages), effectiveMeta)) { state._redeliveredFramesDropped += 1; return }
  countLiveFrame(state)
  // A turn-consuming frame makes a pending stateless question card stale —
  // placed after the redelivery guard so a replayed frame cannot clear a
  // live card (see dropStaleStatelessQuestion).
  dropStaleStatelessQuestion(state, slot, role, effectiveMeta)
  // An inject row starts a turn like a user message does (see runEpoch);
  // a passive `/note` does not (GPT round 10).
  if (role === 'inject' && !isNoteRow({ cls, meta })) {
    bumpRunEpoch(state, slot)
    if (state.slotState === 'idle') state.lastChunkSeq = undefined
  }
  // A change card / guide offer lands mid-turn, right after the tool call that
  // proposed it, so it is placed exactly like that tool row: ahead of the open
  // streaming message (the gateway's own order, which the turn-end refresh
  // restores anyway).
  if (role === 'card') {
    let insertIdx = state.messages.length
    if (insertIdx > 0 && state.messages[insertIdx - 1]?.role === 'streaming') insertIdx--
    state.messages.splice(insertIdx, 0, ensureMsgId({ role, content, cls: cls || '', ts, meta }))
    return
  }
  // Tool call — update state, insert before streaming message
  if (role === 'tool') {
    if (state.slotState === 'idle') bumpRunEpoch(state, slot)
    state.slotState = 'tool_running'
    // Same as `chunk`: the turn is running (#34409).
    state.slotRunning = true
    // Insert tool before any trailing streaming message so
    // chat_segment can still find and finalize it with redacted text.
    let insertIdx = state.messages.length
    if (insertIdx > 0 && state.messages[insertIdx - 1]?.role === 'streaming') {
      insertIdx--
    }
    state.messages.splice(insertIdx, 0, ensureMsgId({ role, content, cls: cls || '', ts, meta }))
    return
  }
  // Thinking — deduplicate, only keep one
  if (role === 'thinking') {
    if (plainRows(state.messages).some(m => m.role === 'thinking')) return
    state.messages.push({ role: 'thinking', content: '', cls: '', meta: { clientTs: mintMsgId() } })
    return
  }
  // Replace streaming placeholder with final assistant message
  if (role === 'assistant') {
    for (let i = state.messages.length - 1; i >= 0; i--) {
      if (state.messages[i].role === 'streaming') {
        state.messages[i].role = 'assistant'; state.messages[i].content = content; state.messages[i].rawText = content; if (ts) state.messages[i].ts = ts
        // Carry the frame's meta — crucially `mid`, this row's server
        // identity. The row was minted client-side by the first `chunk` and
        // has none until now; without it a later redelivery of THIS frame is
        // unrecognisable and would overwrite whatever is streaming then.
        if (meta) state.messages[i].meta = { ...(state.messages[i].meta || {}), ...meta }
        return
      }
    }
  }
  // New user message = new turn — clear activity log
  if (role === 'user') {
    // A steered message does not start a new turn — skip the "stale permissions"
    // cleanup so the approval bar remains visible and answerable (#1667).
    if (!meta?.steer) {
      bumpRunEpoch(state, slot)
      if (state.slotState === 'idle') state.lastChunkSeq = undefined
      state.toolLog = []
      // Auto-resolve any stale permissions from previous turn so they don't block the new turn.
      // A card that outlives its turn stays: only the server settles it.
      for (const m of state.messages) {
        if (m.role === 'permission' && !m.meta?.resolved && !cardOutlivesTurn(m)) {
          if (m.meta) m.meta.resolved = 'rejected'
          else m.meta = { resolved: 'rejected' }
        }
      }
    }
    // Reconcile the optimistic user bubble rather than pushing a duplicate
    // when the server echoes the user frame (#2845). Uses shared helper that
    // scans past non-matching pipelined sends (#3898).
    const echoSendId = meta?.sendId as string | undefined
    if (echoSendId && meta?.mid) {
      // A correlated echo proves delivery (see `pruneDeliveredAttempts`).
      pruneDeliveredAttempts(state, slot, rowSendIds(meta))
      // The scan reads plain rows and the match is rewritten through the draft:
      // the permission sweep above touched only `permission` rows, so no write
      // of this dispatch is one the scan's predicate reads.
      if (reconcileOptimisticEcho(state.messages, echoSendId, meta as Record<string, unknown>, ts, plainRows(state.messages))) return
    } else if (meta?.mid) {
      // Fallback: no sendId on the echo — use tail content match for paths
      // that don't generate a sendId (split-pane, queued promotions).
      const last = state.messages[state.messages.length - 1]
      if (last?.role === 'user' && last.content === content && !last.meta?.mid) {
        if (ts) last.ts = ts
        if (meta) last.meta = { ...(last.meta || {}), ...meta }
        return
      }
    }
  }
  state.messages.push(ensureMsgId({ role, content, cls: cls || '', ts, meta: effectiveMeta, kind }))
}

/** Whether a refused close is the server's "history write still running"
 *  refusal (`code: history_write_running`), which clears on its own in seconds. */
function closeRefusalIsHistoryWrite(err: unknown): boolean {
  return closeRefusalCode(err) === 'history_write_running'
}

/** Null for a dropped connection or a proxy's own 502/504: only a coded refusal
 *  proves the server put the tab back. */
function closeRefusalCode(err: unknown): string | null {
  if (!(err instanceof ApiError)) return null
  try {
    const code = (JSON.parse(err.body) as { code?: unknown } | null)?.code
    return typeof code === 'string' && code ? code : null
  } catch {
    return null
  }
}

/** `discard`: the server closes the slot and deletes its history row only while the
 *  session is empty, and its refusal is quiet: the caller never asked the user to
 *  close anything. A discard of the active slot opens no other session in its
 *  place: its callers discard the active slot only once the user has left for a
 *  page other than the chat, so a landing would open, and mark read, a session
 *  the user never chose. */
export type DeleteSlotArg = string | { key: string; discard: true }

/** What a close answers about the background tasks it stopped. */
interface ClosedSlotAnswer {
  background_jobs_running?: number
  background_jobs_left_running?: { pid: number; cmd: string }[]
  background_jobs_left_total?: number
  background_jobs_left_unchecked?: boolean
}

export const deleteSlot = createAsyncThunk<
  string,
  DeleteSlotArg,
  // `alreadyGone` marks a close the server answered with 404: this request
  // closed nothing, so `deleteSlot.fulfilled` must not tear down the tab's
  // view state for a slot the close that did pop it may still restore.
  // `tasksStopped`: the running background tasks this close stopped, as the
  // server counted them. `tasksLeft`: what those tasks left running in a
  // session of its own (`N (cmd)`). A separate flag carries any unchecked session.
  { fulfilledMeta: { alreadyGone: boolean; tasksStopped: number; tasksLeft: string[]; tasksLeftTotal: number; tasksLeftUnchecked: boolean } }
>(
  'chat/deleteSlot',
  async (arg: DeleteSlotArg, { dispatch, getState, requestId, fulfillWithValue }) => {
    const key = typeof arg === 'string' ? arg : arg.key
    const discard = typeof arg !== 'string' && arg.discard === true
    const root = getState() as RootState
    const deletedSlot = root.dashboard.slots.find(s => s.key === key)
    const confirmationsAtStart = root.dashboard.closeConfirmations?.[key] ?? 0
    // A new close press retires the last refusal's notice; a discard is no press.
    if (!discard && (root.chat.closeRefused || root.dashboard.closeRestored)) dispatch({ type: 'chat/setCloseRefused', payload: null })
    // Read before the optimistic removal takes the row away. An untitled row stores
    // null, not the localized label: the notice outlives a language switch.
    const refusedTitle = deletedSlot ? (isUntitledSession({ key, title: deletedSlot.title }) ? null : deletedSlot.title!) : key
    const incarnation = deletedSlot?.incarnation
    // Use the surface key (forward-compat alias for `mode`) so a future
    // backend that emits a distinct `slot.surface` keeps "switch to a peer
    // session" pinned to the same nav destination.
    const deletedSurface = deletedSlot ? slotSurfaceKey(deletedSlot) : ''
    // Navigate before removeSlotOptimistic to prevent a useEffect race: the
    // active slot must already name a surviving peer by the time this slot
    // leaves the list.
    //
    // What that ordering constrains is the STATE transitions, not the I/O.
    // `switchSlot.pending` assigns `activeSlot` synchronously as it is
    // dispatched, so the invariant above holds from that call — not from the
    // moment its history fetch resolves. That fetch is unbounded (the peer's
    // whole transcript, megabytes on a long session), so it is carried as a
    // promise rather than awaited here: blocking on it would hold the dismissed
    // tab on screen for the length of an unrelated conversation's load, which
    // reads as a dead close control. The peer paints from the `slotMessages`
    // cache when it has one, or from `slotLoading` behind the already-removed
    // tab when it does not.
    let navigation: Promise<unknown> | undefined
    if (root.chat.activeSlot === key) {
      // A Crew Mode worker is its conductor's, never where a close lands: not by
      // the sidebar's displayed order (where it may sit right under its root) and
      // not by recency. Both sets leave it out, and a conversation the Slack list
      // setting leaves out (`slack_list_hidden`) too, as `autoOpenRows` does.
      const landable = (s: ChatSlot) => !crewRootOf(s) && !s.slack_list_hidden
      const sameSurface = new Set(root.dashboard.slots.filter(s => landable(s) && slotSurfaceKey(s) === deletedSurface).map(s => s.key))
      const sidebarSurface = isChatPageSurface(deletedSurface)
        ? new Set(root.dashboard.slots.filter(s => landable(s) && isChatPageSurface(slotSurfaceKey(s))).map(s => s.key))
        : sameSurface
      // Land on the sidebar row below the closed one (above at the bottom): the
      // tab-strip landing rule, applied to the sidebar's displayed order. The
      // sidebar publishes ROW identities, and a remote-bound local session's is
      // `<instance_id>:<peer_key>`, so each row maps back to its slot key first.
      // A closed session the sidebar does not show keeps the recency pick below.
      const keyByRow = new Map(root.dashboard.slots.map(s => [s.row_identity || s.key, s.key]))
      const displayed = [...new Set((root.dashboard.sidebarOrder ?? []).map(row => keyByRow.get(row) ?? row))]
        .filter(k => k === key || sidebarSurface.has(k))
      const landing = nextActiveAfterClose(displayed, key, key)
      const prev = !discard && ((landing !== key ? landing : null)
        || root.chat.slotHistory.filter(k => k !== key && sameSurface.has(k)).pop()
        || root.dashboard.slots.filter(s => s.key !== key && sameSurface.has(s.key)).map(s => s.key)[0])
      // Supersede an older page in flight, as a switch does: it would clear the next chat's loading flag.
      abortActiveOlderFetch()
      // Closing a chat is not choosing the landing: the page picks it. Both
      // moves count as automatic, so a create or fork still pending from
      // before the close opens its new session when it resolves, while a
      // session the user opened during that request still wins (`forkMayOpen`).
      dispatch({ type: 'chat/dropActiveSlot' })
      if (prev) {
        // A pending create or fork can open its chat before this landing's
        // fetch settles. A failure then belongs to a view the user has left,
        // so it clears the pane only while this landing still owns it.
        const landingSwitch = dispatch(switchSlot({ key: prev, automatic: true }))
        navigation = landingSwitch.unwrap().catch(() => {
          const chat = (getState() as RootState).chat
          if (chat.activeSlot === prev && chat.slotSwitchLatestRequestId === landingSwitch.requestId) {
            dispatch({ type: 'chat/clearSlotState' })
          }
        })
      } else {
        dispatch({ type: 'chat/clearSlotState' })
      }
    }
    dispatch(removeSlotOptimistic(key))
    // A 404 means the server no longer has this slot (a second tab or a
    // repeat close got there first): that is the end state being asked for,
    // so it completes the close instead of failing it.
    let alreadyGone = false
    let tasksStopped = 0
    let tasksLeft: string[] = []
    let tasksLeftTotal = 0
    let tasksLeftUnchecked = false
    try {
      const closed = await (discard ? api.discardChatSlot(key) : api.deleteChatSlot(key, deletedSlot?.incarnation)).catch((err: unknown) => {
        if (!isNotFoundError(err)) throw err
        alreadyGone = true
      }) as ClosedSlotAnswer | undefined
      tasksStopped = closed?.background_jobs_running ?? 0
      tasksLeft = (closed?.background_jobs_left_running ?? []).map(p => `${p.pid} (${p.cmd})`)
      tasksLeftTotal = closed?.background_jobs_left_total ?? tasksLeft.length
      tasksLeftUnchecked = closed?.background_jobs_left_unchecked === true
      if (alreadyGone) {
        // Another `_close_slot` popped the key first. Wait for its outcome:
        // `push_slot_removed` confirms the durable close, while the restore arm
        // puts the key back and publishes a list that releases this hold.
        dispatch(awaitCloseOutcome({ key, requestId }))
        // The hold's wall-clock cap is otherwise evaluated only when a list
        // arrives, and an idle main-dashboard tab may receive none; the timer
        // makes the bound real. Fire-and-forget: the reducer's guards make a
        // late or redundant fire a no-op.
        const inFlightUntil = (getState() as RootState).dashboard.closingSlots?.[key]?.inFlightUntil
        // The DELETE answered 404, so this close is done for THIS tab, but the
        // close that popped the key may still be saving. Keep the restore watch
        // quiet until that in-flight cap passes: a re-listing before it is the
        // server putting the row back, one after it is the slow save (#31538).
        dispatch(watchCloseOutcome({ key, title: refusedTitle, incarnation, quietUntil: inFlightUntil ?? undefined }))
        if (inFlightUntil !== null && inFlightUntil !== undefined) {
          setTimeout(() => dispatch(expireCloseHold({ key, requestId })), Math.max(0, inFlightUntil - Date.now()) + 1)
        }
        dispatch(fetchSlots())
      } else {
        // Confirm the close hold NOW, not on `fulfilled`: that action trails the
        // `await navigation` below, and a peer transcript load that outlasts the
        // in-flight cap would otherwise expire a hold whose close succeeded.
        dispatch(confirmCloseHold({ key, requestId }))
      }
    } catch (err) {
      const uncoded = closeRefusalCode(err) === null
      // Release the close hold BEFORE refetching: this thunk's `rejected` (which
      // also releases it) fires only after the `await navigation` below, and
      // the refetch reply must not be filtered out by the hold it exists to undo.
      // Uncoded: the server may have popped the key, so only the refetch decides.
      dispatch(releaseCloseHold({ key, requestId, distrustInFlight: uncoded }))
      const recovery = dispatch(fetchSlots())
      // A refused discard is quiet: the caller never asked the user to close anything.
      if (discard) throw new Error('discard refused')
      if (uncoded) {
        const notice = () => dispatch({ type: 'chat/setCloseRefused', payload: { key, title: refusedTitle, reason: 'failed' } })
        const shouldNotice = (readFailed: boolean) => {
          const dashboard = (getState() as RootState).dashboard
          const confirmedClose = (dashboard.closeConfirmations?.[key] ?? 0) !== confirmationsAtStart
          return !dashboard.durablyRemoved?.[key] && !confirmedClose && (readFailed || dashboard.slots.some(s => s.key === key && isClosedIncarnation(incarnation, s)))
        }
        // The reconciled list, not the raw reply: a `removed` frame or a newer close's hold drops the key.
        // An absent row with no verdict may still come back if the server's archive save fails.
        const noVerdict = () => {
          const dashboard = (getState() as RootState).dashboard
          return !dashboard.durablyRemoved?.[key] && !dashboard.closingSlots?.[key]
        }
        recovery.unwrap().then(
          () => {
            if (shouldNotice(false)) notice()
            else if (noVerdict()) dispatch(watchCloseOutcome({ key, title: refusedTitle, incarnation }))
          },
          () => { if (shouldNotice(true)) notice() },
        )
      } else {
        dispatch({
          type: 'chat/setCloseRefused',
          payload: { key, title: refusedTitle, reason: closeRefusalIsHistoryWrite(err) ? 'historyWrite' : 'failed' },
        })
      }
      throw new Error('save failed')
    } finally {
      // Settle the peer navigation before this thunk reports back, on the
      // failure path too. Callers that await it treat resolution as "the
      // dismissal is done" and then read the store (an app agent tearing its
      // session down, the create-first-then-delete mode switch), so resolving
      // mid-fetch would hand them a half-loaded peer. Rejection is already
      // absorbed by the `.catch` above, so this cannot throw and cannot mask
      // the error being propagated.
      await navigation
    }
    // A closed chat is never shown again, so a failure held for it never would
    // be. A 404 closed nothing here: the close that did may still restore it.
    if (!alreadyGone) forgetSlotUploadFailure(key)
    return fulfillWithValue(key, { alreadyGone, tasksStopped, tasksLeft, tasksLeftTotal, tasksLeftUnchecked })
  },
)

export const loadOlderMessages = createAsyncThunk(
  'chat/loadOlder',
  async (_, { getState, rejectWithValue }) => {
    const state = (getState() as { chat: ChatState }).chat
    if (!state.activeSlot || !state.slotHasMore) return null
    if (state.slotOldestIndex <= 0) return null
    const slot = state.activeSlot
    const controller = new AbortController()
    const abort = () => controller.abort()
    claimOlderFetchAbort(abort)
    try {
      // Landing size is a LAYOUT BURST: on a phone (slow CPU, slow network)
      // a 300-row landing is a long task during which the anchor
      // compensation paints late and the reader visibly loses their place
      // ('突然加载一大堆就不在原来的位置'). Narrow viewports take smaller,
      // cheaper landings; the walk simply takes more of them.
      const isNarrow = typeof window !== 'undefined' && typeof window.matchMedia === 'function'
        && window.matchMedia('(max-width: 640px)').matches
      const walkLimit = isNarrow ? OLDER_PAGE_LIMIT : OLDER_WALK_PAGE_LIMIT
      // Bounded: a read that never answers is a failed page, not one still loading.
      // The person is waiting on it, so it goes ahead of the background re-reads
      // at the read gate. Its one deadline covers the wait in line and the request,
      // and a reconnect that sends the read again does not move it.
      const d = await withDeadline(OLDER_PAGE_DEADLINE_MS, controller.signal,
        signal => asFrontRead(() => api.chatSlotDetail(slot, walkLimit, state.slotOldestIndex, signal)))
      // LANDING BUFFER: the fetch overlaps the reader's gesture, but the
      // MUTATION must not -- splicing rows mid-glide races the pre-paint
      // anchor machinery against the gesture's own pixel-addressed window
      // recompute (phone rig: kilopixel per-landing jumps whose anchor
      // consume mis-bound and stood down). Hold the payload until the
      // scroller has been quiet for a beat; bounded, so a reader who never
      // pauses still gets the page (see scrollQuiet.ts).
      await whenScrollQuiet(controller.signal)
      if (controller.signal.aborted) throw new DOMException('Aborted', 'AbortError')
      return { slot, nextBefore: d.next_before || 0, messages: filterMessages(d.messages || []), hasMore: d.has_more || false, total: d.total || 0 }
    } catch (e) {
      // Rethrow a cancellation so the reducer can tell it from a real failure;
      // a genuine failure names its slot, because a switch may have moved on.
      if (isSupersededPagingRejection(e)) throw e
      return rejectWithValue({ slot })
    } finally {
      // Only clear our own handle: a newer fetch may already have replaced it.
      releaseOlderFetchAbort(abort)
    }
  },
  {
    // `loadingOlder` must be read HERE: `pending` sets it before the creator runs.
    // The cursor check blocks paging mid-switch, when it still describes the old chat.
    condition: (_, { getState }) => {
      const state = (getState() as { chat: ChatState }).chat
      if (state.loadingOlder) return false
      return state.slotCursorKey === state.activeSlot
    },
  },
)

/** One older page for a BACKGROUND pane (a crewmate DM, a split pane), paged
 *  from that pane's own cursor (`slotPaneNextBefore`). `loadOlderMessages` only
 *  walks the active slot, and the Members page never makes a DM active, so its
 *  pane had no way back past the page it opened with.
 *
 *  Not the full page's walk: no scroll-quiet buffer and no shared abort handle,
 *  because neither guards anything here -- the pane's bar is a click, and the
 *  single shared handle belongs to the active slot's walk, which a pane fetch
 *  must not cancel. The cursor read at dispatch is the page's identity: a write
 *  that re-described the head while the fetch flew moves it, and the page then
 *  addresses rows that are no longer the head, so it is dropped. */
export const loadOlderSlotMessages = createAsyncThunk(
  'chat/loadOlderSlot',
  async (slot: string, { getState, rejectWithValue }) => {
    const state = (getState() as { chat: ChatState }).chat
    const before = state.slotPaneNextBefore?.[safeKey(slot)] ?? 0
    try {
      // The same bound as the active walk: a stuck read leaves the pane's bar loading for good.
      const d = await withDeadline(OLDER_PAGE_DEADLINE_MS, undefined, signal => asFrontRead(() => api.chatSlotDetail(slot, OLDER_PAGE_LIMIT, before, signal)))
      return { slot, before, nextBefore: d.next_before || 0, messages: filterMessages(d.messages || []), hasMore: d.has_more || false }
    } catch {
      return rejectWithValue({ slot })
    }
  },
  {
    condition: (slot, { getState }) => {
      const state = (getState() as { chat: ChatState }).chat
      if (isUnsafeKey(slot) || slot === state.activeSlot) return false
      const k = safeKey(slot)
      if (state.slotPaneLoadingOlder?.[k]) return false
      return state.slotPaneHasMore?.[k] === true && (state.slotPaneNextBefore?.[k] ?? 0) > 0
    },
  },
)

/** Shape of the `/stop` reply this thunk reads. `info` is set only on the
 *  backend's no-op branch (`not running` / `stop already in progress`); a real
 *  stop answers a bare `{ok: true}`. */
type StopReply = { ok?: boolean; info?: string; already_stopping?: boolean; error?: string; code?: string } | null | undefined

/** A Stop press's failure, for the host that rendered the button: `null` when
 *  the request landed (a real stop, an in-flight cancel, a settled no-op, or a
 *  debounced repeat), otherwise the error message the host must SHOW (#9547
 *  round 2): a swallowed failure is indistinguishable from the dead Stop
 *  button this fix exists to remove. `status`, `code` and `authRequired` name
 *  the reason, so the host can say it in plain words (#20398). */
export type StopFailure = { error: string; status?: number; code?: string; authRequired?: boolean; edgeChallenge?: boolean } | null

/** `rejectPending` (the composer's Stop) rejects the stopped turn's approval
 *  cards once the stop has landed. A failed stop leaves the turn running, so
 *  its cards must keep their buttons. */
export const requestStop = createAsyncThunk<StopFailure, { slotId: string; force: boolean; rejectPending?: boolean }>(
  'chat/requestStop',
  async ({ slotId, force, rejectPending }, { getState, dispatch }) => {
    // A send still waiting on the network must not start the stopped turn.
    const sendCancelled = abortPendingSends(slotId)
    const state = (getState() as { chat: ChatState }).chat
    if (!force) {
      const lastPress = state.stopPressedAt[slotId] ?? 0
      if (Date.now() - lastPress < SOFT_STOP_DEBOUNCE_MS) return null
    }
    // The turn this press is about. A `not running` answer that lands after a
    // NEWER turn started on the slot must not idle that turn.
    const epoch = state.runEpoch?.[safeKey(slotId)] ?? 0
    dispatch(chatSlice.actions.setStopPressedAt({ slotId, ts: Date.now() }))
    let reply: StopReply
    try {
      reply = (force ? await api.stopChatSlotForce(slotId) : await api.stopChatSlot(slotId)) as StopReply
    } catch (e) {
      dispatch(chatSlice.actions.setStopPressedAt({ slotId, ts: 0 }))
      if (e instanceof ApiError) {
        return { error: e.message, status: e.status, code: apiErrorCode(e), authRequired: e.authRequired, edgeChallenge: e.edgeChallenge }
      }
      return { error: e instanceof Error ? e.message : String(e) }
    }
    // A 2xx can still carry a refusal — a peer-bound slot whose crew could
    // not be reached answers `{ok: false, error, code}` — and `j()` only
    // throws on non-2xx. That is a failed stop the host must show too.
    if (reply && reply.ok === false) {
      dispatch(chatSlice.actions.setStopPressedAt({ slotId, ts: 0 }))
      return { error: reply.error || reply.code || 'stop refused', code: reply.code }
    }
    // The backend found no turn on the slot. Its answer is authoritative and
    // the client's busy view is what was wrong, so settle it — otherwise the
    // Stop button stays, every press repeats this no-op, and the user reads
    // it as "Stop does not work" (#9547). `already_stopping` is the other
    // no-op (a cancel already in flight) and changes nothing here.
    if (reply?.info === 'not running' && !reply.already_stopping) {
      dispatch(chatSlice.actions.settleStopNotRunning({ slot: slotId, epoch, sendCancelled }))
    }
    // The gateway answered this press, so the cancel it carried is settled; a
    // press still waiting on another cancel (`already_stopping`) keeps it.
    if (!reply?.already_stopping) settleCancelledSends(slotId)
    // Only the cards on screen for the turn this press was about: a switch
    // to another chat, or a newer turn on this one, keeps its cards.
    const now = (getState() as { chat: ChatState }).chat
    if (rejectPending && now.activeSlot === slotId && (now.runEpoch?.[safeKey(slotId)] ?? 0) === epoch) {
      dispatch(chatSlice.actions.clearPendingPermissions())
    }
    return null
  },
)

/** Apply one frame of buffered stream traffic (see `store/streamFlush.ts`):
 *  per slot the reasoning, then the content, then the status line those
 *  events imply, then the sub-agent text. The dashboard slice applies the
 *  same action's recency bumps. */
function applyStreamFlush(state: ChatState, p: StreamFlushPayload): void {
  // The entries as they stood before this action, to compare against what the
  // hook saw when each slot's newest event arrived.
  const statusBefore = (state.slotStatusDetail && isDraft(state.slotStatusDetail) ? original(state.slotStatusDetail) : state.slotStatusDetail) ?? {}
  for (const s of p.slots) {
    if (s.thinking) messageReducers.sseThinkingChunk(state, { type: sseThinkingChunk.type, payload: { slot: s.slot, content: s.thinking } })
    if (s.content) {
      const { text, seq, gen, parts } = s.content
      const frame: ChatFrame = { slot: s.slot, role: 'chunk', content: text, seq, gen, batched: true, parts }
      if (s.slot !== state.activeSlot) applyNonActiveFrame(state, frame)
      else applyActiveFrame(state, frame)
    }
    const st = s.status
    if (!st || isUnsafeKey(s.slot)) continue
    const k = safeKey(s.slot)
    // Written directly since the newest buffered event, so newer than all of them.
    if (statusBefore[k] !== st.seen) continue
    const start = st.label ?? st.seen
    const kind = start?.kind
    let next = st.label
    if (st.content && kind !== 'streaming') next = { kind: 'streaming' }
    else if (st.thinking && kind !== 'streaming' && kind !== 'thinking') next = { kind: 'thinking' }
    // Same equal-write skip as setSlotStatusDetail: an unchanged line keeps its identity.
    if (next && !jsonEqual(state.slotStatusDetail?.[k], next)) (state.slotStatusDetail ??= {})[k] = next
  }
  if (p.subagents.length) subagentReducers.sseSubagentBatchChunks(state, { type: sseSubagentBatchChunks.type, payload: { chunks: p.subagents } })
}

const chatSlice = createSlice({
  name: 'chat',
  initialState,
  reducers: {
    setCloseRefused(state, action: PayloadAction<ChatState['closeRefused']>) {
      state.closeRefused = action.payload
    },
    clearCrewItemsOverlay(state) {
      delete state.crewItemsOverlay
    },
    ...runStateReducers,
    ...slotCacheReducers,
    ...composerCardReducers,
    ...messageReducers,
    ...queueReducers,
    ...activityReducers,
    ...subagentReducers,
    ...automationReducers,
    ...sideReducers,
    ...workflowReducers,
    ...mcpAppReducers,
    ...historyNoticeReducers,
    setPendingInput(state, action: PayloadAction<string | null>) { state.pendingInput = action.payload; state.pendingInputSend = false },
    /** Stage text that ChatPage sends at once in the active session (see `pendingInputSend`). */
    stagePendingSend(state, action: PayloadAction<string>) { state.pendingInput = action.payload; state.pendingInputSend = true },
    /** Stage Side Chat text for the main composer of a specific slot. The host
     *  showing that slot appends it to the live draft; passing null clears the
     *  field after it is consumed. */
    stageToMainComposer(state, action: PayloadAction<{ slot: string; text: string } | null>) { state.mainComposerAppend = action.payload },
    setAgentSwitchNotice(state, action: PayloadAction<string | AgentSwitchNotice | null>) {
      // Always create a fresh value so repeating the same refusal restarts the
      // App shell's expiry effect instead of inheriting the previous timer.
      const p = action.payload
      state.agentSwitchNotice = p === null ? null : typeof p === 'string' ? { message: p } : { ...p }
    },
    setVoicePlaying(state, action: PayloadAction<boolean>) {
      state.voicePlaying = action.payload
      if (!state.voicePlaying && !state.voicePreparing) state.voicePaused = false
    },
    setVoicePreparing(state, action: PayloadAction<boolean>) {
      state.voicePreparing = action.payload
      if (!state.voicePlaying && !state.voicePreparing) state.voicePaused = false
    },
    setVoicePaused(state, action: PayloadAction<boolean>) { state.voicePaused = action.payload },
    setVoiceAudio(state, action: PayloadAction<string | null>) { state.voiceAudio = action.payload },
    /** Ask the sidebar to reveal a session row (expand collapsed ancestor
     *  folders, scroll it into view, flash it). Consumed and cleared by
     *  ChatSidebar once it is mounted and ready — see `revealRequest`. */
    requestSlotReveal(state, action: PayloadAction<string>) { state.revealNonce += 1; state.revealRequest = { kind: 'session', target: action.payload, nonce: state.revealNonce } },
    /** Ask the sidebar only to open the folder path of a session the user just
     *  opened, keeping their search and filters (see `revealRequest.openFoldersOnly`).
     *  `folder_id` comes from the create or fork response, not from the listed row,
     *  which can lag it. Set by every fork entry that opens its child (a fork child
     *  inherits its source's folder, which can be collapsed or inside a collapsed
     *  parent) and by the header New tab gesture that opens the new chat in the
     *  foreground, which creates with `activate: false` and so skips createSlot's
     *  own request. No-op for a session filed at the top level.
     *
     *  `onlyIfActive` is for a caller that asks after an await and cannot tell
     *  from its own result whether the session took the view: a create the user
     *  moved away from, or a run filed after the user left it. The request is
     *  then made only while the session is the active one. */
    requestSlotFolderOpen(state, action: PayloadAction<{ key: string; folder_id?: string | null; onlyIfActive?: boolean }>) {
      const { key, folder_id: folderId, onlyIfActive } = action.payload
      if (!folderId) return
      if (onlyIfActive && state.activeSlot !== key) return
      state.revealNonce += 1
      state.revealRequest = { kind: 'session', target: key, nonce: state.revealNonce, openFoldersOnly: true, folderId }
    },
    clearSlotReveal(state) { state.revealRequest = null },
    /** Ask the sidebar to reveal a FOLDER row: make it visible, expand it and every
     *  collapsed ancestor, scroll it into view, flash it. Set by the command
     *  palette's Folders provider and the launcher's Folders group ("search a
     *  folder, land on it").
     *
     *  Writes the SAME field as `requestSlotReveal`, tagged `folder`, so the newer
     *  request replaces the older one instead of sitting beside it. Cleared by
     *  `clearSlotReveal`, which is the one consume path for both kinds. */
    requestFolderReveal(state, action: PayloadAction<string>) { state.revealNonce += 1; state.revealRequest = { kind: 'folder', target: action.payload, nonce: state.revealNonce } },
    /** Handle chat messages pushed via global SSE/WS (works after refresh). */
    sseChatMessage(state, action: PayloadAction<ChatFrame>) {
      if (action.payload.slot !== state.activeSlot) { applyNonActiveFrame(state, action.payload); return }
      applyActiveFrame(state, action.payload)
    },
  },
  extraReducers: (builder) => {
    addSlotListCases(builder)
    addSlotSwitchCases(builder)
    addSlotRefreshCases(builder)
    addLifecycleCases(builder)
    builder
      .addCase(streamFlush, (state, action) => { applyStreamFlush(state, action.payload) })
      .addCase(deleteSlot.fulfilled, (state, action) => {
        // A 404 close closed nothing: the close that did pop the key can still
        // fail and restore the slot, so its caches stay until an authoritative
        // slot list (`reconcileSlotResidue`) or a `removed` frame evicts them.
        if (action.meta?.alreadyGone) return
        evictSlotState(state, action.payload)
        if (state.activeSlot === action.payload) {
          state.activeSlot = null
          state.messages = []
          state.toolLog = []
          state.subagents = {}
        }
      })
      .addCase(loadOlderMessages.pending, (state) => {
        state.loadingOlder = true
        // A retry clears the red state without re-basing the cursor, so the helper cannot.
        state.slotOlderError = false
      })
      .addCase(loadOlderMessages.fulfilled, (state, action) => {
        state.loadingOlder = false
        if (action.payload && action.payload.slot === state.activeSlot) {
          // Merge paste state into the older messages first, then prepend so
          // historical pastes re-tokenize from localStorage instead of showing
          // as fully-expanded text.
          // The loaded view as plain store rows. Read through the Immer draft,
          // each row would become a draft of its own, and the duplicate check
          // below scanned the whole view once per page row, so every press
          // cost more than the last as history piled up.
          const view = isDraft(state.messages) ? original(state.messages) ?? [] : state.messages
          const merged = mergePreservedPastes(view, action.payload.messages)
          // Invariant, not the fix: virtualKeyFor derives a row key from the
          // message ts, so an overlapping page would reach React as a duplicate
          // key. Identity is meta.mid only -- see isRedeliveredMessage on why a
          // ts tuple cannot express this without dropping legitimate rows.
          const loadedMids = new Set<unknown>()
          for (const m of view) {
            const mid = m.meta?.mid
            if (typeof mid === 'string' && mid) loadedMids.add(mid)
          }
          const fresh = merged.filter(m => !loadedMids.has(m.meta?.mid))
          // An unconfirmed send's client-only rows give way to the saved copy this page brings in.
          state.messages = [...fresh, ...liftUnconfirmed(view, action.payload.messages, undefined, () => false).rows]
          // Paging older is exactly when a parked block's anchor becomes loaded.
          const parked = (state.thinkingOrphans ??= {})
          const key = safeKey(action.payload.slot)
          // The payload, not state: setPagingCursor runs below, so state still holds
          // the previous page's value -- true on any page-back.
          const seated = reinsertThinkingOrphans(state.messages, parked[key] ?? [], !action.payload.hasMore)
          state.messages = seated.list
          parked[key] = seated.remaining
          setPagingCursor(state, action.payload.hasMore, action.payload.nextBefore)
        }
      })
      .addCase(loadOlderMessages.rejected, (state, action) => {
        state.loadingOlder = false
        const failed = action.payload as { slot?: string } | undefined
        if (failed?.slot === state.activeSlot) state.slotOlderError = true
      })
      .addCase(loadOlderSlotMessages.pending, (state, action) => {
        const k = safeKey(action.meta.arg)
        ;(state.slotPaneLoadingOlder ??= {})[k] = true
        delete state.slotPaneOlderError?.[k]
      })
      .addCase(loadOlderSlotMessages.fulfilled, (state, action) => {
        const { slot, before, nextBefore, messages, hasMore } = action.payload
        const k = safeKey(slot)
        delete state.slotPaneLoadingOlder?.[k]
        // Became active mid-fetch: the switch owns the transcript and its cursor.
        if (slot === state.activeSlot) return
        if ((state.slotPaneNextBefore?.[k] ?? 0) !== before) return
        // The pane's rows as plain store rows, as the active walk reads them:
        // through the Immer draft each row becomes a draft of its own, and the
        // duplicate check below scanned the whole pane once per page row, so
        // every press cost more than the last as the pane's history piled up.
        const cur = plainRows(state.slotMessages[k] ?? [])
        // The backend never stores `meta.pastes`, so re-collapse this page's sent pastes first.
        const restored = mergePreservedPastes(cur, messages)
        // Identity is meta.mid only, as for the active walk: an overlapping
        // page must not reach the list as a duplicate row key.
        const loadedMids = new Set<unknown>()
        for (const m of cur) {
          const mid = m.meta?.mid
          if (typeof mid === 'string' && mid) loadedMids.add(mid)
        }
        const fresh = restored.filter(m => !loadedMids.has(m.meta?.mid))
        // An unconfirmed send's client-only rows give way to the saved copy this page brings in.
        const { rows: kept, held } = liftUnconfirmed(cur, messages, undefined, () => false)
        const merged = [...fresh, ...kept]
        // Paging older is exactly when a parked block's anchor becomes loaded,
        // as on the active walk; without this a split pane showed the restored
        // answer bare until the slot was made active.
        const parked = (state.thinkingOrphans ??= {})
        const seated = reinsertThinkingOrphans(merged, parked[k] ?? [], !hasMore)
        parked[k] = seated.remaining
        // The bounded length counts leading rows of `cur`, so it shifts with
        // the prepend, with each `held` row it counted, AND with every block
        // seated inside that region. Seating only inserts, keeping every row
        // of `merged` in order, so the region ends right after its last
        // original row.
        const boundedLen = state.slotPaneBounded?.[k]
        let seatedBoundedLen: number | undefined
        if (boundedLen !== undefined) {
          const regionEnd = boundedLen - held.filter(m => cur.indexOf(m) < boundedLen).length + fresh.length
          const original = new Set(merged)
          let seen = 0
          seatedBoundedLen = 0
          for (let i = 0; i < seated.list.length && seen < regionEnd; i++) {
            if (original.has(seated.list[i])) { seen++; seatedBoundedLen = i + 1 }
          }
        }
        writeSlotPage(state, slot, seated.list, hasMore, seatedBoundedLen, nextBefore)
      })
      .addCase(loadOlderSlotMessages.rejected, (state, action) => {
        // A refused dispatch never set the flag, and must not clear one a
        // fetch already in flight owns.
        if (action.meta.condition) return
        const k = safeKey(action.meta.arg)
        delete state.slotPaneLoadingOlder?.[k]
        if (action.payload) (state.slotPaneOlderError ??= {})[k] = true
      })
      // Only a close that worked emits `removed`; a coded refusal never does.
      .addMatcher(sseSlotPatch.match, (state, action) => {
        if (state.closeRefused && action.payload.removed?.includes(state.closeRefused.key)) state.closeRefused = null
      })
  },
})

export const {
  setCloseRefused, clearCrewItemsOverlay,
  setActiveSlot, dropActiveSlot, forkOpenStarted, forkOpenSettled, forkSourceStarted, forkSourceSettled, clearSlotState, setPendingInput, stagePendingSend, stageToMainComposer, setAgentSwitchNotice, clearUnresumableResume, clearUndeletableHistory, setQuestionCard, noteDisplacedQuestion, clearQuestionCard, setQuestionDraft, setQuestionNotice, setQuestionRequestInFlight, markQuestionSettled, resolveQuestionCard, setFollowupCard, clearFollowupCard, dismissFollowupItem, setFolderSuggestion, clearFolderSuggestion, ageFolderSuggestion, appendMessage, appendSlotMessage, updateStreamingMessage, finalizeAssistant,
  removeThinking, confirmOptimisticSend, markSendUnconfirmed, dropUnconfirmedRow, retireRecoveredNotice, recordSendAttempt, resolveOptimisticSteer, removeByApprovalId, retireSwappedRows, resolveApprovalRow, resolveShownApprovalRow, resolveNativeApprovalRows, resolveElicitationRow, clearSlotHydrated, holdHydratedSlotPane, clearPendingPermissions, setSlotRunning, setSlotStopping, settleStopNotRunning, startLocalTurn, startServerTurn, endLocalTurn, syncSlotRunningFromServer, setSlotState, setSlotStatusDetail, setStopPressedAt, clearMessages, clearSlotCache, truncateAfterIndex, replaceMessages, hydrateSlotMessages, sseChatMessage, sseChatMessageUpdate, sseChatMessagePatchByTs, sseThinkingChunk, removeQueuedMessage, appendQueuedMessage, cancelQueuedMessage, editQueuedMessage, reorderQueuedMessages,
  sseContextUsage, setVoicePlaying, setVoicePreparing, setVoicePaused, setVoiceAudio,
  toggleActivity, openActivityToTab, openActivityPanel, closeActivityPanel, setSidePanelAlwaysOpen, openActivityToTool, clearFocusToolCallId, requestSlotReveal, requestSlotFolderOpen, clearSlotReveal, requestFolderReveal, clearSubagentsForSnapshot, subagentReplayDone, subagentReplayTruncated, sseSubagentPending, setSubagentApprovalTarget, markSubagentApproving, markSubagentApprovalGone, reconcileSubagentApprovalGone, sseSubagentSpawn, sseSubagentTool, sseSubagentComputerUse, forgetDrivenRuns, sseSubagentToolResult, fillSubagentToolCalls, sseSubagentStalled, sseSubagentRetrying, sseSubagentDone, sseSubagentQueued, reconcileSubagentQueuedFromSlots,
  sseSubagentBatchUpdate, sseSubagentBatchChunks, selectSubagent, clearTerminalSubagents,
  setAutomations, sseAutomation, removeAutomation,
  sseSubagentSnapshot, sseToolActivity, sseToolResult, markToolReturned, sseActivityEvent,
  sseMcpAppRender,
  sseWorkflowEvent, clearWorkflowRun, reconcileWorkflowRuns,
  sseSideResult, sseSideQueue, sideSendStatus, sideReleaseConsumed, sideClose, sideClosedElsewhere, sideRestore, sideRestoreReading, sideResync, sideOptimisticAccepted, sideOptimisticAppend, sideOptimisticRollback,
} = chatSlice.actions

/** The `GET /api/spawn` read in flight, shared by every gone card that asks
 *  while it is pending: a batch refusal, a reconnect and a tab opening on N
 *  gone cards all dispatch together, and one inventory answers them all. */
let spawnInventoryRead: ReturnType<typeof api.spawnList> | null = null
const readSpawnInventory = () => (spawnInventoryRead ??= api.spawnList().finally(() => { spawnInventoryRead = null }))

/**
 * Reconcile a gone approval immediately against the backend's authoritative
 * process inventory. A failed read deliberately leaves the card unresolved and
 * active; SubagentProgressBar's existing reconciliation loop retries later.
 */
export const reconcileGoneSubagent = createAsyncThunk<void, { slot: string; id: string; approval_id: string }>(
  'chat/reconcileGoneSubagent',
  async ({ slot, id, approval_id }, { dispatch }) => {
    const response = await readSpawnInventory()
    const agent = (response.agents ?? []).find(a => a.id === id) ?? null
    dispatch(reconcileSubagentApprovalGone({ slot, id, approval_id, agent }))
  },
)

/** The `GET .../side` read in flight per slot, shared by the panel and the
 *  `/side` command so one reload costs one read. */
const sideRestoreReads = new Map<string, Promise<SideSnapshot>>()

/** Reads a question stopped waiting on at its deadline, per slot, until each
 *  lands. A later question waits on them as well as on its own read. */
const retiredSideRestoreReads = new Map<string, Set<Promise<SideSnapshot>>>()

function retireSideRead(slot: string, read: Promise<SideSnapshot>): void {
  const retired = retiredSideRestoreReads.get(slot) ?? new Set<Promise<SideSnapshot>>()
  retiredSideRestoreReads.set(slot, retired)
  retired.add(read)
  const forget = () => {
    retired.delete(read)
    if (!retired.size && retiredSideRestoreReads.get(slot) === retired) retiredSideRestoreReads.delete(slot)
  }
  read.then(forget, forget)
}

/** The slot's side read in flight, started when there is none. A 404 is nothing
 *  to restore: the slot is gone, or the gateway predates the read. A read leaves
 *  the map when it settles, unless a newer read has taken its place. */
function sharedSideRead(slot: string): Promise<SideSnapshot> {
  const inFlight = sideRestoreReads.get(slot)
  if (inFlight) return inFlight
  const read: Promise<SideSnapshot> = api.sideState(slot)
    .catch((e: unknown): SideSnapshot => {
      if (isNotFoundError(e)) return { open: false }
      throw e
    })
    .finally(() => { if (sideRestoreReads.get(slot) === read) sideRestoreReads.delete(slot) })
  sideRestoreReads.set(slot, read)
  return read
}

/**
 * Settle a slot's Side Chat against the gateway's copy of its side conversation,
 * once per page (`sideRestore`). Any failure other than a 404 rejects and settles
 * nothing, so the caller can hold a question back instead of sending it into a
 * conversation the panel cannot show.
 */
export const restoreSideConversation = createAsyncThunk<void, string, { state: RootState }>(
  'chat/restoreSideConversation',
  async (slot, { dispatch, getState }) => {
    if (getState().chat.slotSideRestored?.[slot]) return
    const read = sharedSideRead(slot)
    // From here an edit to a queued question this tab has no card for is kept,
    // because the read may be answered before it.
    dispatch(sideRestoreReading({ slot, reading: true }))
    let snapshot: SideSnapshot
    try {
      snapshot = await read
    } catch (e: unknown) {
      // Another read can still answer for this slot: a newer one after this read was
      // retired at a question's deadline, or a retired one when this is the newer.
      // The window stays open for it.
      const stillAnswering = [sideRestoreReads.get(slot), ...(retiredSideRestoreReads.get(slot) ?? [])]
        .some(other => other !== undefined && other !== read)
      if (!stillAnswering) dispatch(sideRestoreReading({ slot, reading: false }))
      throw e
    }
    dispatch(sideRestore({ slot, snapshot }))
  },
)

/**
 * `restoreSideConversation` for a question about to be sent, which waits at most
 * `ms`: 'restored' once the conversation is settled, 'failed' when the read fails,
 * 'timeout' when it is still outstanding then. That read then stops being shared,
 * so the next question asks the gateway again instead of waiting on the same
 * request. It still lands, and the once-per-page `sideRestore` takes whichever
 * read lands first, so the next question waits on it too: whichever lands first
 * settles that question as well.
 */
export const awaitSideRestore = createAsyncThunk<'restored' | 'failed' | 'timeout', { slot: string; ms: number }, { state: RootState }>(
  'chat/awaitSideRestore',
  async ({ slot, ms }, { dispatch, getState }) => {
    if (getState().chat.slotSideRestored?.[slot]) return 'restored'
    const read = sharedSideRead(slot)
    const landedEarlier = [...(retiredSideRestoreReads.get(slot) ?? [])].map(retired => retired.then(
      snapshot => {
        dispatch(sideRestore({ slot, snapshot }))
        return 'restored' as const
      },
      // Only this question's own read can fail it.
      () => new Promise<never>(() => {}),
    ))
    let timer: ReturnType<typeof setTimeout> | undefined
    const outcome = await Promise.race([
      dispatch(restoreSideConversation(slot)).unwrap().then(() => 'restored' as const, () => 'failed' as const),
      ...landedEarlier,
      new Promise<'timeout'>(resolve => { timer = setTimeout(() => resolve('timeout'), ms) }),
    ])
    clearTimeout(timer)
    if (outcome === 'timeout' && sideRestoreReads.get(slot) === read) {
      sideRestoreReads.delete(slot)
      retireSideRead(slot, read)
    }
    return outcome
  },
)

/** The newest socket-open re-read sent per slot. */
const latestSideResyncRead = new Map<string, object>()
/** Test seam: no spawn inventory or Side Chat read in flight, as at load. */
function __resetChatReadsForTests(): void {
  spawnInventoryRead = null
  sideRestoreReads.clear()
  retiredSideRestoreReads.clear()
  latestSideResyncRead.clear()
}
registerModuleStateReset(__resetChatReadsForTests)

/**
 * Side Chat frames reach only the sockets connected when they are sent. While
 * this tab cannot hear them -- before its socket first connects, when the
 * restore read was answered first, or while the socket is down -- a side turn
 * can end, another tab can ask and be answered, and queued questions can be
 * added, run or cancelled. A panel waiting on a turn would wait until the next
 * reload, and an idle one would show a conversation and a queue the gateway no
 * longer holds. So each time the socket opens, every restored panel reads the
 * gateway's copy again (`sideResync`), whether or not it waits on a turn, once
 * any restore read still in flight has landed. A 404 means
 * the slot is gone, so nothing of it still runs. A conversation closed and
 * replaced while the read was out keeps to its own frames. Only the newest read
 * sent for a slot is applied: an older one can answer after it, and would undo
 * what the newer one learned. Given a slot, only that slot's panel reads again
 * (a Blocked link card's Allow or Undo there changed how its answers are served).
 */
export const resyncWaitingSideConversations = createAsyncThunk<void, string | undefined, { state: RootState }>(
  'chat/resyncWaitingSideConversations',
  async (only, { dispatch, getState }) => {
    const slots = only !== undefined ? [only] : new Set([...Object.keys(getState().chat.slotSide), ...sideRestoreReads.keys()])
    await Promise.all([...slots].map(async slot => {
      await sideRestoreReads.get(slot)?.catch(() => undefined)
      const { slotSide, slotSideRestored } = getState().chat
      const side = slotSide[slot]
      if (!slotSideRestored?.[slot] || !side) return
      const thisRead = {}
      latestSideResyncRead.set(slot, thisRead)
      let snapshot: SideSnapshot | undefined
      try {
        snapshot = await api.sideState(slot)
      } catch (e: unknown) {
        if (isNotFoundError(e)) snapshot = { open: false }
      }
      const newest = latestSideResyncRead.get(slot) === thisRead
      if (newest) latestSideResyncRead.delete(slot)
      if (!newest || !snapshot) return
      dispatch(sideResync({ slot, snapshot, readFor: side }))
    }))
  },
)

export { clampToolOutput, TOOL_OUTPUT_MAX_CHARS, fetchSlotDetail, normalizeQueueEntries, normalizeSlotDetail, queueEntryAttachments, queueEntryBanner, queueEntryDecisionCard, queueEntryKnowledgeEnvelope, queueEntryPastes, queueEntryQuote, type QueueEntryAttachments } from './chat/wire'
export { CREW_ITEMS_GRACE_MS, crewItemsRows, drawFromItems, getCrewItemsPreviewGeneration } from './chat/crewApiItems'
export { hydrateQueuedBubbles } from './chat/queue'
export { deduplicateByMid, endsTrailingToolRun, floorForGen, hasUnidentifiedDurableRow, isDurableRow, raiseChunkSeq, snapshotChunkGen, snapshotChunkSeq, transcriptTsMs } from './chat/transcript'
export {
  OLDER_PAGE_DEADLINE_MS, OLDER_PAGE_LIMIT, OLDER_WALK_PAGE_LIMIT, SLOT_DETAIL_MAX_LIMIT, PANE_HYDRATE_LIMIT, REFRESH_LIMIT_CEILING,
  slotSwitchFetchLimit, slotCoverageShortfall, countMatchedFetchLimit, isSupersededPagingRejection,
  abortActiveOlderFetch, type CoverageRow,
} from './chat/paging'
export type { ChatState, FollowupItem, SideMessage, SideQueueEntry, SideSendStatus, SideStandingNotice, SideState, SlotState, SlotStatusDetail, WorkflowRunProgress } from './chat/state'
export { hasSavedActivityOpen } from './chat/state'
export { FOLDER_SUGGESTION_MAX_TURNS, capturePendingAskId, isAnsweredQuestionEnding, pendingQuestionFor, shouldResolveAskOnSend } from './chat/composerCards'
export { mcpAppKey } from './chat/mcpApps'
export {
  isActiveSubagent, isChipSubagent, isAwaitingSpawnApproval, isSpawnApprovalGone, isSpawnApprovalRetired, selectSidebarApprovalCounts, selectSidebarStartedSubagentCounts, selectSidebarSubagentCounts, selectSlotPendingSpawnApprovals,
  selectSlotSubagents, selectSlotSubagentsActive, selectSubagentActivityCount, selectSubagentsBySlot, SUBAGENT_THINKING_CAP, SUBAGENT_THINKING_KEEP,
} from './chat/subagents'
export { WORKFLOW_TERMINAL_STATUSES, isTerminalWorkflowStatus, selectSidebarWorkflowActive, selectSidebarWorkflowActiveKeys } from './chat/workflows'
export { selectAutomationForSlot, selectSidebarAutomationRunningKeys } from './chat/automations'
export { beginSideQueueEdit, finishSideQueueEdit, forgetSideSteerSubmittedText, noteSideQueueCancelWaiting, noteSideQueueDroppedByClose, queueEditBroadcastAt, readSideSteerSubmittedText, recordSideSteerSubmittedText, setSideQueueEditDraft, takeSideQueueDroppedByClose, takeSideQueueDroppedByResyncThenClose, takeSideSteerDroppedByClose, takeSideQueueEditForClose } from './chat/side'
export {
  selectActiveSlotProject, selectComposerBusy, selectSlotTurnRunning, selectContinuable, selectProjectChipLocked, selectSendAccepted, selectSendAttempts, selectSendConfirmed, selectSlotMessages,
  selectPageLoaded, selectPendingTurn, selectSlotOpenApprovalCount, selectSlotPendingApproval, selectSlotRunEpoch, selectSlotStreamState, selectSlotToolLog, selectTrailingSendUnconfirmed,
  selectResumeInterrupted, selectSlotTurnFromWake, selectTurnInterrupted,
  QUIET_END_SERVER, QUIET_END_TOOL, isRefusedQuietEnd,
} from './chat/selectors'
export { clearSwitchSlotGone, setSwitchSlotGone, switchSlot, switchSlotNoticeCopy, type SwitchSlotArg } from './chat/slotSwitch'
export { refreshSlot, warmSlotCache } from './chat/slotRefresh'
export { wireTurnIdentity } from './chat/runState'
export { WINDOW_WALK_MAX_PAGES } from './chat/windowWalk'
export { PENDING_OPEN_LEASE_MS, captureForkOrigin, clearHistorySessions, createSlot, deleteHistorySession, fetchHistory, forkMayOpen, forkSlot, listForkedSlot, promoteSlot, resumeFromHistory, resumeStillOpening, selectNewChatOpening, selectOpeningSession, type ForkOrigin } from './chat/lifecycle'
export { openCreatedSlot } from './chat/openCreatedSlot'
export { isBootChat, primeBootChat } from './chat/bootChat'

export default withRefreshRevision(chatSlice.reducer)
