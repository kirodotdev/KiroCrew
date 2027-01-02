import { memo, useContext, useState, useRef, useEffect, useMemo, useCallback, type CSSProperties, type ReactNode } from 'react'
import { ChevronRight } from 'lucide-react'
import { RowActivityContext, type RowActivityReporter } from './rowActivity'
import type { DisplayItem, SentMidTurn, TurnItem } from './types'
import type { ChatMessage } from '../../types'
import { uniqueRowKeys } from '../../chat-core/transcript/rowKeys'
import { useStableMessageKey } from '../../chat-core/transcript/useStableMessageKey'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { isJumpTarget, useJumpReveal } from '../../hooks/JumpRevealContext'
import { MESSAGE_BODY_ATTR } from '../../messageActions/messageText'
import { attachUserScrollIntent } from '../../utils/searchScroll'
import { useSearchHighlight } from '../../hooks/SearchHighlightContext'
import { ExpandStepsContext } from '../../hooks/useToolCallsStartExpanded'
import { isWorkflowRunTool } from './WorkflowRunCard'
import { isKasRunWorkflowTool } from '../../components/workflows/kas/kasChatParts'
import { isSpawnRunTool } from './SubagentRunCard'
import { isWorkflowCompletionMessage } from '../../lib/workflowCompletion'
import { isSubagentCompletionMessage } from '../../lib/subagentCompletion'
import { isReasoningBurst } from './groupDisplayItems'
import { endsRunTurn, isTurnEnd, isRecoveryInjection, isTurnStatusRow, isEnvelopeRow, isSynthesisInjection, startsNewTurnPart } from './groupDisplayItems'
import { isSystemNoticeRow } from '../../lib/systemNotice'
import { parseRecoveryMessage } from './RecoveryCard'
import { isDiffToolMessage } from './toolDiff'
import { isAskAnsweredToolMessage } from '../../utils/askQuestionAnswers'
import { findOptionMarkers, stripOptionMarkers } from '../../app-sdk/protocol/optionMarker'
import { extractSteeringAcks } from '../../app-sdk/protocol/steering'
import { hasKeepVisibleMarker } from '../../app-sdk/protocol/keepVisibleMarker'
import { i18nT } from '../../i18n/t'
import { browserLiveAnchor, isBrowserToolMessage } from './browserLiveRow'
import { isComputerUseToolMessage } from './computerUseRow'
import { BrowserLiveCard, ComputerUseLiveCard, SubagentLiveCard, liveCardLoading } from './lazyLiveCards'
import { desktopLiveAnchor, itemOfRun, turnHoldsCall, type PlacedCard, type TurnLive } from './turnLiveCards'
import { useDismissedSpecHooksNotice } from './SpecHooksNotice'
import { isToolCallRow } from '../../lib/toolRowContract'
import { denySibling, selectToolRowIndex } from './toolRowIndex'
import { isHiddenInvisibleAssistantRow } from '../../utils/invisibleText'
import { isProjectHooksNotice } from './projectHooksNoticeMatch'
import WakeTurnDivider from './backgroundTasks/WakeTurnDivider'
import { CronForkHint, CronForkHintInFoldContext } from './CronForkHint'
import { isRebuildableAppRow } from '../../lib/mcpAppRebuild'

/**
 * Where a turn's live card goes: the live-browser card for its `browser` calls,
 * the live desktop card for its Computer Use calls. The card belongs to the
 * turn's FIRST such call (that row is its anchor, so the binding survives a
 * remount) and renders after the turn's LAST one, so while the agent works the
 * picture stays at the bottom of the work, next to the live Thinking line, and
 * never has tool rows appearing below it one by one.
 */
function livePlacement(items: TurnItem[], isCall: (msg: ChatMessage) => boolean, anchorOf = browserLiveAnchor): { anchor: PlacedCard['anchor']; after: number } | null {
  const calls = items.flatMap((it, at) => (it.kind === 'single' && isCall(it.msg) ? [{ msg: it.msg, at }] : []))
  return calls.length ? { anchor: anchorOf(calls[0].msg), after: calls[calls.length - 1].at } : null
}

/** The turn's browser card. A turn that was cut and goes on has a browser record for each
 *  part, and the end of a run starts a part too: a turn the agent or the gateway starts has no
 *  row above its first. So the card's anchor is the first call of the newest part that has one. That holds
 *  by choice also for a call the gateway refused before it opened a record: the rows alone
 *  place the card, live and after a reload alike. A browser the person still holds from
 *  before the cut is then handed back in the side panel's "Agent browser". */
function browserPlacement(items: TurnItem[]): ReturnType<typeof livePlacement> {
  const placed = livePlacement(items, isBrowserToolMessage)
  if (!placed) return null
  const cut = items.findLastIndex((it, at) => at < placed.after && it.kind === 'single' && (startsNewTurnPart(it.msg) || endsRunTurn(it.msg) === 'final'))
  return { ...placed, anchor: (livePlacement(items.slice(cut + 1), isBrowserToolMessage) ?? placed).anchor }
}

/** The turn's desktop cards: one for its calls, or one for each run turn that shares it. */
function desktopPlacements(items: TurnItem[], placed: readonly PlacedCard[] | undefined): { anchor: PlacedCard['anchor']; after: number }[] {
  if (!placed) return [livePlacement(items, isComputerUseToolMessage, desktopLiveAnchor)].flatMap(p => p ?? [])
  return placed.map(card => ({ anchor: card.anchor, after: items.findIndex(it => it.kind === 'single' && isComputerUseToolMessage(it.msg) && desktopLiveAnchor(it.msg).key === card.after) }))
}

// A workflow_run launch renders as its own always-visible inline card
// (WorkflowRunCard), so it must never be folded into the collapsible tool-call
// group — treat it as a non-tool, always-visible item.
const isWorkflowRunItem = (it: TurnItem) =>
  it.kind === 'single' && it.msg.role === 'tool' && (isWorkflowRunTool(it.msg) || isKasRunWorkflowTool(it.msg))
// Same for a spawn_run launch (SubagentRunCard): folding it into "Worked
// through N steps" would leave a spawned wave with no visible record in
// scrollback.
const isSpawnRunItem = (it: TurnItem) =>
  it.kind === 'single' && it.msg.role === 'tool' && isSpawnRunTool(it.msg)
// A workflow completion event renders as its own compact card and must stay
// visible even when a turn's reasoning is collapsed (collapseAll mode).
const isWorkflowCompletionItem = (it: TurnItem) =>
  it.kind === 'single' && isWorkflowCompletionMessage(it.msg)
// Same for a sub-agent completion event. The delivery-timeout variant arrives
// under the `assistant` role, which lands mid-turn — collapsing it would hide
// the only notice that a result never made it into the session.
const isSubagentCompletionItem = (it: TurnItem) =>
  it.kind === 'single' && isSubagentCompletionMessage(it.msg)
// An MCP App (SEP-1865) render is anchored to its tool-call row (ToolCallLine
// mounts the sandboxed iframe below the row). Folding that row into a
// collapsed pane hides the interactive app — and re-expanding REMOUNTS the
// iframe, reloading the app and losing in-canvas state. Treat app-bearing
// tool calls like workflow_run / spawn_run cards: first-class, always visible.
// ``appToolCallIds`` is the set of tool_call_ids with a live render payload
// in chat.mcpApps for this slot (computed once per turn render).
// A row whose app has no live payload but names its spool record
// (`meta.mcp_app_ref`, written on the lead row) is one too: ToolCallLine
// rebuilds the frame from POST /api/mcp-apps/rebuild after a reload, a
// reopened chat or an unattended turn, and folded it would rebuild unseen.
const isMcpAppItem = (it: TurnItem, appToolCallIds: ReadonlySet<string>) =>
  it.kind === 'single' && it.msg.role === 'tool' &&
  (isRebuildableAppRow(it.msg) ||
    (typeof it.msg.meta?.tool_call_id === 'string' && appToolCallIds.has(it.msg.meta.tool_call_id)))
// An edit-tool row promoting an inline diff presentation (ToolCallLine
// renders a DiffBlock card or summary chip below the pill). It stays out of
// BOTH folds — a file change is a result, not a working step: the same class
// as the prose ```diff the final summary used to carry, which neither fold
// ever hid. Density relief is per-card (ToolCallLine's fold chip) plus the
// size caps in presentToolDiff, so an edit-heavy turn is N foldable cards,
// not an immovable wall (see rfc-tool-derived-diff-cards.md).
// The exception is a row the gateway stamped `file_change_recorded`: the
// turn's changed-files card lists that change, so the row is a working step
// and folds with the others (rfc-fold-recorded-edit-cards.md). A row without
// the stamp (another harness's write shape, a refused path, an older turn)
// keeps the rule above, since its card may be the only record of the edit.
const isDiffCardItem = (it: TurnItem) =>
  it.kind === 'single' && isDiffToolMessage(it.msg) && it.msg.meta?.file_change_recorded !== true
// An answered ask_question row carries the only record of the user's answers (its chip), so like a diff card it stays out of both folds.
const isAskAnsweredItem = (it: TurnItem) =>
  it.kind === 'single' && isAskAnsweredToolMessage(it.msg)
const isTool = (it: TurnItem, appToolCallIds: ReadonlySet<string>) =>
  it.kind === 'single' && it.msg.role === 'tool' && !isWorkflowRunItem(it) &&
  !isSpawnRunItem(it) && !isMcpAppItem(it, appToolCallIds) && !isDiffCardItem(it) &&
  !isAskAnsweredItem(it)
const isHiddenTool = (it: TurnItem) => it.kind === 'single' && it.msg.role === 'tool' && !isToolCallRow(it.msg.content)
const isConclusion = (it: TurnItem) => it.kind === 'single' && (it.msg.role === 'assistant' || it.msg.role === 'streaming' || it.msg.role === 'file')
/**
 * "Always visible" items — must render inline regardless of TurnBlock collapse state.
 * mcp_oauth: user must always see the Authorize button to act on it.
 * error: errors should never be hidden behind a "Worked through N steps" toggle.
 * mcp_app inject: an embedded app's ui/message delivery is the USER'S OWN action
 * (an Acknowledge click, a form submit) landing in the transcript — folding it
 * into the steps pane hides the record of what they did behind a toggle.
 * card: a change card or guide offer — only the user can confirm it, so
 * it is never folded away with the tool steps that proposed it.
 * crew_dispatch_notice: the Crew Mode dispatch notice and its "Open Board"
 * button exist to make a mid-turn dispatch visible — folding it into the steps
 * pane on the default collapseAll path would hide the one row it adds. The
 * Pause all notice (crew_paused_notice) stays visible for the same reason.
 * memory_change: the Shared Crew notice naming who replaced a Crew preference
 * or lesson lands mid-turn, beside the "Lesson saved" card; folded, the chat
 * keeps the card and loses the only line that says who changed the rule.
 * lesson_contradiction_removed: the row naming a lesson the contradiction check
 * removed lands after the saving turn's reply; a recovery's later reply would fold it.
 * agent_welcome: the agent's greeting (`welcomeMessage`) lands in the turn that
 * activated the agent, after the prompt, and is written for the user to read,
 * so it never folds with the steps.
 * agent_no_tools: the diagnosis and its tool-selection link must remain visible
 * after the answer completes, so the user can fix the agent.
 * mcp_sign_in_unsupported: the session-start notice that an MCP server's sign-in
 * cannot work on this harness. It is the only sign that the server never
 * connects, so it is never folded away either. mcp_client_secret_needed and
 * mcp_organization_sign_in_needed (`mcp_auth_blocked_notice.py`) say the same of
 * a server that waits for a client secret or the organization sign-in.
 * tools_withheld: the session-start notice that a tool, or a setting a tool
 * server needs, was refused or withheld from the agent, or that Kiro Crew's own
 * servers are missing. The gateway tags the row only then; a session-start notice
 * with information alone has no kind and folds.
 * project hooks row (`isProjectHooksNotice`): a folder's hooks row lands in the
 * turn before its tool rows, and its Turn on / Turn off is the only way to change
 * whether the folder's hooks run (or, blocked, why every tool call is refused),
 * so it is never folded with the steps.
 * section_marker: a boundary between units of work; folded away, it marks nothing.
 * background_job_stop: Kiro Crew stopped a background job, could not stop it, or lost
 * it. The turn the job's end starts would fold it once the agent replied. Its other
 * background-job rows (`background_tasks`) fold. memory_guard is the same stop made by
 * the host memory guard: that row's kind is `compaction`, so its notice id is read.
 */
const isAlwaysVisible = (it: TurnItem) => it.kind === 'single' && (
  it.msg.role === 'mcp_oauth' || it.msg.role === 'error' || it.msg.role === 'card' ||
  it.msg.role === 'section_marker' ||
  it.msg.meta?.kind === 'crew_dispatch_notice' || it.msg.meta?.kind === 'crew_paused_notice' ||
  it.msg.meta?.kind === 'memory_change' || it.msg.meta?.kind === 'lesson_contradiction_removed' ||
  it.msg.meta?.kind === 'agent_welcome' || it.msg.meta?.kind === 'agent_no_tools' ||
  it.msg.meta?.kind === 'mcp_sign_in_unsupported' || it.msg.meta?.kind === 'mcp_servers_left_out' ||
  it.msg.meta?.kind === 'mcp_client_secret_needed' || it.msg.meta?.kind === 'mcp_organization_sign_in_needed' ||
  it.msg.meta?.kind === 'tools_withheld' ||
  it.msg.meta?.kind === 'background_job_stop' || it.msg.meta?.notice === 'memory_guard' ||
  isProjectHooksNotice(it.msg) ||
  (it.msg.role === 'inject' && (it.msg.meta?.injectKind === 'mcp_app' || it.msg.meta?.injectKind === 'webhook'))
)

/**
 * Assistant text containing render-significant payloads must stay visible
 * even when reasoning is collapsed. Currently detects:
 *   - <mcwidget>…</mcwidget> bodies
 *   - markdown image embeds: ![alt](path)
 * Without this, a widget or image emitted between tool calls gets folded
 * into the "Worked through N steps" pane and the user can't see it.
 */
const HAS_RENDERABLE_RE = /<mcwidget(?:\s|>)|!\[[^\]]*\]\([^)]+\)/
const isRenderable = (it: TurnItem) =>
  it.kind === 'single' && isConclusion(it) && (it.msg.role === 'file' || HAS_RENDERABLE_RE.test(it.msg.content))

/**
 * A mid-turn hand-back: an assistant message carrying an [OPTIONS:] follow-up
 * marker. The agent emits that marker ONLY when it believes it is ending the
 * turn, so a message bearing it is by construction a user-facing hand-back — a
 * direct signal of *intent*, not a proxy for importance. (Gating on [OPTIONS:]
 * rather than a length / size heuristic is deliberate: the collapse setting is
 * literally "hide intermediate reasoning", so gating on size would override a
 * preference the user set on purpose.) A single turn can contain SEVERAL
 * hand-backs when the
 * agent resumes in the same turn — after a denied tool call, an auto-nudge /
 * monitor cycle, a queued message, or an injected subagent / workflow
 * completion — but findConclusionIdx keeps only the LAST one, so every earlier
 * hand-back would otherwise be buried in the collapse pane. Surfacing each one
 * inline fixes that.
 *
 * Asks the marker module rather than probing a regex: a candidate whose terminator
 * belongs to an unmatched opener is NOT a marker, and only that module can tell.
 */
function hasOptionsMarker(text: string): boolean {
  return findOptionMarkers(text).length > 0
}
const isHandBack = (it: TurnItem) =>
  it.kind === 'single' && isConclusion(it) && hasOptionsMarker(it.msg.content)

/**
 * A message the agent explicitly marked to survive the collapse: a substantive
 * mid-turn deliverable (a report or synthesis followed by more tool calls or a
 * short sign-off) carrying the invisible `<!-- keep-visible -->` marker (#7948).
 * Without it, findConclusionIdx keeps only the LAST substantive message and a
 * deliverable emitted before a terminal tool call folds into the collapse pane.
 * Same design rule as isHandBack above: gate on an explicit intent marker, not
 * on size — the collapse setting is a user preference, so only a direct signal
 * of agent intent may exempt a message from it. The marker is an HTML comment,
 * so the rendered message shows nothing extra (rehypeRaw emits a comment node,
 * which the react renderer skips).
 */
const isKeepVisible = (it: TurnItem) =>
  it.kind === 'single' && isConclusion(it) && hasKeepVisibleMarker(it.msg.content)

/**
 * READ-ONLY COMPAT for transcripts written by the retired Crew Mode: a
 * forwarded topic result, a meta render, or a question back to the user. That
 * mode broke this component's central assumption — that the LAST assistant
 * message of a turn is the conclusion and the earlier ones are reasoning —
 * because each forward was the FINAL answer for a different topic, so
 * collapsing all but the last hides answers the user asked for. Nothing writes
 * these rows any more (the dispatcher is gone), but the sessions it wrote are
 * still the user's record, so the persisted marker keeps rendering them open.
 * Keyed on the persisted `meta.crew_reply` (the durable signal — the periodic
 * slot flush keeps `meta` for every role but `cls` only for role === 'system'),
 * with the older `crew-reply` class as a fallback for rows written before the
 * marker moved.
 */
const isCrewReply = (it: TurnItem) =>
  it.kind === 'single' && isConclusion(it) &&
  (it.msg.meta?.crew_reply === true || /(^|\s)crew-reply(\s|$)/.test(it.msg.cls || ''))

/** A renderable assistant message (widget/image), a mid-turn hand-back
 *  ([OPTIONS:] marker), a keep-visible-marked deliverable (#7948), a legacy
 *  crew-mode answer, a role that must surface inline (mcp_oauth, error), a
 *  workflow_run / spawn_run / workflow-completion / sub-agent-completion card,
 *  an MCP App-bearing tool call (interactive iframe anchored to the row), a
 *  diff card, an answered ask_question row, or a row the caller pins
 *  (`pinnedRows`, see findPinnedRows).
 *  All bypass the collapse pane. */
const NO_PINNED_ROWS: ReadonlySet<TurnItem> = new Set()
const isVisibleInline = (it: TurnItem, appToolCallIds: ReadonlySet<string>, pinnedRows = NO_PINNED_ROWS) =>
  pinnedRows.has(it) ||
  isRenderable(it) || isHandBack(it) || isKeepVisible(it) || isAlwaysVisible(it) || isCrewReply(it) ||
  isWorkflowRunItem(it) || isSpawnRunItem(it) ||
  isSubagentCompletionItem(it) ||
  isWorkflowCompletionItem(it) || isMcpAppItem(it, appToolCallIds) ||
  isDiffCardItem(it) || isAskAnsweredItem(it)

/** How many tool-call rows a RUNNING turn keeps open. */
const LIVE_ACTIVITY_WINDOW = 5

/** A hidden Approved:/Refused: completion row renders nothing in every host, so it is
 *  never folded and never counted: one call is one step. A notice the user
 *  dismissed draws nothing either, so it is not a step to expand onto. */
const isCountedRow = (it: TurnItem, isDismissedNotice: (m: ChatMessage) => boolean) =>
  !isHiddenTool(it) && !(it.kind === 'single' && isDismissedNotice(it.msg))

type FoldMode = 'interim' | 'collapseAll' | 'default'

/**
 * The rows a turn MAY fold, before live rows are taken out (see the fold rule
 * in TurnBlock). Ascending indices into `items`.
 *
 * - Both phases: every tool row older than the newest LIVE_ACTIVITY_WINDOW.
 *   The window is counted over all tool rows FIRST, so a live row among the
 *   newest five never shifts an older one into view.
 * - Settled, on top: the mode's own collapse. Default folds every tool row;
 *   collapseAll folds what precedes the conclusion, or every working step
 *   when the turn has none (collapseAllFoldRange); an interim fan-out folds
 *   every row. `isVisibleInline` rows never fold.
 *
 * The settled set contains the running set, so completion only ever folds
 * more rows. It never opens a row the window had folded.
 */
function foldCandidates(items: TurnItem[], appToolCallIds: ReadonlySet<string>, mode: FoldMode, complete: boolean, cut: boolean, pinnedRows: ReadonlySet<TurnItem>, isDismissedNotice: (m: ChatMessage) => boolean): number[] {
  const tools = items.flatMap((it, i) => isTool(it, appToolCallIds) && isCountedRow(it, isDismissedNotice) ? [i] : [])
  const out = new Set(tools.slice(0, Math.max(0, tools.length - LIVE_ACTIVITY_WINDOW)))
  if (complete && mode === 'default') tools.forEach(i => out.add(i))
  if (complete && mode !== 'default') {
    const { end, wholeTurn } = mode === 'interim'
      ? { end: items.length, wholeTurn: false }
      : collapseAllFoldRange(items, cut)
    const pinned = mode === 'interim' ? NO_PINNED_ROWS : pinnedRows
    for (let i = 0; i < end; i++) {
      const it = items[i]
      if (wholeTurn && !isWorkingStepRow(it)) continue
      if (isCountedRow(it, isDismissedNotice) && !isVisibleInline(it, appToolCallIds, pinned)) out.add(i)
    }
  }
  return Array.from(out).sort((a, b) => a - b)
}

const NO_ACTIVE_KEYS: ReadonlySet<string> = new Set()

/** Row `k`'s activity reporter: each call marks the row live and returns the
 *  undo. Built here, outside the component, because the block caches it for
 *  its whole life: a closure made during a render keeps that render's scope
 *  (its items and row elements) alive through V8's shared closure context. */
function makeRowReporter(
  k: string,
  activeCounts: Map<string, number>,
  setActiveKeys: (update: (s: ReadonlySet<string>) => ReadonlySet<string>) => void,
): RowActivityReporter {
  return () => {
    const n = (activeCounts.get(k) ?? 0) + 1
    activeCounts.set(k, n)
    if (n === 1) setActiveKeys(s => new Set(s).add(k))
    return () => {
      const m = (activeCounts.get(k) ?? 1) - 1
      if (m > 0) { activeCounts.set(k, m); return }
      activeCounts.delete(k)
      setActiveKeys(s => { if (!s.has(k)) return s; const next = new Set(s); next.delete(k); return next })
    }
  }
}

/** The tool call rendered an MCP App (persisted on the message), so its row may host one again. */
const NEVER_LIVE = (): boolean => false
const hadMcpApp = (it: TurnItem) => it.kind === 'single' && it.msg.meta?.mcp_app === true

/** Stable empty set so the mcpApps selector returns a referentially-equal
 *  value when the slot has no app renders (avoids useless re-renders). */
const EMPTY_ID_SET: ReadonlySet<string> = new Set()

/** Strip steering notes, OPTIONS/markdown formatting, and format chars; return visible text length. */
function substantiveLength(text: string): number {
  return stripOptionMarkers(extractSteeringAcks(text).cleaned)
    .replace(/\p{Cf}/gu, '')
    .replace(/[#*_`>\-|]/g, '')
    .trim().length
}

/**
 * Find the index of a turn's conclusion item: the last `isConclusion` item that
 * is substantive (>= 50 chars), falling back to the last `isConclusion` item of
 * any length, else -1. System notice rows (a watchdog recycle, a compaction)
 * never qualify: they trail the answer and must not displace it. Nor does any
 * row after the turn's last stamped reply (`isTurnEnd`, the reply the runner
 * recorded): a workflow result or another writer's row landing after it would
 * otherwise fold the turn's final answer. Shared by the
 * auto-expand decision and the render split so the "what's the always-visible
 * conclusion vs collapsed reasoning" answer can't drift between them (a
 * mismatch wrongly expands reasoning above a visible match and pushes it down).
 */
function findConclusionIdx(items: TurnItem[]): number {
  let conclusionIdx = -1
  let fallbackIdx = -1
  const lastReply = items.findLastIndex(it => it.kind === 'single' && isTurnEnd(it.msg))
  for (let i = lastReply >= 0 ? lastReply : items.length - 1; i >= 0; i--) {
    const it = items[i]
    if (isConclusion(it) && !(it.kind === 'single' && isSystemNoticeRow(it.msg))) {
      if (fallbackIdx === -1) fallbackIdx = i
      if (it.kind === 'single' && substantiveLength(it.msg.content) >= 50) { conclusionIdx = i; break }
    }
  }
  return conclusionIdx === -1 ? fallbackIdx : conclusionIdx
}

/**
 * Where the collapseAll fold stops: the conclusion's index, so everything the
 * agent did BEFORE handing the user its conclusion may fold. A turn with no
 * conclusion handed the user nothing, so there is nothing to keep out of the
 * fold and every row is a working step: the end is the whole turn. That is a
 * quiet `nothing_to_do` end, a turn that stopped on an error, and the rows
 * above a mid-turn steer: the steer is its own display row (the pinned-prompt
 * band pins it, so it cannot live inside a turn), which leaves the work before
 * it as a turn of its own with no answer. A conclusion at `0` is the other
 * boundary, nothing precedes it. Mapping "no conclusion" to `0` instead left
 * every such turn flat, each tool row expanded.
 *
 * `wholeTurn` marks that fold, and it folds only WORKING STEPS
 * (isWorkingStepRow). A turn with no answer usually ends on the row that says
 * why: a Stop card, a `notice`, a compaction or stuck-turn notice. Those rows
 * are not the agent's work, they are the turn's outcome, so they stay in view.
 * An allowlist, not a list of exemptions, so a row kind added later stays
 * visible rather than silently folding. A turn that has a conclusion folds
 * exactly as before.
 *
 * A `cut` turn (the foot of a window of old rows) has no conclusion yet: the last
 * reply loaded is most likely a step, and shown as the answer it would leave the
 * screen when the rest of the turn arrives below it.
 */
const collapseAllFoldRange = (items: TurnItem[], cut: boolean): { end: number; wholeTurn: boolean } => {
  const conclusionIdx = cut ? -1 : findConclusionIdx(items)
  return conclusionIdx < 0
    ? { end: items.length, wholeTurn: true }
    : { end: conclusionIdx, wholeTurn: false }
}

/** The agent's own text (a system notice is the gateway's, not the agent's). */
const isAgentTextRow = (it: TurnItem): boolean =>
  it.kind === 'single' && (it.msg.role === 'assistant' || it.msg.role === 'streaming') && !isSystemNoticeRow(it.msg)

/** A row the agent produced while working: a tool call, a reasoning burst, or
 *  its own text. */
const isWorkingStepRow = (it: TurnItem): boolean => {
  if (it.kind !== 'single') return it.kind === 'group'
  return it.msg.role === 'tool' || isAgentTextRow(it) || isReasoningBurst(it)
}

/**
 * A tool-refusal recovery card whose dispatch ended on a substantive message,
 * plus that message. The gateway queues the recovery after the dispatch ends,
 * so the reply to it becomes the turn's conclusion and would fold a message the
 * user has already read. Text followed by a tool call is working narration and
 * still folds; other recovery kinds resume an interrupted dispatch.
 */
function findAnsweredRefusalRows(items: TurnItem[]): ReadonlySet<TurnItem> {
  const rows = new Set<TurnItem>()
  items.forEach((it, i) => {
    const prev = items[i - 1]
    if (it.kind === 'single' && it.msg.role === 'inject' && parseRecoveryMessage(it.msg.content)?.kind === 'refusal' &&
        prev?.kind === 'single' && isConclusion(prev) && substantiveLength(prev.msg.content) >= 50) {
      rows.add(prev)
      rows.add(it)
    }
  })
  return rows
}

/**
 * A reply the runner ended a turn on and then resumed, plus the `recovery` row
 * that resumed it. An error, a capacity retry or a cancel stamps the reply it
 * cut short (`turn_stats`, see `isTurnEnd`), and the recovery inject continues
 * the SAME turn, so the recovered remainder lands in this block as its
 * conclusion and the first half of the answer would fold as a step: the reader
 * gets a sentence that starts mid-thought. Between the stamped reply and the
 * recovery only the rows that report on the turn (an error card, a system
 * notice) or another writer's envelope may sit, the rows `answerEndIndex`
 * passes over; text a tool call followed is working narration and still
 * folds, as above. A cut reply without the stamp (a transcript older than the
 * stamp) has no such signal and folds as before. The synthesis row directly
 * above the cut reply, when there is one, is pinned with it: the grouper opens
 * the answer's turn on that row (`isSynthesisInjection`), so with the two
 * halves pinned it would be the one row left for a toggle to hide, and `main`
 * shows it, its two-row turn being too short to wrap. A synthesis row a tool
 * call separates from the reply folds with that step, as it does on `main`.
 */
function findResumedReplyRows(items: TurnItem[]): ReadonlySet<TurnItem> {
  const rows = new Set<TurnItem>()
  items.forEach((it, i) => {
    if (it.kind !== 'single' || !isRecoveryInjection(it.msg)) return
    let k = i - 1
    while (k >= 0) {
      const between = items[k]
      if (between.kind !== 'single' || !(isTurnStatusRow(between.msg) || isEnvelopeRow(between.msg))) break
      k--
    }
    const cut = k >= 0 ? items[k] : undefined
    if (cut?.kind === 'single' && isTurnEnd(cut.msg)) {
      rows.add(cut)
      rows.add(it)
      const lead = items[k - 1]
      if (lead?.kind === 'single' && isSynthesisInjection(lead.msg)) rows.add(lead)
    }
  })
  return rows
}

/** A reply the agent had finished when its turn read a notice about work that
 *  runs beside it and went on (`ANSWER_BEFORE_NOTICE_META_KEY` in the gateway):
 *  a workflow's step or end, a background job's end. */
const isAnswerBeforeNotice = (it: TurnItem): boolean =>
  it.kind === 'single' && it.msg.role === 'assistant' && it.msg.meta?.answer_before_notice === true

/** The rows a turn pins out of the collapse-all fold on top of `isVisibleInline`:
 *  an answer and the tool-refusal card that followed it, a reply cut short
 *  and resumed with the recovery row that resumed it and the synthesis row
 *  that led it, and the answer a notice followed. Of several such answers only
 *  the first is for the person; each later one is about the notice before it,
 *  and folds. Under a person's message sent while a turn ran (`sentMidTurn`), the
 *  answer to it too, which is rarely the block's last text: after a `steer`, the
 *  first substantive reply, since the agent answers and then goes back to the work it
 *  was doing (after a `steerCutReply`, the first one past the next tool step, since
 *  the text before it is the rest of the reply the steer cut); after a `queued` send,
 *  each run turn's last reply, since the block holds the end of the turn it waited
 *  for and the turn that took it. */
function findPinnedRows(items: TurnItem[], midTurn?: SentMidTurn): ReadonlySet<TurnItem> {
  const rows = new Set<TurnItem>(findAnsweredRefusalRows(items))
  for (const it of findResumedReplyRows(items)) rows.add(it)
  const answer = items.find(isAnswerBeforeNotice)
  if (answer) rows.add(answer)
  if (midTurn === 'steer' || midTurn === 'steerCutReply') {
    const from = midTurn === 'steer' ? 0 : items.findIndex(isToolStep)
    const reply = from < 0 ? undefined : items.slice(from).find(isSubstantiveReply)
    if (reply) rows.add(reply)
  } else if (midTurn === 'queued') {
    for (const it of items) if (it.kind === 'single' && isTurnEnd(it.msg)) rows.add(it)
  }
  return rows
}

/** The agent's own text, at least as long as `findConclusionIdx` asks of a conclusion. */
const isSubstantiveReply = (it: TurnItem): boolean =>
  it.kind === 'single' && it.msg.role === 'assistant' && !isSystemNoticeRow(it.msg) && substantiveLength(it.msg.content) >= 50

/** A tool call row. No grouper puts one in a `group`: those hold reasoning and
 *  permission rows, which are not the step a cut reply's rest runs up to. */
const isToolStep = (it: TurnItem): boolean => it.kind === 'single' && it.msg.role === 'tool'

/**
 * Fold a turn's reasoning bursts into ONE `thinking` row, hoisted to the TURN
 * TOP.
 *
 * chatSlice opens a fresh `thinking` message per burst — one above every tool
 * step it explains (#4178). That keeps the live stream anchored correctly, but
 * a long agentic turn (a prepare-pr round, a monitor cycle) settles into a WALL
 * of a dozen-plus collapsed "Thought process" rows once the interleaved tool
 * calls fold away. This merges every content-bearing burst of the turn into a
 * single synthetic row.
 *
 * WHY TOP, not the first burst's slot: reasoning is client-only and never
 * persisted, so the `chat_done` slot refresh rebuilds the turn from server
 * history (which has no reasoning) and `mergePreservedThinking` re-inserts the
 * saved bursts. It anchors each burst on its FOLLOWING tool call (#4578/#4218),
 * which keeps the burst↔tool 1:1 case interleaved — but history holds ONE
 * assistant answer row for ALL bursts (segment flush is gated on pending text),
 * so any burst NOT followed by a distinct tool (trailing reasoning, or several
 * bursts collapsing onto that one answer row) falls back to the answer-text
 * anchor and lands at the TAIL, below the answer and its footer. Anchoring the
 * merged row at the first burst's position would therefore drop it below the
 * answer for exactly those turns. Pinning it to the turn top instead makes the
 * folded row's position independent of where the refresh parked the bursts:
 * live (interleaved) and reloaded (piled at the tail) both render one reasoning
 * row above the turn's output, matching the pre-#4178 single-block placement.
 *
 * The merge is render-only: the per-burst messages in the store are untouched,
 * so nothing downstream of the transcript (persistence, search idx, the live
 * accumulation in sseThinkingChunk) changes. The synthetic row reuses the first
 * burst's message object (and therefore its `clientTs`, so `messageRowKey` is
 * stable across renders) with the concatenated content, and keeps that burst's
 * `idx` so `renderItem`'s `renderMessage(idx, msg)` still keys it.
 *
 * Because the content GROWS as later bursts arrive (and as the open burst
 * streams), ThinkingBlock's content-growth liveness fires on the merged row too
 * — so a running turn shows ONE live "Thinking" line with the streaming tail
 * rather than sprouting a new row per burst, and it settles to a single
 * "Thought process" when the turn goes quiet. Empty placeholder `thinking` rows
 * (no content) are left in place, so a bare "Thinking…" placeholder is
 * unaffected; a single burst already sitting at the top is returned untouched.
 */
function mergeTurnThinking(items: TurnItem[]): TurnItem[] {
  const thinkingPositions: number[] = []
  const bursts: Extract<TurnItem, { kind: 'single' }>[] = []
  for (let i = 0; i < items.length; i++) {
    const it = items[i]
    // Shared with the wrap gate that routes multi-burst batches here — see
    // isReasoningBurst in groupDisplayItems.ts for why there is ONE definition.
    if (isReasoningBurst(it)) { thinkingPositions.push(i); bursts.push(it) }
  }
  if (thinkingPositions.length === 0) return items
  // A single burst already at the top is the settled, correct shape (the live
  // path and a 1:1 reload both produce it) — leave it, so a plain reasoning
  // turn is not needlessly rewritten.
  if (thinkingPositions.length === 1 && thinkingPositions[0] === 0) return items
  const first = bursts[0]
  const merged = bursts.map(b => b.msg.content).join('\n\n')
  const mergedItem: TurnItem = { kind: 'single', msg: { ...first.msg, content: merged }, idx: first.idx }
  const drop = new Set(thinkingPositions)
  // Hoist the merged reasoning to the turn top; every other item keeps its order.
  const out: TurnItem[] = [mergedItem]
  for (let i = 0; i < items.length; i++) {
    if (!drop.has(i)) out.push(items[i])
  }
  return out
}

/* Row keys, by message identity.
 *
 * The keys for a turn's rows come from `uniqueRowKeys` — the transcript's own
 * `row-<identity>` / `grp-<identity>` scheme with its collision tie-break — fed
 * by `useStableMessageKey`, the ONE spelling of the per-message identity rule
 * (`clientTs` → `ts` → a minted id) every virtualized host keys rows with. So a
 * turn's rows are keyed exactly as the transcript keys the turn, and a change to
 * that rule cannot de-sync the two.
 *
 * Why identity and not an index: a `single`'s `idx` and a `group`'s `startIdx`
 * are array positions in the transcript, and a history backfill (older page
 * landing) renumbers every one of them while leaving message identities intact
 * — so an index-keyed wrapper would remount every row below the prepend, an
 * inline MCP App iframe among them. The mapped position is worse still:
 * `mergeTurnThinking` hoists a later reasoning burst above earlier rows on the
 * next flush. Every render path keys visible rows through these, in the
 * streaming and the folded render alike (#11083).
 *
 * The minted-id fallback only ever applies to a message with neither timestamp.
 * `mergeTurnThinking`'s merged row spreads its first burst, so it carries that
 * burst's `ts` and keys on it; a timestamp-less burst would mint a new id per
 * flush (a fresh object each time) and re-key that one collapsed row, never an
 * app row, which is always a tool message with a `ts`. */

/** Collapsible agent turn. collapseAll=false (default): only tool calls collapse. collapseAll=true: all working steps collapse, only final assistant text visible, unless ExpandStepsContext is true.
 *
 *  ``appToolCallIds``: tool_call_ids in THIS pane's slot that have a live MCP
 *  App render payload. Those rows carry an interactive iframe and must never
 *  fold into the collapse (see isMcpAppItem). Passed in as a prop rather than
 *  read from Redux so this component stays store-free — app-sdk/ChatMessageList
 *  renders it for ChatEmbed with no Provider mounted, and a pane must scope the
 *  set to its OWN session key, not the globally-active slot. A host that passes
 *  no set is still safe: an app-bearing pill reports itself live (rowActivity).
 *
 *  ``mayBeLive``: a host hint that a row may still report itself live, so a
 *  closed settled fold keeps its content mounted (ChatPage: a pill the user
 *  opened, read from its own disclosure map). Without it such a row folds
 *  after a remount, as it always did.
 */
function TurnBlock({ turn, renderItem, collapseAll = false, appToolCallIds = EMPTY_ID_SET, disclosure, disclosureKey, onDisclosureChange, mayBeLive = NEVER_LIVE, browserLiveSessionKey, desktopLiveSessionKey, live }: { turn: Extract<DisplayItem, {kind:'turn'}>; renderItem: (item: TurnItem, i: number) => ReactNode; collapseAll?: boolean; appToolCallIds?: ReadonlySet<string>; disclosure?: boolean; disclosureKey?: string; onDisclosureChange?: (key: string, expanded: boolean) => void; mayBeLive?: (it: TurnItem) => boolean;
  /** The session this turn belongs to. With it, a turn that called the `browser`
   *  tool shows its live-browser card (BrowserLiveCard) and a turn that called
   *  Computer Use its live desktop card (ComputerUseLiveCard); without it (a host
   *  that cannot name the session) the turn renders as before. */
  browserLiveSessionKey?: string
  /** The session, for a host that shows the live desktop card alone (a chat pane). */
  desktopLiveSessionKey?: string
  /** What the turn draws beyond its rows (`useTurnLive`): a live card kept running past a
   *  steer, and the windows its sub-agents drive. */
  live?: TurnLive }) {
  // memo() bails out of the provider-level language repaint, so this component
  // subscribes to language generation itself: its i18nT() strings must
  // re-translate even when no prop moves.
  useLanguageGeneration()

  // ONE disclosure for the whole life of the turn, running and settled alike.
  // Folded is the default in both phases; `true` opens the fold, whichever
  // rows it holds right now. It is HOST-OWNED when the host passes
  // `disclosure`, because the transcript is virtualised and row-local state
  // dies on every unmount. Deriving the view from this one value at render
  // time is what keeps a choice across completion, a resume and a remount,
  // with no effect that corrects the view a frame late.
  const [localOpen, setLocalOpen] = useState(false)
  const open = disclosure ?? localOpen
  const setOpen = useCallback((next: boolean) => {
    if (onDisclosureChange && disclosureKey !== undefined) onDisclosureChange(disclosureKey, next)
    else setLocalOpen(next)
  }, [onDisclosureChange, disclosureKey])

  // Fold the turn's reasoning bursts into ONE `thinking` row (see
  // mergeTurnThinking). Every render path below reads THIS list, not
  // turn.items, so a running turn shows one live reasoning line and a settled
  // turn shows one collapsed "Thought process" instead of a per-burst wall.
  const items = useMemo(() => mergeTurnThinking(turn.items), [turn.items])
  const pinnedRows = useMemo(() => findPinnedRows(items, turn.sentMidTurn), [items, turn.sentMidTurn])
  const browserLive = useMemo(() => (browserLiveSessionKey ? browserPlacement(items) : null), [items, browserLiveSessionKey])
  const desktopKey = browserLiveSessionKey ?? desktopLiveSessionKey
  const placedDesktop = live?.desktopCards
  const desktopCards = useMemo(() => (desktopKey ? desktopPlacements(items, placedDesktop) : []), [items, desktopKey, placedDesktop])
  const agentRuns = useMemo(() => (desktopKey ? (live?.runs ?? []).map(run => ({ run, after: Math.max(0, itemOfRun(items, run)) })) : []), [items, desktopKey, live])
  // One React key per row of `items`, by message identity (see the block
  // comment above); `rowKey(i)` indexes THIS list.
  const msgKey = useStableMessageKey()
  const keys = useMemo(() => uniqueRowKeys(items, msgKey), [items, msgKey])
  const rowKey = (i: number): string => keys[i] ?? `pos-${i}`

  // Live rows. A row's content reports itself through RowActivityContext
  // (running, awaiting approval, hosting an MCP App, opened by the user), and
  // a row holding keyboard focus is live too. Counted per key, since a group
  // row can hold several reporters.
  const [activeKeys, setActiveKeys] = useState<ReadonlySet<string>>(NO_ACTIVE_KEYS)
  const activeCounts = useRef(new Map<string, number>())
  const reporters = useRef(new Map<string, RowActivityReporter>())
  const reporterFor = (k: string): RowActivityReporter => {
    let r = reporters.current.get(k)
    if (!r) {
      r = makeRowReporter(k, activeCounts.current, setActiveKeys)
      reporters.current.set(k, r)
    }
    return r
  }
  // What a page of rows unfolds in a turn that was cut opens at once: no act of the
  // reader asked for it, and an ease would move the text under their scroll.
  const [eased, setEased] = useState(!turn.cut)
  // The row holding keyboard focus, read from document focus events: rows
  // are siblings with no shared parent element, and a fold under the focused
  // element would drop focus to <body>.
  const [focusedKey, setFocusedKey] = useState<string | null>(null)
  const keysRef = useRef(keys)
  keysRef.current = keys
  useEffect(() => {
    const onFocusIn = (e: FocusEvent) => {
      const k = (e.target as Element | null)?.closest?.('[data-fold-row]')?.getAttribute('data-fold-row') ?? null
      setFocusedKey(k !== null && keysRef.current.includes(k) ? k : null)
    }
    // A null relatedTarget with the document unfocused means focus left the
    // page (keep the row); with the document focused it moved to nothing here.
    const onFocusOut = (e: FocusEvent) => { if ((!e.relatedTarget) && document.hasFocus()) setFocusedKey(null) }
    document.addEventListener('focusin', onFocusIn)
    document.addEventListener('focusout', onFocusOut)
    return () => {
      document.removeEventListener('focusin', onFocusIn)
      document.removeEventListener('focusout', onFocusOut)
    }
  }, [])

  // The fold rule, one for both phases: the candidates (foldCandidates) minus
  // every live row. A row that is running, awaiting approval, hosting an app,
  // opened by the user or focused never folds, whatever the disclosure says.
  // A ChatPanel mounted with `expandSteps` shows its working steps inline,
  // whatever the user's "Show Thinking Inline" setting says.
  const expandSteps = useContext(ExpandStepsContext)
  const mode: FoldMode = turn.interim ? 'interim' : collapseAll && !expandSteps ? 'collapseAll' : 'default'
  // A dismiss drops its notice from the count at once, not on the next flush.
  const isDismissedNotice = useDismissedSpecHooksNotice()
  const candidates = useMemo(
    () => foldCandidates(items, appToolCallIds, mode, turn.complete, !!turn.cut, pinnedRows, isDismissedNotice),
    [items, appToolCallIds, mode, turn.complete, turn.cut, pinnedRows, isDismissedNotice],
  )
  const fold = useMemo(() => {
    const rows = new Set<number>()
    let first = -1
    for (const i of candidates) {
      const k = keys[i] ?? `pos-${i}`
      if (activeKeys.has(k)) continue
      // The toggle's place ignores focus: tabbing from a row onto the toggle
      // must not move (and so remount) the toggle that just took focus.
      if (first < 0) first = i
      if (k !== focusedKey) rows.add(i)
    }
    return { rows: rows as ReadonlySet<number>, first: (rows.size > 0 || open) ? first : -1 }
  }, [candidates, keys, activeKeys, focusedKey, open])

  // A search match inside the fold opens it: a folded row is not rendered
  // visibly, so its <mark> would be invisible. A match in a row already on
  // screen leaves the fold alone, or opening it would push the match down.
  const { term, currentMessageIdx } = useSearchHighlight()
  const matchInFold = useMemo(() => {
    if (!term || currentMessageIdx < 0) return false
    for (const i of fold.rows) {
      const it = items[i]
      if (it.kind === 'single' ? it.idx === currentMessageIdx
        : it.kind === 'group' && currentMessageIdx >= it.startIdx && currentMessageIdx < it.startIdx + it.msgs.length) return true
    }
    return false
  }, [items, term, currentMessageIdx, fold.rows])
  // The message a jump just highlighted opens the fold the same way, so the
  // reader lands on a row they can see.
  const { ts: revealTs, mid: revealMid, seq: revealSeq, claimScroll, scrollerEl } = useJumpReveal()
  const jumpInFold = useMemo(() => {
    if (!revealTs) return false
    for (const i of fold.rows) {
      const it = items[i]
      if (it.kind === 'single' ? isJumpTarget(it.msg, revealTs, revealMid) : it.kind === 'group' && it.msgs.some(m => isJumpTarget(m, revealTs, revealMid))) return true
    }
    return false
  }, [items, revealTs, revealMid, fold.rows])
  const jumpInTurn = useMemo(
    () => !!revealTs && items.some(it => it.kind === 'single' ? isJumpTarget(it.msg, revealTs, revealMid) : it.msgs.some(m => isJumpTarget(m, revealTs, revealMid))),
    [items, revealTs, revealMid],
  )
  // Held in a ref so an inline parent callback cannot re-fire this effect.
  const setOpenRef = useRef(setOpen)
  setOpenRef.current = setOpen
  useEffect(() => { if (matchInFold || jumpInFold) setOpenRef.current(true) }, [matchInFold, jumpInFold, revealSeq])
  // The jump scrolls to this whole turn, which can be taller than the viewport;
  // bring the highlighted row itself into view, once any fold hiding it has
  // opened.
  // shortcut: waits out the 200 ms fold transition on a timer; move to the row's
  // transitionend if the fold's timing ever changes.
  useEffect(() => {
    if (!jumpInTurn || !revealTs) return
    const t = setTimeout(() => {
      // The transcript's own row: not the measuring farm's copy, nor one authored in a message.
      // Searched in this pane's own transcript: split panes can show the same
      // transcript, so the same timestamp can mark a row in another pane.
      const rows = (scrollerEl() ?? document).querySelectorAll<HTMLElement>('[data-jump-target]')
      const row = Array.from(rows).find(el => el.dataset.jumpTarget === revealTs && !el.closest('[data-farm-index]') && !el.closest(`[${MESSAGE_BODY_ATTR}]`))
      if (!row) return
      // The jump's settle poll centres the whole turn each frame; end it first.
      claimScroll()
      row.scrollIntoView({ block: 'center' })
    }, 250)
    // A reader who scrolls while the fold opens has taken over: the row scroll
    // must not pull them back, as the jump's own settle poll does not.
    const detach = attachUserScrollIntent(scrollerEl() ?? undefined, () => clearTimeout(t))
    return () => { clearTimeout(t); detach() }
  }, [jumpInTurn, revealTs, revealSeq, claimScroll, scrollerEl])

  const candidateSet = useMemo(() => new Set(candidates), [candidates])
  // The fold hides or dims the pill that draws its refusal's cron Fork hint, so
  // the toggle draws it, open or closed, and the pills in the fold draw none
  // (CronForkHintInFoldContext). Pair each offer with its own Tool: occurrence,
  // as ToolCallLine does, because a backend restart can reuse a tool_call_id.
  const forkOfferRows = useMemo(() => {
    const messages = items.flatMap(it => it.kind === 'single' ? [it.msg] : it.msgs)
    const index = selectToolRowIndex(messages, [])
    return new Set(messages.filter(message =>
      message.role === 'tool' && isToolCallRow(message.content) &&
      denySibling(index, message.meta?.tool_call_id as string | undefined, message)?.meta?.fork_offer === 'cron'))
  }, [items])
  const forkHintInFold = Array.from(fold.rows).some(i => {
    const it = items[i]
    return (it.kind === 'single' ? [it.msg] : it.msgs).some(message => forkOfferRows.has(message))
  })
  const count = fold.rows.size
  // The collapse-all pill names the folded replies that hold text; an interim
  // fan-out fold does not, as the synthesis below restates its replies.
  const messages = mode === 'collapseAll' ? Array.from(fold.rows, i => items[i]).filter(it => it.kind === 'single' && isAgentTextRow(it) && !isHiddenInvisibleAssistantRow(it.msg, { fileChips: false, steerChip: false })).length : 0
  // "Earlier" only holds while nothing the fold skipped sits above the toggle.
  // A live row older than the folded ones keeps its place there, so the
  // running label falls back to the neutral tool-call count.
  const liveAboveFold = fold.first > 0 && candidates.some(i => i < fold.first)
  const label = !turn.complete && !liveAboveFold
    ? (open ? i18nT('pages.chat.turnBlock.hide_earlier_steps') : i18nT('pages.chat.turnBlock.earlier_step', { count }))
    : mode === 'default' || !turn.complete
      ? (open ? i18nT('pages.chat.turnBlock.hide_tool_calls') : i18nT('pages.chat.collapsibleToolGroup.tool_call', { count }))
      : open ? i18nT('pages.chat.thinkingBlock.hide_reasoning')
        : messages > 0
          ? i18nT('pages.chat.turnBlock.worked_through_step_with_messages', { count, messages: i18nT('pages.chat.turnBlock.folded_message', { count: messages }) })
          : i18nT('pages.chat.turnBlock.worked_through_step', { count })

  // ONE render for every mode and both phases. Each row is a plain keyed
  // <div> in one flat list, so a fold, an unfold, the completion flip, a
  // reorder or a history backfill never changes a row's element, parent or
  // key (the row-identity rule: a re-parented row remounts, and a remounted
  // MCP App iframe reloads and loses its state). Folding collapses that same
  // element's one grid track to 0fr (with `inert`), so a row folding out of
  // the running window or a click on the toggle eases height and opacity
  // instead of jumping, except a settled tool row whose content the fold drops
  // (below), which closes at once; reduced motion cuts straight to the end
  // state. Only a fold candidate clips its content, so no other row's
  // overflow changes.
  // The toggle sits right above the first folded row and is
  // keyed by that row, so when it changes place it is a new element, never
  // a moved one: moving a keyed sibling makes React re-insert the rows it
  // passes, and a re-inserted iframe reloads too.
  const out: ReactNode[] = []
  if (turn.wake) {
    out.push(
      <div key="wake-divider" data-content-column="" className="px-4 mx-auto w-full" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
        <WakeTurnDivider origin={turn.wake} />
      </div>,
    )
  }
  items.forEach((it, i) => {
    const k = rowKey(i)
    if (i === fold.first) {
      out.push(<CollapseToggle key={`fold-${k}`} expanded={open} onToggle={() => { setEased(true); setOpen(!open) }} label={label} />)
      if (forkHintInFold) {
        out.push(
          <div key={`fork-hint-${k}`} className="px-4 mx-auto w-full" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
            <CronForkHint fromFoldToggle />
          </div>,
        )
      }
    }
    const inFold = fold.rows.has(i)
    const folded = inFold && !open
    out.push(
      <div
        key={k}
        // Same marker the bubble-vanish probe reads: a folded row stays mounted.
        data-collapsed={folded ? 'true' : undefined}
        aria-hidden={folded || undefined}
        {...(folded ? { inert: '' } : {})}
        data-fold-row={k}
        className={`grid grid-cols-[minmax(0,1fr)] ${eased ? 'transition-[grid-template-rows,opacity] duration-200 ease-out motion-reduce:transition-none' : ''} ${
          folded ? 'grid-rows-[0fr] opacity-0'
          // An open fold's rows keep the dimmed rail the folded section always
          // had, drawn on the row itself at the content edge.
          : inFold ? 'grid-rows-[1fr] relative opacity-60 before:absolute before:inset-y-0 before:w-[2px] before:bg-[var(--border)] forced-colors:before:bg-[CanvasText] before:left-[var(--fold-rail-left)]'
          : 'grid-rows-[1fr]'}`}
        // The rail sits at the content column's left edge.
        style={inFold && open ? { '--fold-rail-left': 'max(0px, calc((100% - var(--mc-content-width, 900px)) / 2))' } as CSSProperties : undefined}
      >
        {/* A folded row keeps its content mounted while it could still go
            live: only the content can say so. A closed settled fold, in every
            mode, drops the content of the tool rows that cannot, since a
            settled pill costs store reads on every update and a long turn
            folds them by the hundred: not running (a live row is never in the
            fold, and a settled row cannot start running again), no MCP App on
            the message, and not one the host knows may be live (a pill the
            user opened). */}
        <div className={candidateSet.has(i) ? 'min-h-0 min-w-0 overflow-hidden' : 'min-h-0 min-w-0'}>
          {folded && turn.complete && isTool(it, appToolCallIds) && !hadMcpApp(it) && !mayBeLive(it)
            ? null
            : (
              <RowActivityContext.Provider value={reporterFor(k)}>
                <CronForkHintInFoldContext.Provider value={inFold}>{renderItem(it, i)}</CronForkHintInFoldContext.Provider>
              </RowActivityContext.Provider>
            )}
        </div>
      </div>,
    )
    // The live-browser card: its own row, outside the fold (a fold hides working
    // steps; the picture is the turn's result while it runs and its record after).
    if (browserLive && browserLiveSessionKey && i === browserLive.after) {
      out.push(
        <div key={`browser-live-${browserLive.anchor.key}`}>
          <BrowserLiveCard sessionKey={browserLiveSessionKey} anchorKey={browserLive.anchor.key} anchorTs={browserLive.anchor.ts} running={!turn.complete} loading={!turn.complete ? liveCardLoading : null} />
        </div>,
      )
    }
    // The live desktop card, placed the same way after the turn's last Computer Use row.
    desktopCards.forEach(({ anchor, after }, k) => {
      if (!desktopKey || i !== after) return
      // Of several run turns in this one, only the newest can still run.
      const running = k === desktopCards.length - 1 && ((!turn.complete && turnHoldsCall(items, isComputerUseToolMessage)) || !!live?.desktopHeld)
      out.push(
        <div key={`computer-use-live-${anchor.key}`}>
          <ComputerUseLiveCard sessionKey={desktopKey} anchorKey={anchor.key} anchorTs={anchor.ts} running={running} loading={running ? liveCardLoading : null} />
        </div>,
      )
    })
    // A sub-agent's window, after the row that started it: it has no row of its own here.
    for (const { run, after } of agentRuns) {
      if (desktopKey && i === after) {
        out.push(
          <div key={`computer-use-live-run-${run.id}`}>
            <SubagentLiveCard sessionKey={desktopKey} run={run} />
          </div>,
        )
      }
    }
  })
  return <>{out}</>
}

function CollapseToggle({ expanded, onToggle, label }: { expanded: boolean; onToggle: () => void; label: string }) {
  return (
    <div className="px-4 py-0 mx-auto w-full" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      {/* The visible label IS the accessible name ("Worked through 2 steps" folded,
          "Hide reasoning" open), so no aria-label; aria-expanded carries the state,
          which a rotated chevron alone never announces. */}
      <button aria-expanded={expanded} className="flex items-center gap-2 text-[12px] leading-5 text-muted hover:text-text cursor-pointer bg-transparent border-none py-1 transition-colors" onClick={onToggle}>
        <ChevronRight size={12} aria-hidden="true" className={`transition-transform duration-150 motion-reduce:transition-none ${expanded ? 'rotate-90' : ''}`} />
        {label}
      </button>
    </div>
  )
}

// Memoized so settled turns bail out entirely when the grouping's structural
// sharing (createTurnGrouper) hands back identical `turn` references across
// streaming flushes. The bail-out only holds when the host also passes stable
// renderItem/onDisclosureChange props — ChatPage hoists both for exactly this.
export default memo(TurnBlock)
