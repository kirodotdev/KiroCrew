/** Slot-scoped read selectors (a pane reads its own slot, falling back to the
 *  active mirror when it IS the active slot), the composer's busy rule, and the
 *  Continue / Resume predicates that mirror the backend's `_is_interrupted` /
 *  `is_turn_interrupted`. */
import type { RootState } from '../index'
import type { ChatMessage, ChatSlot, PendingApproval, ToolActivity } from '../../types'
import { slotIsRemoteBound } from '../dashboardSlice'
import { isSystemNoticeKind } from '../../lib/systemNotice'
import { isStopEvent } from '../../lib/stopEvent'
import { isModelUnavailable } from '../../lib/modelUnavailable'
import { isGatewaySubagentCard } from '../../lib/subagentCompletion'
import type { InjectKind } from '../../pages/chat/RecoveryCard'
import type { SendAttempt, SlotState } from './state'
import { safeKey } from './wire'
import { rowSendIds } from '../../utils/rowSendIds'
import { mcpIdentityFromTitle } from '../../utils/toolCallTitle'
import { cardOutlivesTurn, isPendingCoordinatorApproval } from './coordinatorApprovals'
import { unconfirmedSendOf } from './transcript'
import { selectSlotSubagentsActive } from './subagents'
import { slotRowByKey } from '../slotIndex'
import { gatewayStripStart, isGatewaySpace } from '../../app-sdk/protocol/gatewayText'

/** Path B selectors: read a slot's messages / stream-state, falling back to the
 *  global active mirror when the slot IS the currently-active one. */
const EMPTY_MESSAGES: ChatMessage[] = []
export const selectSlotMessages = (state: RootState, slot: string): ChatMessage[] =>
  slot === state.chat.activeSlot
    ? state.chat.messages
    // Own keys only: a chat named `__proto__` or `toString` must not read a prototype member.
    : (Object.prototype.hasOwnProperty.call(state.chat.slotMessages, slot) ? state.chat.slotMessages[slot] : undefined) ?? EMPTY_MESSAGES
/** Whether `slot`'s newest turn was opened by a background wake, not by the
 *  user: a monitor loop's cycle row (`nudge`) or a worker's completion row
 *  (`subagent`). The first such row, a user row or a dispatching inject row
 *  from the end decides; the opener roles mirror `_TURN_OPENER_ROLES` in
 *  `dashboard/chat_handlers.py`. A wake turn is the crewmate's own bookkeeping,
 *  not its reply to the person reading. A structured monitor's wake runs before
 *  its row is written; until then the slot frame says so (`wake_starting`). */
export const selectSlotTurnFromWake = (state: RootState, slot: string): boolean => {
  if (slotRowByKey(state.dashboard.slots, slot)?.wake_starting) return true
  const msgs = selectSlotMessages(state, slot)
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]
    if (!m.content) continue
    // A wake STEERED into a running turn (`meta.steer`) opened nothing: the
    // turn is still whoever's row is above it.
    if (m.role === 'nudge' && m.meta?.steer) continue
    if (m.role === 'nudge' || m.role === 'subagent') return true
    if (m.role === 'user') return false
    if (m.role === 'inject' && TURN_INJECT_KINDS.has((m.meta as { injectKind?: unknown } | undefined)?.injectKind)) return false
  }
  return false
}
const EMPTY_SEND_ATTEMPTS: SendAttempt[] = []
/** The prompts this tab submitted in `slot`, oldest first (see `ChatState.sendAttempts`). */
export const selectSendAttempts = (state: RootState, slot: string | null | undefined): SendAttempt[] =>
  (slot ? state.chat.sendAttempts?.[safeKey(slot)] : undefined) ?? EMPTY_SEND_ATTEMPTS
const rowCarriesSend = (m: ChatMessage, sendId: string): boolean => rowSendIds(m.meta).includes(sendId)
/** Only a server-confirmed row for THIS send proves delivery, even if the POST
 *  subsequently fails. An optimistic bubble or identical text proves nothing. */
export const selectSendConfirmed = (state: RootState, slot: string, sendId: string): boolean =>
  selectSlotMessages(state, slot).some(m => m.role === 'user' && rowCarriesSend(m, sendId) && !m.meta?.optimistic)
/** Queue custody is confirmed acceptance, but does not prove a turn started. */
export const selectSendAccepted = (state: RootState, slot: string, sendId: string): boolean =>
  selectSendConfirmed(state, slot, sendId) || selectSlotMessages(state, slot).some(m =>
    m.role === 'queued' && rowCarriesSend(m, sendId) && !m.meta?.optimistic)
export const selectSlotStreamState = (state: RootState, slot: string): SlotState =>
  slot === state.chat.activeSlot ? state.chat.slotState : (state.chat.slotRun?.[slot]?.state ?? 'idle')
/** The turn-start count for `slot` (see `ChatState.runEpoch`): the identity a
 *  settlement captures so a late answer about one turn cannot idle the next. */
export const selectSlotRunEpoch = (state: RootState, slot: string): number =>
  state.chat.runEpoch?.[safeKey(slot)] ?? 0
/** Whether `slot` has a local send still awaiting server confirmation, on
 *  screen (`pendingTurnSlot`) or not (its run entry's `pendingTurn`). */
export const selectPendingTurn = (state: RootState, slot: string): boolean =>
  state.chat.pendingTurnSlot === slot || !!state.chat.slotRun?.[safeKey(slot)]?.pendingTurn
/** Whether the chat page's transcript for `slot`, the active chat, is its
 *  loaded page: no switch to it is in flight and its last open did not fail.
 *  A failed open leaves an empty pane that a retry's page fills later, and
 *  reads loaded once a live row reaches that pane first. */
export const selectPageLoaded = (state: RootState, slot: string): boolean =>
  !state.chat.slotLoading && state.chat.slotSwitchTarget !== slot &&
  (state.chat.slotOpenFailed !== slot || state.chat.messages.length > 0)

const EMPTY_TOOLLOG: ToolActivity[] = []
/** Per-slot tool log, falling back to the global active mirror. */
export const selectSlotToolLog = (state: RootState, slot: string | null): ToolActivity[] =>
  slot && slot !== state.chat.activeSlot ? (state.chat.slotActivity[slot]?.toolLog ?? EMPTY_TOOLLOG) : state.chat.toolLog

/** Per-slot pending tool-approval (unresolved permission after the slot's last
 *  user message) — slot-aware version of ChatInput's old selectPendingApproval,
 *  so each grid pane's approval bar reflects ITS slot, not the global active one.
 *  A card that outlives its turn (`cardOutlivesTurn`) counts wherever it sits,
 *  also when it is older than the loaded page: the chat's row then names it.
 *
 *  Of several open cards this is the OLDEST: it stays until it is answered, so a
 *  later request never takes its place under the pointer. */
export const selectSlotPendingApproval = (state: RootState, slot: string | null): ChatMessage | null =>
  openApprovals(state, slot).first

/** How many approval cards of `slot` wait, the shown one included. */
export const selectSlotOpenApprovalCount = (state: RootState, slot: string | null): number =>
  openApprovals(state, slot).total

const NO_OPEN_APPROVALS: { first: ChatMessage | null; total: number } = { first: null, total: 0 }

function openApprovals(state: RootState, slot: string | null): { first: ChatMessage | null; total: number } {
  const msgs = slot ? selectSlotMessages(state, slot) : state.chat.messages
  // Find the last NON-steer user message — steered messages don't start a new
  // turn, so they must not hide a pending approval bar (#1667). Nor does a send
  // the gateway never received (`unconfirmedSendOf`).
  let lastUserIdx = -1
  for (let i = msgs.length - 1; i >= 0; i--) { if (msgs[i].role === 'user' && !msgs[i].meta?.steer && !msgs[i].meta?.responsiveSend && !unconfirmedSendOf(msgs[i])) { lastUserIdx = i; break } }
  let open = msgs.filter((m, i) => m.role === 'permission' && (i > lastUserIdx ? !m.meta?.resolved && m.meta?.approval_id : cardOutlivesTurn(m)))
  const info = slot ? slotRowByKey(state.dashboard?.slots ?? NO_ROWS, slot)?.pending_approval_info : null
  const listed = new Set([info, ...(info?.more ?? [])].flatMap(a => (a && a.origin !== 'coordinator' && a.request_mid ? [a.request_mid] : [])))
  // The chat's row lists its own open cards whole. A card it leaves out while it
  // lists a later one was settled by a frame this tab missed, so it must not stand
  // in front of the live ones. One newer than every listed card is only not listed yet.
  const lastListed = open.findLastIndex(m => listed.has(m.meta?.mid as string))
  // Nor may one whose request id a later card of the same registry reuses: only
  // one request under it is live.
  const idKey = (m: ChatMessage) => `${isPendingCoordinatorApproval(m)}:${m.meta?.approval_id}`
  const newestById = new Map(open.map(m => [idKey(m), m]))
  open = open.filter((m, i) => newestById.get(idKey(m)) === m
    && (isPendingCoordinatorApproval(m) || i > lastListed || listed.has(m.meta?.mid as string)))
  const above = cardAbovePage(info, msgs)
  const total = open.length + (above ? 1 : 0)
  if (!total) return NO_OPEN_APPROVALS
  // `above` is the oldest of the chat's own cards. Its age against a coordinator
  // card is not known, so a coordinator card already first keeps its place.
  const first = above && !(open[0] && isPendingCoordinatorApproval(open[0])) ? above : open[0]
  return { first, total }
}

const NO_ROWS: ChatSlot[] = []
const cardsAbovePage = new WeakMap<PendingApproval, ChatMessage>()
/** The open card the chat's row names, when no loaded row is that card. One object
 *  per row snapshot, so a selector that returns it stays stable. */
function cardAbovePage(info: PendingApproval | null | undefined, msgs: readonly ChatMessage[]): ChatMessage | null {
  if (!info || info.outlives_turn !== '1' || !info.request_mid) return null
  if (msgs.some(m => m.meta?.mid === info.request_mid)) return null
  let card = cardsAbovePage.get(info)
  if (!card) {
    const { tool, request_id, request_mid } = info
    card = { role: 'permission', content: tool, cls: '', meta: { ...info.card, approval_id: request_id, mid: request_mid } }
    cardsAbovePage.set(info, card)
  }
  return card
}

/** Whether `slot`'s own turn is running, sub-agents aside. A composer send
 *  while only sub-agents run still starts a turn (the gateway exempts it from
 *  their hold), so this, not `selectComposerBusy`, says whether Stop may cancel
 *  it. */
export const selectSlotTurnRunning = (state: RootState, slot: string): boolean =>
  selectSlotStreamState(state, slot) !== 'idle' || (slot === state.chat.activeSlot && state.chat.slotRunning)

/**
 * Single source of truth for "is this slot's composer busy" — the signal that
 * queues the next message (busy affordance) and skips the optimistic user
 * bubble (the backend returns a "queued" message instead, so an optimistic
 * bubble would render a duplicate). Busy = main turn running OR background
 * sub-agents running, with two redundant sub-agent signals OR'd
 * (conservative): the live WS-derived signal (real-time, self-heals on
 * sub-agent crash via the reaper's done event) and the slots-stream snapshot
 * field (covers the first frames after reload/reconnect before WS events
 * replay). Used by ChatPage (main route) and ChatPane (split view) — keep both
 * routes on this selector so the rule cannot drift.
 */
export const selectComposerBusy = (state: RootState, slot: string | null): boolean => {
  if (!slot) return state.chat.slotRunning
  if (selectSlotTurnRunning(state, slot)) return true
  if (selectSlotSubagentsActive(state, slot)) return true
  const dashSlot = slotRowByKey(state.dashboard.slots, slot)
  return !!dashSlot?.subagents_running
}

/** Whether the composer's project chip must stay locked. A busy composer
 *  normally leaves it enabled so a pick stages for the next turn, but any
 *  attached sub-agent keeps it locked, streaming reply or not: the server's
 *  deferred session reset stays armed while children share the runtime, so a
 *  pick would not land at the next turn. */
export const selectProjectChipLocked = (state: RootState, slot: string | null): boolean => {
  if (!slot) return false
  if (selectSlotSubagentsActive(state, slot)) return true
  const dashSlot = slotRowByKey(state.dashboard.slots, slot)
  return !!dashSlot?.subagents_running
}

/** `meta.injectKind` values the gateway stamps on an `inject` row that dispatched a
 *  turn. Every other inject row opens nothing. Mirrors `_TURN_INJECT_KINDS` in
 *  `dashboard/state_parts/transcript_rows.py`. Keyed by `InjectKind` (see `pages/chat/RecoveryCard.tsx`)
 *  so a new kind does not compile until it is classified here, the same guard
 *  `INJECT_KIND_OPENS_TURN` carries. Wider than that record on purpose: it
 *  answers "does this row start a turn the failure streak should count", and
 *  walks past `recovery` / `user_replay` because they resume the same turn;
 *  this one answers "did a dispatch happen that got no reply", and a recovery
 *  or replay dispatch that died is exactly such a turn. */
const TURN_INJECT_DISPATCHED: Readonly<Record<InjectKind, boolean>> = {
  cron: true,
  mcp_app: true,
  resource: true,
  recovery: true,
  synthesis: true,
  user_replay: true,
  automation_notice: true,
  workflow: true,
  heartbeat: true,
  subagent_health: true,
  terminal_run: true,
  card_result: true,
  approval_answered: true,
  webhook: true,
}
const TURN_INJECT_KINDS: ReadonlySet<unknown> = new Set<string>(
  (Object.keys(TURN_INJECT_DISPATCHED) as InjectKind[]).filter((k) => TURN_INJECT_DISPATCHED[k]),
)
/** The kinds above that open a turn of their own; `recovery` and `user_replay` go on with
 *  the turn above them. Mirrors `TURN_OPENING_INJECT_KINDS` in the same Python file. */
const TURN_OPENING_INJECT_KINDS: ReadonlySet<unknown> = new Set(
  [...TURN_INJECT_KINDS].filter((k) => k !== 'recovery' && k !== 'user_replay'),
)
/** Roles the continue scans walk past: they are not the conversation's floor.
 *  Mirrors `_is_interrupted` (`src/kiro_crew/dashboard/chat_api/continue_turn.py`) /
 *  `_has_conversation` (`src/kiro_crew/dashboard/chat_handlers.py`), which likewise only read
 *  `user` / `assistant` / `error` rows. Keep them in sync — these predicates
 *  decide whether to OFFER Continue and what to call it, those decide whether to
 *  authorize it and what to tell the model. */
const CONTINUE_SCAN_SKIP = new Set(['queued', 'tool_call', 'tool_result', 'inject', 'subagent', 'permission', 'nudge'])

/** Project directory of the ACTIVE chat session's slot, or undefined when no
 *  session is selected or the selected session has no project set. Used by the
 *  bottom terminal panel so a freshly opened terminal starts in the selected
 *  session's working tree instead of the server default. */
export const selectActiveSlotProject = (state: RootState): string | undefined => {
  const key = state.chat.activeSlot
  if (!key) return undefined
  return slotRowByKey(state.dashboard.slots, key)?.project || undefined
}

/**
 * True when the active slot can be handed back to the agent — i.e. Continue is
 * worth offering on an empty composer.
 *
 * The rule is "the slot is idle and has a conversation under it", except for
 * a current typed member-memory setup refusal that requires the owner editor. It is
 * NOT limited to turns that visibly died, because a transcript cannot reliably
 * show that they did: a force-quit or force-exit runs no cleanup, so no error
 * row is ever written and a killed turn reads exactly like a finished one (see
 * ``_has_conversation`` in `src/kiro_crew/dashboard/chat_handlers.py`, which
 * authorizes the press under the slot lock). Offering it on every idle slot
 * covers those invisible interruptions, and doubles as a plain "keep going"
 * nudge — the one thing an empty composer's dead send button could never do.
 *
 * Everything that makes a continuation UNSAFE still returns false: a live turn,
 * a stop in flight, an optimistic local turn, a running subagent, or a queued
 * message the runner is about to pick up itself.
 *
 * Computed locally: `messages`, `slotRunning`, `slotStopping` and the queue are
 * all already in this store. One case needs the server: when the loaded rows hold
 * no floor (a long turn's tool rows fill them), the slot row's `has_conversation`
 * decides, since the server's guard reads rows this tab has not loaded. The
 * server re-checks under the slot lock when the button is actually pressed —
 * this view is a lagging WS snapshot, so it cannot be the authority for
 * dispatching a turn.
 *
 * An empty transcript returns false, which keeps a brand-new chat's send button
 * disabled exactly as it is today.
 *
 * `slot` names the session to ask about and defaults to the active one, so
 * `useAppSelector(selectContinuable)` reads the page's own session. A pane
 * showing any other slot (a split pane, a crewmate's chat on the Members page)
 * passes its key: that slot has no mirror fields, so its run state, rows and
 * sub-agent flag are read from its own entries, plus the slots frame's
 * `running` / `stopping` -- a background slot's stream state only hears about a
 * turn from frames this tab was connected for.
 */
export const selectContinuable = (state: RootState, slot?: string | null): boolean => {
  const c = state.chat
  const key = slot ?? c.activeSlot
  const other = key && key !== c.activeSlot ? key : null
  const dashSlot = slotRowByKey(state.dashboard.slots, key)
  if (other) {
    if (selectSlotStreamState(state, other) !== 'idle' || selectPendingTurn(state, other) || dashSlot?.running || dashSlot?.stopping) return false
  } else if (c.slotRunning || c.slotStopping || c.pendingTurnSlot) return false
  if (dashSlot?.subagents_running) return false
  // A relay archive has NO continue: `relay_archive_refusal` rejects
  // `executor === 'remote'` with 409 `relay_archive_read_only`, so offering
  // Resume would show a button whose only possible answer is that 409.
  // Keyed on `executor`, not `instance_id`: a half-open binding (marker set,
  // triple incomplete) is refused server-side too, so it must not offer here.
  if (slotIsRemoteBound(dashSlot)) return false
  const msgs = other ? selectSlotMessages(state, other) : c.messages
  if (!msgs.length) return false
  // As `continue_slot_turn`: a sign-in put-back at the queue head lets Resume past the whole queue.
  const putBackHead = msgs.find(m => m.role === 'queued')?.meta?.withdrawable === true
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]
    // A pending queued message means the backend is about to run the thread on
    // its own — offering Continue would double-fire the turn. Exception:
    // when the slot is interrupted the queue is a restored snapshot that
    // nothing drains on boot, so the runner is NOT about to pick it up.
    // In that case Resume is correct; skip past the queued row to find
    // the interrupted turn below. selectTurnInterrupted reads the same
    // messages and ignores queued rows (they are in CONTINUE_SCAN_SKIP
    // for that scan), so the two functions stay in sync.
    if (m.role === 'queued') {
      // Only a restored entry (meta.restored), or any entry behind a put-back head, is
      // safe to skip — the runner never auto-drains restored entries on boot, so
      // Resume would not double-fire. A live entry (no restored flag, including a
      // synthetic recovery entry inserted by the first Resume press) returns false
      // here, matching the backend's case 1b refusal in continue_slot_turn.
      // selectTurnInterrupted guards the non-interrupted case: a restored entry
      // on a settled (user→assistant) slot must not expose Resume either.
      if ((m.meta?.restored === true || putBackHead) && turnAwaitsResume(state, key)) continue
      return false
    }
    // A prompt that opened a turn of its own (a webhook's message, a heartbeat)
    // delivered to an unused chat is the only request there, so a first turn that
    // was cut stays resumable from it. Mirrors `holds_conversation`
    // (`src/kiro_crew/dashboard/state_parts/transcript_rows.py`).
    if (m.role === 'inject' && m.content && TURN_OPENING_INJECT_KINDS.has((m.meta as { injectKind?: unknown } | undefined)?.injectKind)) return true
    if (CONTINUE_SCAN_SKIP.has(m.role)) continue
    if ((m.role === 'user' || m.role === 'assistant') && m.content) {
      // System notices (compaction, session reload) are assistant-role status
      // messages, not the floor.
      if (m.role === 'assistant' && isSystemNoticeKind((m.meta as { kind?: string } | undefined)?.kind)) continue
      return true
    }
  }
  // The loaded rows hold no floor: a long turn's tool rows can fill every row
  // this tab loaded, or the server's whole window. The server's own guard has
  // seen more of the transcript, so its answer decides.
  return dashSlot?.has_conversation === true
}

/** First whitespace-separated token by PYTHON's splitting rule, or undefined
 *  for all-whitespace content. Mirrors the backend's `content.split()[:1]`, the
 *  rule `is_turn_interrupted` and the runner's `user_requested_compaction` key on. */
function firstPythonToken(content: string): string | undefined {
  const rest = gatewayStripStart(content)
  let end = 0
  while (end < rest.length && !isGatewaySpace(rest[end])) end++
  return end > 0 ? rest.slice(0, end) : undefined
}

/**
 * True when the transcript SHOWS the last turn ending without the assistant
 * handing the floor back — the user's row is last, or an `error` row trails the
 * assistant's.
 *
 * Gates the composer's Resume button (composed with `selectContinuable` in
 * ChatPage) and selects the continuation body handed to the model. Mirrors
 * `_is_interrupted` in `src/kiro_crew/dashboard/chat_api/continue_turn.py` — the two must
 * agree, or the button promises one thing and the agent is told another.
 *
 * A false result means "nothing in the transcript proves an interruption", never
 * "the turn definitely finished": the force-quit case leaves no evidence.
 *
 * A `/compact` answered by its compaction notice (the assistant row tagged
 * `meta.kind="compaction"`) reads as FINISHED: the slash command IS the whole
 * request and the notice IS its result. The tag alone cannot decide -- an
 * automatic compaction can write the same tagged row inside an ordinary turn
 * whose real reply never arrived, and that tail is a genuine interruption --
 * so the rule needs BOTH halves, matching `is_turn_interrupted` in
 * `src/kiro_crew/dashboard/state_parts/transcript_rows.py`.
 */
/**
 * The tool row a turn ends on when the agent called `nothing_to_do`: a quiet
 * end is a FINISHED turn, not an interruption. Decided by `meta.ends_turn`,
 * which the runner stamps only on the row of a directive the applier APPLIED,
 * never from the row's title, so a shell command that prints the tool's name
 * cannot close a turn. The backend's identity halves (`meta.tool_name` /
 * `meta.mcp_server`) are checked when present and may be absent: KAS names no
 * tool on its frame and opencode sends no identity at all. Mirrors
 * `is_quiet_end_row` in `src/kiro_crew/dashboard/state_parts/transcript_rows.py`.
 */
export const QUIET_END_TOOL = 'nothing_to_do'
export const QUIET_END_SERVER = 'kirocrew-core'
const absentOr = (v: unknown, want: string): boolean => v === undefined || v === null || v === '' || v === want
export const isQuietEndRow = (m: ChatMessage): boolean => {
  if (m.role !== 'tool') return false
  const meta = m.meta as { tool_name?: unknown; mcp_server?: unknown; ends_turn?: unknown } | undefined
  // A refused call carries no flag; a present identity half that names
  // something else refuses the row too.
  return meta?.ends_turn === true && absentOr(meta.tool_name, QUIET_END_TOOL) && absentOr(meta.mcp_server, QUIET_END_SERVER)
}

/**
 * A finished `nothing_to_do` call the gateway did NOT apply: a person opened
 * the turn, so the applier refused the quiet end, or the applier failed. Such a
 * row carries no `meta.ends_turn`, and its output is the applier's own result,
 * which starts with `Error` on both paths, while an applied call's output starts
 * with the quiet-end outcome line, ahead of the model's note. The identity is the
 * backend's halves when present, else the `@server/tool` title, and must name
 * both the tool and Kiro Crew's server, so a third-party tool of that name or a
 * row with no identity keeps the ordinary look.
 */
export const isRefusedQuietEnd = (row: { toolName: string; mcpServer: string; title: string; endsTurn: unknown; output: string }): boolean => {
  if (row.endsTurn === true || !/^Error\b/.test(row.output.trimStart())) return false
  const fromTitle = mcpIdentityFromTitle(row.title)
  return (row.toolName || fromTitle?.tool) === QUIET_END_TOOL && (row.mcpServer || fromTitle?.server) === QUIET_END_SERVER
}

/** `meta.kind` of the notice row an agent harness's advisory is shown as: text the
 *  harness sends in place of reply text, such as a hook's block reason. Mirrors
 *  `HARNESS_ADVISORY_KIND` in `src/kiro_crew/dashboard/system_notices.py`. */
export const HARNESS_ADVISORY_KIND = 'harness_advisory'
export const isHarnessAdvisoryRow = (m: ChatMessage): boolean =>
  m.role === 'notice' && (m.meta as { kind?: unknown } | undefined)?.kind === HARNESS_ADVISORY_KIND

export const selectTurnInterrupted = (state: RootState, slot?: string | null): boolean => {
  // `slot` is the session to ask about, the active one when omitted (see
  // `selectContinuable`); `selectSlotMessages` reads the active mirror for it.
  const key = slot ?? state.chat.activeSlot
  return lastTurnInterrupted(key ? selectSlotMessages(state, key) : state.chat.messages)
}

const lastTurnInterrupted = (msgs: readonly ChatMessage[]): boolean => {
  let sawTrailingError = false
  let sawCompactionResult = false
  let sawLaterTool = false
  // ts of the newest (first met) non-quiet-end tool row the scan passed; the
  // settle mark is accepted only when it names this row (a row's own ts, not
  // the provider's tool_call_id, which a provider may reuse).
  let sawNewestTool = false
  let newestToolTs = ''
  // A drained sub-agent completion (role `subagent`) opens a turn of its own,
  // so a refused-model card older than it settles only its own turn.
  let sawLaterOpener = false
  // A harness's advisory of the newest turn answers it as an assistant row does,
  // whichever side of an error row the runner landed it on.
  let sawAdvisory = false
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]
    // A deliberate Stop ENDS the turn; it does not interrupt it. This must be
    // tested before the user/assistant check, because pressing Stop before the
    // reply produced any text leaves `[user, stop_event]` — shape-identical to
    // "the gateway died before anything came back", which is what this scan
    // would otherwise read it as. Without this branch the same visible action
    // (pressing Stop) offered Resume or not depending purely on whether a
    // segment had flushed first, i.e. on invisible timing the user cannot
    // predict. The user chose to stop; the floor is theirs, so the composer
    // shows Send. Reached only for the NEWEST turn's terminator — an older stop
    // card deeper in history is never scanned, because a later user/inject/
    // assistant row returns first.
    if (isStopEvent(m)) return false
    if (m.role === 'subagent') sawLaterOpener = true
    // A quiet end (`nothing_to_do`) is the turn's deliberate ending too, when it
    // is the turn's last tool row (a later tool row means the model kept working
    // past it; mirrors `saw_later_tool` in state_parts/transcript_rows.py). When
    // the model kept working after it, the clean settle path
    // (`turn_settle._turn_settle_answer`) stamps `meta.quiet_end_settled` on this
    // row; that mark — not `meta.turn_end`, which `_mark_turn_end` writes on
    // every exit, a turn cut off by closing its chat included — is what says the
    // quiet end was the turn's real end; the mark also names the turn's newest
    // tool row (`quiet_end_settled_ts`: that row's own ts) and is accepted only
    // when that is the newest tool row this scan met. A newer opener, a
    // trailing error, or a mark on an older turn's row leaves the newer turn
    // interrupted. Mirrors `is_turn_interrupted` in state_parts/transcript_rows.py.
    if (isQuietEndRow(m)) {
      const quietMeta = m.meta as { quiet_end_settled?: unknown; quiet_end_settled_ts?: unknown } | undefined
      const settled =
        quietMeta?.quiet_end_settled === true &&
        !!newestToolTs &&
        quietMeta.quiet_end_settled_ts === newestToolTs
      if (!sawLaterTool || (settled && !sawLaterOpener && !sawTrailingError)) return false
    }
    else if (m.role === 'tool') {
      sawLaterTool = true
      if (!sawNewestTool) {
        sawNewestTool = true
        newestToolTs = typeof m.ts === 'string' ? m.ts : ''
      }
    }
    // The card a refused model's spent ladder ends on settles the turn, like a
    // Stop: Resume would send it to the same refused model again. Mirrors
    // `is_model_unavailable_row` in state_parts/transcript_rows.py.
    if (isModelUnavailable(m) && !sawLaterOpener) return false
    // A decision card's news is an error row (a Bot's chat draws no
    // notice row), but no turn ended in it. Mirrors `is_turn_interrupted`.
    if (m.role === 'error' && m.meta?.notice === 'decision_card_save_failed') continue
    if (m.role === 'error') { sawTrailingError = true; continue }
    // An inject row that DISPATCHED a turn (a queued continuation, a recovery,
    // a synthesis, a cron prompt) opens it exactly as a user row does, so one
    // with no reply after it is an interruption -- and an OLDER Stop card
    // behind it must not be reached and mask it. Only the structurally tagged
    // kinds qualify: a `/note` breadcrumb, a Stop-hook halt card or a refusal
    // notice is appended as `inject` too but ran nothing, and offering Resume
    // on a deliberately halted run would be wrong. Decided before
    // CONTINUE_SCAN_SKIP, where `inject` stays for the selectors that look
    // through continuations to the prior user floor. Mirrors
    // `is_turn_interrupted` in `dashboard/state_parts/transcript_rows.py`.
    if (m.role === 'inject' && m.content && TURN_INJECT_KINDS.has((m.meta as { injectKind?: unknown } | undefined)?.injectKind)) return sawAdvisory ? sawTrailingError : true
    // A monitor loop's cycle row always dispatches a turn; unanswered, it is
    // the same shape as an unanswered user row. Decided before the skip set,
    // where `nudge` stays for the selectors that look through it.
    if (m.role === 'nudge' && m.content) return sawAdvisory ? sawTrailingError : true
    if (isHarnessAdvisoryRow(m) && m.content) { sawAdvisory = true; continue }
    if (CONTINUE_SCAN_SKIP.has(m.role)) continue
    if ((m.role === 'user' || m.role === 'assistant') && m.content) {
      const meta = m.meta as { kind?: string; notice?: string } | undefined
      if (m.role === 'assistant' && isSystemNoticeKind(meta?.kind)) {
        // Remember a compaction RESULT row on the newest turn; whether it
        // completes the turn depends on the user row it leads back to. The
        // recycle and stuck-turn notices borrow `kind="compaction"` and mark
        // themselves with `meta.notice`; they report no compaction, so they
        // must not complete one.
        if (meta?.kind === 'compaction' && !meta?.notice) sawCompactionResult = true
        continue
      }
      if (isGatewaySubagentCard(m)) continue
      if (m.role !== 'user') return sawTrailingError
      // A user row still carrying `meta.optimistic` is the composer's own
      // bubble, minted at send time and cleared only by the send's receipt
      // (`confirmOptimisticSend`) or a correlated echo. Until then nothing
      // proves the server ever received the text -- a POST that hit the
      // transport deadline before leaving the browser draws exactly this row --
      // so no turn was opened and none was interrupted. Reading it as one
      // offers a Resume whose bare continue runs against a transcript that
      // never held the message, and the agent answers the request before it.
      // An error row behind it is the send's own failure, not a reply that
      // died, so it does not revive the verdict. This branch is invisible to
      // the `is_turn_interrupted` mirror by construction: the flag is minted
      // client-side and never sent, so no transcript the server can produce
      // carries a row for it to read, and the two cannot disagree.
      if (m.meta?.optimistic) return false
      if (sawAdvisory) return sawTrailingError
      // A `/compact` answered by its compaction notice is a FINISHED turn --
      // unless an error row trails the notice, the same evidence the
      // plain-assistant branch honors. First-whitespace-token match using
      // PYTHON's whitespace set (the backend rule is `content.split()`, and
      // JS `\s` / `trim()` disagree with it on U+FEFF and U+0085), so the two
      // mirrors cannot split the same content differently.
      if (sawCompactionResult && firstPythonToken(m.content) === '/compact') return sawTrailingError
      return true
    }
  }
  // Ran off the start of the loaded window with no conversational row: a long
  // turn can push its opener and reply into the frozen prefix, leaving only
  // tool rows here. A trailing error row is still the evidence the assistant
  // branch honors, so it decides the same way.
  return sawTrailingError
}

/** `meta.kind` of the row a restart or a close leaves under the turn it cut. */
const CUT_KINDS: ReadonlySet<unknown> = new Set(['gateway_restart_interruption', 'chat_close_interruption'])
/** Inject kinds a schedule or a program outside the chat sends. */
const WAKE_INJECT_KINDS: ReadonlySet<unknown> = new Set<InjectKind>(['cron', 'webhook', 'resource'])

/** Inject kinds that go on with the turn above them. */
const RESUME_INJECT_KINDS: ReadonlySet<unknown> = new Set<InjectKind>(['recovery', 'user_replay'])

/** Whether `m` opened a turn no person asked for: a wake-up the chat set for itself
 *  (its inbox ids begin with `sch_`, `schq_` or `schp_`) or a program's message. */
const isWakeRow = (m: ChatMessage): boolean => {
  const meta = m.meta as { injectKind?: unknown; inboxDeliveryId?: unknown } | undefined
  if (!m.content) return false
  if (m.role === 'inject') return WAKE_INJECT_KINDS.has(meta?.injectKind)
  const ids = [meta?.inboxDeliveryId].flat()
  return m.role === 'user' && ids.every(id => typeof id === 'string' && /^sch[qp]?_/.test(id))
}

/** Whether only wake-ups followed a turn that a restart cut: that turn still waits for
 *  Resume, although the newest turn is finished. Mirrors `cut_turn_end` in
 *  `src/kiro_crew/dashboard/cut_turn.py`, which says what is passed and what ends the walk. */
export const cutTurnBelowWakes = (msgs: readonly ChatMessage[]): boolean => {
  let woken = false, cut = false, settled = false, upto = msgs.length
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]
    const meta = m.meta as Record<string, unknown> | undefined
    if (m.role === 'error') cut ||= woken && !settled && CUT_KINDS.has(meta?.kind)
    else if (isWakeRow(m)) { woken = true; cut = settled = false; upto = i }
    else if (m.role === 'user' || m.role === 'nudge' || m.role === 'subagent' || isStopEvent(m)) return cut
    else if (m.role === 'inject' && RESUME_INJECT_KINDS.has(meta?.injectKind)) {
      if (cut || lastTurnInterrupted(msgs.slice(i, upto))) continue
      // Without a mark it went on with the turn right above it, which can be a wake-up.
      if (meta?.cutTurn) return false
      settled = true
    }
    else if (m.role === 'inject' && TURN_INJECT_KINDS.has(meta?.injectKind)) return cut
  }
  return cut
}

const turnAwaitsResume = (state: RootState, slot?: string | null): boolean => {
  if (selectTurnInterrupted(state, slot)) return true
  const key = slot ?? state.chat.activeSlot
  return cutTurnBelowWakes(key ? selectSlotMessages(state, key) : state.chat.messages)
}

/**
 * Whether the composer may offer Resume for `slot`: the transcript shows an
 * interruption (`selectTurnInterrupted`, or `cutTurnBelowWakes`) AND the gateway
 * does not say otherwise. The `slots` row carries the gateway's own reading, `interrupted`,
 * worked out by the same two readings over the server transcript. An idle row
 * that says `interrupted: false` means the turn handed the floor back, so a tab
 * whose transcript still ends on the user's row has missed the rows that
 * answered it. Offering Resume there would rerun a turn that finished. A row
 * that is running, has no `interrupted` field (an older gateway), or is not in
 * the list leaves the transcript's reading as it was.
 */
export const selectResumeInterrupted = (state: RootState, slot?: string | null): boolean => {
  if (!turnAwaitsResume(state, slot)) return false
  const row = slotRowByKey(state.dashboard.slots, slot ?? state.chat.activeSlot)
  return !(row && row.running === false && row.interrupted === false)
}

/**
 * True while the newest send in the active transcript is a plain-send bubble
 * whose receipt never came (`meta.deliveryUnconfirmed`, stamped by
 * `markSendUnconfirmed` on `response-late`).
 *
 * Gates the footer's plain running indicator. The send did start a local turn,
 * so `slotRunning` is true and "Thinking…" would draw directly under a bubble
 * that says "Delivery pending…" over a notice that says the delivery is not
 * confirmed -- the UI claiming the agent is working on a message nothing proves
 * it received. Keyed on the deadline MARK, never on `optimistic` alone: the
 * flag is also true for the ordinary in-flight second before a receipt, and
 * hiding the indicator there would make every send flicker.
 *
 * Reads the same tail `selectTurnInterrupted` reads, with the same skips and
 * the same terminators, so the two never disagree about which row is newest:
 * the WARN notice under the bubble and the roles in `CONTINUE_SCAN_SKIP` are
 * looked through; a Stop card, a dispatching inject row or a nudge row ends the
 * walk (each means the agent is, or was, visibly at work on something else, and
 * the indicator is theirs); the first user or assistant row decides. The
 * error/compaction bookkeeping that selector carries has no bearing on a
 * boolean about the bubble, so this walk does not repeat it.
 *
 * Client-local by construction, like the mark: nothing the server sends can
 * carry it, and both confirmation doors (`confirmOptimisticSend`, the echo
 * reconcile) clear it, so the indicator returns on its own.
 */
export const selectTrailingSendUnconfirmed = (state: RootState): boolean => {
  const msgs = state.chat.messages
  let sawLaterTool = false
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]
    if (isStopEvent(m)) return false
    // A quiet end (`nothing_to_do`) is the turn's deliberate ending too, when it
    // is the turn's last tool row (a later tool row means the model kept working
    // past it; mirrors `saw_later_tool` in state_parts/transcript_rows.py).
    if (isQuietEndRow(m)) { if (!sawLaterTool) return false }
    else if (m.role === 'tool') sawLaterTool = true
    if (m.role === 'inject' && m.content && TURN_INJECT_KINDS.has((m.meta as { injectKind?: unknown } | undefined)?.injectKind)) return false
    if (m.role === 'nudge' && m.content) return false
    if (CONTINUE_SCAN_SKIP.has(m.role)) continue
    if ((m.role === 'user' || m.role === 'assistant') && m.content) {
      if (m.role === 'assistant' && isSystemNoticeKind((m.meta as { kind?: string } | undefined)?.kind)) continue
      if (isGatewaySubagentCard(m)) continue
      return m.role === 'user' && !!m.meta?.deliveryUnconfirmed
    }
  }
  return false
}
