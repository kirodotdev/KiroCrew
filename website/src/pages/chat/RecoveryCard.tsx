import { memo } from 'react'
import { motion } from 'framer-motion'
import { AlarmClock, Anchor, ChevronRight, Info, Layers, MessageSquareReply, RotateCcw, TriangleAlert } from 'lucide-react'

import { i18nT } from '../../i18n/t'
import { DENY_REASON_MARKER } from '../../utils/denyReason'
import { useRowDisclosure } from './rowDisclosure'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import type { ChatMessage } from '../../types'
import { TURN_OPENER_ROLES } from './groupDisplayItems'
import { readEnvelope, withoutEnvelope } from './sessionRelay'

/**
 * The synthetic-continuation prefixes the gateway prepends when it recovers a
 * turn that ended early. Kept in sync with the constants in
 * `src/kiro_crew/dashboard/state_parts/injected_turns.py` (REFUSAL_RECOVERY_PREFIX,
 * STALE_RECOVERY_PREFIX, TOOL_STALL_RECOVERY_PREFIX, CONN_RECOVERY_PREFIX,
 * BUSY_RECOVERY_PREFIX, POSTTOKEN_RECOVERY_PREFIX,
 * EMPTY_RESPONSE_RECOVERY_PREFIX, COMPACTION_RECOVERY_PREFIX,
 * HOOK_CONTINUATION_RECOVERY_PREFIX, HOOK_HALTED_RECOVERY_PREFIX, APPROVAL_ANSWERED_RECOVERY_PREFIX,
 * SUBAGENT_SYNTHESIS_PREFIX).
 *
 * Detection is by content prefix rather than a meta flag on purpose: the rows
 * are appended with a plain CSS-class meta ("msg msg-inject"), and matching the
 * text means history-restored rows written by any gateway version render as a
 * card too.
 */
export type RecoveryKind =
  | 'refusal'
  | 'tool_blocked'
  | 'stalled'
  | 'tool_stall'
  | 'connection'
  | 'busy'
  | 'posttoken'
  | 'empty'
  | 'promise_only'
  | 'approval_answered'
  | 'compaction'
  | 'manual'
  | 'auto_resume'
  | 'refusal_fallback'
  | 'hook'
  | 'hook_halted'
  | 'synthesis'
  /** A wake-up the chat's own agent set (`meta.wake`, {@link resolveWakeCard}). */
  | 'wake'
  /**
   * Catch-all for an `inject` row this build has no dedicated prefix for — a
   * gateway newer than the frontend, or a shape nobody has written copy for yet.
   * Never produced by {@link parseRecoveryMessage} (which returns null on an
   * unknown prefix); it is constructed at the render site so the `inject` branch
   * can be terminal instead of leaking machine prose into a chat bubble.
   */
  | 'generic'

/**
 * WIRE VALUES, never rendered — do not translate. These are matched with
 * `startsWith` against gateway-authored content and must stay byte-identical to
 * the Python constants; the matched prefix is then SLICED OFF, so no character
 * of it reaches the screen. The card's visible copy is the `i18nT()` title /
 * detail below. Translating these would silently stop every recovery card from
 * rendering in that locale.
 */
const PREFIXES: ReadonlyArray<[RecoveryKind, string]> = [
  ['refusal', '[Tool refusal — automatic recovery]'],
  // A policy block whose reason was steered into the RUNNING turn, so no
  // continuation was needed. Display-only: the row exists so the block is
  // visible as this card rather than only as a generic "Steered" chip, which
  // reads as though the person had steered the turn. Not a recovery — nothing
  // was interrupted and nothing was re-sent — so its copy says neither.
  ['tool_blocked', '[Tool blocked — reason sent to the agent]'],
  ['stalled', '[Stalled turn — automatic recovery]'],
  ['tool_stall', '[Tool stall — automatic recovery]'],
  ['connection', '[Connection lost — automatic recovery]'],
  ['busy', '[Session busy — automatic recovery]'],
  ['posttoken', '[Interrupted turn — automatic recovery]'],
  ['empty', '[Empty response — automatic recovery]'],
  ['promise_only', '[Unfinished action — automatic recovery]'],
  // Not a recovery: a person answered an approval card after its turn had gone on
  // without the answer, and this prompt tells the agent.
  ['approval_answered', '[Approval answered]'],
  // The context window filled mid-turn, the backend summarized, and the turn
  // then ended without finishing the request. Distinct from `posttoken`: nothing
  // errored and nothing was lost — the earlier messages were deliberately
  // replaced by a summary — so its copy names compaction as the cause rather
  // than reporting a backend fault the user might go looking for.
  ['compaction', '[Context compacted — automatic recovery]'],
  // The only USER-initiated entry in this family. Kept here because the row is
  // the same shape (an `inject` continuation the model reads), but its copy must
  // not claim an automatic recovery — a person pressed Continue.
  ['manual', '[Continue — requested by the user]'],
  // The same continuation when nobody asked: the resume after a restart, an agent's
  // retry of a chat. Its copy must not name the reader.
  ['auto_resume', '[Continue — automatic]'],
  // A content-filter refusal landed after the turn had already run tools, and a
  // fallback model is configured. The user's message is not replayed (the tools
  // would run twice); the session is moved to the fallback model and handed the
  // same continuation as Continue. Its copy names the filter as the cause and
  // the other model as the remedy — nothing faulted and nobody pressed anything.
  ['refusal_fallback', '[Content filter — continuing on the fallback model]'],
  // A Stop hook returned a block decision. Also not a recovery: the turn
  // finished and a hook asked for another, so its copy names the hook as the
  // cause rather than reporting an interruption that never happened.
  ['hook', '[Hook continuation — automatic]'],
  // The nudge-cap backstop fired: a Stop-hook run hit agent.max_stop_hook_nudges
  // and was halted with no turn dispatched. Informational, not a continuation —
  // the reached depth rides after the marker as " #N".
  ['hook_halted', '[Stop-hook nudge cap reached]'],
  // Fired once after every sub-agent in a fan-out has completed and each result
  // has been processed in its own turn. Not a recovery either: nothing failed.
  // It is an orchestration prompt asking for the consolidated write-up, so its
  // copy names the fan-out rather than reporting an interruption.
  // WIRE VALUE, not copy: matched byte-for-byte against SUBAGENT_SYNTHESIS_PREFIX
  // in src/kiro_crew/dashboard/state_parts/injected_turns.py and then sliced off, so no character of
  // it reaches the screen. Translating it would stop the card rendering in that
  // locale — the failure the block comment above this table describes. Exempted
  // by shape (leading bracketed ALL-CAPS tag) in eslint.i18n.config.js.
  ['synthesis', '[SYSTEM] Sub-agent synthesis:'],
]

/**
 * `Blocked by security policy: <pattern>` — the deny pattern that fired.
 *
 * Built from the single exported marker rather than re-declaring the literal:
 * this is a wire value compared byte-for-byte against `security.py`, and a second
 * copy would let one half drift while the other kept matching.
 */
const POLICY_RE = new RegExp(`${DENY_REASON_MARKER.source}\\s*(.+?)\\s*$`, 'gm')

/**
 * Deny cause → the card's always-visible detail line.
 *
 * Wire values, matched byte-for-byte against `DENY_CAUSE_*` in
 * `dashboard/state.py`; never translate the KEYS of this map. The reason the map
 * exists at all is the same one the notice's own wording is cause-specific for: an
 * invalid tool name and a faulted hook are not policy verdicts, so a single
 * "safety policy blocked the call" summary asserts a cause the system knows is
 * false and points the reader at a security rule that does not exist.
 */
const TOOL_BLOCKED_DETAIL: Record<string, string> = {
  policy: 'pages.chat.recoveryCard.safety_policy_told_in_turn',
  invalid_name: 'pages.chat.recoveryCard.invalid_name_told_in_turn',
  hook_error: 'pages.chat.recoveryCard.hook_fault_told_in_turn',
}
/** Causes that are no safety policy's: the gateway's own refusals, and a hook's block. Wire values, as above. */
const GATEWAY_CAUSES = new Set([
  'surface_policy', 'batch_cascade', 'batch_read_write', 'batch_write_run',
  'approval_timeout', 'approval_no_budget', 'approval_undeliverable', 'approval_oversize',
  'approval_deferred', 'audit_unavailable', 'unreadable_identity', 'provenance_unretained',
  'reused_call_id', 'desktop_run_ended', 'bot_wake_no_asker', 'new_file_there',
  'no_allow_offered', 'answer_failed', 'check_failed', 'unproven_tool', 'hook_block',
])
/** In the opening line of a refusal body when a safety policy blocked a call (`build_refusal_recovery_prompt`). */
const POLICY_BLOCKED_RE = /blocked by a Kiro Crew safety policy/
/** A blocked-item bullet in the refusal body (`  - <tool>: <reason>`). */
const BULLET_RE = /^\s*-\s+\S/

export interface ParsedRecovery {
  kind: RecoveryKind
  /** What happened, stated as fact. Never claims the recovery succeeded. */
  title: string
  /** Cause plus the attempt, e.g. "safety policy blocked the call · continuation sent automatically". */
  detail: string
  /** Trailing chip: the deny pattern, or a count when several distinct ones fired. */
  chip: string
  /** The verbatim injected prompt, minus the prefix line. */
  body: string
}

/** Leads in the gateway's prompt about a late approval answer (`approval_defer.py`). */
const FURTHER_QUESTION = 'It is a further question about this call: '
const ANSWER_NOTE = '\nIt did not run.\nThey wrote: '
const ANSWER_NOTE_END = '\nDo not make it again.'

/**
 * Parse a recovery continuation into card fields, or null when `content` is not
 * one.
 *
 * Titles deliberately describe the EVENT, not an outcome. At the moment the row
 * renders, the continuation has only just been injected — the model may adapt,
 * or may correctly decide it cannot proceed and stop. "Recovered" would claim a
 * result that has not happened yet, so the attempt lives in `detail` instead.
 */
export function parseRecoveryMessage(content: string): ParsedRecovery | null {
  const raw = content ?? ''
  const found = PREFIXES.find(([, prefix]) => raw.startsWith(prefix))
  if (!found) return null
  const [kind, prefix] = found
  const body = raw.slice(prefix.length).trim()

  if (kind === 'stalled') {
    return {
      kind,
      title: i18nT('pages.chat.recoveryCard.turn_stalled'),
      detail: i18nT('pages.chat.recoveryCard.recovered_continuing'),
      chip: '',
      body,
    }
  }
  if (kind === 'tool_stall') {
    return {
      kind,
      title: i18nT('pages.chat.recoveryCard.tool_stopped_responding'),
      detail: i18nT('pages.chat.recoveryCard.cancelled_continuing'),
      chip: '',
      body,
    }
  }
  if (kind === 'connection' || kind === 'posttoken') {
    return {
      kind,
      title: i18nT('pages.chat.recoveryCard.turn_interrupted'),
      detail: i18nT('pages.chat.recoveryCard.backend_error_continuing'),
      chip: '',
      body,
    }
  }
  if (kind === 'busy') {
    // Same event as `connection` (a turn cut short by a reset) and the same routine
    // severity, but NOT the same cause: nothing errored or dropped, the backend
    // session was occupied. `detail` is documented as the cause plus the attempt and
    // every sibling names one, so it names this one too rather than reusing the
    // cause-neutral phrasing — distinguishing busy from connection is why this kind
    // exists, and the collapsed card is where that distinction has to land.
    return {
      kind,
      title: i18nT('pages.chat.recoveryCard.turn_interrupted'),
      detail: i18nT('pages.chat.recoveryCard.session_busy_continuing'),
      chip: '',
      body,
    }
  }
  if (kind === 'empty') {
    return {
      kind,
      title: i18nT('pages.chat.recoveryCard.no_response_returned'),
      detail: i18nT('pages.chat.recoveryCard.empty_output_continuing'),
      chip: '',
      body,
    }
  }

  if (kind === 'approval_answered') {
    // The gateway's own wording: the answer on the first line, the call on the next. The
    // rest is for the agent, so opened, the row shows the call and the person's own note.
    const [answer = '', call = '', next = ''] = body.split('\n')
    const about = next.startsWith(FURTHER_QUESTION) ? next.slice(FURTHER_QUESTION.length) : ''
    const noteAt = body.lastIndexOf(ANSWER_NOTE)
    const note = noteAt < 0 || !body.endsWith(ANSWER_NOTE_END) ? '' : body.slice(noteAt + ANSWER_NOTE.length, -ANSWER_NOTE_END.length)
    return {
      kind,
      title: answer.startsWith('The approval card for this call closed')
        ? i18nT('pages.chat.recoveryCard.approval_card_closed')
        : answer.startsWith('The person rejected')
        ? i18nT('pages.chat.recoveryCard.approval_answered_no')
        : i18nT('pages.chat.recoveryCard.approval_answered_yes'),
      detail: '',
      chip: call,
      body: [call, about, note].filter(Boolean).join('\n'),
    }
  }
  if (kind === 'promise_only') {
    // The turn announced an immediate action ("I'll do that now") then yielded
    // without doing it. Title states the event; detail names the cause + the one
    // automatic continuation, matching every sibling's "cause · attempt" shape.
    return {
      kind,
      title: i18nT('pages.chat.recoveryCard.action_not_taken'),
      detail: i18nT('pages.chat.recoveryCard.announced_no_action_continuing'),
      chip: '',
      body,
    }
  }

  if (kind === 'compaction') {
    // Title states the event (the context was compacted mid-turn); detail names
    // that cause plus the one automatic continuation, matching every sibling's
    // "cause · attempt" shape.
    return {
      kind,
      title: i18nT('pages.chat.recoveryCard.context_compacted'),
      detail: i18nT('pages.chat.recoveryCard.summarized_mid_turn_continuing'),
      chip: '',
      body,
    }
  }

  if (kind === 'manual' || kind === 'auto_resume') {
    // One card covers Continue after an interruption and after a clean finish, so
    // the detail claims neither; past tense because it outlives the turn.
    return {
      kind,
      title:
        kind === 'manual'
          ? i18nT('pages.chat.recoveryCard.continued_by_you')
          : i18nT('pages.chat.recoveryCard.continued_automatically'),
      detail: i18nT('pages.chat.recoveryCard.sent_without_a_new_instruction'),
      chip: '',
      body,
    }
  }

  if (kind === 'refusal_fallback') {
    // Its own copy: the turn was not interrupted by a fault (the model's filter
    // declined it) and the user did not press anything (the gateway switched
    // models). The continuation the fallback model reads is the expandable body.
    return {
      kind,
      title: i18nT('pages.chat.recoveryCard.content_filter_declined'),
      detail: i18nT('pages.chat.recoveryCard.fallback_model_continuing'),
      chip: '',
      body,
    }
  }

  if (kind === 'hook') {
    // Its own copy rather than a reused interruption label: the turn ran to
    // completion and a Stop hook asked for another, so nothing was interrupted,
    // stalled or recovered. The hook's own instruction is the expandable body.
    // The card stays in the transcript long after that turn ends, so neither
    // line may say it is still running.
    return {
      kind,
      title: i18nT('pages.chat.recoveryCard.hook_asked_for_another_turn'),
      detail: i18nT('pages.chat.recoveryCard.sent_after_the_previous_turn_ended'),
      chip: '',
      body,
    }
  }

  if (kind === 'hook_halted') {
    // Not a continuation: the nudge cap fired and no turn was dispatched. The
    // reached depth rides after the marker as " #N" on the marker line; surface
    // it in the chip and strip that line from the body.
    const after = raw.slice(prefix.length)
    const nl = after.indexOf('\n')
    const markerRest = (nl === -1 ? after : after.slice(0, nl)).trim()
    const depth = markerRest.match(/#(\d+)/)
    return {
      kind,
      title: i18nT('pages.chat.recoveryCard.hook_loop_halted'),
      detail: i18nT('pages.chat.recoveryCard.nudge_cap_reached'),
      chip: depth ? `#${depth[1]}` : '',
      body: nl === -1 ? '' : after.slice(nl + 1).trim(),
    }
  }

  if (kind === 'synthesis') {
    // The marker ends with a colon and the instruction continues on the SAME
    // line (unlike every sibling, whose marker is a standalone bracketed token).
    // `body` therefore already holds the instruction with no leading blank line
    // to strip — the generic slice+trim above is correct as-is.
    return {
      kind,
      title: i18nT('pages.chat.recoveryCard.subagents_finished'),
      detail: i18nT('pages.chat.recoveryCard.consolidated_summary_requested'),
      chip: '',
      body,
    }
  }

  // Refusal: count the blocked-item bullets and collect the distinct deny
  // patterns. A turn can refuse several calls, and they need not share a cause.
  const blocked = body.split('\n').filter(line => BULLET_RE.test(line)).length
  // `tool_blocked` carries its DENY CAUSE on the marker line, the way
  // `hook_halted` carries `#<depth>`. Read here rather than in that branch so the
  // generic marker slice stays the single place the first line is parsed.
  const afterMarker = raw.slice(prefix.length)
  const markerNewline = afterMarker.indexOf('\n')
  const markerCause = (
    markerNewline === -1 ? afterMarker : afterMarker.slice(0, markerNewline)
  ).trim()
  // The cause is a WIRE token (`policy`, `invalid_name`, `hook_error`), consumed
  // above to pick the summary wording. It must not also survive as the first
  // line of the expanded body, where it reads as machine noise above the host
  // notice -- `hook_halted` strips its own marker line for the same reason.
  // Rows written before the cause was added carry an empty marker line, and
  // this drops that instead, which is what the generic `.trim()` did for them.
  const blockedBody = markerNewline === -1 ? '' : afterMarker.slice(markerNewline + 1).trim()
  const patterns = new Set<string>()
  for (const m of body.matchAll(POLICY_RE)) patterns.add(m[1])
  const distinct = [...patterns]
  const chip =
    distinct.length === 1
      ? distinct[0]
      : distinct.length > 1
        ? i18nT('pages.chat.recoveryCard.n_patterns', { count: distinct.length })
        : ''
  const title =
    blocked > 1
      ? i18nT('pages.chat.recoveryCard.n_tool_calls_blocked', { count: blocked })
      : i18nT('pages.chat.recoveryCard.tool_call_blocked')
  // Same EVENT as `refusal` — the host blocked a call — so it shares the title
  // and the pattern chip. Only the second half differs: nothing was interrupted
  // and no continuation was sent, because the reason went to the agent inside
  // the turn that was already running. Saying "continuation sent" here would
  // describe a turn that never happened.
  if (kind === 'tool_blocked') {
    return {
      kind,
      title,
      // Keyed on the cause the marker line carries. A single "safety policy
      // blocked the call" summary would assert a cause the system knows is false
      // for two of the three — an invalid tool name and a faulted hook are not
      // policy verdicts — and send the reader to audit a security rule that does
      // not exist. The expandable body names the real cause either way; this is
      // the line they see WITHOUT expanding. Unknown/absent cause falls back to
      // the policy wording, matching the backend's own cause default.
      detail: GATEWAY_CAUSES.has(markerCause)
        ? i18nT('pages.chat.recoveryCard.gateway_refused_told_in_turn')
        : i18nT(TOOL_BLOCKED_DETAIL[markerCause] ?? TOOL_BLOCKED_DETAIL.policy),
      chip,
      body: blockedBody,
    }
  }
  return {
    kind,
    title,
    // The opening line only: a blocked call's own text follows it.
    detail: POLICY_BLOCKED_RE.test(body.split('\n', 1)[0])
      ? i18nT('pages.chat.recoveryCard.safety_policy_continuing')
      : i18nT('pages.chat.recoveryCard.gateway_refused_continuing'),
    chip,
    body,
  }
}

/**
 * Structural provenance stamped on an `inject` row's `meta` by the gateway.
 *
 * Kept in sync with the `injectKind` values the gateway writes: the queue
 * drain's `_inject_meta` in `src/kiro_crew/dashboard/chat_turn/queue_drain.py`,
 * `_run_pending_synthesis` in `dashboard/chat_turn/queue_cycle.py`,
 * `enqueue_or_run_prompt` in `dashboard/state_parts/chat_slot.py`, and the row
 * builders in `dashboard/chat_utils_injected_rows.py` and `dashboard/session_deliver.py`.
 *
 * Why this exists rather than more prefix matching: `meta` is persisted and
 * restored, whereas an `inject` row's `cls` is NOT (chat_persistence keeps `cls`
 * only for `role === "system"`), so `meta.cronLabel` — synthesized from `cls` at
 * emit time — vanishes after a flush + rehydrate. Anything keyed on its absence
 * therefore mis-renders every restored row.
 */
export type InjectKind =
  | 'cron'
  | 'mcp_app'
  | 'resource'
  | 'recovery'
  | 'synthesis'
  | 'user_replay'
  | 'automation_notice'
  | 'workflow'
  | 'heartbeat'
  | 'subagent_health'
  | 'terminal_run'
  | 'card_result'
  | 'approval_answered'
  | 'webhook'

/**
 * Whether each gateway-stamped inject kind OPENS a turn of its own, or
 * continues the one above it.
 *
 * Every kind is a queued prompt the runner drains into a dispatch (the
 * `_inject_meta` stamp in chat_turn/queue_drain.py's drain,
 * `_run_pending_synthesis` in chat_turn/queue_cycle.py), so
 * "a new dispatch" is not the question -- WHOSE request the dispatch carries is.
 * A cron notification is an unrelated prompt with its own reply, and a synthesis
 * row leads the turn that folds a fan-out into one answer (the boundary
 * `groupDisplayItems` and `_orphan_in_current_turn` already flush on): both
 * begin work the rows above did not ask for. A `recovery` continuation resumes
 * the SAME turn after a stall, and a `user_replay` re-queues the SAME request
 * verbatim when a turn emitted nothing (`build_recovery_requeue`): the reply
 * below either one still answers the request above it.
 *
 * A `Record` over the union rather than a set of the openers, deliberately: a
 * fifth kind added to `InjectKind` does not compile until it is classified
 * here. A hand-listed set would read it as a continuation and never say so.
 */
export const INJECT_KIND_OPENS_TURN: Readonly<Record<InjectKind, boolean>> = {
  cron: true,
  synthesis: true,
  recovery: false,
  user_replay: false,
  // An app message's delivery dispatches a whole new turn (both the direct
  // dispatch and the drain), so its inject row opens that turn — without
  // this, isFeatureRequestRefusal walks past it to an earlier user row and
  // mis-attributes an app turn's error to that older message.
  mcp_app: true,
  // An MCP resource-subscription wake dispatches a turn of its own the same way
  // an app message does (`session_deliver`'s `resource` origin).
  resource: true,
  // A re-routed automation refusal is drained ALONE and dispatches a turn of
  // its own (chat_turn/queue_drain.py `_start_next_queued_turn`), carrying the originating
  // wake's provenance; so it OPENS a turn, and the interrupt-recovery and
  // session-start-failure scans must land on it, not walk past to an earlier
  // reply.
  automation_notice: true,
  // The gateway's follow-up after a workflow result lands, asking the agent to
  // answer the request that started the run: a dispatch of its own.
  workflow: true,
  // A heartbeat task's prompt delivered to this chat
  // (`deliver:prompt:dashboard:<slot>`): a dispatch of its own.
  heartbeat: true,
  // A running sub-agent's health notice: it wakes the parent to decide, a dispatch of its own.
  subagent_health: true,
  // A command the user ran in the terminal ended: a dispatch of its own.
  terminal_run: true,
  // A person answered a change card the chat asked for, or its restart ran or did not:
  // a dispatch of its own.
  card_result: true,
  // A person answered an approval card after its turn went on: a dispatch of its own, and
  // other requests can stand between it and the one that made the call.
  approval_answered: true,
  // A message a program sent on a webhook connection: a dispatch of its own.
  webhook: true,
}

/**
 * True when an `inject` row begins a turn of its own (see
 * {@link INJECT_KIND_OPENS_TURN}). A row with no stamped kind never does: a
 * note rides the NEXT turn's context (`isNoteRow`), and the policy-block notice
 * and the hook-halt marker are display-only rows appended into the running turn
 * with nothing dispatched. A kind this build does not know (a newer gateway)
 * reads the same way -- the fail-passive direction `resolveInjectCard` takes
 * for an unmarked row.
 */
export function injectOpensTurn(m: { role: string; meta?: Record<string, unknown> | null }): boolean {
  if (m.role !== 'inject') return false
  const kind = m.meta?.injectKind
  return typeof kind === 'string' && Object.hasOwn(INJECT_KIND_OPENS_TURN, kind) && INJECT_KIND_OPENS_TURN[kind as InjectKind]
}

/** Whether `row` OPENS a turn (the feature-request scans in
 *  transcriptRenderers, the crewmate chat's live-turn start). Read
 *  from the transcript's own row-kind vocabulary, not a role list of this
 *  module's: the opener ROLES (`TURN_OPENER_ROLES`: a typed row, an auto-nudge
 *  cycle, a drained sub-agent completion) minus a STEER, plus the inject KINDS
 *  the gateway stamps as a prompt of their own (`injectOpensTurn`: a cron
 *  notification, a fan-out synthesis -- a `recovery` or `user_replay` continues
 *  the request above it, and an unstamped inject dispatches nothing). A steer is
 *  persisted as a `user` row with `meta.steer` (chat_delivery.py) and appended
 *  optimistically in the same shape (ChatPage `steer()`), but it was injected
 *  INTO a running turn, so it cannot begin one. Same answer as the store's
 *  `isTurnBoundaryUser`, `selectSlotPendingApproval`'s walk and the turn-head
 *  walk in `app-sdk/turnPolicyBlock.ts`. Every steer row is exempt, the
 *  optimistic bubble included: a bubble the server turned into a NEW turn is
 *  reconciled by the echo that carries its `sendId` (the store deletes its
 *  `steer` flag), and until then a misread here only moves a link between two
 *  rows -- it never splices content, which is the one reason
 *  `isTurnBoundaryUser` keeps its optimistic exception. */
export function opensTurn(row: ChatMessage): boolean {
  if (row.role === 'user') return !row.meta?.steer
  return TURN_OPENER_ROLES.has(row.role) || injectOpensTurn(row)
}

/**
 * Decide which card, if any, an `inject` row gets. The single decision point,
 * called by the app-sdk default registry that every surface draws through, so
 * the surfaces cannot disagree.
 *
 * Returns a {@link ParsedRecovery} to render as a folded note, or null to mean
 * "not mine — let the caller's own renderer draw this row".
 *
 * Null is deliberately the answer for three distinct cases, because rendering a
 * row as machine prose when it is not is strictly worse than the reverse:
 *
 *   - a CRON row, whose scheduled output is the user's own and which owns a
 *     dedicated labelled bubble downstream;
 *   - a USER_REPLAY row — `build_recovery_requeue` replays the user's original
 *     message verbatim when the turn emitted nothing, and that is speech;
 *   - an UNMARKED row, i.e. one persisted by a gateway older than this field.
 *     Those keep whatever the surface drew before, so no history changes
 *     rendering underneath the user.
 */
export function resolveInjectCard(m: { content: string; meta?: Record<string, unknown> | null }): ParsedRecovery | null {
  // Content-based first: the recovery markers live in the text, which IS durable,
  // and they carry per-kind copy no structural tag can reproduce.
  const recovery = parseRecoveryMessage(m.content ?? '')
  if (recovery) return recovery

  const meta = m.meta ?? {}
  const kind = meta.injectKind as InjectKind | undefined
  // POSITIVE allowlist, deliberately: only a row that declares itself
  // gateway-authored becomes a note. Everything else returns null, which covers
  // `cron`, `user_replay` and an unstamped legacy row in one rule — explicit
  // early returns for those three were measured to be unreachable (the allowlist
  // already rejects them), so they are omitted rather than kept as dead code.
  // The behavioural contract for each is pinned in RecoveryCard.test.tsx.
  // `automation_notice` is not a note: the registry's `automation_notice_inject`
  // row hides it, because the refusal's `notice` bar already shows it.
  if (
    kind !== 'recovery' &&
    kind !== 'synthesis' &&
    kind !== 'workflow' &&
    kind !== 'heartbeat' &&
    kind !== 'resource' &&
    kind !== 'subagent_health' &&
    kind !== 'terminal_run' &&
    kind !== 'card_result' &&
    kind !== 'approval_answered'
  ) {
    return null
  }

  // A finished command and a card's answer each have their own title: what happened,
  // and that its result went to the agent.
  const ofRun = kind === 'terminal_run'
  const ofCard = kind === 'card_result'
  return {
    kind: 'generic',
    title: ofRun ? i18nT('pages.chat.recoveryCard.command_finished')
      : ofCard ? i18nT('pages.chat.recoveryCard.card_answered')
      : i18nT('pages.chat.recoveryCard.system_notice'),
    detail: ofRun ? i18nT('pages.chat.recoveryCard.output_sent_to_the_agent')
      : ofCard ? i18nT('pages.chat.recoveryCard.result_sent_to_the_agent')
      : i18nT('pages.chat.recoveryCard.injected_by_the_gateway'),
    chip: '',
    body: m.content ?? '',
  }
}

/**
 * The note a wake-up's row gets, or null for any other row. The row's role is `user`, as
 * a peer's message, because it opens a turn as one does; the gateway marks it with
 * `meta.wake` (`channel_host/wake_receiver.py`), which no client can send. `envelope`
 * names the gateway's own words in it, so the closed note reads the reminder alone.
 */
export function resolveWakeCard(m: Pick<ChatMessage, 'role' | 'content' | 'meta'>): ParsedRecovery | null {
  const wake = (m.meta as { wake?: unknown } | undefined)?.wake
  if (m.role !== 'user' || !wake || typeof wake !== 'object') return null
  const body = m.content ?? ''
  return {
    kind: 'wake',
    title: i18nT('pages.chat.recoveryCard.wake_up'),
    detail: withoutEnvelope(body, readEnvelope((wake as { envelope?: unknown }).envelope)) ?? '',
    chip: '',
    body,
  }
}

/** The folded note a row draws as, or null when another renderer owns it. */
export const resolveNoteCard = (m: ChatMessage): ParsedRecovery | null =>
  m.role === 'inject' ? resolveInjectCard(m) : resolveWakeCard(m)

/** The `inject` row that goes on with a turn: a Resume press (`manual`), or a resume nobody pressed (`auto_resume`). */
export const isResumePress = (m: ChatMessage): boolean => {
  const kind = m.role === 'inject' ? resolveInjectCard(m)?.kind : undefined
  return kind === 'manual' || kind === 'auto_resume'
}

/**
 * Compact one-line card for an automatic turn-recovery continuation.
 *
 * The injected text is machine-facing instruction ("decide how to proceed…") —
 * it belongs in the transcript for auditability but does not deserve a
 * full-width bubble every time a deny pattern fires. Collapsed it states what
 * happened and which pattern fired, which is the part the user acts on;
 * expanding reveals the prompt verbatim so nothing is hidden, only folded.
 *
 * Expansion is per-row local state and is not persisted: the transcript is
 * virtualized, so a scrolled-away row remounts collapsed. Same behaviour as
 * NudgeCard.
 */
export default memo(function RecoveryCard({ parsed, disclosureKey, layoutId }: {
  parsed: ParsedRecovery
  disclosureKey?: string
  /** A steered resource wake's shared `layoutId` (`resourceWakeLayoutId`): the
   *  card it drains as is the same element as its steer row. */
  layoutId?: string
}) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const [expanded, setExpanded] = useRowDisclosure(disclosureKey, false)
  const { kind, title, detail, chip, body } = parsed
  // Severity split: a refusal or a stall means something was blocked or died and
  // the user may need to act, so it keeps the warning triangle. A transient
  // backend error, an empty generation, or a continuation someone asked for is
  // not a fault the user must act on — a neutral retry glyph, so it does not
  // read as urgently as a deny-pattern block.
  const routine =
    kind === 'connection' ||
    kind === 'busy' ||
    kind === 'posttoken' ||
    kind === 'empty' ||
    kind === 'promise_only' ||
    kind === 'approval_answered' ||
    kind === 'compaction' ||
    kind === 'manual' ||
    kind === 'auto_resume' ||
    kind === 'refusal_fallback' ||
    kind === 'hook' ||
    kind === 'synthesis' ||
    kind === 'wake' ||
    kind === 'generic'
  // Synthesis is routine, but the retry glyph would misdescribe it — nothing is
  // being retried, several results are being folded into one. Layers says that.
  // A generic notice makes no claim at all about what happened, so it gets the
  // neutral info glyph rather than borrowing another kind's meaning. A hook
  // continuation retried nothing either; it wears the Hooks page's anchor.
  const Icon =
    kind === 'synthesis'
      ? Layers
      : kind === 'generic'
        ? Info
        : kind === 'hook'
          ? Anchor
          : kind === 'approval_answered'
            ? MessageSquareReply
            : kind === 'wake'
              ? AlarmClock
              : routine
                ? RotateCcw
                : TriangleAlert

  return (
    <motion.div
      layoutId={layoutId}
      className="self-center w-full max-w-full min-w-0 rounded-md ring-1 ring-inset forced-colors:border ring-border bg-card text-muted animate-scale-in"
      data-testid="recovery-card"
      data-kind={kind}
      data-severity={routine ? 'routine' : 'attention'}
    >
      <button
        type="button"
        onClick={() => setExpanded(v => !v)}
        aria-expanded={expanded}
        // Deliberately NO aria-label: it would REPLACE the accessible name, so
        // assistive tech would announce only "Show recovery details" and never
        // the title, detail or deny pattern this card exists to surface — the
        // one thing a screen-reader user would otherwise have to expand the raw
        // machine prose to learn. The inner text names the button (matching what
        // sighted users read) and aria-expanded carries the toggle state.
        className="w-full flex items-center gap-2 px-3 py-2 min-w-0 text-left text-[13px] leading-5 hover:text-text transition-colors"
        data-testid="recovery-card-toggle"
      >
        <ChevronRight
          size={13}
          className={`lucide-inline shrink-0 transition-transform ${expanded ? 'rotate-90' : ''}`}
          aria-hidden="true"
        />
        <Icon
          size={13}
          className={`lucide-inline shrink-0 ${routine ? 'text-muted' : 'text-warn'}`}
          aria-hidden="true"
        />
        <span className="font-medium text-text shrink-0">{title}</span>
        <span className="truncate text-[12px] leading-5 opacity-75 min-w-0">{detail}</span>
        {chip && (
          <code
            className="ml-auto shrink-0 max-w-[45%] truncate text-[11px] leading-4 px-1.5 py-0.5 rounded border border-border bg-bg-elevated font-mono"
            data-testid="recovery-card-chip"
          >
            {chip}
          </code>
        )}
      </button>
      {expanded && (
        <div
          className="px-3 pb-3 pt-2 text-[12px] font-mono leading-5 whitespace-pre-wrap overflow-hidden border-t border-border"
          style={{ overflowWrap: 'anywhere', wordBreak: 'break-word' }}
          data-testid="recovery-card-body"
        >
          {body}
        </div>
      )}
    </motion.div>
  )
})
