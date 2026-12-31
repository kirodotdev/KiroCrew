import type { ChatMessage } from '../../types'
import type { DisplayItem, TurnItem } from './types'
import { isSubagentCompletionMessage } from '../../lib/subagentCompletion'
import { isNoteRow } from '../../lib/noteContract'
import { isStopEvent, stopCardStoppedTurn } from '../../lib/stopEvent'
import { isSystemNoticeRow } from '../../lib/systemNotice'
import { injectOpensTurn } from './RecoveryCard'
import { liveWakeStart, wakeOrigin, wakeTurnStartingAt, type LiveWake, type WakeOrigin } from './backgroundTasks/wakeRows'

/** The role a call's MCP App is drawn under in a crewmate's chat
 *  (`crewmateLiveCards`). `ChatMessageList` keeps such a row out of every turn
 *  block: moving it into one remounts the iframe, which reloads the app. */
export const CREWMATE_MCP_APP_ROLE = 'crewmate_mcp_app'

/** Roles that fold into a collapsible group in the turn view. Thinking is NOT
 *  here: it carries real content and renders as its own standalone block (a
 *  content-bearing reasoning trace), so grouping it into the "N tool calls"
 *  collapsible would bury and mislabel it. */
export const GROUPABLE = new Set(['permission'])

/**
 * The reasoning roles, and what "content-bearing reasoning" means. These are
 * THE single definition of the classification, shared by every display-layer
 * site that acts on it:
 *
 *  - the wrap gate below (`contentThinkingCount` via `isReasoningBurst`, which
 *    decides when a batch is routed into a {kind:'turn'} wrapper),
 *  - the per-turn fold that gate feeds (`mergeTurnThinking` in TurnBlock.tsx,
 *    which folds a turn's bursts into one hoisted row),
 *  - ChatPage's `renderMessage` (content-bearing → ThinkingBlock, empty
 *    placeholder → nothing, via `hasReasoningContent` + `isReasoningRole`),
 *  - the shared-transcript registry entry (`transcriptRenderers.tsx`, whose
 *    `roles` key and render guard both derive from here).
 *
 * These sites used to keep hand-written copies of the same condition; any
 * future refinement (a new reasoning role, a whitespace guard, a meta flag)
 * must happen HERE so the wrap threshold, the fold, and the row renderers can
 * never drift apart — that drift is exactly how the duplicate
 * "Thought process" rows of #6376 would regrow. (The store's burst-lifecycle
 * mechanics in chatSlice are a different concern — they manage streaming
 * placeholders, not display classification — and deliberately stay separate.)
 */
export const REASONING_ROLES = ['thinking'] as const

const REASONING_ROLE_SET: ReadonlySet<string> = new Set(REASONING_ROLES)

/** Is this message a reasoning trace (regardless of whether it has content)?
 *  Structurally typed so raw-snapshot (wire-shape) surfaces can reuse it. */
export const isReasoningRole = (msg: { role: string }): boolean =>
  REASONING_ROLE_SET.has(msg.role)

/** A content-bearing reasoning message; empty placeholders render nothing and never count. */
export const hasReasoningContent = (msg: { role: string; content: string }): boolean =>
  isReasoningRole(msg) && !!msg.content

/** Item-level form of {@link hasReasoningContent} for TurnItem scans. */
export const isReasoningBurst = (t: TurnItem): t is Extract<TurnItem, { kind: 'single' }> =>
  t.kind === 'single' && hasReasoningContent(t.msg)

/**
 * Roles that OPEN a turn, and are therefore the rows a reader can be anchored to.
 *
 * `nudge` and `subagent` are machine-injected but they ARE the thing that started
 * the turn below them, so the grouping treats them as openers: each cycle of a
 * babysit loop, each drained fan-out completion, folds into its own turn.
 *
 * The pinned-prompt banner is deliberately NOT derived from this set. It admits
 * only what the human typed (`isPrompt` in `utils/pinnedPrompt.ts`): a machine
 * opener taking the band on every loop cycle was the defect that decoupled them.
 * Grouping and pinning answer different questions — "where does this turn start"
 * versus "what did I ask" — so the two lists are allowed to differ here.
 *
 * Mirrored by `_TURN_OPENER_ROLES` in `src/kiro_crew/dashboard/chat_handlers.py`
 * (the stop-card same-turn reuse boundary, #9556) — keep the two in agreement.
 */
export const TURN_OPENER_ROLES = new Set(['user', 'nudge', 'subagent'])

/**
 * Whether a row starts a turn in the grouping: an opener role, or an `inject`
 * row whose kind dispatched a turn of its own (`injectOpensTurn`: a cron
 * delivery, an app message, an automation notice, a synthesis).
 *
 * A session driven by cron deliveries has no `user` rows between its turns.
 * Without the inject branch, every row after its last typed prompt is one turn
 * item, and the virtualizer mounts that item whole: thousands of rows in one
 * commit on a long-running patrol session.
 *
 * A `recovery` or `user_replay` inject continues the turn above it, and an
 * unstamped inject (a note, a hook or policy notice) dispatches nothing, so
 * neither opens a turn here.
 *
 * Mirrored by `_orphan_in_current_turn` in
 * `src/kiro_crew/dashboard/chat_handlers.py` (`_TURN_OPENER_ROLES` plus
 * `TURN_OPENING_INJECT_KINDS`).
 */
export const opensDisplayTurn = (msg: ChatMessage): boolean =>
  TURN_OPENER_ROLES.has(msg.role) || injectOpensTurn(msg)

/**
 * A row that starts the next run turn. A steer (`meta.steer`, whatever its
 * role: a typed one or a wake steered in) belongs to the turn already running.
 * So does a parked send: drawn as a bubble (`withQueuedAsBubbles`), or written
 * at send time with `queuedEntryId` while the running turn goes on below it.
 * The parked turn starts once the running one ends (`isTurnEnd`).
 */
export const opensRunTurn = (msg: ChatMessage): boolean =>
  opensDisplayTurn(msg) && !msg.meta?.steer && !msg.meta?.queuedBubble && !msg.meta?.queuedEntryId

/**
 * A steer the turn never took, whose own queued turn has since written a fresh
 * row with the same text (`steerState: 'superseded'`, see `chat_delivery.py`).
 * The row stays in the transcript for history; drawing it would show the
 * message twice. A `user` row is a person's or a peer's steer, and a `nudge`
 * row is an automation steer (a work-ledger wake).
 */
export function isSupersededSteerRow(m: ChatMessage): boolean {
  const meta = m.meta as { steer?: unknown; steerState?: unknown } | undefined
  return (m.role === 'user' || m.role === 'nudge') && meta?.steer === true && meta.steerState === 'superseded'
}

/**
 * A resource-steer `nudge` row the running turn never took: `requeued`,
 * `retracted` or `superseded`. A requeued wake has its own queue card and, if it
 * drains, its own `inject` row; one cancelled, dropped by containment or the
 * stale-wake sweep, or cleared by a Force Stop never runs at all. Either way this
 * row stands for nothing, so it is hidden by its state, whichever path left it
 * (a requeued wake waiting to drain is shown by its queue card meanwhile).
 * A `user` row and a loop's steer keep their own rules.
 */
const UNDRAWN_RESOURCE_STEER_STATES = new Set(['requeued', 'retracted', 'superseded'])

export function isDroppedResourceSteerRow(m: ChatMessage): boolean {
  const meta = m.meta as { steer?: unknown; steerState?: unknown } | undefined
  return (
    m.role === 'nudge' &&
    meta?.steer === true &&
    typeof meta.steerState === 'string' &&
    UNDRAWN_RESOURCE_STEER_STATES.has(meta.steerState) &&
    // Live, a requeued row stays until its `inject` row supersedes it (client-only
    // `awaitingInject`), so it turns into that row rather than leave a gap.
    !(meta.steerState === 'requeued' && (m.meta as Record<string, unknown>).awaitingInject === true) &&
    // A superseded row naming its successor follows `supersededSuccessorIdx`, so
    // a view that cuts the successor off still draws the only copy it has.
    !(meta.steerState === 'superseded' && (m.meta as Record<string, unknown>).supersededBy) &&
    isResourceSteerNudge(m)
  )
}

/** Whether the given nudge row is a resource steer (loop_id starts with 'resource:'). */
export function isResourceSteerNudge(m: ChatMessage): boolean {
  const meta = m.meta as { nudge?: { loop_id?: string } } | undefined
  const loopId = meta?.nudge?.loop_id
  return typeof loopId === 'string' && loopId.startsWith('resource:')
}

/** Whether the given inject row is a resource wake (injectKind === 'resource'). */
function isResourceInject(m: ChatMessage): boolean {
  const meta = m.meta as { injectKind?: string } | undefined
  return m.role === 'inject' && meta?.injectKind === 'resource'
}

/** Steer states of a resource steer whose wake may still show somewhere else:
 *  waiting for the turn (`written`), or left for its own turn (`requeued`, then
 *  `superseded` once that turn's row lands). A taken (`consumed`) steer has no
 *  later place. */
const RESOURCE_STEER_IN_TRANSIT = new Set(['written', 'requeued', 'superseded'])

/**
 * The `mid` of the resource-steer row a wake with this text came from: the
 * nearest row before `end` with the same text, when it is a resource steer still
 * in transit. A resource `inject` row with the same text met first already
 * drained that steer (or a queued twin), so the scan stops there.
 */
export function resourceSteerRowMid(messages: readonly ChatMessage[], end: number, content: string): string | undefined {
  for (let i = Math.min(end, messages.length) - 1; i >= 0; i--) {
    const m = messages[i]
    if (m.content !== content) continue
    if (isResourceInject(m)) return undefined
    if (m.role !== 'nudge' || !isResourceSteerNudge(m)) continue
    const meta = m.meta as { steer?: unknown; steerState?: unknown; mid?: unknown } | undefined
    if (meta?.steer !== true || typeof meta.steerState !== 'string' || !RESOURCE_STEER_IN_TRANSIT.has(meta.steerState)) return undefined
    return typeof meta.mid === 'string' && meta.mid ? meta.mid : undefined
  }
  return undefined
}

/**
 * The Framer Motion `layoutId` one steered resource wake keeps in the two places
 * it shows when the turn ends without taking it: its steer row (`nudge`) and the
 * `inject` row it drains as, in the same transcript. Keyed by the steer row's
 * own `mid`, so the row turns into the `inject` row as one element, and a later
 * wake of the same subscription (the same text) has its own row and so its own
 * id. Undefined for every other row: a loop's steer, a person's message, a queue
 * card, a resource wake that was never steered.
 * `messages` and `idx` locate an `inject` row in its transcript.
 */
export function resourceWakeLayoutId(m: ChatMessage, messages?: readonly ChatMessage[], idx?: number): string | undefined {
  const meta = m.meta as Record<string, unknown> | undefined
  let mid: unknown
  if (m.role === 'nudge' && meta?.steer === true && isResourceSteerNudge(m)) mid = meta.mid
  else if (isResourceInject(m) && messages && idx !== undefined) mid = resourceSteerRowMid(messages, idx, m.content)
  return typeof mid === 'string' && mid ? `resource-wake-${mid}` : undefined
}

/**
 * The index of the row drawn in place of the superseded steer at `idx`, or -1
 * when that row is not in `messages`.
 *
 * The server names the successor by `meta.supersededBy` (its `mid`,
 * `superseded_steer._retire_superseded_steer_row`). An ID match also requires a
 * non-steer row with the superseded row's own role and the same text. A caller
 * can supply `mid`, and a fork can copy `supersededBy`. These checks prevent an
 * unrelated row from replacing the copied steer: a `user` row never takes a
 * `nudge` steer's place, and a `nudge` row never takes a `user` steer's place.
 * Rows that fail the checks do not stop the scan.
 *
 * **Exception for resource wakes:** a superseded `nudge` row that is a resource
 * steer (`meta.nudge.loop_id` starts with `resource:`) may be hidden by an
 * `inject` row with `meta.injectKind === 'resource'` and the same text. This
 * covers the normal drain path where a steered resource wake requeues as a
 * `resource_wake` entry and drains as an `inject` row.
 *
 * In a live tab the successor of a `user` steer is the row `queue_pop`
 * rebuilt. It has no `mid` until a refresh, so the fallback is the first later
 * non-steer row with the same role, no `mid` and the same text. The server
 * supersedes a row only when the drained text equals it.
 */
export function supersededSuccessorIdx(messages: ChatMessage[], idx: number): number {
  const row = messages[idx]
  if (!row || !isSupersededSteerRow(row)) return -1
  const next = (row.meta as Record<string, unknown> | undefined)?.supersededBy
  if (typeof next !== 'string' || !next) return -1
  const isResourceNudge = row.role === 'nudge' && isResourceSteerNudge(row)
  // First pass: exact mid match with role pairing
  for (let i = idx + 1; i < messages.length; i++) {
    const m = messages[i]
    const meta = m.meta as Record<string, unknown> | undefined
    // Same-role match (original rule)
    if (m.role === row.role && !meta?.steer && meta?.mid === next && m.content === row.content) return i
    // Resource nudge -> inject pairing: a resource steer's successor may be an
    // inject row with injectKind 'resource' and the same text
    if (isResourceNudge && isResourceInject(m) && meta?.mid === next && m.content === row.content) return i
  }
  // Second pass: no mid, same content (live tab before refresh)
  for (let i = idx + 1; i < messages.length; i++) {
    const m = messages[i]
    const meta = m.meta as Record<string, unknown> | undefined
    if (m.role === row.role && !meta?.steer && !meta?.mid && m.content === row.content) return i
    if (isResourceNudge && isResourceInject(m) && !meta?.mid && m.content === row.content) return i
  }
  return -1
}

/**
 * Whether the row at `idx` is left undrawn: a superseded steer whose successor
 * is in the same list, or a dropped resource steer that has none. The successor
 * always comes later, so any view that cuts it off (a fork made above it, a
 * bounded page) still draws the old row, the only copy of the text in that view.
 */
export function isHiddenSupersededSteer(messages: ChatMessage[], idx: number): boolean {
  const row = messages[idx]
  if (row && isDroppedResourceSteerRow(row)) return true
  if (row && isAwaitingResourceSteerRow(row) && drainedAsInject(messages, idx)) return true
  return supersededSuccessorIdx(messages, idx) >= 0
}

/** A live requeued resource steer row still drawn while its wake drains
 *  (client-only `awaitingInject`, `sseChatMessagePatchByTs`). */
function isAwaitingResourceSteerRow(m: ChatMessage): boolean {
  const meta = m.meta as Record<string, unknown> | undefined
  return m.role === 'nudge' && meta?.steerState === 'requeued' && meta.awaitingInject === true && isResourceSteerNudge(m)
}

/** Whether a later resource `inject` row in `messages` is the one the steer row
 *  at `idx` drained as: its row leaves in the same render the `inject` row comes
 *  in, so the shared `layoutId` draws one element changing. */
function drainedAsInject(messages: ChatMessage[], idx: number): boolean {
  const row = messages[idx]
  const mid = (row.meta as Record<string, unknown> | undefined)?.mid
  if (typeof mid !== 'string' || !mid) return false
  for (let i = idx + 1; i < messages.length; i++) {
    const m = messages[i]
    if (isResourceInject(m) && m.content === row.content) return resourceSteerRowMid(messages, i, m.content) === mid
  }
  return false
}

/**
 * The synthesis injection that closes a sub-agent fan-out.
 *
 * `_run_pending_synthesis` (chat_turn/queue_cycle.py) appends this row before dispatching
 * the one turn that folds every sub-agent's result into a single answer, and
 * stamps `meta.injectKind = 'synthesis'` on it. Its presence is therefore proof
 * that everything the agent emitted since the user's prompt was INTERIM: the
 * per-completion summaries the synthesis turn is about to restate.
 *
 * Keyed on the meta, not on the prompt's text: the prose is a backend constant
 * that may be reworded, the meta key is a wire contract.
 */
export const isSynthesisInjection = (msg: ChatMessage): boolean =>
  msg.role === 'inject' &&
  (msg.meta as Record<string, unknown> | undefined)?.injectKind === 'synthesis'

/**
 * The row a turn that ENDED carries its per-turn stats on: its last
 * assistant-role row for a completed turn (`_attach_turn_stats`), the newest
 * reply the runner recorded for any other end (`_persist_partial_reply`,
 * chat_turn/turn_reply_seams.py).
 *
 * This is how the region walk finds where a synthesis turn ENDED. A synthesis
 * row opens a turn whose answer is real, user-facing content no later synthesis
 * restates, so that answer must stay outside every later fold — but the rows
 * after it, which belong to the NEXT wave, are interim work that should fold.
 * Nothing else in the display layer marks a turn boundary: the runner's
 * `chat_segment` finalize is a live wire event, not a property of a persisted
 * row, so a reload has only this meta to go on.
 *
 * A turn that produced no assistant message carries no stats, and neither does
 * an answer still streaming. Both are handled by the caller degrading to the
 * previous behaviour (leave the region unfolded) rather than guessing a
 * boundary, because a wrong guess hides an answer behind a toggle that promises
 * a repeat below. A reply an error cut short DOES carry stats (the runner stamps
 * every turn end), so where a `recovery` inject resumes that turn the answer
 * runs on past it: see `answerEndIndex`.
 */
export const isTurnEnd = (msg: ChatMessage): boolean =>
  msg.role === 'assistant' &&
  !!(msg.meta as Record<string, unknown> | undefined)?.turn_stats

/** How a row ends a run turn. `final`: the row the gateway marked as the turn's last,
 *  whatever its kind (`meta.turn_end`, `_mark_turn_end`), or a Stop that ended it; nothing
 *  takes that turn up again. `resumable`: a reply with its footer and no mark, which a
 *  `recovery` below it still resumes. Null for any other row. An error row alone says
 *  nothing: one is also written while a turn goes on (a call the host declined), before
 *  the turn is taken up again (a lost connection), and by the page itself (a message that
 *  was not sent). */
export const endsRunTurn = (msg: ChatMessage): 'final' | 'resumable' | null =>
  msg.meta?.turn_end === true || (isStopEvent(msg) && stopCardStoppedTurn(msg.meta)) ? 'final' : isTurnEnd(msg) ? 'resumable' : null

/** Whether *msg* is the first row of a turn the agent started on its own: its
 *  `meta.origin` is `{kind: 'agent', turn_start: true}` (`chat_turn/agent_started.py`). */
export function opensAgentTurn(msg: ChatMessage | undefined): boolean {
  const origin = (msg?.meta as Record<string, unknown> | undefined)?.origin as Record<string, unknown> | undefined
  return typeof origin === 'object' && origin !== null && origin.kind === 'agent' && origin.turn_start === true
}

/** Whether *item* begins with the first row of a turn the agent started (`opensAgentTurn`). */
export const itemOpensAgentTurn = (item: TurnItem): boolean =>
  opensAgentTurn(item.kind === 'single' ? item.msg : item.msgs[0])

/** A `recovery` inject: the runner resuming the SAME turn after it ended
 *  abnormally (`build_recovery_requeue`), not a prompt of its own. */
export const isRecoveryInjection = (msg: ChatMessage): boolean =>
  msg.role === 'inject' &&
  (msg.meta as Record<string, unknown> | undefined)?.injectKind === 'recovery'

/** A row that reports on the turn above it rather than starting anything: an
 *  error card, or a system notice (`isSystemNoticeRow`: a compaction or
 *  session-reload status row, written under the assistant role). */
export const isTurnStatusRow = (msg: ChatMessage): boolean =>
  msg.role === 'error' || isSystemNoticeRow(msg)

/** Whether *item*'s last row ends the run turn it is in (`endsRunTurn`). */
export const itemEndsRunTurn = (item: TurnItem): boolean =>
  endsRunTurn(item.kind === 'single' ? item.msg : item.msgs[item.msgs.length - 1]) !== null

/** Whether *item* still belongs to a turn whose last row is above it: a card that
 *  reports on that turn, or the `recovery` that takes it up again. */
export const itemStaysWithEndedTurn = (item: TurnItem): boolean =>
  item.kind === 'single' && (isTurnStatusRow(item.msg) || isRecoveryInjection(item.msg))

/** Whether *item* is a person's prompt drawn on its own, with no row of its turn below it yet. */
export const isUnansweredPrompt = (item: DisplayItem | undefined): boolean =>
  item?.kind === 'single' && item.msg.role === 'user'

/** An assistant-role envelope another writer appends into the window while a
 *  turn runs: a workflow result (`kind` `workflow_result`) or a sub-agent
 *  completion. The runner never records one as its reply, so after a stamped
 *  answer it is neither the next reply nor the answer's end. */
export const isEnvelopeRow = (msg: ChatMessage): boolean =>
  msg.role === 'assistant' &&
  ((msg.kind ?? (msg.meta?.kind as string | undefined)) === 'workflow_result' ||
    isSubagentCompletionMessage(msg))

/**
 * Index in `items` of the row that ends a synthesis answer, or -1 when it cannot
 * be located. A stamped reply ends the answer, and so does an error card or a
 * system notice drawn after it before any other reply: it reports on the turn
 * that wrote the answer, as the rows between them belong to it. Another
 * writer's envelope in between is passed over. When the first reply-or-inject
 * row after that is a `recovery` inject, the turn was cut short and resumed, the
 * recovered remainder is still the answer, and the end is the next stamped
 * reply. A resumed answer with no stamped reply yet has no locatable end. The
 * runner's own status lines (an approval that timed out unattended, an agent
 * switch) carry no marker, so one after the stamped answer reads as the next
 * reply.
 */
function answerEndIndex(items: readonly TurnItem[]): number {
  let end = -1
  let resumed = false
  for (let k = 0; k < items.length; k++) {
    const t = items[k]
    if (t.kind !== 'single') continue
    if (end < 0 || resumed) {
      if (isTurnEnd(t.msg)) { end = k; resumed = false }
      continue
    }
    if (isRecoveryInjection(t.msg)) { resumed = true; continue }
    if (isTurnStatusRow(t.msg)) { end = k; continue }
    if (isEnvelopeRow(t.msg)) continue
    if (t.msg.role === 'assistant' || t.msg.role === 'streaming' || t.msg.role === 'inject') return end
  }
  return resumed ? -1 : end
}

/**
 * An injected row that is NOT part of the fan-out, and whose presence therefore
 * disqualifies the region from being folded.
 *
 * The slot's queue is shared. While a wave is landing, the drain can deliver a
 * CRON notification (`injectKind: 'cron'`) — an unrelated prompt with its own
 * reply — or replay the USER'S OWN message verbatim when a turn emitted nothing
 * (`user_replay`, see `build_recovery_requeue`). A NOTE is the third case and it
 * carries no `injectKind` at all: notes are appended as `inject` with
 * `meta.noteSession` (`slot_buffers.py`, `chat_handlers.py`), so they are
 * recognised through the shared `isNoteRow` contract rather than by a kind — the
 * same predicate every other note consumer uses, and the reason a `cls`-only
 * check would not survive a reload.
 *
 * None of these is restated by the synthesis turn, so folding them behind
 * the fan-out toggle would hide content on the promise that something below
 * repeats it, which nothing does. An `mcp_app` row (an embedded MCP App's
 * ui/message delivery) is here for the same reason: the user's own click
 * landed it, and nothing in the fold repeats it. A `workflow` follow-up is the
 * same again: its answer is about a workflow run, not the fan-out; and so is a
 * `heartbeat` prompt, whose answer is about the heartbeat task. A `resource`
 * wake is a server-delivered turn about an outside change, not part of the
 * sub-agent work being folded; a `webhook` message is another program's turn.
 *
 * `recovery` is deliberately NOT here: a tool-stall recovery inside a fan-out is
 * a continuation of the very work being folded.
 */
const FOREIGN_INJECT_KINDS = new Set(['cron', 'user_replay', 'mcp_app', 'workflow', 'heartbeat', 'resource', 'subagent_health', 'terminal_run', 'card_result', 'approval_answered', 'webhook'])
const isForeignInjection = (msg: ChatMessage): boolean => {
  if (msg.role !== 'inject') return false
  if (isNoteRow(msg)) return true
  const kind = (msg.meta as Record<string, unknown> | undefined)?.injectKind
  return typeof kind === 'string' && FOREIGN_INJECT_KINDS.has(kind)
}

/**
 * A batch holding a tool call: the rows a turn's fold counts (TurnBlock's
 * `isTool` matches `single` tool rows only). Such a batch wraps as a turn
 * whatever its length, so a one-tool turn folds like a two-tool turn (#23017).
 * Shared with app-sdk `ChatMessageList`, which keeps its own grouping (its
 * groups hold reasoning, which must not count) but must wrap the same batches.
 */
export const hasToolStep = (items: TurnItem[]): boolean =>
  items.some(t => t.kind === 'single' && t.msg.role === 'tool')

export interface GroupedTurns {
  turns: DisplayItem[]
  /** Index into `turns` of the turn object produced by the TRAILING flush, or
   *  -1 when the trailing group did not collapse into a turn (it was spread as
   *  loose items instead, and so carries no `complete` flag). This is the only
   *  element whose `complete` value depends on whether the slot is still
   *  running. */
  trailingTurnIdx: number
}

/**
 * Collapse `turns[start..]` into ONE turn flagged `interim`.
 *
 * The region can hold both loose TurnItems (a batch too short to have been
 * wrapped) and already-wrapped turns (a completion opener splits the region
 * into several), so it is flattened back to a single item list. Flattening is
 * what makes the fold reliable: a short reply with no tool call is spread loose by `flushTurn`
 * and would otherwise have no TurnBlock to fold it.
 *
 * Always `complete: true` — a region is only folded once the synthesis row that
 * terminates it exists, which by definition is after the interim work finished.
 * The trailing (still-running) turn is never part of a folded region.
 */
function foldInterimRegion(turns: DisplayItem[], start: number): void {
  if (start >= turns.length) return
  const region = turns.splice(start)
  const items: TurnItem[] = []
  for (const d of region) {
    if (d.kind === 'turn') items.push(...d.items)
    else items.push(d)
  }
  if (items.length === 0) return
  turns.push({ kind: 'turn', items, complete: true, interim: true })
}

/**
 * Group a slot's messages into transcript display items.
 *
 * Split out of ChatPage for two reasons. It is pure and O(N) over the whole
 * message list, so it must be memoized on `messages` ALONE — bundling the
 * `slotRunning` flag into the same memo re-ran this entire pass on every turn
 * start/stop just to flip one boolean, and the resulting new identity cascaded
 * into the display-index maps and the virtualizer. And it decides what the user
 * actually sees, which makes it worth testing directly rather than through a
 * 4,000-line component.
 *
 * The trailing turn is always flushed as `complete: true`; the caller applies
 * the running state in O(1) via `trailingTurnIdx`.
 */
/** What the grouping may do beyond main's. */
export interface GroupOptions {
  /** The background-tasks preview is on: split a turn the agent started on its
   *  own from the turn above (see `agentTurnStarts`). Off, main's grouping. */
  backgroundTasks?: boolean
  /** The wake turn running now, as `background_wake_turn` announced it: its
   *  rows split off, divider included, before its first reply segment. */
  liveWake?: LiveWake | null
}

/**
 * The rows where a turn the agent started for a background task begins: the
 * first row of a turn whose reply names a background-task origin
 * (`wakeTurnStartingAt`). Only that positive sign splits: a reply carrying
 * `turn_stats` is no sign, since a stopped turn's stats land on its last reply
 * while its later tool rows still belong to it. Before the agent turn's first
 * reply arrives, *live* (`background_wake_turn`) is that sign for the rows
 * after the last reply.
 */
function agentTurnStarts(messages: ChatMessage[], liveWake: LiveWake | null): { at: number; origin: WakeOrigin | null }[] {
  const out: { at: number; origin: WakeOrigin | null }[] = []
  const live = liveWake ? { origin: liveWake.origin, start: liveWakeStart(messages, liveWake, opensRunTurn) } : null
  // From 0: a loaded history window can open inside an agent-started turn.
  for (let i = 0; i < messages.length; i++) {
    const origin = wakeTurnStartingAt(messages, i, live)
    if (origin) out.push({ at: markedWakeStart(messages, i), origin })
  }
  return out
}

/**
 * Where the background-task turn read as starting at row *i* starts by its own
 * mark. The start is read from the turn's reply alone, so it is the first row
 * after the reply before it. A turn that wrote only tool rows leaves no reply,
 * so its rows fall in that span too: the last row marked as opening an agent
 * turn (`opensAgentTurn`) up to the reply is the replying turn's first row.
 * Rows saved before turns were marked carry no mark and keep *i*.
 */
function markedWakeStart(messages: ChatMessage[], i: number): number {
  let at = i
  for (let k = i; k < messages.length; k++) {
    const m = messages[k]
    if (opensAgentTurn(m)) at = k
    if (m.role === 'user') return i
    if (m.role === 'assistant' && !isSystemNoticeRow(m)) return wakeOrigin(m) ? at : i
  }
  return i
}

export function groupDisplayItems(messages: ChatMessage[], opts: GroupOptions = {}): GroupedTurns {
  // Phase 1: build raw items (singles + groups)
  const raw: TurnItem[] = []
  let group: ChatMessage[] = [], groupStart = 0
  // A skipped row that opened an agent-started turn hands that to the next shown row.
  const carriedOpeners = new Set<TurnItem>()
  let carryOpener = false
  for (let i = 0; i < messages.length; i++) {
    // Permission messages handled by pinned ApprovalBar — skip entirely
    if (messages[i].role === 'permission') continue
    // A sub-agent completion the card cannot parse stays internal: the LLM sees
    // it, the user does not. One it CAN parse renders as a compact outcome row,
    // which is the only scrollback record that a wave's results arrived.
    if (messages[i].role === 'subagent' && !isSubagentCompletionMessage(messages[i])) {
      carryOpener ||= opensAgentTurn(messages[i])
      continue
    }
    if (isHiddenSupersededSteer(messages, i)) { carryOpener ||= opensAgentTurn(messages[i]); continue }
    if (GROUPABLE.has(messages[i].role)) {
      if (!group.length) groupStart = i
      group.push(messages[i])
    } else {
      if (group.length) { raw.push({ kind: 'group', msgs: group, startIdx: groupStart }); group = [] }
      const item: TurnItem = { kind: 'single', msg: messages[i], idx: i }
      if (carryOpener) { carriedOpeners.add(item); carryOpener = false }
      raw.push(item)
    }
  }
  if (group.length) raw.push({ kind: 'group', msgs: group, startIdx: groupStart })

  // Phase 2: group into turns (user message → next user message).
  const turns: DisplayItem[] = []
  let turnItems: TurnItem[] = []
  // First index in `turns` after the last USER/nudge prompt — the start of the
  // region a synthesis injection retroactively folds as interim. A sub-agent
  // completion deliberately does NOT reset it: the completions, and the replies
  // the agent writes to each of them, ARE the interim work being folded.
  let regionStart = 0
  // Set when the open region also carries an injected row that the synthesis
  // turn will not restate (see isForeignInjection). Such a region is left
  // UNFOLDED — degrading to the pre-fold rendering is always safe, whereas
  // folding it would hide unrelated content behind the fan-out's toggle.
  let regionHasForeign = false
  // Set while the batch being accumulated still holds an un-flushed synthesis
  // ANSWER, which `settlePendingSynthesisAnswer` below splits off before any
  // later fold can reach it.
  let pendingSynthesisAnswer = false
  // The first row of each turn the agent started for a background task, and
  // the batch such a turn opens. That turn writes no prompt row, so without the
  // split its rows would join the turn above and fold with it.
  const wakeStarts = opts.backgroundTasks ? agentTurnStarts(messages, opts.liveWake ?? null) : []
  let nextWake = 0
  let lastEnd = -1
  let wakeBatch: { first: TurnItem; origin: WakeOrigin | null } | null = null
  const firstIdx = (it: TurnItem) => (it.kind === 'single' ? it.idx : it.startIdx)
  const lastIdx = (it: TurnItem) => (it.kind === 'single' ? it.idx : it.startIdx + it.msgs.length - 1)
  // Set while the open batch is a turn the agent started on its own.
  let agentTurnOpen = false
  // That turn opened right below a prompt with no answer yet, and has written its
  // last row. The prompt was sent while the turn ran and its row is written when it
  // is sent (`write_row_at_send`), so the rows after the turn's end are its answer.
  let promptAboveAgentTurn = false
  let agentTurnEnded = false
  const hasWorkingSteps = (items: TurnItem[]) =>
    items.some(t =>
      (t.kind === 'single' && (t.msg.role === 'tool' || t.msg.role === 'assistant' || t.msg.role === 'streaming')) ||
      t.kind === 'group'
    )
  // A batch that carries TWO OR MORE content-bearing reasoning bursts must be
  // wrapped as a {kind:'turn'}, even when it has no tool/assistant "working
  // steps" and even when it is short. The per-turn reasoning-burst dedup
  // (mergeTurnThinking in TurnBlock) — which folds a turn's many `thinking`
  // bursts into ONE row hoisted above the answer — runs ONLY on {kind:'turn'}
  // items. Left as loose singles (the else branch), each burst renders as its
  // own standalone "Thought process" row via ChatPage's renderMessage,
  // bypassing the dedup entirely: the duplicate-row wall of #6376. This bites a
  // reasoning-only trailing turn (a monitor/nudge cycle that has only emitted
  // reasoning so far) and any turn whose reasoning bursts land as a short/
  // answerless batch — and it became common because finer-grained models (e.g.
  // claude-opus-5) emit many small bursts per turn. The threshold is TWO: a
  // single burst renders as exactly one row whether loose or wrapped (nothing
  // to dedup), so wrapping it would only re-home it needlessly. `thinking` is
  // deliberately NOT counted in hasWorkingSteps (it is a reasoning trace, not a
  // working step that gates the "Worked through N steps" collapse), so this is
  // a separate predicate. Empty placeholder bursts do not count (they render
  // nothing, and mergeTurnThinking ignores them too).
  const contentThinkingCount = (items: TurnItem[]) =>
    items.reduce((n, t) => n + (isReasoningBurst(t) ? 1 : 0), 0)
  // A batch with a tool call wraps at ANY length (#23017). The `> 2` rule alone
  // spread a one-tool turn (tool + answer) loose, so it never got the
  // "1 tool call" fold a two-tool turn gets. Assistant-only batches keep the
  // length rule: a lone answer has no step to fold and must stay loose.
  // A turn the agent started wraps at any length too, so TurnBlock heads it with
  // its label even when it holds a single row.
  const flushTurn = (items: TurnItem[], complete: boolean, agentStarted = false) => {
    // A turn the agent started for a background task is always its own turn
    // object, however short, so its divider has one place to be drawn.
    if (wakeBatch && items[0] === wakeBatch.first) {
      const origin = wakeBatch.origin
      wakeBatch = null
      if (origin) {
        turns.push({ kind: 'turn', items, complete, wake: origin, ...(agentStarted ? { agentStarted: true } : {}) })
        return
      }
    }
    if (agentStarted) {
      turns.push({ kind: 'turn', items, complete, agentStarted: true })
    } else if (hasToolStep(items) || (hasWorkingSteps(items) && items.length > 2) || contentThinkingCount(items) >= 2) {
      turns.push({ kind: 'turn', items, complete })
    } else {
      turns.push(...items)
    }
  }
  /**
   * Settle an un-flushed synthesis ANSWER sitting at the head of the open batch.
   *
   * A synthesis row opens a turn whose answer is real, user-facing content that
   * no later synthesis restates, so it must never end up inside a later wave's
   * fold. Splitting it off at its turn boundary and re-anchoring the region
   * behind it is what lets the rows AFTER it — the next wave's interim work —
   * fold normally.
   *
   * Called at EVERY flush site that can be holding such an answer: the synthesis
   * branch, and the `subagent` turn-opener a queue-drained completion arrives
   * as. Missing the second one let the next synthesis mistake that wave's own
   * per-completion reply for the answer boundary and leave the wave unfolded.
   *
   * With no locatable turn end the answer cannot be separated, so the region is
   * marked foreign and degrades to UNFOLDED — the pre-fix rendering. Showing
   * interim prose is a cosmetic cost; hiding an answer behind a toggle that
   * promises a repeat below is a correctness one.
   */
  const settlePendingSynthesisAnswer = () => {
    if (!pendingSynthesisAnswer) return
    const end = answerEndIndex(turnItems)
    if (end >= 0) {
      flushTurn(turnItems.slice(0, end + 1), true)
      turnItems = turnItems.slice(end + 1)
      regionStart = turns.length
      // A fresh region starts after the answer, so a foreign row that
      // disqualified the PREVIOUS one must not disqualify this one too —
      // otherwise one cron reply in wave 1 suppresses every later wave's fold.
      // RE-DERIVED, never simply cleared: the retained batch can itself hold the
      // foreign row the old flag was set for (a cron drained AFTER the answer),
      // and clearing on that would fold an unrelated prompt's reply behind the
      // fan-out toggle — the exact outcome the foreign guard exists to prevent.
      // A foreign row arriving later still raises the flag on its own.
      regionHasForeign = turnItems.some(t => t.kind === 'single' && isForeignInjection(t.msg))
    } else {
      regionHasForeign = true
    }
    pendingSynthesisAnswer = false
  }
  for (const item of raw) {
    // A wake turn starts at or before this row (a row phase 1 skipped, such as
    // its approval, can be its first): close the open batch and open its own.
    let split = false
    let wakeHere: WakeOrigin | null = null
    while (nextWake < wakeStarts.length && wakeStarts[nextWake].at <= firstIdx(item)) {
      if (wakeStarts[nextWake].at > lastEnd) { split = true; wakeHere = wakeStarts[nextWake].origin ?? wakeHere }
      nextWake++
    }
    lastEnd = lastIdx(item)
    if (split && !(item.kind === 'single' && opensDisplayTurn(item.msg))) {
      // The open batch is this same turn when its marked first row came before
      // the row the start was read at (after a prompt that got no reply, that is
      // the turn's reply): it takes the origin and stays one batch.
      const sameTurn = agentTurnOpen && turnItems.length > 0 && wakeBatch?.first !== turnItems[0]
        && !carriedOpeners.has(item) && !itemOpensAgentTurn(item)
      if (sameTurn) {
        wakeBatch = { first: turnItems[0], origin: wakeHere }
      } else {
        settlePendingSynthesisAnswer()
        if (turnItems.length > 0) { flushTurn(turnItems, true, agentTurnOpen); turnItems = [] }
        agentTurnOpen = false
        wakeBatch = { first: item, origin: wakeHere }
      }
      // Not the fan-out's own work: a later synthesis must not fold it away.
      regionHasForeign = true
    }
    // The synthesis injection closes a fan-out: flush what is open, then fold
    // everything since the user's prompt into ONE interim turn. Checked BEFORE
    // the opener test because an `inject` row is not an opener — without this it
    // would be swallowed into the region it is supposed to terminate, and the
    // synthesis answer would fold away with the summaries it replaces.
    if (item.kind === 'single' && isSynthesisInjection(item.msg)) {
      // A previous synthesis in this same user turn left its answer inside the
      // open batch; get it out before the fold below runs.
      settlePendingSynthesisAnswer()
      if (turnItems.length > 0) { flushTurn(turnItems, true, agentTurnOpen); turnItems = [] }
      agentTurnOpen = false
      if (!regionHasForeign) foldInterimRegion(turns, regionStart)
      // The synthesis row leads the turn that carries the answer, so it opens
      // the next batch rather than joining the region behind it.
      turnItems.push(item)
      regionStart = turns.length
      // ...and that batch will contain the synthesis ANSWER, which is a real
      // answer no LATER synthesis restates. A synthesis turn can itself spawn a
      // wave (the gateway re-arms `_pending_synthesis` whenever a wave's last
      // agent finishes, whichever turn spawned it), putting a second synthesis
      // row in the same user turn. That answer must stay outside round two's
      // fold — but the rows AFTER it are round two's interim work and must fold,
      // which is why this no longer disqualifies the whole region: doing so left
      // every wave after the first rendering its per-completion prose in full,
      // beside a synthesis that restates it — the duplication the fold exists
      // to remove.
      pendingSynthesisAnswer = true
      continue
    }
    if (item.kind === 'single' && isForeignInjection(item.msg)) regionHasForeign = true
    // A nudge opens a new turn exactly like a user message does — it IS the
    // turn's prompt. Without this it gets swallowed into the previous turn's
    // collapsed step group and the cycle chip disappears. A sub-agent
    // completion is the same case: the gateway injects it as the next turn's
    // input, so the agent's reply belongs BELOW the card, not beside it. A
    // turn-dispatching inject (a cron delivery, an app message) is the same
    // case again: it is the prompt of the turn below it.
    if (item.kind === 'single' && opensDisplayTurn(item.msg)) {
      // A `subagent` completion opener flushes the open batch WITHOUT resetting
      // the region (the completions are part of the interim work), so an answer
      // still sitting in that batch has to be settled here too -- otherwise it
      // is flushed into the region a later synthesis folds, and that synthesis
      // then reads the next wave's own reply as the answer boundary.
      settlePendingSynthesisAnswer()
      if (turnItems.length > 0) { flushTurn(turnItems, true, agentTurnOpen); turnItems = [] }
      agentTurnOpen = false
      turns.push(item)
      // A user/nudge prompt begins a fresh interim region; a sub-agent
      // completion belongs to the one already open.
      if (item.msg.role !== 'subagent' && item.msg.role !== 'inject') {
        regionStart = turns.length
        regionHasForeign = false
        // The prompt ends the previous fan-out outright: any synthesis answer it
        // left behind is now in a region no later fold can reach.
        pendingSynthesisAnswer = false
      } else if (isForeignInjection(item.msg)) {
        // An inject opener stays in the open region, as it did before it
        // opened a turn: a cron reply drained mid-wave is still not something
        // the synthesis restates. The settle above re-derives the flag from the
        // rows it kept, which do not include this row, so set it again.
        regionHasForeign = true
      }
      continue
    }
    // A turn the agent started on its own has no prompt row; its first row opens
    // it instead, so the rows before that row stay with the turn they belong to.
    if (carriedOpeners.has(item) || itemOpensAgentTurn(item)) {
      settlePendingSynthesisAnswer()
      promptAboveAgentTurn = turnItems.length === 0 && isUnansweredPrompt(turns[turns.length - 1])
      if (turnItems.length > 0) { flushTurn(turnItems, true, agentTurnOpen); turnItems = [] }
      agentTurnOpen = true
      agentTurnEnded = false
    } else if (agentTurnOpen && promptAboveAgentTurn && agentTurnEnded && !itemStaysWithEndedTurn(item)) {
      flushTurn(turnItems, true, true)
      turnItems = []
      agentTurnOpen = false
    }
    turnItems.push(item)
    if (agentTurnOpen) {
      agentTurnEnded = itemEndsRunTurn(item) || (agentTurnEnded && !(item.kind === 'single' && isRecoveryInjection(item.msg)))
    }
  }
  // Flush the trailing group as complete, and remember whether that flush
  // actually produced a turn object (flushTurn spreads the items instead when
  // the turn is too short to collapse). Only that element carries a `complete`
  // flag for the running state to affect.
  let trailingTurnIdx = -1
  if (turnItems.length > 0) {
    const before = turns.length
    flushTurn(turnItems, true, agentTurnOpen)
    const last = turns[turns.length - 1]
    if (turns.length === before + 1 && last && last.kind === 'turn') {
      trailingTurnIdx = turns.length - 1
    }
  }
  return { turns, trailingTurnIdx }
}

/** Two turn items describe the same rows: same kind, same underlying message
 *  REFERENCES, same transcript indices. Reference equality on `msg` is the
 *  load-bearing check — the store replaces a message object whenever its
 *  content changes, so an unchanged reference means the row's input is
 *  byte-identical. */
// PURITY INVARIANT for the reconcile below: every field of a DisplayItem/
// TurnItem must be a pure function of (its message references, their indices,
// and `complete`). The equality helpers compare exactly those inputs, so a
// future field derived from anything else will be silently frozen by the
// substitution — such a field must be added to these comparisons.
const sameTurnItem = (a: TurnItem, b: TurnItem): boolean => {
  if (a.kind === 'single') return b.kind === 'single' && a.msg === b.msg && a.idx === b.idx
  if (b.kind !== 'group') return false
  if (a.startIdx !== b.startIdx || a.msgs.length !== b.msgs.length) return false
  for (let i = 0; i < a.msgs.length; i++) if (a.msgs[i] !== b.msgs[i]) return false
  return true
}

const sameDisplayItem = (a: DisplayItem, b: DisplayItem): boolean => {
  if (a.kind === 'turn') {
    if (b.kind !== 'turn') return false
    if (a.complete !== b.complete || a.items.length !== b.items.length) return false
    // Part of the PURITY INVARIANT above: `interim` is derived from the message
    // list (the presence of a synthesis row), so it must be compared or the
    // substitution below would freeze a turn at a stale fold state.
    if (!!a.interim !== !!b.interim) return false
    // Derived from the message list too: a later reply segment's origin.
    if (a.wake?.reason !== b.wake?.reason || a.wake?.taskId !== b.wake?.taskId || a.wake?.credits !== b.wake?.credits) return false
    if (!!a.agentStarted !== !!b.agentStarted) return false
    for (let i = 0; i < a.items.length; i++) if (!sameTurnItem(a.items[i], b.items[i])) return false
    return true
  }
  if (b.kind === 'turn') return false
  return sameTurnItem(a, b)
}

/**
 * Identity-preserving wrapper around {@link groupDisplayItems}.
 *
 * The grouping is memoized on `messages` alone, but every streaming rAF flush
 * replaces the messages array, so the memo re-runs and mints FRESH turn objects
 * for every turn in the transcript — handing each mounted TurnBlock a new
 * `turn` prop per flush and defeating all downstream memoization
 * (memo(TurnBlock), mergeTurnThinking's [turn.items] memo, the disclosure
 * machinery). This factory reconciles each fresh result against the previous
 * one and substitutes the PRIOR object wherever the new element describes the
 * same underlying message references — so a flush that only grew the trailing
 * message returns the identical settled-turn objects and only the trailing
 * turn carries a new identity. The substitution itself is
 * {@link createDisplayItemReconciler}'s.
 *
 * Cache shape and why it cannot leak: the closure holds exactly ONE
 * (messages, result) pair — the last call's — and the reconciler holds that
 * call's turns; all of it is overwritten on every call, so the previous
 * messages array is released as soon as the next one arrives. Each caller creates its own grouper (one per mounted
 * ChatPage via useMemo), so two transcripts never thrash a shared slot and the
 * whole cache dies with the component. `applyRunningState` stays downstream
 * and untouched: it already applies the running flag in O(1) on top of
 * whatever this returns.
 */
export function createTurnGrouper(opts: GroupOptions = {}): (messages: ChatMessage[]) => GroupedTurns {
  const reconcile = createDisplayItemReconciler()
  let prevMessages: ChatMessage[] | null = null
  let prevResult: GroupedTurns | null = null
  return (messages: ChatMessage[]): GroupedTurns => {
    if (prevMessages === messages && prevResult) return prevResult
    const next = groupDisplayItems(messages, opts)
    reconcile(next.turns)
    if (prevResult) {
      const prevTurns = prevResult.turns
      // Every element (and the trailing index) survived: keep the previous
      // top-level object too, so the [groupedTurns] memos downstream also hit.
      // The reconcile handed back the prior object for every element that
      // survived, and `groupDisplayItems` mints a fresh one for every other.
      const allReused = next.turns.length === prevTurns.length &&
        next.trailingTurnIdx === prevResult.trailingTurnIdx &&
        next.turns.every((t, i) => t === prevTurns[i])
      if (allReused) {
        prevMessages = messages
        return prevResult
      }
    }
    prevMessages = messages
    prevResult = next
    return next
  }
}

/**
 * The identity reconcile behind {@link createTurnGrouper}, used directly by a
 * host that groups with its own rules (app-sdk `ChatMessageList`). Substitutes
 * the PRIOR object, in place, wherever a freshly grouped element describes the
 * same message references, so a streaming flush that only grew the trailing
 * message hands every settled row its previous object and `memo(TurnBlock)` and
 * the memoized list rows can bail out. One-slot cache: the closure holds only
 * the last result, overwritten on every call, and each mounted list or grouper
 * creates its own reconciler.
 */
export function createDisplayItemReconciler(): (items: DisplayItem[]) => DisplayItem[] {
  let prev: DisplayItem[] | null = null
  return (items: DisplayItem[]): DisplayItem[] => {
    if (prev) {
      for (let i = 0; i < items.length; i++) {
        const p = prev[i]
        if (p && sameDisplayItem(items[i], p)) items[i] = p
      }
    }
    prev = items
    return items
  }
}

/**
 * Apply the slot's running state to the grouped output. O(1): when the slot is
 * still running the trailing turn is not complete yet, so exactly one element is
 * replaced and every other item keeps its identity.
 */
export function applyRunningState(grouped: GroupedTurns, slotRunning: boolean): DisplayItem[] {
  const { turns, trailingTurnIdx } = grouped
  if (trailingTurnIdx < 0 || !slotRunning) return turns
  const out = turns.slice()
  const t = out[trailingTurnIdx]
  if (t && t.kind === 'turn') out[trailingTurnIdx] = { ...t, complete: false }
  return out
}

/** Strip the machine provenance envelope from an MCP-App message's text.
 *  The banner is written in ONE place (the backend producer) and parsed in
 *  none — this is display-side removal only; classification is structural
 *  (the row's `injectKind` / the queue entry's `kind`), never textual.
 *  The single implementation: every render surface (transcript, app-sdk,
 *  queue card) imports this rather than inlining the regex pair. */
export function stripAppEnvelope(content: string): string {
  return content
    .replace(/^\[MCP app message from ".*"\]\n/, '')
    .replace(/\n\[End of MCP app message\]$/, '')
}

/** The sender's own message out of a webhook connection's row: the frame
 *  `webhook_connections.frame_message` puts around it is not the sender's. Its header (the
 *  name, the lines addressed to the agent, the connection's own instruction) holds no blank
 *  line, so the first one ends it. Display only, like {@link stripAppEnvelope}: what kind of
 *  row it is comes from `injectKind`. */
export function stripWebhookFrame(content: string): string {
  const framed = /^\[Webhook message from "[^\n]*"\]\n(?:[^\n]+\n)+\n([\s\S]*)\n\[End of webhook message\]$/.exec(content)
  return framed ? framed[1] : content
}

/** Map message index → displayItems index, for scroll-to-match and the turn minimap. */
export function buildMessageToDisplayIdx(items: DisplayItem[]): Map<number, number> {
  const map = new Map<number, number>()
  items.forEach((item, di) => {
    if (item.kind === 'turn') {
      for (const ti of item.items) {
        if (ti.kind === 'single') map.set(ti.idx, di)
        else if (ti.kind === 'group') ti.msgs.forEach((_, mi) => map.set(ti.startIdx + mi, di))
      }
    } else if (item.kind === 'single') map.set(item.idx, di)
    else if (item.kind === 'group') item.msgs.forEach((_, mi) => map.set(item.startIdx + mi, di))
  })
  return map
}
