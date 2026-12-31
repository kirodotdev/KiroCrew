/** The active-slot handover and the run state both halves of a slot carry:
 *  the active mirror (`slotRunning` / `slotState` / `slotStopping`), the keyed
 *  `slotRun` entry with its receipt tick, the turn-start epoch, the failed-
 *  switch origin snapshot, and the navigation MRU. */
import type { PayloadAction } from '@reduxjs/toolkit'
import type { ToolActivity, TurnIdentityFields } from '../../types'
import type { ChatState, EndedTurn, SlotState, SlotStatusDetail } from './state'
import { settleUnreturnedToolCalls } from './activity'
import { isUnsafeKey, safeKey } from './wire'
import { jsonEqual } from '../../utils/structuralEqual'
import { boundSlotWindow, parkActiveTranscript, setPagingCursor } from './slotCache'

/** A new parent turn on *slot* adopts its still-running subagents again, so the
 *  "parent stopped" mark a Stop left on them is lifted. Both maps, as
 *  `sseParentStopped` marks both. */
function clearParentStopped(state: ChatState, slot: string) {
  if (isUnsafeKey(slot)) return
  const key = safeKey(slot)
  const maps = [state.slotActivity[key]?.subagents, key === state.activeSlot ? state.subagents : undefined]
  for (const subs of maps) {
    for (const a of Object.values(subs ?? {})) if (a.parentStopped) delete a.parentStopped
  }
}

/** *list* without *key*, or *list* itself when it does not hold *key*.
 *
 *  Components select these lists by reference, so a filter that removes
 *  nothing must not hand them a new array: a slot closing elsewhere would then
 *  re-render every reader of the navigation MRU for no change. */
export function withoutKey<T extends string>(list: T[], key: string): T[] {
  return list.includes(key as T) ? list.filter(k => k !== key) : list
}

export function pushHistory(history: string[], key: string): string[] {
  // Already the newest entry and listed once: the MRU is unchanged.
  if (history[history.length - 1] === key && history.indexOf(key) === history.length - 1) return history
  const deduped = history.filter(k => k !== key)
  deduped.push(key)
  return deduped.length > 50 ? deduped.slice(-50) : deduped
}

/** Mirror a NON-ACTIVE slot's run transition into the failed-switch origin
 *  snapshot, when that slot is the origin. The snapshot is captured by
 *  `switchSlot.pending` and applied verbatim by `rejected`'s restore; without
 *  this event-time write, a turn that settles mid-switch through a SAME-VALUE
 *  round trip (idle -> [runs and completes] -> idle for a queued turn) is
 *  indistinguishable from "never moved" after the fact, and the restore would
 *  resurrect the stale busy state (#6364 review). Every `slotRun` state
 *  writer for non-active slots routes through here, so the snapshot ages the
 *  same way the per-slot entry does. */
export function syncOriginRun(state: ChatState, slot: string, runState: SlotState): void {
  const o = state.slotSwitchOrigin
  if (!o || safeKey(o.key) !== safeKey(slot)) return
  o.run = { state: runState, running: runState !== 'idle', stopping: runState === 'stopping' }
}

/** Count one turn START for `slot` (see `ChatState.runEpoch`). Every detected
 *  turn start comes through here (a local send, an inject frame, a cron or
 *  Slack turn seen by the slots sync), so it also lifts the "parent stopped"
 *  mark: the new parent turn owns the slot's subagents again. */
export function bumpRunEpoch(state: ChatState, slot: string | null): void {
  if (!slot || isUnsafeKey(slot)) return
  if (!state.runEpoch) state.runEpoch = {}
  const k = safeKey(slot)
  state.runEpoch[k] = (state.runEpoch[k] ?? 0) + 1
  clearParentStopped(state, slot)
}

/** The ONE writer of an OBSERVED `slotRun` state transition (see the field's
 *  doc on `ChatState.slotRun`): the write and its receipt-tick bump are a
 *  single operation, so the "every observed writer bumps" invariant is
 *  structural rather than a convention each new writer has to remember -- a
 *  writer that assigned `state` directly would be invisible to
 *  `warmSlotCache.fulfilled`. A same-value write (idle over idle) bumps too:
 *  that is exactly the transition a snapshot cannot see on its own. Callers:
 *  the live frame writers, the two background settlements, and the active
 *  mirror's hand-back. A warm's own write goes through `applyWarmRunState`. */
export function setRunState(run: { state: SlotState; tick?: number }, next: SlotState): void {
  run.state = next
  run.tick = (run.tick ?? 0) + 1
}

/** A warm's run-state write: records the verdict and the warm's own order
 *  (`runWarmSeq`) WITHOUT consuming the receipt tick. The tick orders a
 *  snapshot against observed transitions; a snapshot is not one, and two
 *  warms for one slot resolve in any order -- the older one landing first
 *  must not make the newer one read as stale (that ordering is `runWarmSeq`'s,
 *  checked by the caller). Also used to record a verdict that changed nothing
 *  (a running snapshot over a busier entry), so an older warm cannot land
 *  after it and overwrite. */
export function applyWarmRunState(run: { state: SlotState; runWarmSeq?: number }, next: SlotState | null, warmSeq: number | undefined): void {
  if (next !== null) run.state = next
  if (typeof warmSeq === 'number') run.runWarmSeq = Math.max(run.runWarmSeq ?? 0, warmSeq)
}

/** Parse the two-field wire identity. Both fields are required: the counter
 *  restarts with the gateway, so either field alone is ambiguous. */
export const wireTurnIdentity = (payload: TurnIdentityFields): EndedTurn | null => {
  const { turn, turn_gen: gen } = payload
  return Number.isSafeInteger(turn) && (turn as number) >= 0 && typeof gen === 'string' && !!gen
    ? { gen, turn: turn as number }
    : null
}

/** Whether this tab already knows this turn (or a later turn in the same
 *  gateway generation) ended. */
export const turnAlreadyEnded = (
  state: ChatState,
  slot: string,
  identity: EndedTurn,
): boolean => {
  const known = state.endedTurn?.[safeKey(slot)]
  return known?.gen === identity.gen && known.turn >= identity.turn
}

/** Remember the newest ended turn for a slot. A different gateway generation
 *  replaces the old counter because counters are comparable only within gen. */
export const recordEndedTurn = (
  state: ChatState,
  slot: string,
  payload: TurnIdentityFields,
): void => {
  if (isUnsafeKey(slot)) return
  const identity = wireTurnIdentity(payload)
  if (!identity) return
  const turns = (state.endedTurn ??= {})
  const key = safeKey(slot)
  const known = turns[key]
  if (!known || known.gen !== identity.gen || identity.turn > known.turn) turns[key] = identity
}

/** A history reply cannot restore busy for a turn a live idle row or `_done`
 *  already ended. Identity-less replies retain the older-gateway behavior. */
export const historyReportsRunning = (
  state: ChatState,
  slot: string,
  running: boolean,
  payload: TurnIdentityFields,
): boolean => {
  const identity = wireTurnIdentity(payload)
  return running && !(identity && turnAlreadyEnded(state, slot, identity))
}

/** Finalize the last streaming row with turn-end semantics, and settle the
 *  turn's calls that never returned (`settleUnreturnedToolCalls`) in the
 *  slot's tool log `log`.
 *
 *  Deliberately not `finalizeTrailingStreaming`: that segment-boundary helper
 *  drops placeholder rows such as "…" and "---", while `_done` preserves them.
 *  Live-slot settlement must leave the same transcript as `_done` alone. */
const finalizeEndedTurn = (messages: ChatState['messages'], log: ToolActivity[] | undefined): void => {
  settleUnreturnedToolCalls(log)
  for (let i = messages.length - 1; i >= 0; i--) {
    if (messages[i].role === 'streaming') {
      const msg = messages[i]
      msg.role = 'assistant'
      msg.rawText = msg.content
      break
    }
  }
}

/** Finalize the active slot exactly as `_done` does. The chunk replay floor
 *  deliberately survives; the at-least-once delivery contract keeps it until
 *  the next turn starts. */
export const finalizeActiveTurn = (state: ChatState): void => {
  state.slotState = 'idle'
  finalizeEndedTurn(state.messages, state.toolLog)
  state.slotRunning = false
  state.slotStopping = false
}

/** Apply `_done`-equivalent finalization to an idle row for a background slot.
 *  The ordered row is a terminal signal just like the active-slot row, so its
 *  cached run and transcript must settle before its identity is recorded. */
export const settleEndedBackgroundTurn = (state: ChatState, slot: string): void => {
  if (slot === state.activeSlot || isUnsafeKey(slot)) return
  const key = safeKey(slot)
  const messages = state.slotMessages?.[key] ?? []
  const settled = ((state.slotRun ??= {})[key] ??= { state: 'idle' })
  setRunState(settled, 'idle')
  // The turn a parked send was waiting on has ended, as `_done` clears the
  // active slot's mark; the other background idle writers drop it too.
  delete settled.pendingTurn
  syncOriginRun(state, slot, 'idle')
  finalizeEndedTurn(messages, state.slotActivity?.[key]?.toolLog)
  // A completed background turn is where this slot's array grows one assistant
  // row at a time -- a monitor loop in a background pane does it forever -- so
  // trim it to the retention window here (#11139). `boundSlotWindow` leaves a
  // hydrated pane whole and no-ops while within the bound.
  boundSlotWindow(state, slot)
}

/** Whether an idle row ends the turn `slot`'s pending local send waits on:
 *  it is newer than the last turn this tab knows ended in the row's gateway
 *  generation. With none known (a new chat, or a restarted gateway whose
 *  counters begin again) the baseline is turn 0: the counter advances when a
 *  turn task is assigned, so no turn carries 0. */
export const rowEndsPendingTurn = (state: ChatState, slot: string, identity: EndedTurn | null): boolean => {
  const known = state.endedTurn?.[safeKey(slot)]
  const baseline = identity && known?.gen === identity.gen ? known.turn : 0
  return !!identity && identity.turn > baseline
}

/** Idle the active slot when a live `slots` frame reports its turn ended.
 *
 * The server emits the idle row before `chat_done` on the ordinary path, and
 * both carry the same `{turn, turn_gen}`. The row therefore records the ended
 * turn and the later `_done` is a duplicate, even if a successor has already
 * started or the slot moved into the background. The socket hook flushes this
 * slot's buffered chunks before dispatching the row, so finalization cannot
 * strand a text tail below the finished reply.
 *
 * A local send awaiting confirmation is released only by a row
 * `rowEndsPendingTurn` accepts. HTTP slot-list replies never call this helper
 * because they have no ordering against live frames. */
export const settleEndedActiveTurn = (
  state: ChatState,
  payload: readonly (TurnIdentityFields & { key: string; running?: boolean })[],
): void => {
  const slot = state.activeSlot
  if (!slot || isUnsafeKey(slot)) return
  const row = payload.find(s => s.key === slot)
  if (!row || row.running !== false) return
  if (state.slotState === 'idle' && !state.slotRunning) return
  // The `sseSlots` reducer records the row after this, so refusing a row that
  // ends the pending turn would fence that turn's own `_done`.
  if (state.pendingTurnSlot === slot && !rowEndsPendingTurn(state, slot, wireTurnIdentity(row))) return
  finalizeActiveTurn(state)
  if (state.pendingTurnSlot === slot) state.pendingTurnSlot = null
}

/** THE way `activeSlot` moves to `target`: hands the outgoing slot's run
 *  mirror back to its keyed entry, assigns, and records the entry epoch. A
 *  change of chat also sets the chat a held-off side panel reopens.
 *  Fused into one setter so a future `activeSlot` writer cannot skip the
 *  hand-back -- the same structural shape `setRunState` gives the tick bump.
 *
 *  Why the hand-back exists: while a slot is active every frame writes the
 *  mirror (`slotRunning` / `slotState`) and not its `slotRun` entry, so
 *  without it the entry keeps whatever its last BACKGROUND frame wrote: a
 *  turn that ended on screen leaves the entry busy, and a warm dispatched for
 *  the slot BEFORE it became active cannot see that its run state moved --
 *  the active writers never touched the entry's tick -- so a stale
 *  `running: true` fulfillment would relock the finished pane. The hand-back
 *  is therefore an OBSERVED write of the entry (`setRunState`, tick bumped)
 *  -- but only when the mirror observed something: a mirror whose state
 *  equals the entry's and whose `runEpoch` is unchanged since entry (a
 *  provisional switch in and straight out) is not an observation, and
 *  consuming the tick for it would discard a pending warm that is still the
 *  newest view. A same-value round trip always counts a turn start, so the
 *  epoch check tells it apart from "never moved".
 *
 *  A running mirror that has not streamed yet hands over 'streaming', the
 *  reading the tick-ordered warm gives a turn with no frame -- EXCEPT while
 *  that turn is still an unconfirmed local send (`pendingTurnSlot`): the POST
 *  may yet come back refused, and the `endLocalTurn` that follows clears only
 *  the mirror, so a busy entry parked here would keep the background pane's
 *  indicator on and its composer locked for a turn that never started. Such a
 *  send parks idle; its first frame (or a warm that finds it running)
 *  promotes the entry through the ordered writers. Its mark parks with it
 *  (`pendingTurn`) and comes back into `pendingTurnSlot` when the slot is
 *  entered again, so the send stays guarded until the server confirms it.
 *
 *  Two `activeSlot` writers are deliberately NOT routed here, and leave no
 *  slot worth handing back to: `deleteSlot.fulfilled` (the outgoing slot was
 *  just evicted; a hand-back would recreate its entry) and the
 *  `switchSlot.rejected` origin restore (the slot being left is the 404'd
 *  target, which has no entry and never will). Neither sets the side panel's
 *  reopen the way a chat change here does. The restore puts back the value
 *  `switchSlot.pending` saved in `slotSwitchOrigin`. A delete can leave the
 *  evicted chat's key, which matches nothing while `activeSlot` is null, and
 *  the next entry here replaces it. */
export function enterActiveSlot(state: ChatState, target: string | null, automatic: boolean | 'request' = false): void {
  const outgoing = state.activeSlot
  if (outgoing !== null && outgoing !== target && !isUnsafeKey(outgoing)) {
    const runs = (state.slotRun ??= {})
    const entryState = runs[safeKey(outgoing)]?.state ?? 'idle'
    const unconfirmedSend = state.pendingTurnSlot === outgoing && state.slotState === 'idle'
    const mirrorState: SlotState = state.slotRunning && !unconfirmedSend ? (state.slotState === 'idle' ? 'streaming' : state.slotState) : 'idle'
    const observed = mirrorState !== entryState
      || (state.runEpoch?.[safeKey(outgoing)] ?? 0) !== (state.activeRunEpochAtEntry ?? 0)
    if (observed) setRunState(runs[safeKey(outgoing)] ??= { state: 'idle' }, mirrorState)
    if (unconfirmedSend) (runs[safeKey(outgoing)] ??= { state: 'idle' }).pendingTurn = true
  }
  if (outgoing !== target) {
    const incoming = target !== null && !isUnsafeKey(target) ? state.slotRun?.[safeKey(target)] : undefined
    state.pendingTurnSlot = incoming?.pendingTurn ? target : null
    if (incoming) delete incoming.pendingTurn
  }
  // `'request'`: a create, fork or resume opening its session as it answers.
  if (outgoing !== target && automatic === 'request') state.activeSlotRequestMoves = (state.activeSlotRequestMoves ?? 0) + 1
  else if (outgoing !== target && automatic) state.activeSlotAutoMoves = (state.activeSlotAutoMoves ?? 0) + 1
  else if (outgoing !== target) state.activeSlotMoves = (state.activeSlotMoves ?? 0) + 1
  // A chat entered while a phone or an embedded chat holds Keep side panel
  // open off opens its panel when the hold lifts, because without the hold it
  // would have entered open. Any other chat change leaves nothing to reopen
  // (see `sidePanelReopenSlot`).
  if (outgoing !== target) state.sidePanelReopenSlot = state.sidePanelAlwaysOpenSetting === true && !state.sidePanelAlwaysOpen ? target : null
  state.activeSlot = target
  state.activeRunEpochAtEntry = target !== null && !isUnsafeKey(target) ? (state.runEpoch?.[safeKey(target)] ?? 0) : 0
}

export const runStateReducers = {
  setActiveSlot(state: ChatState, action: PayloadAction<string | null>) {
    // New Chat clears the selection here before `createSlot` lands, so this is
    // the last point at which the chat being left can be cached.
    if (action.payload !== state.activeSlot) parkActiveTranscript(state)
    enterActiveSlot(state, action.payload); state.slotState = 'idle'
  },
  /** `setActiveSlot(null)` for the chat page itself, when its list no longer
   *  has the active chat (closed elsewhere, dropped by a frame, another mode).
   *  The user did not move, so it counts in `activeSlotAutoMoves`. */
  dropActiveSlot(state: ChatState) {
    if (state.activeSlot !== null) parkActiveTranscript(state)
    enterActiveSlot(state, null, true); state.slotState = 'idle'
  },
  /** A fork that may open its child started (`pendingForkOpens`). Every
   *  caller pairs it with exactly one `forkOpenSettled`, after its own
   *  switch to the child, so the count stays raised from the click until
   *  the child is active. */
  forkOpenStarted(state: ChatState) {
    state.pendingForkOpens = (state.pendingForkOpens ?? 0) + 1
    state.requestSeq = (state.requestSeq ?? 0) + 1
    state.requestBurst = (state.requestBurst ?? 0) + 1
  },
  forkOpenSettled(state: ChatState) { state.pendingForkOpens = Math.max(0, (state.pendingForkOpens ?? 0) - 1) },
  /** A Fork chat of this session was sent (`forkingSources`). */
  forkSourceStarted(state: ChatState, action: PayloadAction<string>) {
    const sources = state.forkingSources ?? []
    if (!sources.includes(action.payload)) state.forkingSources = [...sources, action.payload]
  },
  /** The Fork chat request of this session settled, whatever its outcome. */
  forkSourceSettled(state: ChatState, action: PayloadAction<string>) {
    state.forkingSources = (state.forkingSources ?? []).filter(k => k !== action.payload)
  },
  clearSlotState(state: ChatState) {
    state.messages = []; state.toolLog = []; state.subagents = {}; state.activityTab = 'changes'; state.slotRunning = false; state.slotStopping = false; state.slotState = 'idle'; setPagingCursor(state, false, 0); state.loadingOlder = false; state.lastChunkSeq = undefined; state.lastChunkGen = undefined; state._wsChunkedDuringFetch = false; if (state.activeSlot) delete state.slotStatusDetail[state.activeSlot]; state.voicePlaying = false; state.voiceAudio = null; if (state.activeSlot) { delete state.pendingQuestions?.[state.activeSlot]; delete state.displacedQuestions?.[state.activeSlot] }
    // Only the active slot's status line goes: another slot's line is set by
    // its `chat_phase` and `tool_status` frames, sent once per change, so
    // wiping it would leave that sidebar row blank until its next transition.
    // This clears only the active mirror, not the slot's cached identity. Keep
    // ended-turn identity so a late `_done` remains guarded while the slot is
    // live; `evictSlotState` removes it when the slot is gone.
    state.pendingTurnSlot = null
  },
  setSlotRunning(state: ChatState, action: PayloadAction<boolean>) {
    // Only an idle -> running flip is a new parent turn; a repeat `true` while a
    // Stop is still settling must not lift the parent-stopped mark.
    if (action.payload && !state.slotRunning && state.activeSlot) clearParentStopped(state, state.activeSlot)
    state.slotRunning = action.payload
    if (!action.payload) state.pendingTurnSlot = null
  },
  /** Optimistically start a turn for `slot` after a local send. Marks it
   *  pending so the slots-sync won't clobber running=true before the server
   *  catches up. Only the active slot drives the visible footer; a slot that
   *  is not on screen keeps its mark on its run entry. */
  startLocalTurn(state: ChatState, action: PayloadAction<string>) {
    const slot = action.payload
    bumpRunEpoch(state, slot)
    if (slot === state.activeSlot) {
      state.pendingTurnSlot = slot
      state.slotRunning = true
    } else if (!isUnsafeKey(slot)) {
      ((state.slotRun ??= {})[safeKey(slot)] ??= { state: 'idle' }).pendingTurn = true
    }
  },
  /** A turn the gateway started on `slot` at this tab's request, with no
   *  transcript row to announce it (Mate's first greeting). Until its first
   *  live frame the slot reads idle, so a send made meanwhile would mint an
   *  optimistic bubble the server then queues: the user's words drawn twice.
   *  `epoch` is the slot's turn count when the request was made; any frame
   *  since has already moved the run, so a stale answer changes nothing. */
  startServerTurn(state: ChatState, action: PayloadAction<{ slot: string; epoch: number }>) {
    const { slot, epoch } = action.payload
    if (isUnsafeKey(slot)) return
    if ((state.runEpoch?.[safeKey(slot)] ?? 0) !== epoch) return
    bumpRunEpoch(state, slot)
    if (slot === state.activeSlot) {
      state.pendingTurnSlot = slot
      state.slotRunning = true
      return
    }
    const run = (state.slotRun[safeKey(slot)] ??= { state: 'idle' })
    if (run.state !== 'idle') return
    setRunState(run, 'streaming')
    syncOriginRun(state, slot, 'streaming')
  },
  /** The inverse of `startLocalTurn` for a send that did NOT start a turn
   *  (refused, or never left). Slot-keyed like its counterpart: only the slot
   *  the send was for loses its pending mark, and only when that slot is the
   *  active one does the visible footer change -- a failure that lands after
   *  the user switched to a RUNNING session must not clear that session's
   *  running state (which `setSlotRunning(false)` would). */
  endLocalTurn(state: ChatState, action: PayloadAction<string>) {
    const slot = action.payload
    if (state.pendingTurnSlot === slot) state.pendingTurnSlot = null
    if (!isUnsafeKey(slot)) delete state.slotRun?.[safeKey(slot)]?.pendingTurn
    if (slot === state.activeSlot) state.slotRunning = false
  },
  /** Reconcile the active slot's running state from a WS slots broadcast.
   *  running=true is always trusted (also catches Slack/cron-initiated turns);
   *  running=false is ignored while a local turn is pending confirmation, since
   *  the snapshot may predate the send. Turn end is owned by _done/refreshSlot. */
  syncSlotRunningFromServer(state: ChatState, action: PayloadAction<TurnIdentityFields & { slot: string; running: boolean; stopping: boolean; epoch?: number }>) {
    const { slot, running, stopping, epoch } = action.payload
    if (slot !== state.activeSlot) {
      // A BACKGROUND slot (a member DM thread, a split pane) keeps its run
      // state in `slotRun`, written only by ordered live frames (chunk /
      // tool -> busy, _done -> idle). Nothing else ever idled it: a `_done`
      // that never reached this tab — a turn that died with the gateway, a
      // frame lost across a socket drop — left the pane busy for good, so
      // its composer kept offering a Stop button for a turn the backend had
      // long finished, and every press came back `not running` (#9547).
      // The slots snapshot IS the server's answer, so take the idle
      // direction from it. Only that direction: the running direction stays
      // with the live frames and the tick-ordered warm: a slots broadcast
      // has no dispatch point to order its snapshot against (see
      // warmSlotCache.fulfilled for the ordering a promotion needs).
      if (isUnsafeKey(slot)) return
      if (running) return
      // The snapshot answered about the turn the caller OBSERVED running.
      // A turn that started since — its first live frame bumped the epoch —
      // is not that turn, and idling it here would finalize its streaming
      // row mid-reply and split it (GPT round 7). Same guard as
      // `settleStopNotRunning`.
      if (epoch !== undefined && (state.runEpoch?.[safeKey(slot)] ?? 0) !== epoch) return
      // Optional: tests and older persisted shapes preload a partial state.
      const run = state.slotRun?.[safeKey(slot)]
      if (!run || run.state === 'idle') return
      // `stopping` is ignored on purpose: a slot that is not running has
      // nothing left to stop, whatever flag the cancel left behind.
      setRunState(run, 'idle')
      run.lastChunkSeq = undefined
      delete run.pendingTurn
      syncOriginRun(state, slot, 'idle')
      // The `_done` this settlement stands in for would also have finalized
      // the trailing streaming row; a reply left as `streaming` hides its
      // final-only rendering and actions (GPT round 3).
      finalizeEndedTurn(state.slotMessages?.[safeKey(slot)] ?? [], state.slotActivity?.[safeKey(slot)]?.toolLog)
      return
    }
    if (running) {
      // `dashboard.slots` is also written by the HTTP `fetchSlots` reply,
      // which can land after the live idle row. A snapshot naming a turn this
      // tab already knows ended cannot restore busy, the same rule the
      // history replies follow (`historyReportsRunning`).
      const identity = wireTurnIdentity(action.payload)
      if (identity && turnAlreadyEnded(state, slot, identity)) return
      if (!state.slotRunning) bumpRunEpoch(state, slot)
      state.slotRunning = true
      state.slotStopping = stopping
      state.pendingTurnSlot = null
    } else if (state.pendingTurnSlot !== slot) {
      state.slotRunning = false
      state.slotStopping = stopping
    }
    // Pending turn: ignore both fields so a leftover stopping=true from a
    // prior turn can't falsely show a "stopping" state on the new turn.
  },
  setSlotStopping(state: ChatState, action: PayloadAction<boolean>) { state.slotStopping = action.payload },
  /** The backend answered a Stop press with `not running`: nothing is in
   *  flight on that slot, so whatever made this tab think otherwise is
   *  stale. Settle the client's own view to match, on whichever path holds
   *  it (the active mirror or a background slot's `slotRun`), so the
   *  composer stops offering a Stop button that can never do anything and
   *  the press has a visible result (#9547). */
  settleStopNotRunning(state: ChatState, action: PayloadAction<{ slot: string; epoch?: number; sendCancelled?: boolean }>) {
    const { slot, epoch, sendCancelled } = action.payload
    if (isUnsafeKey(slot)) return
    // A turn that STARTED after the press was made is not the one the
    // backend answered about: a delayed reply must not idle it.
    if (epoch !== undefined && (state.runEpoch?.[safeKey(slot)] ?? 0) !== epoch) return
    if (slot === state.activeSlot) {
      // A send still awaiting its first frame owns this slot's running state:
      // the backend answered "not running" because the turn had not been
      // registered yet, not because it is gone. Settling here would reopen
      // the composer mid-send and invite a duplicate turn; the same guard
      // syncSlotRunningFromServer applies to a stale snapshot applies to this
      // answer. startLocalTurn/endLocalTurn and the first live frame own the
      // mark's lifecycle. A Stop that cancelled that send settles it too: a
      // POST that still reached the gateway turns the pane busy again with its
      // first live frame.
      if (state.pendingTurnSlot === slot) {
        if (!sendCancelled) return
        state.pendingTurnSlot = null
      }
      state.slotRunning = false
      state.slotStopping = false
      state.slotState = 'idle'
      state.lastChunkSeq = undefined
      finalizeEndedTurn(state.messages, state.toolLog)
      return
    }
    const run = state.slotRun?.[safeKey(slot)]
    // A send this Stop cancelled leaves no pending mark behind, even when the
    // slot was switched away from while the stop was in flight.
    if (run && sendCancelled) delete run.pendingTurn
    if (!run || run.state === 'idle') return
    setRunState(run, 'idle')
    run.lastChunkSeq = undefined
    delete run.pendingTurn
    syncOriginRun(state, slot, 'idle')
    // Stand-in for the `_done` that never came: finalize the trailing
    // streaming row as that frame would have (GPT round 3).
    finalizeEndedTurn(state.slotMessages?.[safeKey(slot)] ?? [], state.slotActivity?.[safeKey(slot)]?.toolLog)
  },
  setStopPressedAt(state: ChatState, action: PayloadAction<{ slotId: string; ts: number }>) {
    if (isUnsafeKey(action.payload.slotId)) return
    state.stopPressedAt[safeKey(action.payload.slotId)] = action.payload.ts
  },
  setSlotState(state: ChatState, action: PayloadAction<SlotState>) { state.slotState = action.payload },
  /** Replace a slot's live status line wholesale. A `tool` phase may carry the
   *  `toolCallId` it describes so a later refinement of the SAME call can be
   *  merged into it (see the `tool_call` case in useWebSocket) without a
   *  refinement of one call inheriting a sibling's purpose when tools run in
   *  parallel. A write equal to the stored entry is skipped, so a repeated
   *  status or an `is_update` refinement that resolves to the same fields
   *  keeps the map's identity and every row selecting it stays put. */
  setSlotStatusDetail(state: ChatState, action: PayloadAction<SlotStatusDetail & { slot: string }>) {
    const { slot, ...detail } = action.payload
    if (isUnsafeKey(slot)) return
    const key = safeKey(slot)
    if (jsonEqual(state.slotStatusDetail[key], detail)) return
    state.slotStatusDetail[key] = detail
  },
}
