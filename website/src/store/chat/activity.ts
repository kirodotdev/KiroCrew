/** The activity panel and the live tool log: which tab a slot shows and
 *  whether its panel is open (persisted per slot), the inline tool-focus
 *  signal, and the tool-call / approval / tool-result frames that fill the
 *  log. */
import type { PayloadAction } from '@reduxjs/toolkit'
import type { ApprovalTarget, ChatMessage, ToolActivity } from '../../types'
import { permissionRowTarget, sameApprovalTarget } from '../../types/approvalTarget'
import { SPAWN_LAUNCH_MARKER, TOOL_LOG_CAP } from '../../pages/chat/types'
import { isAskAnsweredOutput } from '../../utils/askQuestionAnswers'
import { toolReturned } from '../../utils/toolReturned'
import { isToolCallRow } from '../../lib/toolRowContract'
import { ASK_QUESTION_SERVER, isAskQuestionToolName, MAX_TOOL_RESULT_CHARS } from '../../utils/askQuestionTool'
import { entryActivityOpen, persistActivityOpen, restoreSavedActivityOpen, type ChatState } from './state'
import { clampToolOutput, isUnsafeKey, safeKey } from './wire'
import { endsInRunningCall } from './transcript'

/** Write a clamped payload onto a tool-log entry as its `input`/`input_cut` or
 *  `output`/`output_cut` pair. An unclamped payload CLEARS a stale `*_cut`: an
 *  `is_update` frame can replace an oversize `input_preview` with a short one,
 *  and a leftover offset would make the renderer split the new text. */
function setClampedField(entry: ToolActivity, field: 'input' | 'output', payload: string): void {
  const { text, cut } = clampToolOutput(payload)
  const cutField = field === 'input' ? 'input_cut' : 'output_cut'
  entry[field] = text
  if (cut) entry[cutField] = cut
  else delete entry[cutField]
}

/** Write a call's output, and when it last changed: a repeat is not news. */
function setToolOutput(entry: ToolActivity, payload: string): void {
  const { output = '', output_cut } = entry
  setClampedField(entry, 'output', payload)
  if (entry.output !== output || entry.output_cut?.count !== output_cut?.count) entry.output_at = Date.now()
}

/** A call's newest row in a running turn, all there is of a call a reload restored: it has no log entry. */
function callRow(state: ChatState, slot: string, tid: string): ChatMessage | undefined {
  const active = slot === state.activeSlot
  if (active ? !state.slotRunning : (state.slotRun?.[safeKey(slot)]?.state ?? 'idle') === 'idle') return undefined
  return (active ? state.messages : state.slotMessages?.[safeKey(slot)])?.findLast(m => m.role === 'tool' && m.meta?.tool_call_id === tid && isToolCallRow(m.content))
}

/** Load a slot's cached activity-panel state (or the empty defaults) into the
 *  live view. Shared by `switchSlot.pending` (entering the target) and
 *  `switchSlot.rejected` (falling back to the origin when the target is gone,
 *  #6309), so the two entry paths cannot drift apart. */
export function loadSlotActivity(state: ChatState, key: string): void {
  const cached = state.slotActivity[key]
  state.toolLog = cached?.toolLog ?? []
  state.subagents = cached?.subagents ?? {}
  // Inline expansion replaced the old 'tools' tab, and 'files' is no
  // longer one of this viewer's tabs (the file browser is its own pinned
  // panel now, and this viewer hosts 'links' instead). Any of those
  // legacy cached values fall back to 'changes'.
  const legacyTab = (t: unknown) => t === 'tools' || t === 'nav' || t === 'files'
  state.activityTab = (cached?.activityTab && !legacyTab(cached.activityTab)) ? cached.activityTab : 'changes'
  // Panel open/closed is per-chat; a chat we've never opened defaults to closed,
  // and Keep side panel open opens a chat the switch moves to. Both callers run
  // this while `activeSlot` still names the chat being left (pending) or already
  // names the origin it fell back to (rejected), so `key !== activeSlot` is
  // exactly "the chat changes".
  state.activityOpen = entryActivityOpen(state, key !== state.activeSlot, cached)
}

/**
 * Attach a tool result's output to the tool MESSAGE meta for every message
 * carrying `tid`, in both the live list and the per-slot cache.
 *
 * All matching messages, not just the newest: an auto-approved tool produces
 * TWO tool messages sharing one tool_call_id (Tool: pre-approval + Approved:
 * post-approval) and the server patches both, so stopping at the first would
 * leave the pair disagreeing about the same call.
 */
function applyToolOutputToMessages(
  state: ChatState,
  slot: string,
  tid: string,
  output: string,
  askAnswerOnly = false,
): void {
  if (isUnsafeKey(slot)) return
  const patch = (msgs: ChatMessage[] | undefined): void => {
    if (!Array.isArray(msgs)) return
    for (const m of msgs) {
      if (m.role !== 'tool') continue
      const meta = m.meta as Record<string, unknown> | undefined
      if (!meta || meta.tool_call_id !== tid) continue
      if (askAnswerOnly && (
        output.length > MAX_TOOL_RESULT_CHARS
        || meta.mcp_server !== ASK_QUESTION_SERVER
        || !isAskQuestionToolName(typeof meta.tool_name === 'string' ? meta.tool_name : '')
      )) continue
      m.meta = { ...meta, output }
    }
  }
  if (slot === state.activeSlot) patch(state.messages)
  // The cache can hold the SAME array reference as state.messages (switchSlot
  // caches by reference), so this may be a second pass over one list — the
  // patch is idempotent, and skipping it would strand a genuinely separate
  // cached copy with no output. `safeKey` mirrors hydrateSlotMessages: the
  // early return above already rejects unsafe keys, this is the codebase's
  // defense-in-depth companion.
  patch(state.slotMessages[safeKey(slot)])
}

/** Set `meta.done` on every tool row carrying `tid`, in the live list and the
 *  per-slot cache, as `applyToolOutputToMessages` writes `output`. */
function markToolRowsDone(state: ChatState, slot: string, tid: string): void {
  const mark = (msgs: ChatMessage[] | undefined): void => {
    if (!Array.isArray(msgs)) return
    for (const m of msgs) {
      if (m.role === 'tool' && m.meta?.tool_call_id === tid && m.meta.done !== true) m.meta = { ...m.meta, done: true }
    }
  }
  if (slot === state.activeSlot) mark(state.messages)
  // Optional for the same reason as the status map below.
  mark(state.slotMessages?.[safeKey(slot)])
}

/** A tool call's return, as far as surfaces that do not render its tool log see
 *  it: the scrollback copy of a spawn launch or an answered ask, and the status
 *  line moving off the call. Shared by `sseToolResult` and `markToolReturned`. */
function noteToolReturn(state: ChatState, slot: string, tid: string | undefined, out: string, final?: boolean): void {
  // Land the output on the tool MESSAGE's meta as well as the tool log, for
  // the one consumer that reads scrollback rather than the tool log: the
  // inline SubagentRunCard detects a spawn_run launch by parsing
  // "Spawned N subagent(s)." out of `meta.output`. Without this the card
  // sees nothing until the slot is refetched, since `chatSlotDetail` would
  // be the only source carrying this field — a reload-only artifact. Mirrors
  // the server, which writes the same redacted string to the same field
  // (`_on_tool_result` in chat_turn/tool_results.py), so live and reloaded state agree.
  //
  // Restricted to launch results on purpose. `state.messages` has no entry
  // cap and a single output can reach the server's 1 MB cap, so copying
  // EVERY tool result here would let one long autonomous turn grow the
  // heap without bound. The tool log below is bounded on both axes:
  // `TOOL_LOG_CAP` entries, each clamped by `clampToolOutput`.
  //
  // Runs BEFORE the tool-log lookup below, which returns early for a slot
  // that has no toolLog yet — a background slot's scrollback still needs
  // the output.
  //
  // Only with an explicit tool_call_id: the id-less fallback below is safe
  // for the tool log (positional, single-writer) but would attach output
  // to an arbitrary tool bubble in scrollback. The server applies the same
  // condition (`if _tcid:`), so skipping is parity, not a gap.
  // An answered ask result is copied only onto its trusted, bounded tool row.
  if (tid && out.includes(SPAWN_LAUNCH_MARKER)) {
    applyToolOutputToMessages(state, slot, tid, out)
  } else if (tid && isAskAnsweredOutput(out)) {
    applyToolOutputToMessages(state, slot, tid, out, true)
  }
  // The live status line (`slotStatusDetail`) names the call that is
  // running. Once that call RETURNS, the model is reading its result, so the
  // line reads thinking until the next status frame -- on every surface that
  // renders it (the sessions sidebar, the command palette, the crewmate DM
  // pill), not only on the one that checks the tool log. Matched by the
  // call's own id, so a result for an earlier call cannot flip the line while
  // a later, parallel call is still running. A mid-stream frame
  // (`final: false`) is not a return. Runs before the tool-log lookup below,
  // which returns early for a slot with no log yet.
  if (tid && final !== false && !isUnsafeKey(slot)) {
    // Record the return on the row itself (the server stores `done` too): a
    // row with no log entry (a transcript read mid-call, a trimmed log) reads it.
    markToolRowsDone(state, slot, tid)
    // A view that opened mid-call read `tool_running` from its page, with no log entry for the call. Once
    // the page's running calls have all returned, the quiet is the model's again, as for a live view.
    if (slot === state.activeSlot && state.slotState === 'tool_running'
      && !state.toolLog.some(e => e.type === 'tool' && e.tool_call_id === tid)
      && !endsInRunningCall(state.messages)) state.slotState = 'streaming'
    const statusKey = safeKey(slot)
    // Optional: a store built from a partial chat state carries no status map.
    const status = state.slotStatusDetail?.[statusKey]
    if (status?.kind === 'tool' && status.toolCallId === tid) {
      state.slotStatusDetail[statusKey] = { kind: 'thinking' }
    }
  }
}

/** Mark a tool-log entry returned with no output of its own. A mid-stream
 *  output is a prefix of the result, so it must not stand in for it: drop it and
 *  readers fall back to the persisted row's output. */
function markEntryReturned(own: ToolActivity): void {
  if (own.output_partial === true) {
    delete own.output
    delete own.output_cut
  }
  own.output_partial = false
}

/** A transcript page settles the tool-log entry of each call its rows mark
 *  `done`. `tool_result` frames are live only, so a call that returned while
 *  the socket was down never reaches the log, and its entry would read as in
 *  flight until the turn ends. A call is judged by its newest row: an id a
 *  later backend session reissued leaves the earlier row its own `done`. An
 *  entry made after the read started (`readStartedAt`, against the entry's
 *  `created_at`, which a refinement does not move) may be such a reissued call
 *  the page predates, so it is left to its own frames. A call still running
 *  takes the output it printed while this tab did not watch its slot, unless a
 *  frame newer than the read already landed.
 *  shortcut: the gateway broadcasts `tool_call` before it appends the row, so a
 *  read landing in that gap after an id was reissued can still settle the new
 *  call; closing it needs a per-occurrence id on the frame and the row. */
export function settleToolLogFromRows(log: ToolActivity[] | undefined, rows: readonly ChatMessage[], readStartedAt: number): void {
  if (!log?.length) return
  const metaById = new Map<string, NonNullable<ChatMessage['meta']>>()
  for (const row of rows) {
    const tid = row.role === 'tool' ? row.meta?.tool_call_id : undefined
    if (row.meta && typeof tid === 'string' && tid) metaById.set(tid, row.meta)
  }
  for (const [tid, { done, output }] of metaById) {
    if (done !== true && !(typeof output === 'string' && output)) continue
    const own = log.findLast(e => e.type === 'tool' && e.tool_call_id === tid)
    if (!own || own.output_partial === false || (own.created_at ?? own.ts) > readStartedAt) continue
    if (done === true) markEntryReturned(own)
    else if (!toolReturned(own) && !own.turn_ended && !own.rejected && (own.output_at ?? 0) <= readStartedAt) {
      setToolOutput(own, output as string)
      own.output_partial = true
    }
  }
}

/** A turn that ended leaves none of its calls running: mark each call of `log`
 *  that has not returned `turn_ended`. Its result never came (the stall
 *  watchdog cancelled it, the backend died under it, a Stop left it pending),
 *  and only a user message clears the log (`applyActiveFrame`), so a turn the
 *  gateway starts with an `inject`, `subagent` or `nudge` row would read it as
 *  running again. The entry is not marked returned: the output it streamed
 *  stays, a Stop still rejects it (`clearPendingPermissions`), and a later
 *  result or a page marking its row `done` still settles it as a return.
 *  `madeBefore` leaves alone the calls made from then on: a re-read settles
 *  only the calls made before it started, which its page can describe. */
export function settleUnreturnedToolCalls(log: ToolActivity[] | undefined, madeBefore = Infinity): void {
  for (const e of log ?? []) {
    if (e.type !== 'tool' || (e.created_at ?? e.ts) >= madeBefore) continue
    if (e.output_partial === true || !toolReturned(e)) e.turn_ended = true
  }
}

export const activityReducers = {
  // A toggle is the user's own choice for the panel, so it also cancels a reopen
  // the phone or embed hold is waiting to make (see `sidePanelReopenSlot`),
  // including the one a switch in flight saved to give back if it fails (see
  // `slotSwitchOrigin`), and before the setting's first report it keeps that
  // report from opening the panel (see `sidePanelAlwaysOpenSetting`).
  toggleActivity(state: ChatState) { state.activityOpen = !state.activityOpen; if (!state.activityOpen) state.focusToolCallId = null; state.sidePanelReopenSlot = null; if (state.slotSwitchOrigin) state.slotSwitchOrigin.sidePanelReopenSlot = null; if (state.sidePanelAlwaysOpenSetting === null) state.sidePanelAlwaysOpenSetting = true; persistActivityOpen(state.activeSlot, state.activityOpen) },
  openActivityPanel(state: ChatState) { state.activityOpen = true; persistActivityOpen(state.activeSlot, true) },
  /** Turn Keep side panel open on or off (see `sidePanelAlwaysOpen`). Off puts
   *  every chat back on its own saved choice. An off that only holds the setting
   *  back (a phone, an embedded chat) keeps the chat whose open panel it closed
   *  (`sidePanelReopenSlot`). A chat entered during the hold takes its place
   *  (see `enterActiveSlot`). The on that lifts the hold opens that chat's
   *  panel when it is still the current chat. Apart from that, on opens the
   *  current chat's panel only when the user's `setting`
   *  itself just turned on, read against the copy this store keeps
   *  (`sidePanelAlwaysOpenSetting`), so lifting the hold does not reopen a panel
   *  the user closed, and a turn-on made while no chat page was mounted still
   *  counts. The first report of a setting that is on (a reload) opens it too,
   *  unless the user toggled the panel before that report. A dispatch with no
   *  `setting` (an embedded chat) leaves that copy as it is. A repeat of the
   *  current value changes nothing. */
  setSidePanelAlwaysOpen(state: ChatState, action: PayloadAction<{ on: boolean; setting?: boolean }>) {
    const { on, setting } = action.payload
    const settingTurnedOn = setting === true && !state.sidePanelAlwaysOpenSetting
    if (setting !== undefined) state.sidePanelAlwaysOpenSetting = setting
    // The setting itself turning off reopens nothing, also during a hold, and
    // also for a switch in flight that saved a reopen to give back if it fails
    // (see `slotSwitchOrigin`).
    if (setting === false) { state.sidePanelReopenSlot = null; if (state.slotSwitchOrigin) state.slotSwitchOrigin.sidePanelReopenSlot = null }
    // `!!`: a state built without the field (a partial store) is off, so an
    // off arriving there changes nothing and must not reset any panel.
    if (on === !!state.sidePanelAlwaysOpen) return
    state.sidePanelAlwaysOpen = on
    if (!on) {
      const wasOpen = state.activityOpen
      restoreSavedActivityOpen(state)
      // A hold (the setting is still on) that just closed the chat's panel.
      state.sidePanelReopenSlot = state.sidePanelAlwaysOpenSetting && wasOpen && !state.activityOpen ? state.activeSlot : null
      return
    }
    const reopen = state.sidePanelReopenSlot === state.activeSlot
    state.sidePanelReopenSlot = null
    if ((settingTurnedOn || reopen) && state.activeSlot) state.activityOpen = true
  },
  /** Close the active slot's panel, whatever it was: for a switch that must land
   *  on the chat even when the target slot remembers its panel open (a phone
   *  opening a Crew Mode worker from the Workers sheet). */
  closeActivityPanel(state: ChatState) { state.activityOpen = false; state.focusToolCallId = null; persistActivityOpen(state.activeSlot, false) },
  openActivityToTab(state: ChatState, action: PayloadAction<'changes' | 'issues' | 'subagents' | 'workflows' | 'logs' | 'links' | 'side' | 'artifacts'>) { state.activityOpen = true; state.activityTab = action.payload; state.activityTabRequest += 1; state.focusToolCallId = null; persistActivityOpen(state.activeSlot, true) },
  /** Tool details expand inline in the chat. This action signals the matching
   *  ToolCallLine pill to auto-expand and scroll into view. */
  openActivityToTool(state: ChatState, action: PayloadAction<string>) { state.focusToolCallId = action.payload },
  /** Clear after the matching pill has consumed the focus signal, so the same trigger
   *  doesn't re-fire on subsequent re-renders. */
  clearFocusToolCallId(state: ChatState) { state.focusToolCallId = null },
  sseToolActivity(state: ChatState, action: PayloadAction<{ slot: string; tool: string; kind: string; purpose: string; input_preview: string; auto?: boolean; tool_call_id?: string; is_update?: boolean; is_shell?: boolean; tool_name?: string; mcp_server?: string }>) {
    if (isUnsafeKey(action.payload.slot)) return
    const log = action.payload.slot !== state.activeSlot
      ? (state.slotActivity[safeKey(action.payload.slot)] ??= { toolLog: [], subagents: {} }).toolLog
      : state.toolLog
    // claude-agent-acp emits an initial tool_call with empty rawInput followed
    // by tool_call_update notifications carrying the populated payload. The
    // backend sets is_update:true on the second-phase event so we merge into
    // the existing entry by tool_call_id. We gate strictly on is_update to
    // avoid silently merging a replayed initial event (e.g. WebSocket
    // reconnect) into an unrelated tool with a colliding id.
    const tcid = action.payload.tool_call_id
    if (tcid && action.payload.is_update) {
      const existing = log.findLast(e => e.type === 'tool' && e.tool_call_id === tcid)
      if (existing) {
        if (action.payload.tool) existing.text = action.payload.tool
        if (action.payload.purpose) existing.purpose = action.payload.purpose
        if (action.payload.input_preview) setClampedField(existing, 'input', action.payload.input_preview)
        if (action.payload.kind) existing.kind = action.payload.kind
        if (action.payload.is_shell !== undefined) existing.is_shell = action.payload.is_shell
        if (action.payload.tool_name) existing.tool_name = action.payload.tool_name
        if (action.payload.mcp_server) existing.mcp_server = action.payload.mcp_server
        // Update ts for recency sorting but NEVER overwrite executionStartedAt
        // — the elapsed timer must reflect real wall time since the tool began.
        existing.ts = Date.now()
        return
      }
    }
    // `input` is fed by the server's `input_preview`, which `_redact_tool_field`
    // caps at the same 1 MB as a result, so it takes the same clamp.
    const now = Date.now()
    // A refinement with no entry is of a call a reload restored, which began at its row's time (ISO, or epoch ms).
    const row = tcid && action.payload.is_update ? callRow(state, action.payload.slot, tcid) : undefined
    const created_at = (row && !row.meta?.done && new Date(row.ts ?? '').getTime()) || now
    const entry: ToolActivity = { type: 'tool', text: action.payload.tool, purpose: action.payload.purpose, kind: action.payload.kind, ts: now, created_at, auto: action.payload.auto, tool_call_id: action.payload.tool_call_id, is_shell: action.payload.is_shell, tool_name: action.payload.tool_name, mcp_server: action.payload.mcp_server }
    setClampedField(entry, 'input', action.payload.input_preview)
    log.push(entry)
    if (log.length > TOOL_LOG_CAP) log.splice(0, log.length - TOOL_LOG_CAP)
  },
  sseActivityEvent(state: ChatState, action: PayloadAction<{ slot: string; kind: string; text: string; approval_id?: string; approval_type?: string; approval_target?: ApprovalTarget }>) {
    if (isUnsafeKey(action.payload.slot)) return
    const log = action.payload.slot !== state.activeSlot
      ? (state.slotActivity[safeKey(action.payload.slot)] ??= { toolLog: [], subagents: {} }).toolLog
      : state.toolLog
    if (action.payload.kind === 'approval_resolved') {
      const id = action.payload.approval_id
      // With a target, only the request it names: the id recurs, and a chat
      // runner's row can share it.
      const target = action.payload.approval_target
      const entry = log.find(e => e.type === 'approval' && (target
        ? sameApprovalTarget(e.approval_target, target)
        : e.approval_id === id))
      if (entry) entry.type = 'approval_resolved'
      // Resolve against the OWNING slot's message array — active slot uses
      // state.messages, a background slot its slotMessages entry. Reading only
      // state.messages would miss a background-slot approval, so its tool
      // timer would never get the post-approval anchor and would inflate by
      // the whole approval wait after switching back to that slot.
      const msgs = action.payload.slot !== state.activeSlot
        ? (state.slotMessages[safeKey(action.payload.slot)] ?? [])
        : state.messages
      const msg = msgs.findLast(m => m.role === 'permission' && (target
        ? sameApprovalTarget(permissionRowTarget(m.meta, action.payload.slot), target)
        : (m.meta as Record<string,unknown>)?.approval_id === id))
      if (msg && !(msg.meta as Record<string,unknown>).resolved) (msg.meta as Record<string,unknown>).resolved = 'approved'
      // Stamp execution_started_at on the EXACT tool entry linked to this
      // approval via the permission message's tool_call_id. This persists in
      // Redux and survives component remounts, preventing the elapsed timer
      // from inflating by the approval wait time.
      const tcid = (msg?.meta as Record<string, unknown>)?.tool_call_id as string | undefined
      if (tcid) {
        const toolEntry = log.findLast(e => e.type === 'tool' && e.tool_call_id === tcid)
        if (toolEntry && !toolEntry.execution_started_at) toolEntry.execution_started_at = Date.now()
      }
      return
    }
    const entry: ToolActivity = { type: action.payload.kind, text: action.payload.text, ts: Date.now() }
    if (action.payload.approval_id) entry.approval_id = action.payload.approval_id
    if (action.payload.approval_type) entry.approval_type = action.payload.approval_type
    if (action.payload.approval_target) entry.approval_target = action.payload.approval_target
    log.push(entry)
  },
  /** `tool_status` with `returned: true`: a call returned on a slot this tab
   *  does not watch (websocket/chunkWatch). It carries no tool output, so it
   *  marks only its own tool-log entry returned; writing an output, or landing
   *  on an id-less entry, would erase output the tab cached while it watched. */
  markToolReturned(state: ChatState, action: PayloadAction<{ slot: string; tool_call_id: string; output?: string }>) {
    const { slot, tool_call_id: tid } = action.payload
    noteToolReturn(state, slot, tid, action.payload.output ?? '')
    const log = slot !== state.activeSlot ? state.slotActivity[slot]?.toolLog : state.toolLog
    const own = log?.findLast(e => e.type === 'tool' && e.tool_call_id === tid)
    if (own) markEntryReturned(own)
  },
  sseToolResult(state: ChatState, action: PayloadAction<{ slot: string; output: string; tool_call_id?: string; final?: boolean }>) {
    const tid = action.payload.tool_call_id
    noteToolReturn(state, action.payload.slot, tid, action.payload.output, action.payload.final)
    const log = action.payload.slot !== state.activeSlot
      ? state.slotActivity[action.payload.slot]?.toolLog
      : state.toolLog
    if (tid && !log?.some(e => e.type === 'tool' && e.tool_call_id === tid)) {
      // A call a reload restored shows its row's output. Late progress never replaces a result, nor a bodiless return the output.
      const row = callRow(state, action.payload.slot, tid)
      if (row && action.payload.output && (action.payload.final !== false || !row.meta?.done)) row.meta = { ...row.meta, output: action.payload.output }
    }
    if (!log) return
    // Prefer an exact tool_call_id match when a tid is supplied. Only if no
    // entry carries that id do we fall back to the most-recent id-less tool
    // entry. A single-pass `... || !log[i].tool_call_id` clause would let a
    // supplied tid latch onto an unrelated id-less tool sitting later in the
    // log, attaching the output to the wrong tool bubble.
    let target = -1
    if (tid) {
      for (let i = log.length - 1; i >= 0; i--) {
        if (log[i].type === 'tool' && log[i].tool_call_id === tid) { target = i; break }
      }
    }
    if (target === -1) {
      for (let i = log.length - 1; i >= 0; i--) {
        if (log[i].type === 'tool' && (!tid || !log[i].tool_call_id)) { target = i; break }
      }
    }
    if (target >= 0) {
      setToolOutput(log[target], action.payload.output)
      // `final: false` is a mid-stream frame: the call is still running, so
      // nothing that reads "has this call returned?" may count it. A frame
      // without the field (an older server) keeps the old reading: returned.
      // Once a call returned (`output_partial === false`) it stays returned,
      // even if a late frame follows.
      const entry = log[target]
      if (action.payload.final !== false) entry.output_partial = false
      else if (entry.output_partial === undefined || entry.output_partial) entry.output_partial = true
    }
  },
}
