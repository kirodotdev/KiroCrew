import { memo, useCallback, useContext, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { shallowEqual } from 'react-redux'
import { useAppSelector, useAppDispatch, type RootState } from '../../store'
import { clearFocusToolCallId, crewItemsRows, isRefusedQuietEnd, mcpAppKey, sseMcpAppRender } from '../../store/chatSlice'
import { fetchRebuiltMcpApp, rebuildableAppSpool } from '../../lib/mcpAppRebuild'
import { claimAppAutoOpen } from '../../hooks/usePanelTabs'
import { useSimplifiedToolNames } from '../../hooks/useSimplifiedToolNames'
import { useBackgroundTaskForToolCall } from './backgroundTasks/backgroundTasksData'
import { MoveToBackgroundBtn, ToolJobLine, taskPillIcon } from './backgroundTasks/ToolJobState'
import { useLanguage } from '../../i18n/LanguageProvider'
import { deriveShellSummary, pickToolLabel } from '../../utils/toolLabel'
import { deriveToolCallTitle, relDisplayPath } from '../../utils/toolCallTitle'
import { showInvisible } from '../../utils/invisibleText'
import { LoaderCircle, CircleSlash, CircleAlert, CircleDot, Lock, PanelRight, ChevronDown, AppWindow } from 'lucide-react'
import { SidePanelGlyph } from '../../components/SidePanelGlyph'
import ErrorNotice from '../../components/ErrorNotice'
import { lazyRetry } from '../../components/lazyRetry'
import { motion, AnimatePresence, useReducedMotion } from 'framer-motion'
import type { ChatMessage } from '../../types'
import { ToolDetails } from './ToolDetails'
import { extractDenyDetail, extractDenyNotice } from '../../utils/denyReason'
import { registerToolPill } from '../../store/toolPillRegistry'
import { ROW_PILL_BUTTON_CLASS, ROW_PILL_WRAPPER_CLASS } from './rowPill'
import { extractToolFilePath } from '../../utils/toolFilePath'
import { extractToolImagePaths } from '../../utils/toolImagePaths'
import { ToolImageThumbnails } from './ToolImageThumbnails'
import { countDiffStats } from '../../utils/diffLineCounts'
import { isWaitToolTitle } from '../../utils/waitToolTitle'
import { isSafePath } from '../../utils/safePath'
import { usePathKind } from '../../hooks/usePathKind'
import { ChatProjectDirCtx } from '../../components/markdown/contexts'
import { joinProjectRelative } from '../../components/markdown/pathReferences'
import McpAppFrame from '../../components/McpAppFrame'
import DiffBlock, { extractFilePath as extractDiffHeaderPath } from '../../components/DiffBlock'
import { presentToolDiff } from './toolDiff'
import { FileDiff, CircleCheck } from 'lucide-react'
import { ASK_QUESTION_SERVER, isAskQuestionToolName } from '../../utils/askQuestionTool'
import { isAskAnsweredOutput } from '../../utils/askQuestionAnswers'
import { i18nT } from '../../i18n/t'
import { fmtDateFields, fmtDuration as fmtDurationParts, fmtUnit } from '../../i18n/format'
import { api } from '../../api/client'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import { isApprovedDecision, isRejectedDecision } from '../../utils/approvalDecision'
import { selectToolRowIndex, lookupLogEntry, denySibling as denySiblingRow, isNewestOccurrence, isRestoredRowRunning } from './toolRowIndex'
import { slotRowByKey } from '../../store/slotIndex'
import type { ToolActivity } from '../../types'
import { pathBasename, decodePathForDisplay } from '../../utils/pathBasename'
import { selectEditRuns } from './editRuns'
import { useToolCallsStartExpanded } from '../../hooks/useToolCallsStartExpanded'
import { InstantTip, useInstantTip } from '../../components/InstantTip'
import { PILL_TIP_OPEN_CLASS, ToolCommandTip } from './ToolCommandTip'
import { useReportRowActive } from './rowActivity'
import { toolRailColor } from '../../utils/toolRailColor'
import { useSecondClock } from '../../hooks/useSecondClock'
import { toolReturned } from '../../utils/toolReturned'
import { stripToolCallLead } from '../../lib/toolRowContract'
import { ComputerUseSetupLink, computerUseSetupNeeded } from './ComputerUseSetupLink'
import { CronForkHint } from './CronForkHint'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

// Lazy so the rarely-shown answers card stays out of the App chunk. A chunk
// that fails to load shows one block in the card's place, with Try Again and
// the hand-off this row's other notices offer.
const AskAnswersResult = lazyRetry(async () => ({ default: (await import('./AskAnswersCard')).AskAnswersResult }), {
  layout: 'block',
  title: () => i18nT('pages.chat.toolCallLine.answers_load_failed'),
  scope: 'ask-answers-card',
})

// Stable empties for slots with no per-slot state yet. A fresh `[]` per
// selector run would change identity every dispatch and defeat the
// per-(messages, toolLog) memoization of selectToolRowIndex.
const EMPTY_MESSAGES: ChatMessage[] = []
const EMPTY_TOOL_LOG: ToolActivity[] = []

// Tool-call ids that have already played their one-shot `.ft-block-reveal`
// entrance fade. A CSS animation re-fires on every DOM *mount*, and a pill
// remounts in several normal situations that are NOT a genuine first
// appearance — singles→turn promotion (ChatPage flushTurn), the flat→segmented
// restructure at turn completion (TurnBlock), expand/collapse via
// AnimatePresence, and virtualizer window recycling on scroll. Without this
// guard every one of those remounts replays the fade, so all previously-shown
// tool results visibly flash whenever a new tool runs / the turn advances.
// Keyed by the stable tool_call_id and held at module scope so it outlives any
// unmount, this lets a pill fade in exactly once — the first time it appears.
// (Same philosophy as the `.ft-word` streaming reveal: already-revealed nodes
// don't re-fire.)
const revealedToolIds = new Set<string>()
/** Test seam: no pill has faded in yet, as at load. */
function __resetRevealedToolIdsForTests(): void {
  revealedToolIds.clear()
}
registerModuleStateReset(__resetRevealedToolIdsForTests)

// Diff cards the reader OPENED, by tool_call_id — survives virtualizer
// unmounts for the page lifetime so an opened card does not snap shut on
// scroll. Cards start folded, so the remembered state is the expansion (the
// same inversion `FoldableDiffBlock.expandedDiffFences` makes for prose
// fences); session-scoped by intent, a reload starts folded again.
const openedDiffCards = new Set<string>()

/** Exported for tests: forget every remembered card expansion. */
export function resetOpenedDiffCards(): void {
  openedDiffCards.clear()
}
registerModuleStateReset(resetOpenedDiffCards)

// ── Row slide (height easing) ──
// The transcript is pinned to the bottom, and the virtualizer's pin is
// deliberately INSTANT (a smooth pin chases the moving bottom while output
// streams, so it never converges). Every height change therefore lands in a
// single frame: a tool row mounting at its full height, or its status line
// unmounting, teleports everything above it by that many pixels.
//
// Easing the ROW's height instead of the scroll leaves the pin instant and
// spreads the same movement over ~13 frames, which reads as the content sliding.
// It rides the path streaming growth already uses — the ResizeObserver reports
// each frame's height and re-pins — so no new scroll machinery is involved.
//
// Kept short and cheap: this fires on every tool call, and each animated frame
// costs one scrollTop write.
const SLIDE_DURATION = 0.22
const SLIDE_EASE = [0.4, 0, 0.2, 1] as const

// ── Shell elapsed line threshold ──
// The "Running · Ns" line under a shell pill exists so a reader can tell that a
// LONG command is still going. Most shell calls (a grep, a git show) return well
// under a second, and a line under every one of them is noise: the elapsed clock
// only ticks once a second, so a call that finishes before its first tick reads
// a meaningless "0s". The line therefore waits until the command has run this
// many seconds before it appears, and is removed the moment the command ends.
//
// This is also what keeps the transcript steady above a bottom-pinned reader: a
// status line that appears and then collapses moves everything above it by its
// own height, once per tool boundary. Short calls now add no line and remove
// none, so that step only ever happens at the end of a command that genuinely
// ran long — not at every tool boundary of a working turn.
const SHELL_ACTIVITY_MIN_SECS = 10

// ── Collapsed label clamp ──
// A tool title is whatever the transport hands us, and for a shell call that is
// the WHOLE command — an inline heredoc or a chained one-liner is routinely
// several kB. Rendered with `break-words` that wrapped to forty-odd lines, so a
// single folded tool row could be taller than the answer it belongs to, and the
// reader had to scroll a wall of quoting to reach the next message.
//
// A collapsed row is a STATUS line, exactly like ThinkingBlock's folded
// "Thought process": it says which tool is running and that it is running, and
// nothing more. So the collapsed label is pinned to one line with an ellipsis
// and the full text lives one click away in ToolDetails, which already renders
// the verbatim input. Expanding restores wrapping — the user asked to see it.
//
// `truncate` (not `line-clamp-1`) because the label is a plain flex child:
// line-clamp would force `display: -webkit-box` on it and drop the flex
// alignment the icon's centering depends on.
const LABEL_COLLAPSED_CLASS = 'truncate'
const LABEL_EXPANDED_CLASS = 'break-words'

/**
 * A tool row's secondary status line (shell elapsed time, `wait` countdown).
 *
 * Appears and disappears by easing its own height rather than mounting at full
 * height, so the transcript above slides instead of stepping. The clip is only
 * needed while the height is mid-animation, but it is harmless at rest: the box
 * settles at its content height, so nothing is ever cut off.
 *
 * `children` are constructed by the caller even while hidden (ordinary JSX
 * evaluation) — they must therefore stay cheap and side-effect free, which the
 * two status lines are.
 *
 * `snap` disables the ease while the transcript is streaming at high
 * frequency (see the `transcriptHot` prop): each animated frame costs a
 * scrollTop re-pin, and during a hot stream those stack across rows. The ease
 * stays for quiet-transcript transitions.
 */
function StatusRow({ show, snap = false, children }: { show: boolean; snap?: boolean; children: ReactNode }) {
  const reduce = useReducedMotion()
  return (
    <AnimatePresence initial={false}>
      {show && (
        <motion.div
          initial={{ height: 0, opacity: 0 }}
          animate={{ height: 'auto', opacity: 1 }}
          exit={{ height: 0, opacity: 0 }}
          transition={reduce || snap
            ? { duration: 0 }
            : { height: { duration: SLIDE_DURATION, ease: SLIDE_EASE }, opacity: { duration: 0.15 } }}
          style={{ overflow: 'hidden' }}
        >
          {children}
        </motion.div>
      )}
    </AnimatePresence>
  )
}

/** The live shell line's "Ns" figure. Its own component so the 1 Hz clock
 *  repaints this text, not the whole tool row. */
function ShellElapsedLabel({ anchor }: { anchor: number }) {
  const secs = useSecondClock(now => Math.max(0, Math.floor((now - anchor) / 1000)))
  return <>{fmtDurationParts([[Math.floor(secs / 60), 'minute'], [secs % 60, 'second']], { dropZero: true })}</>
}

/** Remaining time on a sleeping `wait`, ticking in its own leaf.
 *
 *  Ceil so the label reads "1s" for the final fractional second instead of
 *  flashing "0s" while the tool is still asleep, and clamp at zero: the sleep
 *  can outlast its own deadline by up to one poll interval, and a negative
 *  countdown is worse than a parked "0s". Minutes are dropped below 60s but
 *  the seconds place is NEVER dropped above it, so the label steps 2m 1s →
 *  2m 0s → 59s instead of collapsing to a bare "2m" for one tick. Same
 *  reasoning as fmtTurnElapsed's "2m 0s" comment. */
function WaitRemainingLabel({ deadlineTs }: { deadlineTs: number }) {
  const secs = useSecondClock(now => Math.max(0, Math.ceil((deadlineTs * 1000 - now) / 1000)))
  const label = secs < 60
    ? fmtUnit(secs, 'second', { maximumFractionDigits: 0 })
    : fmtDurationParts([[Math.floor(secs / 60), 'minute'], [secs % 60, 'second']])
  return <>{i18nT('pages.chat.toolCallLine.wait_remaining', { time: label })}</>
}

type ToolCallLineProps = { message: ChatMessage; slot?: string; onFileOpen?: (path: string) => void; disclosure?: boolean; disclosureKey?: string; onDisclosureChange?: (key: string, expanded: boolean) => void; appInPanel?: boolean; onOpenApp?: (toolCallId: string) => void;
  /** The Crew API items overlay the host drew this row's transcript with, so the
   *  row indexes are built from the same rows the host draws. */
  crewItemsOverlay?: CrewItemsOverlay
  /** True while the transcript is streaming at high frequency (host-derived
   *  from useStreamIdle). Gates the entrance/status height eases: a hot-stream
   *  mount lands at full height in one frame, a quiet-transcript mount keeps
   *  the ease. Defaults to false so hosts without a heat signal keep the
   *  animations unconditionally. */
  transcriptHot?: boolean }

type CrewItemsOverlay = RootState['chat']['crewItemsOverlay']

/** The slot's transcript as the host draws it, the same choice every selector in
 *  this file makes. The overlay is the active slot's. */
const slotMessagesOf = (s: RootState, slot: string | undefined, overlay?: CrewItemsOverlay): ChatMessage[] => {
  const bg = slot && slot !== s.chat.activeSlot ? slot : null
  return bg ? (s.chat.slotMessages[bg] ?? EMPTY_MESSAGES) : crewItemsRows(s.chat.messages, overlay)
}

/** The slot's tool log, the same choice every selector in this file makes. */
const slotToolLogOf = (s: RootState, slot: string | undefined): ToolActivity[] => {
  const bg = slot && slot !== s.chat.activeSlot ? slot : null
  return bg ? (s.chat.slotActivity[bg]?.toolLog ?? EMPTY_TOOL_LOG) : s.chat.toolLog
}

const slotEditRuns = (s: RootState, slot: string | undefined, overlay: CrewItemsOverlay) =>
  selectEditRuns(slotMessagesOf(s, slot, overlay), slotToolLogOf(s, slot))

/** Same members, same order: the run index rebuilds on every transcript flush,
 *  and a fresh array of the same rows must not repaint the row. */
const sameRows = (a: readonly ChatMessage[], b: readonly ChatMessage[]): boolean =>
  a.length === b.length && a.every((m, i) => m === b[i])

const NO_RUN: readonly ChatMessage[] = []
const NO_OUTPUTS: readonly string[] = []

/** The call's tool-log entry, or the row's persisted meta when the log has
 *  none (a historical row). Returns purpose/input/output for the inline
 *  expansion as well as completion status for the icon. All transcript scans
 *  go through the shared per-slot index (see toolRowIndex.ts): built once per
 *  (messages, toolLog) identity change, O(1) per row per dispatch. */
function readToolEntry(s: RootState, slot: string | undefined, message: ChatMessage, toolCallId: string | undefined, label: string, overlay: CrewItemsOverlay) {
  // Slot-aware: for a non-active slot (split-view pane) read that slot's
  // per-slot tool log / messages / running state; `slot` undefined or equal to
  // the active slot → active-slot globals.
  const bg = slot && slot !== s.chat.activeSlot ? slot : null
  const log = bg ? (s.chat.slotActivity[bg]?.toolLog ?? EMPTY_TOOL_LOG) : s.chat.toolLog
  const slotRunning = bg ? ((s.chat.slotRun[bg]?.state ?? 'idle') !== 'idle') : s.chat.slotRunning
  const index = selectToolRowIndex(slotMessagesOf(s, slot, overlay), log)

  // Was this tool's permission resolved as rejected? Only the NEWEST
  // permission message for the id carries the decision.
  const wasRejectedByPerm = () => {
    if (!toolCallId) return false
    const perm = index.lastPermById.get(toolCallId)
    return perm ? isRejectedDecision(perm.meta?.resolved) : false
  }

  // Auto-denied detection. When a security-policy deny rule or hook blocks a
  // tool, the gateway appends a SECOND tool message — "Refused: <title> …" —
  // sharing this pill's tool_call_id. That message never renders (TurnBlock
  // hides every tool message not starting with Tool:), so the visible Tool: pill
  // must find its hidden sibling to know the call was blocked. Its CONTENT is
  // used too: the row carries "— Blocked by security policy: <reason>", and the
  // Output panel leads with its own LOCALIZED sentence and follows with the
  // rule, so the user learns which rule fired without a translated sentence
  // being replaced by untranslated English (extractDenyDetail yields "" for a
  // row without that marker). A row without the marker but with the host's
  // own "Blocked: …" sentence — the gate-crash refusal, which says no policy
  // rule fired — yields that sentence as the NOTICE, and the panel shows it
  // in place of the localized line rather than contradicting it. A row with
  // neither (hook blocked) shows the localized line alone. The interactive
  // user-reject path also appends a Refused: message, but that flow ALSO resolves
  // a permission message as rejected — wasRejectedByPerm() takes precedence
  // below, so a user rejection still shows red, not amber.
  const refusedRow = denySiblingRow(index, toolCallId, message)
  const denySibling = refusedRow?.content ?? ''
  const autoDenied = !!denySibling
  // The gateway's Fork offer on a cron tab's refusal. Only in the active chat:
  // the fork it runs forks the active chat, not a split-view pane's. The paired
  // refusal belongs to this Tool: occurrence even when another call reuses its id.
  const cronForkOffer = !bg && refusedRow?.meta?.fork_offer === 'cron'
  const autoDenyReason = extractDenyDetail(denySibling)
  const autoDenyNotice = extractDenyNotice(denySibling)

  const e = lookupLogEntry(index, toolCallId, label)
  if (e) {
    const rejected = !!e.rejected || wasRejectedByPerm()
    const isDone = toolReturned(e) || !!e.turn_ended || rejected || autoDenied || !slotRunning
    // A log entry seeded from `tool_status` (a slot this tab did not watch)
    // has no input or output. The persisted row carries both, and for a call
    // that still runs it holds the progress the watch-ack catch-up restored.
    // So the row's output is read whenever the entry has none, whether or not
    // the call returned; `isDone` above decides completion on its own.
    const metaOutput = typeof message.meta?.output === 'string' ? message.meta.output : ''
    return {
      effectiveId: e.tool_call_id || null,
      isDone, isRejected: rejected,
      isAutoDenied: !rejected && autoDenied,
      autoDenyReason,
      autoDenyNotice,
      cronForkOffer,
      purpose: e.purpose || '',
      input: e.input || (typeof message.meta?.input === 'string' ? message.meta.input : ''),
      output: e.output || metaOutput,
      // Clamp seams for the two payloads (null when nothing was cut). The
      // panel renders the localized marker there at view time; the store
      // holds only the offset, so a language switch re-renders it. The
      // persisted row is served whole, so its output has no seam.
      inputCut: e.input_cut ?? null,
      outputCut: e.output ? (e.output_cut ?? null) : null,
      auto: !!e.auto,
      ts: e.ts || 0,
      executionStartedAt: e.execution_started_at || 0,
      hasEntry: true,
      // Older ACP update frames may omit is_shell; execute is the stable
      // tool-kind value used by the transport and keeps those frames live.
      isShell: e.is_shell === true || e.kind === 'execute' || e.text.startsWith('Running:'),
      // Raw ACP tool kind — gates the inline diff-card promotion below
      // (only kind === 'edit' rows promote).
      toolKind: e.kind || '',
      // Raw transport tool name, kept separate from the display `label`:
      // the label is simplified/localized for humans, so gating behaviour on
      // it would break under `useSimplifiedToolNames` or a translated UI.
      toolName: e.text || '',
      // Trusted identity from the transport's `_meta.kiro`, when it sent one;
      // '' otherwise, and the title derivation falls back to parsing the title.
      trustedToolName: e.tool_name || '',
      mcpServer: e.mcp_server || '',
      fromLog: true,
    }
  }
  // No toolLog entry — historical message. Check permission state for rejection.
  const rejected = wasRejectedByPerm()
  // Backend persists `input` (when the call was issued) and `output` (when
  // the result arrived) directly on the tool message's meta — see
  // _tool_meta() in chat_turn/tool_rows.py and _on_tool_result() in
  // chat_turn/tool_results.py.
  // Pre-persistence messages won't have these fields and fall through to
  // the empty-state hint inside ToolDetails.
  const metaInput = (message.meta?.input as string | undefined) || ''
  const metaOutput = (message.meta?.output as string | undefined) || ''
  // A transcript read mid-call (a reload, a URL opened) has no log entry for
  // the call still running; the move-to-background chord reads the same test.
  const stillRunning = isRestoredRowRunning(index, message, slotRunning)
  return {
    effectiveId: toolCallId || null,
    isDone: !stillRunning, isRejected: rejected,
    isAutoDenied: !rejected && autoDenied,
    autoDenyReason,
    autoDenyNotice,
    cronForkOffer,
    purpose: (message.meta?.purpose as string) || '',
    // Persisted meta is served whole by the server (_tool_meta caps at 1 MB,
    // never clamps), so a historical row has no seam to mark.
    input: metaInput, output: metaOutput, inputCut: null, outputCut: null, auto: false,
    // ChatMessage.ts is a string (ISO timestamp) when restored from history;
    // parse it for the meta-row time renderer. Falls to 0 if unparseable —
    // fmtTime hides the row when ts is 0.
    ts: typeof message.ts === 'number' ? message.ts : (message.ts ? Date.parse(String(message.ts)) || 0 : 0),
    executionStartedAt: 0,
    // Treat the message as having an entry when persisted I/O is available,
    // so the empty-state copy only shows for truly bare historical messages.
    hasEntry: !!(metaInput || metaOutput),
    // The persisted ACP kind; `is_shell` is never persisted.
    isShell: message.meta?.kind === 'execute',
    // Persisted ACP tool kind (see _tool_meta in chat_turn/tool_rows.py). Rows
    // written before the field existed read '' and never promote a card.
    toolKind: (message.meta?.kind as string | undefined) || '',
    // Historical rows have no log entry; the message content is the only
    // carrier. Harmless either way — a replayed wait is never in flight.
    toolName: stripToolCallLead(message.content),
    // Persisted by _tool_meta (chat_turn/tool_rows.py) since the title-derivation
    // change; rows written before it read '' and derive from the title.
    trustedToolName: (message.meta?.tool_name as string | undefined) || '',
    mcpServer: (message.meta?.mcp_server as string | undefined) || '',
    // No live tool-log entry backs this row. `isDone` above is inferred from
    // the transcript, not observed, so anything that needs real liveness must
    // consult server state instead of trusting it (see the wait countdown).
    fromLog: false,
  }
}

/** The `wait` countdown this row owns, or null. See the comment above the
 *  countdown in ToolCallLineBody for why each guard is here. */
function readWaitState(s: RootState, slot: string | undefined, waitSlotKey: string | null, toolCallId: string | undefined,
  isWaitTool: boolean, hasPendingPerm: boolean, fromLog: boolean, isDone: boolean, overlay: CrewItemsOverlay) {
  if (!isWaitTool || hasPendingPerm) return null
  if (fromLog && isDone) return null
  const found = waitSlotKey ? slotRowByKey(s.dashboard.slots, waitSlotKey) : undefined
  const ws = found?.wait_state
  if (!ws) return null
  // The turn must actually be running. Cheap on its own, but load-bearing for
  // a replayed row: the historical branch cannot observe liveness, so without
  // this an idle slot's old wait pill would count down against a deadline
  // belonging to some other sleep the backend is tracking.
  if (!found?.running) return null
  const msgs = slotMessagesOf(s, slot, overlay)
  const log = slotToolLogOf(s, slot)
  // Exactly one pill owns the countdown, and it must be the transcript's
  // newest TOOL call of any kind -- not merely its newest wait. Scanning only
  // for waits would let a completed wait from earlier in the turn light up
  // while the agent is busy in some later tool, which is the shape a sleep
  // belonging to a different ACP session on this same slot would take.
  const last = selectToolRowIndex(msgs, log).lastToolMsg
  if (!last || last.meta?.tool_call_id !== toolCallId) return null
  return isWaitToolTitle(stripToolCallLead(last.content)) ? ws : null
}

/** Every store fact a tool row draws, read in ONE subscription. Each mounted
 *  row's selectors run on every store notification, and this used to be
 *  thirteen subscriptions per row, which made the transcript's tool rows the
 *  largest share of the selector calls per dispatch. Compare with
 *  `sameToolRowView`, which keeps each fact's old equality rule. */
function selectToolRowView(s: RootState, slot: string | undefined, message: ChatMessage, toolCallId: string | undefined, label: string, overlay: CrewItemsOverlay) {
  const entry = readToolEntry(s, slot, message, toolCallId, label, overlay)
  const waitSlotKey = slot ?? s.chat.activeSlot
  const bg = slot && slot !== s.chat.activeSlot ? slot : null
  const msgs = slotMessagesOf(s, slot, overlay)
  const log = slotToolLogOf(s, slot)
  const index = selectToolRowIndex(msgs, log)
  // MCP App (SEP-1865) render payload attached to this tool call, if any.
  // Rendered as an inline sandboxed iframe below the tool-call row. Selected
  // by (slot, tool_call_id) — this row's own slot — so another session's app
  // (and its callback capability) can never mount here.
  const mcpApp = toolCallId && waitSlotKey ? s.chat.mcpApps?.[mcpAppKey(waitSlotKey, toolCallId)] : undefined
  // The answers card belongs to one ask occurrence; on a reused id only the newest row owns the log entry's output.
  const isNewestRow = isNewestOccurrence(index, toolCallId, message)
  // Every call of the edit run this row leads (see editRuns.ts), lead first;
  // empty unless this row leads a run of two or more.
  const runMembers = selectEditRuns(msgs, log).membersByLead.get(message) ?? NO_RUN
  const isRun = runMembers.length > 1
  // A person approved this call at a prompt, on the dashboard or a channel (its
  // newest permission record says so). editRuns never merges such a call, so an approved edit can sit as its
  // own row right after a merged run of the same file; the tag next to its
  // chip says why it is separate. Auto-approved calls have no record and no tag.
  const perm = toolCallId ? index.lastPermById.get(toolCallId) : undefined
  const approvedByUser = perm ? isApprovedDecision(perm.meta?.resolved) : false
  // A merged row is one row for several calls, so it reads as running until
  // the last of them has returned. Followers draw nothing of their own.
  const slotRunning = bg ? ((s.chat.slotRun[bg]?.state ?? 'idle') !== 'idle') : s.chat.slotRunning
  const runMemberRunning = isRun && slotRunning && runMembers.slice(1).some(m => {
    const e = index.logById.get(m.meta?.tool_call_id as string)
    return !!e && !toolReturned(e) && !e.turn_ended && !e.rejected
  })
  // Every member's output, lead first: its newest tool-log entry's output when
  // the log has one, else the output persisted on the row (history). The
  // details panel lists them all, so a later member's result stays reachable.
  const runOutputs = isRun
    ? runMembers.map(m => index.logById.get(m.meta?.tool_call_id as string)?.output || (m.meta?.output as string | undefined) || '')
    : NO_OUTPUTS
  // The tool log is authoritative here: its output/rejection/turn-running
  // state survives the ACP initial-call → update handoff.
  const isDone = entry.isDone && !runMemberRunning
  // Check if this specific tool has a pending (unresolved) permission matching its tool_call_id.
  // Only match when tool_call_id is present on both sides — prevents batched approvals from
  // incorrectly lighting up all pills as pending approval.
  const hasPendingPerm = !isDone && !!toolCallId && index.pendingPermIds.has(toolCallId)
  const waitState = readWaitState(s, slot, waitSlotKey, toolCallId, isWaitToolTitle(entry.toolName), hasPendingPerm, entry.fromLog, isDone, overlay)
  // External focus signal (e.g. ChatInput's "Jump to tool" link) aimed at this pill.
  const focusId = s.chat.focusToolCallId
  const focused = !!focusId && !!entry.effectiveId && focusId === entry.effectiveId
  // The slot's project directory, so native-tool titles show paths relative
  // to it (`Read src/a.ts`, not the absolute path). Reads THIS row's slot —
  // a split-view pane must not borrow the active session's tree.
  const projectDir = waitSlotKey ? (slotRowByKey(s.dashboard.slots, waitSlotKey)?.project || undefined) : undefined
  // A pending security-rule override card (DenyOverrideDropdown): the gate already
  // refused this call, so the pill must not still read as "Running". The card's
  // redacted command is what it names; empty for every other row.
  const denyOverrideCommand = hasPendingPerm && perm?.meta?.deny_override_rule
    ? String(perm.meta?.deny_override_command || '') || label
    : ''
  // A waiting first-use AWS card: the row shows the card's text (the resolved
  // account and role), not the words the agent asked with.
  const input = hasPendingPerm && perm?.meta?.aws_first_use === '1' ? String(perm.meta.tool_input || '') : entry.input
  return { ...entry, input, isDone, mcpApp, isNewestRow, runMembers, approvedByUser, hasPendingPerm, denyOverrideCommand, runOutputs, waitSlotKey, waitState, focused, projectDir }
}

type ToolRowView = ReturnType<typeof selectToolRowView>

/** Field-wise equality for `selectToolRowView`: identity for every fact, except
 *  the three the separate subscriptions compared by value. The run index
 *  rebuilds on every transcript flush, so a fresh array of the same members or
 *  outputs must not repaint the row, and neither must a re-sent wait state. */
function sameToolRowView(a: ToolRowView, b: ToolRowView): boolean {
  for (const k of Object.keys(a) as (keyof ToolRowView)[]) {
    if (k === 'runMembers') {
      if (!sameRows(a.runMembers, b.runMembers)) return false
    } else if (k === 'runOutputs' || k === 'waitState') {
      if (!shallowEqual(a[k], b[k])) return false
    } else if (!Object.is(a[k], b[k])) return false
  }
  return true
}

/** Inline tool call pill. Click toggles an expanded panel below the pill that
 *  shows purpose / input / output. A row folded into an earlier edit run of
 *  the same file (see editRuns.ts) draws nothing: the run's lead row shows it. */
export default memo(function ToolCallLine(props: ToolCallLineProps) {
  const follower = useAppSelector(s => slotEditRuns(s, props.slot, props.crewItemsOverlay).followers.has(props.message))
  return follower ? null : <ToolCallLineBody {...props} />
})

// Not memo()ized: the wrapper above is the memo boundary, and every store
// read below subscribes on its own.
function ToolCallLineBody({ message, slot, onFileOpen, disclosure, disclosureKey, onDisclosureChange, appInPanel, onOpenApp, transcriptHot = false, crewItemsOverlay }: ToolCallLineProps) {
  // memo() bails out of the provider-level repaint; subscribe directly. The
  // generation is also a dependency of the derived-title memo below, whose
  // `i18nT` output would otherwise stay in the previous locale after a switch.
  const langGen = useLanguageGeneration()
  const dispatch = useAppDispatch()
  const label = stripToolCallLead(message.content)
  const toolCallId = message.meta?.tool_call_id as string | undefined
  const simplified = useSimplifiedToolNames()
  const uiLang = useLanguage().resolved

  // An auto-approved call writes TWO tool rows under one `tool_call_id` (the
  // pre-approval pill and the post-approval one), and the durable app flag is
  // stored on both, so a bare flag check would draw the notice twice and read as
  // two lost apps rather than one. The BACKEND marks one of them: it stamps
  // `mcp_app_lead` on the first row it flags for that call, and only that row
  // draws.
  //
  // Read rather than derived, because deriving it here cannot work. Two client
  // rules were tried and each failed on a transcript-preserving reset, which
  // leaves a historical row holding an id the backend later reissues: keying on
  // the first row for the id picked the stale row, which the backend does not
  // flag, so nothing drew at all; keying on the first FLAGGED row picked the
  // stale row whenever IT had had an app of its own, so the newer app's notice
  // was suppressed instead. The transcript simply does not say which rows belong
  // to one call -- only the turn that wrote them does, and the marker is that
  // turn speaking. It also removes the scan: no row index, no ordering compare.
  //
  // Every row carrying `mcp_app` is written by the code that also writes this
  // marker, since both arrive together, so there is no earlier flagged row to
  // fall back for. A flagged row without the marker is therefore a non-lead
  // sibling and is meant to stay bare.
  const isFirstRowForCall = message.meta?.mcp_app_lead === true

  // Did this call produce an MCP App? Persisted by the backend on the tool row
  // (`_meta["mcp_app"]`, chat_turn/tool_results.py) when the app's single-use render was
  // claimed, because the payload is the only carrier of the app and it is
  // live-only: owner-scoped WS, a callback capability, and a spool record that
  // expires. A reload, a bounded-cache eviction, a guest WebSocket and an
  // unattended run with no viewer all leave `mcpApp` undefined with nothing to
  // rebuild from, and this flag is what tells those apart from a row that never
  // had an app. Rows written before the field existed read undefined and render
  // nothing.
  const hadMcpApp = message.meta?.mcp_app === true

  // The server name for the ABSENCE NOTICE, read from the row's own persisted meta
  // rather than from `mcpServer` below. The two disagree whenever a `tool_call_id`
  // is shared: `mcpServer` prefers the matching tool-log entry, and a
  // transcript-preserving reset can hand a NEWER call an id an older row also
  // carries, so that lookup resolves to the newer call and names ITS server in a
  // notice about this row's app. A row's meta is written with the row and no later
  // call can reassign it, which is the property the notice needs.
  const noticeServer = (message.meta?.mcp_server as string | undefined) || ''

  // Every store fact this row draws, in ONE subscription (selectToolRowView).
  const { effectiveId, isDone, isRejected, isAutoDenied, autoDenyReason, autoDenyNotice, cronForkOffer, purpose, input, output, inputCut, outputCut, auto, ts, executionStartedAt, hasEntry, isShell, toolKind, toolName, trustedToolName, mcpServer, mcpApp, isNewestRow, runMembers, approvedByUser, hasPendingPerm, denyOverrideCommand, runOutputs, waitSlotKey, waitState, focused, projectDir } =
    useAppSelector(s => selectToolRowView(s, slot, message, toolCallId, label, crewItemsOverlay), sameToolRowView)

  // Rebuild the app after a reload, a reopened chat or an unattended turn: the
  // lead row names its spool record (`meta.mcp_app_ref`) and the payload is
  // asked for once per mount. Once, not on every miss, because the store keeps a
  // bounded number of payloads per slot and an evicted row asking again would
  // evict another. shortcut: asks on mount, not when the row scrolls into view;
  // switch to an IntersectionObserver if a chat with many app rows shows the cost.
  const rebuildSpool = isFirstRowForCall && hadMcpApp ? rebuildableAppSpool(message) : ''
  const rowMid = typeof message.meta?.mid === 'string' ? message.meta.mid : ''
  const rowSubAgent = typeof message.meta?.sub_agent === 'string' ? message.meta.sub_agent : ''
  const rebuildAsked = useRef(false)
  const [rebuildAsking, setRebuildAsking] = useState(false)
  useEffect(() => {
    // A row that has held a payload (live or rebuilt) never asks: when the
    // bounded cache later evicts it, the row shows the notice instead, so one
    // eviction cannot start a chain of rebuilds that evict each other.
    if (mcpApp) { rebuildAsked.current = true; return }
    if (rebuildAsked.current || !rebuildSpool || !rowMid || !toolCallId || !waitSlotKey) return
    rebuildAsked.current = true
    setRebuildAsking(true)
    // No cancel on unmount: the ask is made once per mount (StrictMode's
    // remount included), so a dropped answer would leave the row waiting for
    // good. The store write is harmless after an unmount.
    void fetchRebuiltMcpApp(waitSlotKey, toolCallId, rebuildSpool, rowMid, rowSubAgent).then((payload) => {
      if (payload) {
        // A rebuilt app already ran: take its auto-open claim first, so the side
        // panel build does not open (and focus) a tab for it the way it does for
        // a live render. The row's own open control still reaches it.
        claimAppAutoOpen(waitSlotKey, toolCallId)
        dispatch(sseMcpAppRender(payload))
      }
      setRebuildAsking(false)
    })
  }, [mcpApp, rebuildSpool, rowMid, rowSubAgent, toolCallId, waitSlotKey, dispatch])
  // The notice waits only while the ask is in flight, so it does not flash
  // before the frame arrives. Once the ask has finished it shows whenever there
  // is no payload: the ask failed, or the payload was later evicted from the
  // bounded per-slot cache.
  const rebuildPending = rebuildAsking

  const isRun = runMembers.length > 1

  // The tool log is authoritative here: its output/rejection/turn-running
  // state survives the ACP initial-call → update handoff. The host passes no
  // running flag: one derived from the slot state would flip for every tool
  // row of the turn and re-render each of them without changing any.
  // `isDone` already folds in a merged run's still-running members.
  const turnRunning = !isDone

  // Check if this specific tool has a pending (unresolved) permission matching its tool_call_id.
  // Only match when tool_call_id is present on both sides — prevents batched approvals from
  // incorrectly lighting up all pills as pending approval.

  // Shell commands do not expose a reliable total, so their live indicator is
  // deliberately indeterminate. The existing tool output remains the source
  // of truth; this status only makes an in-flight command visible while its
  // details panel is collapsed after approval. Whether the line is actually
  // SHOWN is decided below, once the elapsed clock is known — see
  // SHELL_ACTIVITY_MIN_SECS.
  // A blocking ask_question is waiting on the user, so its line says so instead of Running.
  const askToolTitle = toolName.trim().replace(/^@/, '').toLowerCase()
  const askToolServer = /^([^/]+)\/ask_question$/.exec(askToolTitle)?.[1]
  const isAskTool = (mcpServer ? mcpServer === ASK_QUESTION_SERVER : !askToolServer || askToolServer === ASK_QUESTION_SERVER) && (
    isAskQuestionToolName(trustedToolName)
    || isAskQuestionToolName(askToolTitle)
    || askToolTitle === `${ASK_QUESTION_SERVER}/ask_question`
  )
  const liveShellActivity = (isShell || isAskTool) && turnRunning && !hasPendingPerm

  // ── `wait` countdown ──
  // Matched to this pill by tool NAME, not by id: the wait_id is minted inside
  // the MCP subprocess and never appears on the ACP tool_call frame, so there is
  // nothing to join on. The title has to go through isWaitToolTitle rather than
  // `=== 'wait'` because the transport decides its shape (`wait`,
  // `kirocrew-core___wait`, `wait (mcp)`) — see that helper.
  //
  // `slot.wait_state` is the ONLY liveness signal consulted, and deliberately so.
  // The backend mints it on the sleep's first keepalive ping and clears it on the
  // final one (and again at turn end as a backstop), so its presence means a wait
  // is genuinely sleeping right now. The row's own `isDone` cannot stand in for
  // that: after a mid-wait reload the runtime tool log is empty, the historical
  // branch can only infer `isDone`, and gating on it would blank the countdown
  // in exactly the case the server-side deadline exists to serve. `isDone` is
  // still honoured while a real log entry backs the row, so a wait that finishes
  // in a live session stops ticking on the tool_result rather than waiting for
  // the slots push.
  //
  // The deadline likewise comes from the slots payload, not the tool input: it is
  // minted on the backend clock (the log entry's `ts` is browser-side and is
  // reset by ACP's second tool_call frame) and re-seeds from GET /api/chat/slots.
  //
  // The `running` and newest-tool-row guards below are containment for a session
  // identity that resolves per RUNTIME rather than per ACP session; the cure is
  // tracked in https://github.com/kirodotdev/KiroCrew/issues/2347.
  const showWaitCountdown = !!waitState && waitState.deadline_ts > 0
  // When this mount first saw the row, the anchor of last resort.
  const [mountedAt] = useState(() => Date.now())
  // When an approval resolved during this mount. Once set it outranks the
  // pre-approval `ts`, which would inflate the clock by the whole approval wait.
  // Stamped during render on the pending -> resolved transition, not in an
  // effect: an effect runs after the first resolved frame commits, and that
  // frame would measure from `ts` and flash the activity line for an approval
  // that waited past the threshold. The durable anchor arrives separately:
  // the approval_resolved frame sets execution_started_at on the tool entry
  // in Redux (see sseActivityEvent), which survives remount.
  const [approvalResolvedAt, setApprovalResolvedAt] = useState<number | null>(null)
  const [prevPending, setPrevPending] = useState(hasPendingPerm)
  if (prevPending !== hasPendingPerm) {
    setPrevPending(hasPendingPerm)
    if (prevPending && !hasPendingPerm) setApprovalResolvedAt(Date.now())
  }
  // The elapsed clock's start. execution_started_at is persisted in Redux,
  // survives remount, and records when execution actually began after
  // approval, so it wins. Then the in-mount approval instant, then the tool
  // log ts (tool issuance time), then the mount for brand-new calls.
  const activityStart = executionStartedAt || approvalResolvedAt || ts || mountedAt
  const [endingWait, setEndingWait] = useState(false)
  // The refused End-wait press. Previously the button only rolled back to its
  // idle label, so a transport failure looked like a press that did nothing.
  const [endWaitError, setEndWaitError] = useState<string | null>(null)

  // Re-arm the button for a NEW sleep. Left latched otherwise: after a
  // successful request the row lives on for up to one poll interval, and a
  // re-enabled button there would invite a second click the backend answers 409.
  const endedWaitIdRef = useRef<string | null>(null)
  useEffect(() => {
    const id = waitState?.wait_id ?? null
    if (id !== endedWaitIdRef.current) {
      endedWaitIdRef.current = id
      setEndingWait(false)
      setEndWaitError(null)
    }
  }, [waitState?.wait_id])

  const endWaitNow = useCallback(() => {
    if (!waitSlotKey || !waitState || endingWait) return
    setEndingWait(true)
    setEndWaitError(null)
    void api.endWait(waitSlotKey, waitState.wait_id).catch(() => {
      // Roll back so a transport failure is retryable, and say so. A 409 also
      // lands here, and re-enabling is still right: the countdown it referred
      // to is gone — the row leaves on the next poll and takes the notice.
      setEndingWait(false)
      setEndWaitError(i18nT('pages.chat.toolCallLine.end_wait_failed'))
    })
  }, [waitSlotKey, waitState, endingWait])

  // Live only, and only once the command has run long enough to be worth a
  // line. The clock is anchored to the tool's own start (execution_started_at,
  // then the log ts), so a row that mounts mid-command — the virtualizer
  // re-mounting a scrolled-back row, a reload — shows the line at once when
  // the command is already past the threshold rather than waiting another
  // ten ticks.
  // The row subscribes to a BOOLEAN of the shared clock, so it re-renders once,
  // when the threshold passes; the figure itself ticks in ShellElapsedLabel.
  const showShellActivity = useSecondClock(
    now => now - activityStart >= SHELL_ACTIVITY_MIN_SECS * 1000,
    liveShellActivity,
  ) && liveShellActivity
  const activityLabel = isAskTool
    ? i18nT('pages.chat.toolCallLine.ask_wait_status')
    : i18nT('pages.chat.activityViewer.running')

  // Inline expansion state.
  //
  // Default `expanded` mirrors `hasPendingPerm` so a tool that lands awaiting
  // approval (or one that's still pending after a page reload) opens with its
  // details visible — the inline panel is the only place the user can read
  // what the agent is about to run.
  //
  // `pendingAutoExpand` tracks whether the current expanded state was *driven*
  // by the pending-approval transition. We clear it on any user interaction
  // (manual toggle / focus signal) so the panel stays open if the user took
  // explicit control, and only auto-collapse when the approval resolves
  // *and* we were the ones who opened it.
  //
  // The "Tool calls start expanded" chat setting (#18254) opens every pill on
  // first render instead. It is the initial value only: a choice the user made
  // (held by the host's `disclosure`) still wins, and with it on there is no
  // collapse to return to once an approval resolves.
  const startExpanded = useToolCallsStartExpanded()
  const [localExpanded, setLocalExpanded] = useState(() => hasPendingPerm || startExpanded)
  // Disclosure is HOST-OWNED when `disclosure` is supplied. The transcript is
  // virtualised, so this pill is unmounted whenever its row leaves the mounted
  // window, and state kept only here dies with it. `undefined` means the host
  // holds no choice for this pill, so the local value applies.
  const expanded = disclosure ?? localExpanded
  // Both the notifier and the key are passed in already-stable, so memo() on
  // this component still short-circuits.
  const onDisclosureChangeRef = useRef(onDisclosureChange)
  onDisclosureChangeRef.current = onDisclosureChange
  const disclosureKeyRef = useRef(disclosureKey)
  disclosureKeyRef.current = disclosureKey
  // Write both channels: the local value keeps an uncontrolled host (split-view
  // ChatPane, app-sdk) working, and the notification is what survives a remount.
  const applyExpanded = useCallback((next: boolean) => {
    setLocalExpanded(next)
    const notify = onDisclosureChangeRef.current
    const key = disclosureKeyRef.current
    if (notify && key) notify(key, next)
  }, [])
  // Set once the user opens or closes this pill themselves (a click or a jump),
  // so an open state is theirs and not just the start-expanded default.
  const [userChoseOpen, setUserChoseOpen] = useState(false)
  const [pendingAutoExpand, setPendingAutoExpand] = useState(() => hasPendingPerm && !startExpanded)
  const prevPendingRef = useRef(hasPendingPerm)
  useEffect(() => {
    const wasPending = prevPendingRef.current
    prevPendingRef.current = hasPendingPerm
    if (hasPendingPerm && !wasPending) {
      // Approval just became pending → auto-expand. Only mark it as ours to
      // undo when the row would otherwise rest collapsed. Local only: the
      // host's disclosure holds the user's own choices, and an auto-open
      // stored there would read as one (it never folds, see below).
      setLocalExpanded(true)
      setPendingAutoExpand(!startExpanded)
    } else if (!hasPendingPerm && wasPending && pendingAutoExpand) {
      // Approval just resolved (approved/rejected/cancelled) and the user
      // didn't take over → auto-collapse. Defer to the next animation frame
      // so any concurrent state changes (inner Input/Output section auto-
      // promote when output arrives, output content rendering, etc.) commit
      // and settle layout first. Without this, AnimatePresence captures a
      // mid-flux height for the exit animation and the panel snaps shut
      // instead of animating cleanly.
      const raf = requestAnimationFrame(() => {
        setLocalExpanded(false)
        setPendingAutoExpand(false)
      })
      return () => cancelAnimationFrame(raf)
    }
  }, [hasPendingPerm, pendingAutoExpand, startExpanded])

  const containerRef = useRef<HTMLDivElement>(null)

  // External focus signal (e.g. from ChatInput's "Jump to tool" link). When the
  // redux focusToolCallId matches this pill, auto-expand and scroll into view,
  // then clear the focus so subsequent re-renders don't keep firing. Treat the
  // jump as user intent — clear pendingAutoExpand so the panel stays open
  // through approval resolution.
  useEffect(() => {
    if (focused) {
      applyExpanded(true)
      setPendingAutoExpand(false)
      setUserChoseOpen(true)
      requestAnimationFrame(() => containerRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' }))
      dispatch(clearFocusToolCallId())
    }
  }, [focused, dispatch, applyExpanded])

  // File-op tool pills (read/edit/write) get a side-panel open affordance.
  // Extract the fs path from the tool's JSON args; the chip is gated on a
  // safe path AND an onFileOpen handler AND a successful HEAD probe (the file
  // still exists on disk).
  const filePath = useMemo(() => extractToolFilePath(input), [input])
  // Inline diff presentation: an edit tool's input IS a unified diff
  // (backend-derived from the ACP diff content block, see
  // acp/_dispatch_parts/session_update_parser.py).
  // Small diffs promote to a DiffBlock card below the pill, folded to its chip
  // until the reader opens it; over-cap diffs degrade to a summary chip
  // (filename, −N +M) that expands the details panel — never to nothing,
  // because under the relaxed prompt
  // the model no longer restates tool edits as ```diff blocks. Null for every
  // non-edit tool and for rows predating meta.kind — those keep the
  // collapsed-details rendering.
  //
  // A REJECTED or auto-denied call never promotes: the edit was not applied,
  // and a first-class diff card visually dominates the pill's small red/amber
  // status icon — a reader scanning history would believe the file changed.
  // The full diff stays readable in the expanded details panel.
  //
  // The card renders REGARDLESS of the collapse-all-steps preference: a file
  // change is a result, not a working step — the same class as the prose
  // ```diff the final summary used to carry, which that preference never
  // folded either. Density relief is per-card (the fold chip below) plus the
  // size caps in presentToolDiff.
  const denied = isRejected || isAutoDenied
  // Images a read looked at, previewed under the row. Not for a rejected or
  // auto-denied call: the agent never read them, and a preview would say it had.
  // `read_path_arg` is the backend's mark naming the argument a read call's one
  // file is in (Claude Code's Read), written with the row and never by the agent.
  const readPathArg = typeof message.meta?.read_path_arg === 'string' ? message.meta.read_path_arg : ''
  const imagePaths = useMemo(
    () => (denied ? [] : extractToolImagePaths(input, readPathArg)),
    [denied, input, readPathArg],
  )
  // An edit run's diffs, one per call in order, read from each member's
  // persisted input: editRuns admitted every member on exactly that input as a
  // card-sized, untruncated diff. A run the lead's own log entry calls denied
  // falls back to the lead alone.
  const runCodes = useMemo(
    () => (isRun && !denied ? runMembers.map(m => m.meta?.input as string) : null),
    [isRun, denied, runMembers],
  )
  const diffView = useMemo(
    () => (denied ? null : runCodes ? { mode: 'card' as const, code: runCodes[0] } : presentToolDiff(toolKind, input, inputCut)),
    [denied, runCodes, toolKind, input, inputCut],
  )
  // Blocking `ask_question`: the user's answers are this call's RESULT and
  // appear nowhere else in the transcript, so they render as a card below the
  // pill — a result, not a working step, the same class as the diff card. Keyed
  // on the backend-recorded tool name, never the model-visible title, so no
  // other tool's output can dress itself up as the user's answers. A third-party
  // server can name its own tool ask_question, so the server must be ours too.
  const askAnswered =
    !denied && isNewestRow && mcpServer === ASK_QUESTION_SERVER && isAskQuestionToolName(trustedToolName)
    && isAskAnsweredOutput(output)
  // Per-card density control, FOLDED by default: a turn that edits several
  // files stacks a full patch per file, so the answer the reader came for
  // scrolls off. The chip still states the three facts that decide whether to
  // look (file, +N, −M) and one click opens the patch. Expansions are
  // remembered at module scope by tool_call_id (same lifetime pattern as
  // revealedToolIds above) so a virtualizer unmount does not silently re-fold
  // a card the reader opened.
  const [cardFolded, setCardFolded] = useState(
    () => !(toolCallId && openedDiffCards.has(toolCallId)),
  )
  const toggleCardFolded = useCallback(() => {
    setCardFolded(prev => {
      const next = !prev
      if (toolCallId) {
        if (next) openedDiffCards.delete(toolCallId)
        else openedDiffCards.add(toolCallId)
      }
      return next
    })
  }, [toolCallId])
  const cardStats = useMemo(() => {
    if (diffView?.mode !== 'card') return null
    if (!runCodes) return countDiffStats(diffView.code)
    return runCodes.reduce((sum, code) => {
      const s = countDiffStats(code)
      return { added: sum.added + s.added, removed: sum.removed + s.removed }
    }, { added: 0, removed: 0 })
  }, [diffView, runCodes])
  const showCard = diffView?.mode === 'card' && !cardFolded
  // The chip is the one-line handle for every diff presentation and it STAYS
  // MOUNTED while the card is open: the same chip that opened the patch is
  // the one that closes it, so the reader never has to find a second control
  // (the card's own header gets no fold handle — one toggle, one place — and
  // the chip's `aria-expanded` names the state). An earlier design swapped the
  // chip for a chevron in the card header; that chevron sat under Pierre's
  // header in paint order and a card, once opened, could not be closed. The
  // filename and ±counts do render twice while open — the price of a control
  // that does not move out from under the pointer.
  const chipView: { path: string | null; added: number; removed: number; truncated: boolean; opensCard: boolean } | null =
    diffView?.mode === 'card'
      ? { path: extractDiffHeaderPath(diffView.code)?.path ?? filePath, added: cardStats?.added ?? 0, removed: cardStats?.removed ?? 0, truncated: false, opensCard: true }
      : diffView?.mode === 'summary'
        ? { ...diffView, opensCard: false }
        : null
  // What the Open pill probes and opens: a relative tool path joined to the
  // transcript's project, the same rule the chips and diff headers follow, so
  // it is never resolved against the gateway's own directory. The context,
  // not the slot row's `projectDir`: the host provides it only for a chat
  // confirmed to run on this machine (`useChatProjectDir`), and a remote
  // chat's project names a folder on another machine. `filePath` stays as
  // written for the label.
  const transcriptProjectDir = useContext(ChatProjectDirCtx)
  const openPath = filePath ? joinProjectRelative(filePath, transcriptProjectDir) : null
  // Not before the call is done: a running write tool names a file that does
  // not exist yet, and a `missing` verdict measured then is shared with every
  // chip that names the same path.
  const probeEnabled = !!openPath && isSafePath(openPath) && !!onFileOpen && isDone
  // The existence probe shares the transcript-wide cache and batch the markdown
  // chips and diff headers use, so a file a chip already resolved costs no
  // request and N pills for one path ask once.
  //
  // A refused probe collapses to "not a file" on purpose: this gates an
  // affordance (the Open-file pill), it is not something the person asked for.
  // The pill is simply not offered, which is the same outcome as the file not
  // being there, and a failed-probe notice on every tool row would be noise
  // about a link nobody clicked. Opening the file itself reports its own
  // failure when pressed.
  const fileExists = usePathKind(probeEnabled ? openPath : null) === 'file'
  const showFileOpen = probeEnabled && fileExists

  // A `nothing_to_do` the gateway refused ended nothing: the green done look
  // and its "Nothing to report" title would read as a quiet end that landed.
  // A reused id shares one log entry, so an older row reads its own persisted meta.
  const ownMeta = message.meta as { tool_name?: unknown; mcp_server?: unknown; output?: unknown } | undefined
  const quietEndRow = isNewestRow
    ? { toolName: trustedToolName, mcpServer, title: label, endsTurn: message.meta?.ends_turn, output }
    : {
        toolName: typeof ownMeta?.tool_name === 'string' ? ownMeta.tool_name : '',
        mcpServer: typeof ownMeta?.mcp_server === 'string' ? ownMeta.mcp_server : '',
        title: label, endsTurn: message.meta?.ends_turn,
        output: typeof ownMeta?.output === 'string' ? ownMeta.output : '',
      }
  const quietEndRefused = !!isDone && !isRejected && !isAutoDenied && isRefusedQuietEnd(quietEndRow)
  // A call that moved to the background: the pill's icon is the task's own
  // state, not the call's (which reads done as soon as it moved).
  const { task: bgTask, list: bgList } = useBackgroundTaskForToolCall(waitSlotKey, effectiveId)
  const jobIcon = bgTask && !isRejected && !isAutoDenied ? taskPillIcon(bgTask) : null
  const Icon = jobIcon ? jobIcon.Icon : isDone
    ? (isRejected ? CircleSlash : isAutoDenied || quietEndRefused ? CircleAlert : CircleDot)
    : hasPendingPerm ? Lock
    : LoaderCircle
  const iconClass = jobIcon ? jobIcon.className : isDone
    // Auto-denied or a refused quiet end: amber (warn). User-rejected: red (danger). Completed: green (ok).
    ? (isRejected ? 'text-danger' : isAutoDenied || quietEndRefused ? 'text-warn' : 'text-ok')
    : hasPendingPerm ? 'text-warn'
    : 'text-accent animate-spin'
  // Match the panel's left rail to the pill's status — keeps the visual chain
  // (icon → bar → content) coherent across auto-denied (amber), user-rejected
  // (red), done (green), pending-approval (yellow), and running (accent) states.
  // The mapping is shared with the SDK's ToolCallPill (utils/toolRailColor.ts). This
  // row only counts rejected / auto-denied once the whole run is done, like the
  // icon above, so it passes those flags gated on `isDone`.
  const barStyle = toolRailColor({
    isRejected: isDone && !!isRejected,
    isAutoDenied: isDone && (!!isAutoDenied || quietEndRefused),
    isDone: !!isDone,
    hasPendingPerm: !!hasPendingPerm,
  })
  // A blocked call's Output leads with the LOCALIZED sentence and follows with
  // the rule that fired. Leading with the rule would hand every non-English
  // reader untranslated English (and a bare regex is not an explanation in any
  // language), while showing only the localized line is what this change set out
  // to fix: it names no rule, so the reader cannot tell WHICH policy fired.
  // Detail is absent for a hook-blocked row, which carries no marker; the
  // localized line then stands alone, exactly as it did before.
  //
  // A row that carries no marker but does carry the host's own "Blocked: …"
  // sentence (the gate-crash refusal) shows that sentence INSTEAD of the
  // localized line: the sentence states that no policy rule fired, so leading
  // with "blocked by security policy" would assert the very thing it denies.
  // The gate-crash sentence is an error (a caught gate exception), so it
  // renders through ErrorNotice below rather than as the details output.
  const denyOutput = autoDenyNotice
    ? ''
    : [i18nT('pages.chat.toolCallLine.blocked_by_security_policy'), autoDenyReason]
      .filter(Boolean)
      .join('\n')

  // A run's details output: each member's output under its "Edit N of M"
  // label, the same label its diff card carries. Null when no member has
  // output yet, so the panel keeps its usual empty state. editRuns admits no
  // member whose logged output was clamped, so the joined text has no seam.
  const runOutput = useMemo(() => {
    void langGen // the labels are localized
    if (!isRun || runOutputs.every(o => !o)) return null
    return runOutputs
      .map((o, i) => `${i18nT('pages.chat.toolCallLine.edit_n_of_m', { n: i + 1, total: runOutputs.length })}\n${o}`)
      .join('\n\n')
  }, [isRun, runOutputs, langGen])

  // The language-neutral, argument-derived title for this call — `List files
  // in src` for `ls -la src`, `Session send: <target>` for an MCP call, kiro-cli's
  // own `Reading a.rs:1-20` when nothing better can be said. Live and replayed
  // rows share this one function, so a replayed shell row whose title degraded
  // to the bare `shell` is recomputed from its persisted `input.command`. The
  // verbatim command / incoming title survives as `rawTitle` for the tooltip
  // and the expanded header's tool chip.
  // The slot's project directory, so native-tool titles show paths relative
  // to it (`Read src/a.ts`, not the absolute path). Reads THIS row's slot —
  // a split-view pane must not borrow the active session's tree.

  const derived = useMemo(() => {
    void langGen // the localized title is a function of the catalog generation too
    return deriveToolCallTitle({
      title: label,
      kind: toolKind,
      rawInput: input,
      isShell,
      toolName: trustedToolName,
      mcpServer,
      cwd: projectDir,
    })
  }, [label, toolKind, input, isShell, trustedToolName, mcpServer, projectDir, langGen])

  // Purpose is the agent's prose label (simplified mode). Guard it against the
  // active UI language so a purpose written in another language (e.g. a Chinese
  // label persisted before the user switched to English) falls back to the
  // language-neutral derived title instead of showing foreign-script text.
  //
  // With `simplifiedToolNames` OFF the user opted into the verbatim command on
  // the row, so the raw title stays the label whenever it says anything; the
  // derived title steps in only where the transport's title was already useless
  // (the replayed `shell` stub, KAS's fixed `Run Command`, an empty title).
  // That rule lives in `pickToolLabel`, shared with the approval bar and the
  // session status line, so every surface agrees by construction.
  const toolLabel = pickToolLabel({
    simplified,
    purpose: purpose || (message.meta?.purpose as string | undefined),
    rawLabel: label,
    derivedTitle: derived.title,
    uiLang,
  })

  // Design C: surface the file basename as a chip that hugs the open-in-pane
  // icon, so the affordance names the file it opens — crucial in simplified /
  // purpose mode where the label is prose and no path is otherwise shown. The
  // full path stays in the button tooltip and the expanded details.
  const basename = useMemo(() => (filePath ? (pathBasename(filePath) || filePath) : null), [filePath])
  // When the chip is shown, strip the now-redundant path out of the visible
  // label. A derived `Read src/a.ts` → `Read` (the title carries the display
  // path, the chip the basename); purpose-mode prose contains no path substring
  // → unchanged. Falls back to the full label if stripping would leave it empty
  // (label was nothing but the path).
  const displayLabel = useMemo(() => {
    if (!showFileOpen || !filePath) return toolLabel
    // The derived title spells the path decoded (decodePathForDisplay), so
    // both spellings are candidates.
    const rel = relDisplayPath(filePath, projectDir)
    for (const candidate of [filePath, rel, decodePathForDisplay(filePath), decodePathForDisplay(rel)]) {
      if (candidate && toolLabel.includes(candidate)) {
        const stripped = toolLabel.split(candidate).join('').replace(/\s+/g, ' ').trim()
        if (stripped) return stripped
      }
    }
    return toolLabel
  }, [showFileOpen, filePath, toolLabel, projectDir])
  // Simplified mode, shell command the classifier refused (`$VAR`, redirects,
  // heredocs, loops) and no purpose to show. The command digest — the binaries
  // it runs plus the first redirect target (`ls, grep → out.txt`) — says more
  // than the raw prefix cut at 80 chars when it names TWO OR MORE things; a
  // lone binary (`wc` for `for f in …; do wc -l "$f"; done`) says less than the
  // command itself, so that case keeps the raw first line. Raw mode never
  // digests: that mode asked for the exact command.
  const pillLabelText = useMemo(() => {
    // Refused by a security rule and waiting on the person's choice: say so.
    void langGen // the blocked label is localized
    if (denyOverrideCommand) return i18nT('components.denyOverride.pill_blocked', { command: denyOverrideCommand })
    if (quietEndRefused) return i18nT('pages.chat.toolCallLine.quiet_end_refused')
    // `derived.kind` is the shell signal here: a historical row has no
    // `is_shell` on its log entry, but the derivation read the same title.
    if (!simplified || derived.derived || derived.kind !== 'execute') return displayLabel
    if (displayLabel !== derived.title) return displayLabel // the purpose is showing
    const digest = deriveShellSummary(derived.rawTitle, { bareCommand: true })
    return digest && (digest.includes(', ') || digest.includes(' → ')) ? digest : displayLabel
  }, [displayLabel, simplified, derived, denyOverrideCommand, quietEndRefused, langGen])
  // Hover reveals the verbatim command / incoming title whenever the pill shows
  // a substitute for it — a derived title, a digest, or the purpose.
  const pillLabelTitle = pillLabelText === derived.rawTitle ? undefined : (derived.rawTitle || undefined)
  // The label may be the transport's own title, which spells the path the
  // way the transport received it (`Edit drafts/My%20Notes.md`). Only the
  // path this row's input names is decoded, so a `%` anywhere else in a label
  // (a shell command's printf format) is left alone.
  const labelPath = chipView?.path ?? filePath
  const shownLabel = useMemo(() => {
    if (!labelPath) return pillLabelText
    let out = pillLabelText
    for (const raw of [labelPath, relDisplayPath(labelPath, projectDir)]) {
      const decoded = decodePathForDisplay(raw)
      if (decoded !== raw) out = out.split(raw).join(decoded)
    }
    return out
  }, [pillLabelText, labelPath, projectDir])
  // The diff chip names its file only when the row's label does not already:
  // a derived `Edit drafts/notes.md` sits right above it, so a second copy of
  // the name is noise, while a purpose label ("Tighten the intro") names no
  // file and the chip is the only place it appears. Decoded for display like
  // the title (decodePathForDisplay); the hidden name stays the button's
  // accessible name.
  // While the call waits for approval the label draws hidden characters as
  // their code (`showInvisible`), as the approval bar does: the person reads
  // this pill before Approve. (Its tooltip is withheld while pending.)
  const drawnLabel = hasPendingPerm ? showInvisible(shownLabel) : shownLabel
  const chipBaseName = chipView?.path ? decodePathForDisplay(pathBasename(chipView.path)) : ''
  const chipName = chipBaseName && !shownLabel.includes(chipBaseName) ? chipBaseName : ''
  // The chip's file name and tooltip come from the call's input too, so while
  // it waits they draw hidden characters as their code, like the label.
  const drawnChipName = hasPendingPerm ? showInvisible(chipName) : chipName
  const chipTitle = chipView?.path ? decodePathForDisplay(chipView.path) : undefined
  const drawnChipTitle = hasPendingPerm && chipTitle ? showInvisible(chipTitle) : chipTitle
  // A shell row the classifier left verbatim (`$VAR`, redirects, loops) sits
  // among prose titles; setting it in the code face says "this is the exact
  // command" instead of leaving the reader to guess why one row reads
  // differently. `font-mono` pins Tailwind's `var(--mono)` on purpose here —
  // the label IS code — where the prose labels around it must not (see the
  // note on the pill wrapper below).
  const pillLabelIsVerbatimCommand =
    derived.kind === 'execute' && !derived.derived && pillLabelText === derived.title && Boolean(derived.rawTitle)
  const pillLabelFaceClass = pillLabelIsVerbatimCommand ? 'font-mono text-[0.92em]' : ''
  // Both running and pending-approval pills shimmer — the highlight color
  // tracks the status so pending shimmers warn-yellow (matching the approval
  // bar) and running shimmers accent.
  const isShimmering = !isDone
  const shimmerHighlight = hasPendingPerm ? 'var(--warn)' : 'var(--accent)'
  const shimmerBase = 'var(--muted)'

  // Click-to-toggle handler — kept stable so memo() short-circuits work.
  // User click is explicit intent — clear pendingAutoExpand so the panel
  // doesn't auto-collapse out from under them when the approval resolves.
  // Pending-approval pills are locked open: clicking them is a no-op so the
  // user can't hide the input they're being asked to approve.
  const onToggle = useCallback(() => {
    if (hasPendingPerm) return
    applyExpanded(!expanded)
    setPendingAutoExpand(false)
    setUserChoseOpen(true)
  }, [hasPendingPerm, expanded, applyExpanded])

  // A live pill never folds into its turn's fold (see rowActivity): it is
  // running (which covers awaiting approval: `hasPendingPerm` is false once
  // `isDone`), hosting an MCP App, or open by a choice. The host's
  // `disclosure` holds only choices (clicks and jumps); an open state that
  // comes only from the "Tool calls start expanded" setting is not one, so
  // with that setting on a finished pill still folds.
  useReportRowActive(!isDone || !!mcpApp ||
    (expanded && (disclosure === true || userChoseOpen || !startExpanded)))

  const fmtTime = (t: number) => t ? fmtDateFields(t, { hour: '2-digit', minute: '2-digit' }) : ''

  // Pending pills are always expanded — `expanded` state still tracks the
  // user's intent for after the approval resolves, but the rendered panel
  // ignores it while pending.
  const effectivelyExpanded = expanded || hasPendingPerm
  // The verbatim command / title rides in a styled bubble rather than the
  // native `title`: the OS tooltip wrapped a long pipeline mid-word in the UI
  // font after a ~1s delay. Folded rows only -- an opened row already shows the
  // exact payload in its details, and a bubble over it would repeat it. The
  // handlers stay attached while open so a leave still closes the bubble and
  // a fold under a resting pointer brings it back where it belongs.
  const { tip: pillTip, tipHandlers: pillTipHandlers, tipId: pillTipId } = useInstantTip()
  const pillTipText = effectivelyExpanded ? undefined : pillLabelTitle
  // The bubble floats 8px above with no arrow, and tool rows stack tightly, so
  // the row it belongs to is marked while it is open: the hover fill plus a
  // 1px inset outline in neutral `--muted`. The fill alone is near-invisible on
  // light palettes (`--bg-hover` sits ~1.1:1 off `--bg`); the outline
  // measures at least 2.5:1 against that fill on every palette in index.css,
  // and above 3:1 on all but four dark ones. It is neither the accent focus
  // ring nor a selection colour, and `.focus-ring-accent:focus-visible`
  // (index.css) overrides the outline with its transparent one under keyboard
  // focus, so the focus ring stays the only mark there.
  const pillTipOpen = !!pillTip && !!pillTipText

  // One line while folded, full wrap once opened. See LABEL_COLLAPSED_CLASS.
  const labelWrapClass = effectivelyExpanded ? LABEL_EXPANDED_CLASS : LABEL_COLLAPSED_CLASS

  // Stable per-instance fallback id for framer-motion's `LayoutGroup`. When a
  // pre-persistence historical message has neither `effectiveId` nor
  // `toolCallId`, multiple pills would otherwise share `tool-detail-` and the
  // segmented-control highlight would fly between unrelated panels.
  const fallbackId = useId()

  // While this pill is awaiting approval, register its DOM node with the
  // tool pill visibility registry. The approval bar in ChatInput subscribes
  // and grows a "ghost pill" mirror when this node scrolls out of view, so
  // the user never loses sight of what the tool is about to do. We use
  // useLayoutEffect so registration commits before paint — eliminates the
  // brief flicker that would otherwise show a ghost on the same frame the
  // pill mounts already-visible.
  const pillButtonRef = useRef<HTMLButtonElement>(null)
  useLayoutEffect(() => {
    if (!hasPendingPerm || !toolCallId) return
    const el = pillButtonRef.current
    if (!el) return
    return registerToolPill(toolCallId, el)
  }, [hasPendingPerm, toolCallId])

  // Play the `.ft-block-reveal` entrance fade only on a pill's genuine first
  // appearance, never on a remount (turn promotion, flat→segmented restructure,
  // expand/collapse, virtualizer recycling). `revealId` prefers the message's
  // own tool_call_id (available immediately) and falls back to the resolved
  // toolLog id. The decision is read once in a useState initializer (pure — no
  // side effect in render, so it's StrictMode-safe) and the id is marked
  // revealed in an effect after commit; a later remount finds it already in the
  // set and renders without the animation class, so it appears instantly. An
  // id-less historical pill (no stable identity) falls back to animating.
  const revealId = toolCallId ?? effectiveId ?? null
  const [animateEntrance] = useState(() => !revealId || !revealedToolIds.has(revealId))
  useEffect(() => { if (revealId) revealedToolIds.add(revealId) }, [revealId])

  // Drop the class once the fade has played. It is a ONE-SHOT animation, and
  // `ft-fade` animates opacity — so leaving the class on keeps a
  // compositing/stacking context alive long after the 0.6s is over. That traps
  // a `position: fixed` DESCENDANT (an MCP app's full-screen sheet) inside this
  // row's stacking context instead of the viewport's, leaving it painted
  // beneath shell navigation. Removing the class when it finishes is both tidier
  // and what keeps that escape hatch working.
  //
  // Guarded on the event target so a nested element's animation cannot end the
  // parent's, and only armed while the class is present. Under
  // `prefers-reduced-motion` the animation is `none` and never fires — harmless,
  // because with no opacity animation there is no stacking context to escape.
  const [revealPlayed, setRevealPlayed] = useState(false)
  const revealing = animateEntrance && !revealPlayed

  // Height half of the entrance (see SLIDE_DURATION): grow from 0 so the rows
  // above slide up instead of stepping. Same one-shot decision as the fade —
  // a remount must not replay it — but tracked separately because the two have
  // different lengths, and the height must be released as soon as IT finishes:
  // a lingering inline px height would freeze the row at its entrance size and
  // clip everything that grows later (details panel, MCP app iframe).
  //
  // `revealId` is REQUIRED, unlike for the fade. An id-less pre-persistence
  // historical row cannot be recorded in `revealedToolIds`, so its
  // `animateEntrance` is permanently true and the virtualizer would replay the
  // grow every time the row re-enters the mounted window — shifting layout under
  // a reader scrolling back through history. Replaying an opacity fade there
  // moves nothing, so the fade keeps its id-less fallback; replaying a height
  // does, so the slide takes stable identity or nothing.
  const reduceMotion = useReducedMotion()
  const [slidePlayed, setSlidePlayed] = useState(false)
  // Heat is sampled ONCE at mount: a row that mounts during a hot stream snaps
  // to full height (each animated frame costs a scrollTop re-pin, and bursts
  // of tool calls stack those), while a quiet-transcript mount keeps the ease.
  // Captured in a state initializer so a heat flip mid-animation can neither
  // cut a playing slide short nor start one retroactively — the one-shot
  // revealedToolIds/slidePlayed machinery still prevents replays either way.
  const [snapOnMount] = useState(() => transcriptHot)
  const sliding = !!revealId && animateEntrance && !slidePlayed && !reduceMotion && !snapOnMount
  // Release from the effect rather than from the completion callback alone, so
  // the inline values are cleared however `sliding` ends — the animation
  // finishing, or the OS reduced-motion preference flipping mid-flight, which
  // drops `animate` while framer's `height: 0px` is still on the node and would
  // otherwise leave the row collapsed forever.
  useEffect(() => {
    if (sliding) return
    const el = containerRef.current
    if (!el) return
    el.style.height = ''
    el.style.overflow = ''
  }, [sliding])
  const endSlide = useCallback(() => setSlidePlayed(true), [])

  return (
    <motion.div
      ref={containerRef}
      className={revealing ? 'ft-block-reveal' : undefined}
      initial={sliding ? { height: 0 } : false}
      animate={sliding ? { height: 'auto' } : undefined}
      transition={{ height: { duration: SLIDE_DURATION, ease: SLIDE_EASE } }}
      onAnimationComplete={sliding ? endSlide : undefined}
      style={sliding ? { overflow: 'hidden' } : undefined}
      onAnimationEnd={revealing
        ? (e) => { if (e.target === e.currentTarget) setRevealPlayed(true) }
        : undefined}
    >
      {/* The pill (icon + label) and the file chip WRAP rather than sharing one
          line unconditionally. The chip is `shrink-0` with its own 240px label
          cap while the pill's label is `min-w-0` shrinkable, so on a no-wrap row
          the chip takes its width first and the label lives on whatever is left
          — in a 358px column that left the pill 78px and stacked "Editing
          <long_name>.ion" into a ten-line ribbon beside a chip carrying the same
          truncated name.
          The wrap is deliberately NOT gated on a viewport breakpoint. The
          starvation is a function of the COLUMN's width, and the column is not
          the viewport: `ChatPane` sets `--mc-content-width: 100%`, so a
          quarter-width pane in the session grid is a ~350px column at a 1440px
          viewport. Flex wrapping already keys on the space actually available,
          which is the same axis as the defect — a `md:` gate would have re-pinned
          exactly those panes to one row and let the ribbon back in.
          Wrapping also costs less than an unconditional column: a flex item
          wraps on its BASE size, so the common short row ("Reading the turn
          grouping" + TurnBlock.tsx) keeps its chip beside the label and only a
          pair that genuinely cannot share the width pays a second line. */}
      <div className={`inline-flex flex-wrap items-start gap-x-0 gap-y-1 group/toolpill ${ROW_PILL_WRAPPER_CLASS}`}>
      {/* No `font-mono`: the pill's label is prose with the odd argument spliced
          in ("Searching for 'YOLO' in src"), not code, and Tailwind's
          `font-mono` pins `var(--mono)` — which the Font Family setting never
          writes. The file-path chip below keeps mono, where it is earned. */}
      <button
        ref={pillButtonRef}
        className={`inline-flex ${ROW_PILL_BUTTON_CLASS} focus-ring-accent ${hasPendingPerm ? 'cursor-default' : 'cursor-pointer hover:brightness-110'}${pillTipOpen ? ` ${PILL_TIP_OPEN_CLASS}` : ''}`}
        data-tip-open={pillTipOpen || undefined}
        aria-expanded={effectivelyExpanded}
        {...(pillLabelTitle ? pillTipHandlers : {})}
        aria-label={hasPendingPerm
          ? i18nT('pages.chat.toolCallLine.aria_awaiting_approval', { label })
          : effectivelyExpanded
            ? i18nT('pages.chat.toolCallLine.aria_hide_details', { label })
            : i18nT('pages.chat.toolCallLine.aria_show_details', { label })}
        onClick={onToggle}
      >
        {/* Deterministic vertical centering: the label spans pin leading-5
            (20px), so the 12px icon centers on the first line at exactly
            (20 − 12) / 2 = 4px. items-start keeps the icon on the first line
            when the label wraps, which only an EXPANDED row now does. */}
        <Icon size={12} className={`shrink-0 ${iconClass}`} style={{ marginTop: '4px' }} />
        {isShimmering ? (
          <motion.span
            data-testid="tool-pill-label" dir="auto"
            className={`${labelWrapClass} ${pillLabelFaceClass} min-w-0 leading-5 bg-clip-text`}
            style={{
              backgroundImage: `linear-gradient(90deg, ${shimmerBase} 0%, ${shimmerBase} 40%, ${shimmerHighlight} 50%, ${shimmerBase} 60%, ${shimmerBase} 100%)`,
              backgroundSize: '300% 100%',
              WebkitTextFillColor: 'transparent',
              color: 'transparent',
            }}
            animate={{ backgroundPosition: ['100% 0%', '-50% 0%'] }}
            transition={{ duration: 2.4, repeat: Infinity, ease: 'linear' }}
          >{drawnLabel}</motion.span>
        ) : (
          <span data-testid="tool-pill-label" dir="auto" className={`${labelWrapClass} ${pillLabelFaceClass} min-w-0 leading-5 text-muted hover:text-text transition-colors`}>{drawnLabel}</span>
        )}
      </button>
      {pillTipText && (
        <InstantTip tip={pillTip} tipId={pillTipId}>
          <ToolCommandTip text={pillTipText} shell={derived.shell} />
        </InstantTip>
      )}

      {/* Side-panel open: a basename CHIP hugging the open-in-pane icon, as one
          clickable unit and a SIBLING of the pill (never nested) — clicking it
          opens the file in the right-hand MarkdownPanel and must NOT toggle the
          pill's expand. stopPropagation guards against the click bubbling to any
          ancestor handler. Unlike the pill label, the chip is always visible: it
          carries the filename (the whole point in purpose mode) and the full
          path lives in the tooltip + expanded details. Neutral at rest, accent
          on hover; the icon inherits the button's currentColor. The `ms-2`
          cancels the wrapper's -ml-2, so when the chip wraps onto its own line
          its left edge lands on the message column's text edge instead of 8px
          into the gutter. It is unconditional because no CSS condition — a media
          query or a container query — can report whether a flex line WRAPPED;
          keying it on a width threshold would only be a proxy that is wrong on
          both sides of its guess. The wrapper's row gap is therefore 0 and this
          margin is the whole separation: 8px on an unwrapped row, where it was
          the wrapper's 4px before. */}
      {showFileOpen && openPath && (
        <button
          className="pi-morph shrink-0 inline-flex items-center gap-1 ms-2 px-1.5 py-0.5 rounded font-mono text-[12px] leading-5 bg-bg-hover text-muted hover:text-accent hover:bg-accent/10 cursor-pointer transition-colors focus-ring-accent"
          style={{ marginTop: '1px' }}
          onClick={(e) => { e.stopPropagation(); onFileOpen!(openPath) }}
          title={i18nT('pages.chat.toolCallLine.open_in_side_panel', { path: openPath })}
          aria-label={i18nT('pages.chat.toolCallLine.open_in_side_panel', { path: openPath })}
        >
          <span className="max-w-[240px] truncate">{basename}</span>
          <SidePanelGlyph size={12} className="shrink-0" />
        </button>
      )}
      </div>

      {/* Image-read thumbnails: visible on the folded row, so a glance shows
          which picture the agent read. A sibling of the pill, so a click on a
          thumbnail opens the viewer and never toggles the details panel. */}
      <ToolImageThumbnails paths={imagePaths} version={effectiveId || toolCallId || undefined} escapeHidden={hasPendingPerm} />

      {/* Diff chip: the one-line handle for every diff presentation. For a
          promoted card it folds/unfolds the card below and stays put while the
          card is open (open look: filled background, full-strength text, and
          the trailing chevron turned up — colour alone did not read as a
          state); for a summary /
          pathname row it expands the details panel. Full path in the native
          tooltip — the visible basename alone cannot tell two same-named
          files apart. Truncated transports prefix counts with ≥ (lower
          bounds) next to a visible localized note. The two testids name which
          of those two roles the chip is playing; both are distinct from
          FoldableDiffBlock's `prose-diff-chip`, which carries the same
          data-diff-toggle and can sit in the very same transcript. */}
      {chipView && (
        <button
          type="button"
          className={`mt-1 ml-3 inline-flex items-center gap-1.5 px-2 py-0.5 rounded-md border text-[12px] leading-5 hover:text-text hover:border-border-strong cursor-pointer transition-colors focus-ring-accent ${chipView.opensCard && showCard ? 'text-text border-border-strong bg-bg-hover' : 'text-muted border-border bg-bg-elevated'}`}
          title={drawnChipTitle}
          aria-expanded={chipView.opensCard ? showCard : effectivelyExpanded}
          data-diff-toggle={chipView.opensCard ? true : undefined}
          data-testid={chipView.opensCard ? 'tool-diff-chip' : 'tool-diff-summary-chip'}
          onClick={e => {
            e.stopPropagation()
            if (chipView.opensCard) toggleCardFolded()
            else onToggle()
          }}
        >
          <FileDiff size={12} className="shrink-0" aria-hidden />
          {chipName && <span className="font-mono max-w-[240px] truncate">{drawnChipName}</span>}
          {!chipName && chipBaseName && <span className="sr-only">{chipBaseName}</span>}
          {runCodes && <span>{i18nT('pages.chat.toolCallLine.edit_count', { count: runCodes.length })}</span>}
          <span className="tabular-nums">
            {chipView.removed > 0 && <span className="text-danger">{chipView.truncated ? '≥' : ''}-{chipView.removed}</span>}
            {chipView.removed > 0 && chipView.added > 0 && ' '}
            {chipView.added > 0 && <span className="text-ok">{chipView.truncated ? '≥' : ''}+{chipView.added}</span>}
          </span>
          {chipView.truncated && (
            <span className="text-warn">· {i18nT('pages.chat.toolCallLine.diff_truncated')}</span>
          )}
          {/* Card chips only: the disclosure cue. Down = a card can open below;
              up = it is open and this same chip closes it. The summary chip
              expands the details panel, whose own pill already carries that
              cue. */}
          {chipView.opensCard && (
            <ChevronDown size={12} aria-hidden className={`shrink-0 transition-transform ${showCard ? 'rotate-180' : ''}`} />
          )}
        </button>
      )}
      {/* Approved tag: an edit the user approved at a prompt keeps its own row
          (editRuns never merges it), so it can sit right under a merged run of
          the same file and read as a duplicate. The tag names the difference.
          Not on a rejected row: the pill already reads rejected there. */}
      {chipView && approvedByUser && !isRejected && (
        <span
          className="mt-1 ml-1.5 inline-flex items-center gap-1 px-1.5 py-0.5 rounded-md text-[12px] leading-5 text-ok-text bg-ok/10"
          title={i18nT('pages.chat.toolCallLine.approved_tag_tip')}
          data-testid="tool-approved-tag"
        >
          <CircleCheck size={12} className="shrink-0" aria-hidden />
          {i18nT('pages.chat.toolCallLine.approved_tag')}
        </span>
      )}
      {/* Diff card: the full inline diff, folded by the chip above — no
          `onFold`, the chip is the card's only toggle. A sibling of the pill
          (not inside the expanded panel) — the primary display of the change;
          the details panel keeps the raw copy. The wrapper is a pointer-only
          event fence (role="presentation"): clicks inside the card must never
          toggle a surrounding TurnBlock / collapsed-group wrapper. */}
      {showCard && diffView?.mode === 'card' && (
        <div className="mt-1.5 flex flex-col gap-1.5" role="presentation" onClick={e => e.stopPropagation()}>
          {/* One card per call, in order: consecutive edits are patches
              against successive versions of the file, so their hunks cannot
              be spliced into one diff without renumbering every line. */}
          {(runCodes ?? [diffView.code]).map((code, i) => (
            <div key={i} className="flex flex-col gap-0.5">
              {runCodes && (
                <span className="text-[12px] leading-5 text-muted" data-testid="edit-run-card-label">
                  {i18nT('pages.chat.toolCallLine.edit_n_of_m', { n: i + 1, total: runCodes.length })}
                </span>
              )}
              {/* No line links: a replace's card diffs the replaced text
                  alone, so its gutter counts from 1, not from the file. */}
              <DiffBlock code={code} complete onFileOpen={onFileOpen} lineLinks={false} escapeHidden={hasPendingPerm} />
            </div>
          ))}
        </div>
      )}
      {askAnswered && <AskAnswersResult output={output} toolCallId={toolCallId} />}

      <StatusRow show={showShellActivity} snap={transcriptHot}>
        {/* ml-5 = the pill's icon (12px) + the pill BUTTON's gap-2 (8px), so
            this secondary line starts exactly where the pill's label text
            does. (The outer wrapper's gap-1 is between pill and file chip —
            not the icon-to-label gap.) */}
        <div className="ml-5 mt-1 text-[12px] leading-5 text-muted" data-testid="shell-activity">
          <span className="sr-only" aria-live="polite">{activityLabel}</span>
          <span aria-hidden="true" className="tabular-nums font-mono">
            {activityLabel} · <ShellElapsedLabel anchor={activityStart} />
          </span>
        </div>
      </StatusRow>
      <StatusRow show={showWaitCountdown} snap={transcriptHot}>
        {/* Same ml-5 anchor as the shell-activity line above: the countdown is
            a continuation of the pill's label text, not of its icon column. */}
        <div className="ml-5 mt-1 flex items-center gap-2 text-[12px] leading-5 text-muted" data-testid="wait-countdown">
          {/* The status word is announced once; the digits are aria-hidden so a
              screen reader is not re-read every second. Same split as the shell
              activity row above. */}
          <span className="sr-only" aria-live="polite">{i18nT('pages.chat.toolCallLine.wait_status')}</span>
          {/* tabular-nums only, no font-mono: the fixed-width digits are what
              stops the label jittering as it ticks, but a mono FACE next to the
              pill's body-font label reads as a different kind of text. */}
          <span aria-hidden="true" className="tabular-nums">
            {i18nT('pages.chat.toolCallLine.wait_status')} · {waitState && <WaitRemainingLabel deadlineTs={waitState.deadline_ts} />}
          </span>
          {/* stopPropagation is defensive, not load-bearing for the pill: this
              row is a SIBLING of the pill button, not inside its click target.
              It guards against an ancestor click handler (TurnBlock and the
              collapsed-group wrapper both bind one) treating the press as a
              request to expand or collapse the surrounding block. */}
          <button
            type="button"
            disabled={endingWait}
            data-testid="wait-end-now"
            className="px-2 py-0.5 rounded-md border border-border bg-transparent text-muted text-[12px] leading-5 cursor-pointer font-body hover:text-text hover:border-border-strong hover:bg-bg-hover transition-all disabled:opacity-50 disabled:cursor-not-allowed"
            onClick={e => { e.stopPropagation(); endWaitNow() }}
          >
            {endingWait
              ? i18nT('pages.chat.toolCallLine.wait_ending')
              : i18nT('pages.chat.toolCallLine.wait_end_now')}
          </button>
          {/* askAgent on: a transcript row holds no draft of its own, the
              composer draft is persisted per slot, and an in-chat hand-off
              opens a fresh slot rather than navigating away. */}
          <ErrorNotice variant="inline" message={endWaitError} askAgent testId="wait-end-error" />
        </div>
      </StatusRow>

      {bgTask && waitSlotKey && <ToolJobLine slot={waitSlotKey} task={bgTask} />}
      {!bgTask && bgList?.actions.move && isShell && !isDone && !hasPendingPerm && waitSlotKey && effectiveId && <MoveToBackgroundBtn slot={waitSlotKey} toolCallId={effectiveId} />}

      <AnimatePresence initial={false}>
        {effectivelyExpanded && (
          <motion.div
            key="tool-details"
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: 'auto', opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.35, ease: [0.4, 0.0, 0.2, 1] /* Material standard */ }}
            style={{ overflow: 'hidden' }}
          >
            {/* askAgent on: a transcript row holds no draft of its own, the
                composer draft is persisted per slot, and an in-chat hand-off
                opens a fresh slot rather than navigating away. */}
            {isAutoDenied && <ErrorNotice variant="inline" message={autoDenyNotice} askAgent testId="gate-crash-notice" />}
            {quietEndRefused && <ErrorNotice variant="inline" message={quietEndRow.output.trim()} askAgent testId="quiet-end-refused-notice" />}
            <ToolDetails purpose={purpose} pillLabel={toolLabel} toolName={derived.rawTitle || label} input={input} output={isAutoDenied ? denyOutput : (runOutput ?? output)} inputCut={inputCut} outputCut={isAutoDenied || isRun ? null : outputCut} auto={auto} pending={hasPendingPerm} ts={ts} hasEntry={hasEntry} fmtTime={fmtTime} barColor={barStyle} layoutId={`tool-detail-${effectiveId || toolCallId || fallbackId}`} flush />
          </motion.div>
        )}
      </AnimatePresence>

      {/* A computer-use refusal that setup can clear gets the one button that
          opens the setup dialog, visible without expanding the row. */}
      {isDone && !denied && computerUseSetupNeeded({ mcpServer, trustedToolName, output }) && <ComputerUseSetupLink />}
      {cronForkOffer && <CronForkHint />}

      {/* MCP App (SEP-1865): inline sandboxed render attached to this tool
          call. Appears below the details panel; presence is driven by the
          `mcp_app_render` WS event stored in chat.mcpApps. */}
      {/* With dashboard.mcp_app_panel on, the app is hosted by its own side-panel
          tab instead of here. The bubble keeps a compact affordance: a
          historical transcript has no live panel, and an empty gap where a
          diagram used to be reads as a broken render. Clicking it re-focuses —
          or re-creates — the tab, which is the route back after the user closes
          it, since auto-open does not re-open a tab they dismissed. */}
      {mcpApp ? (appInPanel
        ? (
          <button
            type="button"
            onClick={() => { if (toolCallId) onOpenApp?.(toolCallId) }}
            className="mt-1.5 flex items-center gap-2 px-1.5 py-0.5 -ml-1.5 rounded text-[12px] leading-5 text-muted hover:text-text hover:bg-bg-hover bg-transparent border-none cursor-pointer transition-colors focus-ring-accent"
          >
            <PanelRight size={13} aria-hidden />
            <span>{i18nT('pages.chat.toolCallLine.opened_in_the_side_panel')}</span>
          </button>
        )
        : <McpAppFrame payload={mcpApp} />)
        /* The app this call produced is not on screen. Say so where the frame
           would have been: the tool's own text survives a reload and can
           describe a diagram the reader cannot see, and an unmarked gap gives
           them no way to tell a degraded view from a turn that was only ever
           text. The copy names the outcome and the way back rather than the
           cause, because the causes differ (reload, eviction, a guest socket,
           an unattended run) while the remedy is one: ask the agent again.
           Plain content rather than an ErrorNotice -- nothing failed, and this
           is the designed lifecycle. */
        : hadMcpApp && isFirstRowForCall && !rebuildPending && (
          <div className="mt-1.5 flex items-center gap-2 px-1.5 py-0.5 -ml-1.5 text-[12px] leading-5 text-muted">
            <AppWindow size={13} aria-hidden />
            {/* Name the app when the ROW knows which one it was -- `noticeServer`,
                the row's own persisted `meta.mcp_server` (`_tool_identity_fields`),
                never the log-preferring `mcpServer`, which a reused `tool_call_id`
                can point at a newer call's server. It survives a reload for the
                same reason, which matters because a reload is the main way this
                notice is reached. The backend omits the field rather than sending
                it empty when it has no identity, and the generic string covers
                exactly that case. Two notices in one transcript then name two
                different apps instead of reading as one app reported twice. */}
            <span>{noticeServer
              ? i18nT('pages.chat.toolCallLine.app_not_viewable_here_named', { server: noticeServer })
              : i18nT('pages.chat.toolCallLine.app_not_viewable_here')}</span>
          </div>
        )}
    </motion.div>
  )
}
