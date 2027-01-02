/**
 * transcriptRenderers — the dashboard's row set for the shared chat transcript.
 *
 * This is the ONE dashboard row set (chat-core P5-b): the single-chat surface
 * (ChatPage) spreads this factory into its host list and adds only its
 * page-only entries (the conversational bubble with fork/pin/footer chrome,
 * the undrawn/permission rows); ChatPane calls it with fewer options. Rows the
 * SDK default registry already draws from the same component and the same
 * inputs -- the stop-event card, the notice card, the MCP OAuth banner -- are
 * registered NOWHERE else: not here (a second copy is what the "leaves the
 * stop row to the SDK default" test pins shut) and, since P5-c, not on the
 * page either. Behaviour a surface cannot supply is an
 * OPTION with the pane's default -- the tool row's disclosure key, its
 * "animating" rule, the hot-transcript hint, the completion cards' session
 * hand-offs -- so the two surfaces differ only in what they wire, never in
 * how a row is drawn.
 * Every OTHER dashboard surface draws through app-sdk/ChatMessageList, whose
 * default registry is deliberately store-free and therefore renders a WEAKER
 * transcript: a static pill instead of the live tool line, and nothing at all
 * for a thinking trace, a sent file, an auto-nudge turn, a workflow launch, a
 * sub-agent launch or a workflow completion. This module carries ChatPage's
 * row set as registry entries so a second surface reads the
 * SAME transcript rather than a reduced one.
 *
 * It lives under pages/chat rather than in app-sdk on purpose: the registry's
 * own module must stay importable by consumers that have no Redux store at all,
 * so anything store-connected is supplied BY the host as an entry — which is
 * exactly what this is.
 *
 * The returned array is merged AHEAD of the SDK defaults (see mergeRenderers),
 * so an entry reusing a default's `id` REPLACES it, a new `id` ADDS a row type,
 * and a narrow entry must precede the broader one it refines.
 */
import type React from 'react'
import { Fragment } from 'react'
import ElicitationCard from './ElicitationCard'
import ThinkingBlock from './ThinkingBlock'
import ToolCallLine from './ToolCallLine'
import NudgeCard, { nudgeMatchesLoop } from './NudgeCard'
import ConversationCard, { CARD_ROLE, changeCardShownAgainBelow } from '../../cards/ConversationCard'
import RecoveryCard, { opensTurn, resolveNoteCard } from './RecoveryCard'
import { SystemNoticeRow } from './CompactionCard'
import { isSystemNoticeRow } from '../../lib/systemNotice'
import SkillLoadCard, { isSkillLoadRow } from './SkillLoadCard'
import { ErrorCard } from './lazyErrorCard'
import { SESSION_START_REPEAT_REFUSAL_AT, capabilityRefusal, isAppAgentRefused, isAuthRequired, isKiroCliSignIn, kiroCliRowOffersCrewSignIn, isContextOverflow, isImageRepair, isKiroCliMissing, isModelUnentitled, isSessionStartFailed, isTurnTimeout, isUsageLimit, sessionStartFailureStreak, type CapabilityFix, type FreshSessionState, type RepairImagesState } from './errorCardKinds'
import { isFeatureRequestRow } from '../../prompts/featureRequest'
import { feedbackTracker } from '../../feedbackTracker'
import NoticeCard from './NoticeCard'
import { installRemovedCanRestart, isKasSignedOut, isKiroProfileGone, resolveGatewayNotice, toolLimitsOpensHarnessSetting } from './gatewayNotice'
import KiroProfileGoneChooser from './KiroProfileGoneChooser'
import { selectErrorRuns } from './errorRuns'
import CrewDispatchNoticeCard from './CrewDispatchNoticeCard'
import CrewPausedNoticeCard from './CrewPausedNoticeCard'
import McpSignInNeededNotice, { isMcpSignInNeededNotice } from './McpSignInNeededNotice'
import TrustResetNoticeCard, { type LostMode } from './TrustResetNoticeCard'
import WorkflowRunCard, { extractWorkflowRunId, isWorkflowRunTool } from './WorkflowRunCard'
import {
  KasInlineRunCard, extractKasWorkflowId, isKasRunWorkflowTool, KasTurnMarkerRow, KasEventMarkerRow, parseKasEventMarker,
  KasWorkflowToolLine, kasWorkflowToolKind,
} from '../../components/workflows/kas/kasChatParts'
import { parseKasTurnMarker } from '../../components/workflows/kas/kasTurnMarkers'
import SubagentRunCard, { extractSpawnRunLaunch, isSpawnRunTool } from './SubagentRunCard'
import WorkflowCompletionCard from './WorkflowCompletionCard'
import { isWorkflowCompletionMessage } from '../../lib/workflowCompletion'
import SubagentCompletionCard from './SubagentCompletionCard'
import { isGatewaySubagentCard, isSubagentCompletionMessage, isUntaggedSubagentCard, type ParsedSubagentCompletion } from '../../lib/subagentCompletion'
import { CrewReplyStatus } from '../../components/crew/CrewReplyStatus'
import { REASONING_ROLES, hasReasoningContent, opensRunTurn, resourceWakeLayoutId } from './groupDisplayItems'
import { FileCard } from '../../components/FileCard'
import { joinProjectRelative } from '../../components/markdown/pathReferences'
import { parseFileRecord } from '../../lib/fileRecord'
import { isModelUnavailable } from '../../lib/modelUnavailable'
import UserMessage from './UserMessage'
import { QueuedSendLabel } from './shared-crew/QueuedSendLabel'
import { continuesAuthorRun } from '../../api/sharedCrewUi'
import SessionMessageCard from './SessionMessageCard'
import { isSessionSendTool, parseSessionSend } from './sessionRelay'
import { i18nT } from '../../i18n/t'
import CrewmateMessage, { type CrewmateIdentity } from './CrewmateMessage'
import { crewmateBubbleClass, crewmateCornerClass, crewmateRunPosition } from '../../components/chat/crewmateBubbles'
import { withTimeBreak } from '../../components/chat/CrewmateTimeDivider'
import { CardCornersContext } from '../../cards/cardCorners'
import { CardAuthorContext } from '../../cards/cardAuthor'
import { formatTs, quoteMessageFor, renderAssistantBubble, replyInThreadFor, threadFooterFor, threadMidOf, type MessageRenderer, type MessageRenderContext } from '../../app-sdk/messageRenderers'
import { isMarkedReply } from './replyUnreadMark'
import type { UnreadFrom } from '../../store/dashboard/unread'
import { renderUserContent } from './ChatPageMessageContent'
import { fmtMessageTimeFull } from './messageTime'
import type { ChatMessage } from '../../types'
import { isToolCallRow } from '../../lib/toolRowContract'

/** `withTimeBreak`'s shape for a surface that draws no time line. */
const keepNode = (_m: ChatMessage, _ctx: MessageRenderContext, node: React.ReactNode): React.ReactNode => node

/** Disclosure-map identity for a tool row (#8204). messageRowKey is
 *  `${role}-${clientTs ?? ts}` and tool rows are never clientTs-stamped, so a
 *  burst of tool rows appended in one server tick all share `tool-<tick>` —
 *  expanding one expanded them all, because the row key doubled as the
 *  toolDisclosure map key. Fold `meta.tool_call_id` in when present (ACP-issued,
 *  globally unique) so each row owns its disclosure entry.
 *
 *  Deliberately NOT folded into messageRowKey: the React-key role is not at
 *  stake (each renderMessage element is the sole child of a separately keyed
 *  wrapper), and the key-stability suite pins messageRowKey(tool) === 'tool-<ts>'.
 *  Scoped to role 'tool' and identity when the id is absent, so every other
 *  role's in-session disclosure state keeps its existing key shape.
 *  Shared by every dashboard surface through this row set (chat-core P5-b);
 *  exported for tests. */
export function toolDisclosureKey(m: ChatMessage, key: string): string {
  if (m.role !== 'tool') return key
  const tcid = m.meta?.tool_call_id
  return typeof tcid === 'string' && tcid ? `${key}-${tcid}` : key
}

export interface TranscriptRendererOptions {
  /** Slot these rows belong to. The tool line keys its per-slot log off it;
   *  omitted (the single-chat surface) it reads the active slot's. */
  slot?: string
  /** The LOCAL slot whose replies may draw lock tags with the owner's reveal.
   *  A host showing this gateway's own session passes its key; the crew
   *  window (another gateway's rows) never does. */
  revealSlot?: string
  /** The transcript is scrolling / streaming hard; tool rows defer their
   *  heavier work. */
  transcriptHot?: boolean
  /** These rows are old ones that do not reach the chat's live end, so the last
   *  error among them is not its newest: none offers a remedy for the turn that
   *  ran last. */
  inHistory?: boolean
  /** The Crew API items overlay the host draws these rows with; the tool line
   *  builds its row indexes from the same rows. */
  crewItemsOverlay?: React.ComponentProps<typeof ToolCallLine>['crewItemsOverlay']
  /** What to draw for a `file` row whose content is not a file record (see
   *  lib/fileRecord.ts: not JSON, or no non-empty `filename`, or malformed
   *  metadata). Default: nothing (a pane); the single-chat surface falls
   *  through to its conversational bubble for one and passes that. */
  renderUnparsedFile?: (m: ChatMessage, ctx: MessageRenderContext) => React.ReactNode
  /** Session routing for EVERY row this factory draws: open a session chip, and
   *  the title map + active key the chip resolver needs. The completion cards
   *  read it, and so do the two conversational entries below (the crewmate
   *  bubble, the steer-only user row), so a `/chat?sid=…` link, a bare slot key
   *  and a short name behave the same in a crewmate DM as on the single-chat
   *  page. The renderer gates on (`onSessionOpen` AND `sessions`): a host that
   *  wires neither -- a side chat, an embedded chat -- keeps today's plain
   *  navigating link, and one that withholds `sessions` while offline gets the
   *  same, never a live-looking affordance that cannot act. */
  onSessionOpen?: (key: string) => void
  sessions?: ReadonlyMap<string, string>
  activeSession?: string
  /** Open a file in the host's side panel. Unwired from a pane until #3300:
   *  the dock is `activeSlot`-keyed while pane focus deliberately is not. */
  onFileOpen?: (path: string, opts?: { line?: number; endLine?: number }) => void
  /** Open a directory in the host's side panel. Same #3300 blocker. */
  onFolderOpen?: (path: string) => void
  /** Reveal the Crew (Workers) tab from the Crew Mode dispatch-notice button.
   *  Host-owned because it must end the history search, as every tab opened
   *  from the chat does, and rebind a background pane's slot to the active one
   *  before opening — neither reachable from the card. Absent (a side/embedded
   *  chat, a crew window) leaves the card's button inert, the same opt-in shape
   *  as the other host reveals above. */
  onOpenCrewTab?: (slot: string) => void
  /** "Show in side panel" on a sub-agent completion card. Same #3300 blocker. */
  onOpenSubagentPanel?: (parsed: ParsedSubagentCompletion) => void
  /** Expanded-state map for tool rows, held ABOVE the row: a virtualised or
   *  remounted transcript unmounts the row and would otherwise forget it. */
  toolDisclosure?: Record<string, boolean>
  onToolDisclosureChange?: (key: string, expanded: boolean) => void
  /** Whether an MCP app may be revealed in the panel, and how. Unwired from a
   *  pane for the same reason as `onFileOpen` — the dock is `activeSlot`-keyed
   *  while pane focus is not, tracked in #3300. */
  appInPanel?: boolean
  onOpenApp?: (toolCallId: string) => void
  /** Id of the auto-nudge loop this surface can open, plus the opener. The
   *  match rule stays here so a host never re-implements it. Unwired from a
   *  pane because a pane's composer cannot reach the auto-nudge popover yet;
   *  wire it when that popover becomes reachable per pane. */
  activeNudgeLoopId?: string | null
  onOpenNudgeLoop?: () => void
  /** Turn-recovery state for the error row's Continue button. Omitted → the
   *  row renders without one, which is correct for a surface that cannot
   *  continue a turn. ChatPage hands over the active slot's; a pane hands over
   *  its own slot's (`useChatPaneContinue`), since `selectContinuable` /
   *  `selectTurnInterrupted` take the slot to ask about. */
  continuable?: boolean
  interrupted?: boolean
  continuing?: boolean
  onContinue?: () => void
  /** Fix affordances for a model-entitlement error row (`model_unentitled`
   *  kind): open this surface's model picker, and deep-link to the Default
   *  Model setting. Omitted → the row renders as plain prose, which is correct
   *  for a surface with no picker of its own (a pane). Offered on EVERY such
   *  row, not only the newest: an entitlement error is settled state the user
   *  still has to act on, whereas Continue resumes a turn and so is unique. */
  onPickModel?: () => void
  onOpenDefaultModel?: () => void
  /** Draw confirmed steers as ordinary user messages (no "Steered into the
   *  running turn" badge). A `steer-only` composer host sets it: every busy
   *  send on that surface is a steer, so the badge would label each one with
   *  the very mechanics the surface hides. Off (default) the SDK's `user`
   *  entry is used unchanged. */
  hideSteerBadge?: boolean
  /** The user row (by `ts`) that carries the Shared Crew queued line and its
   *  Start now, chosen by `queuedLabelRow` over these same rows. Drawn by the
   *  user entry below, so only where that entry is used (a crewmate's chat, a
   *  steer-only surface). Omitted: no row carries it. */
  queuedSend?: { ts: string; admissionQueued: boolean; workId?: string }
  /** Set where the surface offers Kiro Crew's own sign-in on an `auth_required`
   *  row: the row then draws the Sign in strip, which opens the sign-in dialog
   *  in place. Omitted (embed, popout, a crew window's peer rows): plain text. */
  onOpenSignIn?: () => void
  /** True while Kiro's own sign-in works (`/api/kas-login`). The newest
   *  `kas_signed_out` row then offers Resume with the sign-in, since a
   *  retry no longer meets that wall. Omitted: that row never does. */
  kiroSignedIn?: boolean
  /** That read's failure, on a surface where nothing else reports it. */
  kiroSignInCheckError?: Error | null
  /** Fix affordance for a capability refusal row (`capabilityRefusal`): open
   *  the named crew member where that code's fix lives. Omitted on a surface
   *  with no crew editor. */
  onOpenCapabilities?: (member: string, fix: CapabilityFix) => void
  /** Fix affordances for a `project_identity_changed` row: switch this chat
   *  to the project the row names, or open the project picker when it names
   *  none. Omitted on a surface that does not own the chat's project picker. */
  onSwitchProject?: (project: string) => void
  onOpenProjectPicker?: () => void
  /** Fix affordance for a `turn_timeout` row: deep-link to the Turn Time Limit
   *  setting. Omitted on a surface with no settings route. */
  onOpenTurnLimit?: () => void
  /** Fix affordance for the newest `session_start_failed` row once the same
   *  start failed twice in a row: restart the gateway after a confirmation.
   *  Omitted on a surface that cannot drive the gateway (embed, popout, a
   *  pane); the card then keeps its terminal hint with a copyable command. */
  onRestartGateway?: () => Promise<unknown>
  /** Fix affordance for the newest `context_overflow` row: reset this slot's
   *  native conversation so the next message starts fresh from a text recap.
   *  Omitted on a surface that cannot reset a session. */
  onFreshSession?: () => void
  /** Where that press stands, for the card's spinner and its "done" line. */
  freshSession?: FreshSessionState
  /** Fix for the newest `image_repair` row: downscale the oversized images in
   *  the slot's transcript in place, then re-issue the interrupted turn. Omitted
   *  on a surface that cannot repair a session. */
  onRepairImages?: () => void
  /** Where that press stands, for the card's spinner and its "done" line. */
  repairImages?: RepairImagesState
  /** Draw the assistant rows as a CREWMATE speaking: avatar + name + time on
   *  the first message of a run, one bordered bubble per message, grouped
   *  corners (components/chat/crewmateBubbles). Set by the Members page for a
   *  member-mode slot; absent everywhere else, so an ordinary chat keeps the
   *  SDK's assistant row byte-for-byte. The host also filters the transcript
   *  with `filterCrewmateChat` — this option only changes how what remains is
   *  drawn. */
  crewmate?: CrewmateIdentity
  /** Reads the UNFILTERED transcript behind a crewmate's chat. The rows the
   *  pane draws are `ctx.messages`; the turn boundaries the pane dropped (a
   *  patrol wake, a cron or sub-agent envelope between two replies) are only
   *  here. Read for the run position, never for layout. Meaningless without
   *  `crewmate`. A getter, called on every row render, so the host can keep
   *  this renderer set's identity while the transcript streams. */
  crewmateTranscript?: () => ChatMessage[] | undefined
  /** Read a crewmate's reply aloud from its More menu, the same action the
   *  Sessions chat offers (`speakReply`). Read only with `crewmate`. */
  onSpeak?: (content: string) => void
  /** The browser blocked playback for this crewmate's slot: its replies show
   *  their action rows without hover (the Sessions chat's `revealActions`).
   *  Read only with `crewmate`. */
  revealActions?: boolean
  /** Settings -> Chat -> Copy on Select and Link Previews for the replies this
   *  host draws, as the Sessions chat hands its own. Absent: both off. */
  copyOnSelect?: boolean
  linkPreviews?: boolean
  /** A Bot's chat: Copy link and Pin on its messages and Mark unread on its
   *  replies, as the Sessions chat offers them (`transcriptRendering`). Read
   *  only with `crewmate`. Absent: none of the three. */
  rowActions?: CrewmateRowActions
}

/** What a Bot's chat hands its rows for Copy link, Pin and Mark unread. */
export interface CrewmateRowActions {
  /** The thread's slot, which Copy link names. */
  slot: string
  isPinned: (mid: string) => boolean
  onTogglePin: (mid: string, ts: string, role: 'user' | 'assistant', content: string) => void
  /** Open the Pins tab, from a pinned message's mark. */
  onShowPins?: () => void
  markedReply?: UnreadFrom
  onToggleUnread: (ts: string, mid?: string) => void
}

/** The Copy link and Pin props of one row in a Bot's chat. A row with no
 *  stored `ts` or `mid` cannot be found again, so it offers neither Pin nor
 *  Mark unread; a streaming reply offers neither. */
function crewmateRowProps(m: ChatMessage, ra: CrewmateRowActions | undefined, role: 'user' | 'assistant') {
  const ts = m.ts
  if (!ra || !ts) return {}
  const mid = threadMidOf(m)
  const finished = m.role !== 'streaming'
  return {
    slotKey: ra.slot,
    pinned: mid ? ra.isPinned(mid) : false,
    onTogglePin: mid && finished ? () => ra.onTogglePin(mid, ts, role, m.content) : undefined,
    onShowPins: ra.onShowPins,
    ...(role === 'assistant' ? {
      markedUnread: isMarkedReply(ra.markedReply, ts, mid),
      onToggleUnread: finished ? () => ra.onToggleUnread(ts, mid) : undefined,
    } : {}),
  }
}

/** True when the error row at `index` is the seeded feature-request turn's own
 *  refusal: the nearest TURN OPENER above it (`opensTurn`) is a user row
 *  carrying the flow's stamp (`meta.featureRequest: true`,
 *  `prompts/featureRequest.isFeatureRequestRow`). Stopping at every opener --
 *  not only a typed row -- is what keeps a later turn's limit its own: a nudge
 *  that fires after the request was filed, or a cron notification drained after
 *  it, starts a new turn, so a limit hit below either must get Resume back, not
 *  the form. Walking PAST a steer is the mirror: the user steering the seeded
 *  turn does not unmark it, so the form stays and Resume (a retry that replays
 *  the rejection) stays withheld -- and so does walking past the runtime's own
 *  retry of the request (a `recovery` or `user_replay` inject). The
 *  stamp rides the send's `meta`, which the gateway persists verbatim on the
 *  user row and echoes back, so the rule reads the same before the echo (the
 *  optimistic bubble), after it, on a reloaded transcript and in a second tab
 *  -- nothing is asked of the host. A window that no longer holds the marked
 *  row (paged out) answers false: the form is offered on evidence, never on
 *  the slot alone. */
export function isFeatureRequestRefusal(messages: readonly ChatMessage[], index: number): boolean {
  for (let i = index - 1; i >= 0; i--) {
    const row = messages[i]
    if (!opensTurn(row)) continue
    return row.role === 'user' && isFeatureRequestRow(row.meta)
  }
  return false
}

/** True when the composer's Resume would replay the feature-request refusal:
 *  the newest error row is a `usage_limit` or `kiro_cli_missing` row that
 *  `isFeatureRequestRefusal` claims, and neither a reply nor a turn opener
 *  follows it (`followsUpError`; a later turn is the composer's business, not
 *  this row's).
 *  `newestErrorOwnsRecovery` reads it to suppress the composer's Resume and its
 *  "press Resume" hint beside a card that has just withheld Resume for the same
 *  reason -- the two must not argue. */
export function featureRequestRefusalIsNewest(messages: readonly ChatMessage[]): boolean {
  const idx = lastErrorIndex(messages)
  if (idx < 0) return false
  for (let j = idx + 1; j < messages.length; j++) {
    if (followsUpError(messages, idx, j)) return false
  }
  return offersFeatureRequestForm(messages[idx]) && isFeatureRequestRefusal(messages, idx)
}

/** True for the error kinds where a feature-request turn cannot run at all, so
 *  its row offers the repository's form instead of Resume: a spent allowance
 *  (`usage_limit`) and a kiro-cli that is not installed (`kiro_cli_missing`).
 *  The card and the composer's Resume gate both read this, so they agree. */
function offersFeatureRequestForm(m: ChatMessage): boolean {
  return isUsageLimit(m) || isKiroCliMissing(m)
}

/** True when the transcript's newest state is a session start that failed
 *  `SESSION_START_REPEAT_REFUSAL_AT` times in a row: the newest error row is a
 *  `session_start_failed` row, nothing after it opens a new turn, and the
 *  streak scan reaches the threshold. The same predicate the error row uses
 *  to withhold its Resume; `newestErrorOwnsRecovery` reads it to suppress the
 *  composer's Resume and its "press Resume" hint beneath that card, because a
 *  composer urging the press the card just withheld (and the server refuses
 *  with `session_start_repeat`) would argue with it. Typing still works. */
export function sessionStartRepeatIsNewest(messages: readonly ChatMessage[]): boolean {
  const idx = lastErrorIndex(messages)
  if (idx < 0) return false
  for (let j = idx + 1; j < messages.length; j++) {
    if (followsUpError(messages, idx, j)) return false
  }
  return isSessionStartFailed(messages[idx]) && sessionStartFailureStreak(messages) >= SESSION_START_REPEAT_REFUSAL_AT
}

/** True when the transcript's newest state is a context overflow: the newest
 *  error row is a `context_overflow` row and nothing after it opens a new
 *  turn. The card withholds Resume there (it re-sends the history that
 *  overflowed); `newestErrorOwnsRecovery` reads this to withhold the
 *  composer's Resume too. */
export function contextOverflowIsNewest(messages: readonly ChatMessage[]): boolean {
  const idx = lastErrorIndex(messages)
  if (idx < 0) return false
  for (let j = idx + 1; j < messages.length; j++) {
    if (followsUpError(messages, idx, j)) return false
  }
  return isContextOverflow(messages[idx])
}

/** True when the newest error row is a many-image dimension wedge
 *  (`isImageRepair`) and nothing after it opens a new turn. The row offers
 *  "Repair images and resume" instead of Resume, and `newestErrorOwnsRecovery`
 *  hides the composer's Resume too. */
export function imageRepairIsNewest(messages: readonly ChatMessage[]): boolean {
  const idx = lastErrorIndex(messages)
  if (idx < 0) return false
  for (let j = idx + 1; j < messages.length; j++) {
    const row = messages[j]
    // The repair route itself posts a `session_reload` SYSTEM-NOTICE assistant
    // row after the teardown; it is not real assistant output, so skip it before
    // the role check or this would return false the moment a repair runs and the
    // card would lose its `done`/`done_not_resumed` state.
    if (isSystemNoticeRow(row)) continue
    if (followsUpError(messages, idx, j)) return false
  }
  return isImageRepair(messages[idx])
}

/** True when the newest error row is a refused app-owned agent turn
 *  (`isAppAgentRefused`) and nothing after it opens a new turn. The row
 *  withholds Resume (a retry re-runs the same refusal); `newestErrorOwnsRecovery`
 *  reads this to drop the composer's Resume and "press Resume" hint beneath it.
 *  Typing still works. */
export function appAgentRefusalIsNewest(messages: readonly ChatMessage[]): boolean {
  const idx = lastErrorIndex(messages)
  if (idx < 0) return false
  for (let j = idx + 1; j < messages.length; j++) {
    if (followsUpError(messages, idx, j)) return false
  }
  return isAppAgentRefused(messages[idx])
}

/** True when the transcript's newest state is a capability start refusal
 *  (`capabilityRefusal`): the newest error row is one, and nothing after it
 *  opens a new turn. A retry runs the same check, so the composer's Resume
 *  yields to the card's own fix. */
function capabilityRefusalIsNewest(messages: readonly ChatMessage[]): boolean {
  const idx = lastErrorIndex(messages)
  if (idx < 0) return false
  for (let j = idx + 1; j < messages.length; j++) {
    if (followsUpError(messages, idx, j)) return false
  }
  return capabilityRefusal(messages[idx]) !== undefined
}

/** True when the newest error row is a host that cannot build an OS sandbox
 *  (`host_sandbox_unavailable`) that is not a momentary refusal, and nothing
 *  after it opens a new turn: the next start meets the same host and fails the
 *  same way, so the composer's Resume yields until the host changes. */
function hostSandboxIsNewest(messages: readonly ChatMessage[]): boolean {
  const idx = lastErrorIndex(messages)
  if (idx < 0) return false
  for (let j = idx + 1; j < messages.length; j++) {
    if (followsUpError(messages, idx, j)) return false
  }
  const meta = messages[idx].meta as { code?: unknown; retryable?: unknown } | undefined
  return meta?.code === 'host_sandbox_unavailable' && meta.retryable !== true
}

/** True when *m* is an agent start refused because an update removed the
 *  install the gateway runs from (`install_removed`). Every start fails the
 *  same way until Kiro Crew restarts, so the card's remedy is that restart. */
function isInstallRemoved(m: ChatMessage): boolean {
  return (m.meta as { notice?: unknown } | undefined)?.notice === 'install_removed'
}

/** True when the newest error row is an `install_removed` start refusal and
 *  nothing after it opens a new turn: the composer's Resume would repeat it. */
function installRemovedIsNewest(messages: readonly ChatMessage[]): boolean {
  const idx = lastErrorIndex(messages)
  if (idx < 0) return false
  for (let j = idx + 1; j < messages.length; j++) {
    if (followsUpError(messages, idx, j)) return false
  }
  return isInstallRemoved(messages[idx])
}

/** True when *m* is a start refused because the agent harness cannot apply
 *  the bot's tool limits (`capability_tool_limits_unsupported`), by its notice
 *  token or, on a row from before the token, by its wire prefix. Until the
 *  harness changes every start is refused the same way, so the remedy is the
 *  row's own step, never Resume. */
function isToolLimitsRefusal(m: ChatMessage): boolean {
  const notice = (m.meta as { notice?: unknown } | undefined)?.notice
  if (notice !== undefined) return notice === 'capability_tool_limits_unsupported'
  return typeof m.content === 'string' && m.content.startsWith('capability_tool_limits_unsupported:')
}

/** True when the newest error row is a tool-limits refusal and nothing after
 *  it opens a new turn: the composer's Resume would repeat it. */
function toolLimitsRefusalIsNewest(messages: readonly ChatMessage[]): boolean {
  const idx = lastErrorIndex(messages)
  if (idx < 0) return false
  for (let j = idx + 1; j < messages.length; j++) {
    if (followsUpError(messages, idx, j)) return false
  }
  return isToolLimitsRefusal(messages[idx])
}

/** True when the newest error row is one of the ones above: its card has
 *  withheld Resume (a retry replays the rejection) and names a remedy of its
 *  own, so the composer must not urge the press beneath it either. The one
 *  place that spells the set for the composer: ChatPage's and every pane's
 *  (`useChatPaneContinue`) both read this, so another remedy card joins the
 *  composer's gate by joining it here. Typing still works. A sign-in error
 *  is not in the set: see `authRequiredIsNewest`. */
export function newestErrorOwnsRecovery(messages: readonly ChatMessage[]): boolean {
  return featureRequestRefusalIsNewest(messages) || sessionStartRepeatIsNewest(messages)
    || contextOverflowIsNewest(messages) || imageRepairIsNewest(messages) || appAgentRefusalIsNewest(messages)
    || capabilityRefusalIsNewest(messages) || hostSandboxIsNewest(messages)
    || installRemovedIsNewest(messages) || toolLimitsRefusalIsNewest(messages)
}

/** True when the newest error row is a sign-in error (`auth_required`, or
 *  `kiro_cli_sign_in` for kiro-cli's own sign-in) and nothing after it opens a
 *  new turn. The card withholds its own Continue (a `kas_signed_out` row offers
 *  it once Kiro's sign-in reads working, see `kiroSignedIn`), but the composer
 *  keeps Resume either way: once the sign-in lands, the same press works
 *  (Continue is not readiness-gated), and it is the one-press way back. So the
 *  composer only words its hint to name the sign-in first. */
export function authRequiredIsNewest(messages: readonly ChatMessage[]): boolean {
  const idx = lastErrorIndex(messages)
  if (idx < 0) return false
  for (let j = idx + 1; j < messages.length; j++) {
    if (followsUpError(messages, idx, j)) return false
  }
  return isAuthRequired(messages[idx]) || isKiroCliSignIn(messages[idx])
}

/** Index of the last `error` row, so only that one offers Continue. Derived
 *  from the transcript the list already handed us rather than asked of the
 *  host, which would let the two drift apart. */
function lastErrorIndex(messages: readonly ChatMessage[]): number {
  for (let j = messages.length - 1; j >= 0; j--) if (messages[j].role === 'error') return j
  return -1
}

/** True when no row after `index` starts a new run turn (`opensRunTurn`: a
 *  typed prompt, a nudge, a sub-agent completion, or an inject that dispatched
 *  a turn of its own such as a cron delivery), so the row belongs to the
 *  transcript's last turn. A turn's reasoning bursts render as one block
 *  (TurnBlock's merge), so while that turn runs its block can still grow. */
function inLastTurn(messages: readonly ChatMessage[], index: number): boolean {
  for (let i = index + 1; i < messages.length; i++) {
    if (opensRunTurn(messages[i])) return false
  }
  return true
}

/** The roles of the rows a turn writes as it runs; notice and status rows are not
 *  among them. Twin of `TURN_ROW_ROLES` in `dashboard/system_notices.py`. */
const TURN_ROW_ROLES: ReadonlySet<string> = new Set([
  'user', 'assistant', 'nudge', 'subagent', 'inject', 'tool', 'tool_call', 'tool_result', 'error',
])

/** The row a turn's file changes ride on when it wrote no reply (`_attach_file_changes`):
 *  an assistant row with no text whose `meta.file_changes` lists the files. */
function isFileChangesRow(row: ChatMessage): boolean {
  const changes = (row.meta as { file_changes?: unknown } | undefined)?.file_changes
  return row.role === 'assistant' && !row.content && Array.isArray(changes)
}

/** True when the row at *j*, after the newest error row at *idx*, is a reply with
 *  text or a row that opens a turn, so that error is not what the chat ends on.
 *  Every predicate in this file that asks whether the newest error row still
 *  stands ("nothing after it opens a new turn") reads the rows after it through
 *  this. The row a turn's file changes ride on right after the error row (only
 *  notice or status rows between) is that turn's and is read past; after a tool row
 *  it is a later turn's quiet ending, since an agent-started turn writes no opener.
 *  The gateway's twin is `newest_first_past_file_changes_row`. */
function followsUpError(messages: readonly ChatMessage[], idx: number, j: number): boolean {
  const row = messages[j]
  if (isFileChangesRow(row)) {
    return messages.slice(idx + 1, j).some((m) => TURN_ROW_ROLES.has(m.role) && !isSystemNoticeRow(m) && !isGatewaySubagentCard(m))
  }
  if (isGatewaySubagentCard(row)) return false
  return row.role === 'assistant' || opensTurn(row)
}

export function createTranscriptRenderers(
  o: TranscriptRendererOptions,
): readonly MessageRenderer[] {
  // The chat a completion card's file peek reads for: the one its click opens
  // the file for. A host that opens this gateway's files from these rows (the
  // chat page, a pane) passes that chat as `slot`; the crew window opens none,
  // and its `slot` names no local chat. Peek only: `slotKey` would also key the
  // card's folds, widgets and Blocked link Allow.
  const peekSlot = o.onFileOpen ? o.slot : undefined
  const toolLineContent = (m: ChatMessage, ctx: MessageRenderContext) => {
    const dKey = toolDisclosureKey(m, ctx.key)
    return (
      <ToolCallLine
        message={m}
        slot={o.slot}
        onFileOpen={o.onFileOpen}
        disclosure={o.toolDisclosure?.[dKey]}
        disclosureKey={dKey}
        onDisclosureChange={o.onToolDisclosureChange}
        appInPanel={o.appInPanel}
        onOpenApp={o.onOpenApp}
        transcriptHot={o.transcriptHot}
        crewItemsOverlay={o.crewItemsOverlay}
      />
    )
  }
  const toolLine = (m: ChatMessage, ctx: MessageRenderContext) => ctx.row(toolLineContent(m, ctx), true)
  // Narrowed once here so the crewmate entry below can close over a definite
  // identity instead of re-asserting `o.crewmate` inside its render.
  const crewmate = o.crewmate
  // Read at render time, so this renderer set (and every settled row drawn by
  // it) stays stable across streaming flushes.
  const crewmateTranscriptOf = (): ChatMessage[] | undefined => o.crewmateTranscript?.()

  return [
    {
      // The SDK default's card, except for a Resume press inside a run of
      // identical failures: the run's one card stands for it (`errorRuns.ts`).
      id: 'recovery_inject',
      roles: ['*'],
      match: m => resolveNoteCard(m) !== null,
      render: (m, ctx) => {
        const parsed = resolveNoteCard(m)
        if (!parsed || selectErrorRuns(ctx.messages).folded.has(m)) return null
        // A steered resource wake's steer row turns into this card, as one element.
        return ctx.row(<RecoveryCard parsed={parsed} disclosureKey={ctx.key} layoutId={resourceWakeLayoutId(m, ctx.messages, ctx.index)} />)
      },
    },
    {
      id: 'warm_task_brief_claim',
      roles: ['notice'],
      match: m => m.meta?.kind === 'warm_task_brief_claim',
      render: () => null,
    },
    {
      // Where a reset_conversation landed: the gateway's replay boundary, not a message.
      id: 'conversation_reset',
      roles: ['notice'],
      match: m => m.meta?.kind === 'conversation_reset',
      render: () => null,
    },
    {
      // The gateway's one-per-turn Crew Mode dispatch notice: a dispatched crew
      // member is in the Crew (Workers) tab, not the session list, so this row
      // names that tab and opens it. The gateway decides when it appears; the
      // card only renders localized copy and the button.
      id: 'crew_dispatch_notice',
      roles: ['notice'],
      match: m => m.meta?.kind === 'crew_dispatch_notice',
      render: (_m, ctx) => ctx.row(
        <CrewDispatchNoticeCard
          key={ctx.key}
          slot={o.slot}
          onOpenCrewTab={o.onOpenCrewTab}
        />,
      ),
    },
    {
      // The row a chat shows once when its MCP servers wait for a sign-in; its
      // sentence names the chat message that signs in.
      id: 'mcp_sign_in_needed',
      roles: ['notice'],
      match: isMcpSignInNeededNotice,
      render: (m, ctx) => ctx.row(<McpSignInNeededNotice key={ctx.key} content={m.content} meta={m.meta} slot={o.slot} />),
    },
    {
      // The main chat's one "You paused the crew" row (conductor mode Pause all).
      // A card row when it counts dropped work: a Bot's own chat draws no notice row.
      id: 'crew_paused_notice',
      roles: ['notice', CARD_ROLE],
      match: m => m.meta?.kind === 'crew_paused_notice',
      render: (m, ctx) => ctx.row(<CrewPausedNoticeCard key={ctx.key} meta={m.meta} />),
    },
    {
      // The row a restart leaves on a chat it took Trust or Reads from, with
      // the one-click re-pick. A crew window's peer rows keep it out
      // (crewWindowRenderers' PEER_SAFE_ROWS): the pick goes to this gateway.
      id: 'trust_reset_notice',
      roles: ['system'],
      match: m => m.meta?.kind === 'trust_reset_notice'
        && (m.meta?.approval_mode === 'trust' || m.meta?.approval_mode === 'trust_reads'),
      render: (m, ctx) => ctx.row(
        <TrustResetNoticeCard key={ctx.key} slot={o.slot} mode={m.meta?.approval_mode as LostMode} />,
      ),
    },
    // ── Shape-matched rows, ahead of anything keyed only by role ──
    {
      // A dollar-picked skill is gateway-authored context, not a conversational
      // reply. Its metadata carries the exact redacted body that entered this
      // turn, so the card remains truthful after the source skill changes.
      id: 'skill_load',
      roles: ['system'],
      match: isSkillLoadRow,
      render: (m, ctx) => ctx.row(
        <SkillLoadCard key={ctx.key} message={m} disclosureKey={ctx.key} onArtifactOpen={ctx.onArtifactOpen} />,
      ),
    },
    {
      // Replaces the default: same card, but wired to open a folder and the
      // side panel the way the single-chat surface does.
      id: 'subagent_completion',
      roles: ['*'],
      match: isSubagentCompletionMessage,
      render: (m, ctx) => ctx.row(
        <SubagentCompletionCard
          key={ctx.key}
          message={m}
          onFileOpen={o.onFileOpen}
          onFolderOpen={o.onFolderOpen}
          onArtifactOpen={ctx.onArtifactOpen}
          onSessionOpen={o.onSessionOpen}
          sessions={o.sessions}
          activeSession={o.activeSession}
          messageTs={m.ts}
          peekSlot={peekSlot}
          disclosureKey={ctx.key}
          onOpenPanel={o.onOpenSubagentPanel}
        />,
        true,
      ),
    },

    // ── Tool rows: the two launch cards refine the generic line, so they
    //    must be resolved before it. Both reuse the shared predicate the
    //    grouping logic uses, so a launch card and TurnBlock can never
    //    disagree about whether a row is a launch. ──
    {
      // The gateway's KAS workflow turn markers (reconnect / observe):
      // machinery rows, drawn as one quiet notice instead of a user bubble. An
      // observe row draws nothing: the run-end or step-note row written before
      // it (`kas_event_marker`) is that turn's line.
      // It is a `user` row, so a crewmate's chat draws its time line as the
      // `user` entry below does. That line's look-back counts every `user` row
      // as one that drew it, so there an observe row still draws its line,
      // alone, and the reply after it reads in its group. Its node is an empty
      // fragment, not null, so the unread divider, which the list draws only
      // above a node, still shows when the unseen messages start at it.
      id: 'kas_turn_marker',
      roles: ['user'],
      match: m => parseKasTurnMarker(m) !== null,
      render: (m, ctx) => {
        const marker = parseKasTurnMarker(m)
        if (!marker) return null
        if (marker.kind === 'observe') return crewmate ? withTimeBreak(m, ctx, <Fragment key={ctx.key} />) : null
        return (crewmate ? withTimeBreak : keepNode)(m, ctx, ctx.row(<KasTurnMarkerRow key={ctx.key} />, true))
      },
    },
    {
      // The gateway's KAS run-end / step-note rows (role 'notice', carrying
      // meta.kas_event): drawn as one localized notice line (gap 10). Only a
      // notice: a person's own row is never drawn as the gateway's words.
      id: 'kas_event_marker',
      roles: ['notice'],
      match: m => parseKasEventMarker(m) !== null,
      render: (m, ctx) => {
        const marker = parseKasEventMarker(m)
        return marker ? ctx.row(<KasEventMarkerRow key={ctx.key} marker={marker} />, true) : null
      },
    },
    {
      // KAS's own run_workflow (agent.kas_workflows): the run's live card,
      // with its steps, controls and approvals, where the launch happened.
      id: 'kas_run_workflow_tool',
      roles: ['tool'],
      match: m => isKasRunWorkflowTool(m),
      render: (m, ctx) => {
        const workflowId = extractKasWorkflowId(m)
        if (!workflowId) return toolLine(m, ctx)
        return ctx.row(
          <KasInlineRunCard key={ctx.key} workflowId={workflowId} fallback={toolLineContent(m, ctx)} />,
          true,
        )
      },
    },
    {
      id: 'workflow_run_tool',
      roles: ['tool'],
      match: m => isToolCallRow(m.content) && isWorkflowRunTool(m),
      render: (m, ctx) => {
        const runId = extractWorkflowRunId(m)
        // The match already proved this, but a null here must draw the generic
        // line rather than crash the row.
        if (!runId) return toolLine(m, ctx)
        return ctx.row(<WorkflowRunCard key={ctx.key} runId={runId} message={m} slot={o.slot} />, true)
      },
    },
    {
      id: 'subagent_run_tool',
      roles: ['tool'],
      match: m => isToolCallRow(m.content) && isSpawnRunTool(m),
      render: (m, ctx) => {
        const launch = extractSpawnRunLaunch(m)
        if (!launch) return toolLine(m, ctx)
        return ctx.row(<SubagentRunCard key={ctx.key} launch={launch} slot={o.slot ?? ''} />, true)
      },
    },
    {
      // KAS's other workflow tools (validate / inspect / update / save / send):
      // a compact line with a verdict badge and an Open-run link, instead of the
      // generic tool pill (gap 26). run_workflow is handled above and wins.
      id: 'kas_workflow_tool_line',
      roles: ['tool'],
      match: m => isToolCallRow(m.content) && kasWorkflowToolKind(m) !== null,
      render: (m, ctx) => {
        const kind = kasWorkflowToolKind(m)
        if (!kind) return toolLine(m, ctx)
        // The same key as the generic line's: either draws this one tool row.
        const dKey = toolDisclosureKey(m, ctx.key)
        return ctx.row(
          <KasWorkflowToolLine
            key={ctx.key}
            message={m}
            kind={kind}
            fallback={toolLineContent(m, ctx)}
            disclosure={o.toolDisclosure?.[dKey]}
            disclosureKey={dKey}
            onDisclosureChange={o.onToolDisclosureChange}
          />,
          true,
        )
      },
    },
    {
      // This session's OWN `session_send` tool call, once it DELIVERED: the
      // OUTGOING session-message card, its `@tag` naming the slot the gateway
      // resolved (so a send addressed by title links to the real key). Refines
      // the generic tool line and must precede it. A call still running, refused,
      // rejected or denied has no success result and stays that line, which shows
      // its state; so does one whose args will not parse. `session_broadcast`
      // (many targets) is left to the generic line — one `@tag` cannot name a
      // fan-out.
      id: 'session_send_tool',
      roles: ['tool'],
      match: m => isToolCallRow(m.content) && isSessionSendTool(m),
      render: (m, ctx) => {
        const call = parseSessionSend(m)
        if (!call) return toolLine(m, ctx)
        const selfKey = o.slot ?? o.activeSession ?? ''
        const selfTitle = (selfKey && o.sessions?.get(selfKey)) || i18nT('pages.chat.sessionMessageCard.this_session')
        const recipientTitle = o.sessions?.get(call.delivered) || o.sessions?.get(call.target) || call.target
        return ctx.row(
          <SessionMessageCard
            key={ctx.key}
            sender={{ key: selfKey || 'self', title: selfTitle }}
            recipient={{ key: call.delivered, title: recipientTitle }}
            body={call.message}
            time={formatTs(m.ts)}
            // The same gate as the body's session chips: a host that withholds
            // the roster (offline) cannot navigate, so the @tag stays plain text.
            onOpenSession={o.sessions ? o.onSessionOpen : undefined}
            onArtifactOpen={ctx.onArtifactOpen}
          />,
          true,
        )
      },
    },
    {
      // An MCP server's own question to the person (a form or a link). The SDK
      // default draws it read-only because it has no slot to answer on; every
      // dashboard surface that knows its slot (the page, a pane, a crew window)
      // takes this entry instead, so the card answers on the slot it belongs to.
      id: 'elicitation',
      roles: ['elicitation'],
      render: (m, ctx) => ctx.row(<ElicitationCard message={m} slot={o.slot ?? null} />),
    },
    {
      // Replaces the default pill with the live, store-connected tool line:
      // purpose label, expandable detail, elapsed time, file affordance, MCP
      // app reveal. The Tool: guard is the default's and must be kept — the
      // hidden Refused: deny sibling shares this role and is never drawn.
      id: 'tool',
      roles: ['tool'],
      match: m => isToolCallRow(m.content),
      render: toolLine,
    },
    {
      // The Approved: / Refused: completion sibling of a tool call carries state, not a row:
      // completion is drawn by the tool line's own icon, and the Refused: sibling is
      // read for the auto-denied flag. Claimed explicitly so it draws nothing on
      // EVERY surface -- a pane's unclaimed-role fallback already drew nothing,
      // but the single-chat surface's is the bubble, and "Approved: done" as a bubble is
      // the row this closes.
      id: 'tool_completion',
      roles: ['tool'],
      render: () => null,
    },

    // ── Rows the default registry leaves undrawn ──
    {
      // The default registry draws nothing for a thinking trace. It carries
      // real content, so it gets its own block.
      //
      // LIMITATION: `thinking` is in GROUPED_ROLES, so this row renders INSIDE
      // the collapsible group rather than standalone the way the single-chat
      // surface renders it. Opting a grouped role out of the group is not an
      // extension point yet — tracked in #2940.
      id: 'thinking_block',
      // Both the role key and the content guard derive from the shared
      // reasoning predicate (see groupDisplayItems.ts) so this surface can
      // never drift from ChatPage's renderer or the gate→fold pipeline.
      roles: [...REASONING_ROLES],
      render: (m, ctx) => (hasReasoningContent(m) ? ctx.row(<ThinkingBlock content={m.content} disclosureKey={ctx.key} live={ctx.running && inLastTurn(ctx.messages, ctx.index)} />) : null),
    },
    {
      // Same card and the same record check as the default (lib/fileRecord.ts);
      // only the fallback differs: a row that is not a file record goes to
      // renderUnparsedFile instead of drawing nothing.
      id: 'file',
      roles: ['file'],
      render: (m, ctx) => {
        const file = parseFileRecord(m.content)
        if (!file) return o.renderUnparsedFile ? o.renderUnparsedFile(m, ctx) : null
        return ctx.row(<FileCard file={file} onFileOpen={o.onFileOpen} />)
      },
    },
    {
      // Mate's change card or guide offer, at the point it was proposed. The
      // row holds a reference; the live card is the card / guide store's, so it
      // updates in place (cards/ConversationCard). The SDK default draws nothing
      // for this role, which is right for a store-free surface.
      id: 'conversation_card',
      roles: [CARD_ROLE],
      // In a crewmate's chat the card is the crewmate's own message: it joins
      // the run of the reply that explains it, in the same column, and spans
      // that column.
      render: (m, ctx) => {
        const shownAgainBelow = changeCardShownAgainBelow(m, ctx.messages, ctx.index)
        if (!crewmate) return ctx.row(<ConversationCard message={m} slot={o.slot} shownAgainBelow={shownAgainBelow} />)
        const pos = crewmateRunPosition(ctx.messages, ctx.index, crewmateTranscriptOf())
        return ctx.row(
          <CrewmateMessage pos={pos}>
            {/* The content column (--mc-content-width): the card takes no intrinsic width. */}
            <div className="max-w-full" style={{ fontSize: 'var(--mc-message-font-size, 14px)' }}>
              <CardCornersContext.Provider value={crewmateCornerClass(pos)}>
                <CardAuthorContext.Provider value={crewmate.label || crewmate.name}>
                  <ConversationCard message={m} slot={o.slot} shownAgainBelow={shownAgainBelow} />
                </CardAuthorContext.Provider>
              </CardCornersContext.Provider>
            </div>
          </CrewmateMessage>,
        )
      },
    },
    {
      // No default entry: an auto-nudge turn would draw nothing at all.
      id: 'nudge',
      roles: ['nudge'],
      render: (m, ctx) =>
        ctx.row(
          <NudgeCard
            message={m}
            disclosureKey={ctx.key}
            onOpenLoop={
              o.onOpenNudgeLoop && nudgeMatchesLoop(m, o.activeNudgeLoopId) ? o.onOpenNudgeLoop : undefined
            }
          />,
        ),
    },
    {
      // Refines `assistant`: a gateway system notice (kind=compaction or
      // kind=session_reload, the SYSTEM_NOTICE_KINDS set the last-real-message
      // scans already skip) is a status card, not a reply. The gateway writes
      // them as assistant rows (chat_utils._append_compaction_notice,
      // chat_handlers' reload confirmation); the compaction row's content is the
      // backend's whole context summary, so the bubble fallback painted
      // kilobytes of machine digest as if the model had said it — on this page
      // AND in every ChatPane (Crew DM) that shares this factory. Must precede
      // any assistant-keyed bubble.
      id: 'system_notice',
      roles: ['assistant'],
      match: isSystemNoticeRow,
      render: (m, ctx) => ctx.row(<SystemNoticeRow key={ctx.key} message={m} disclosureKey={ctx.key} />),
    },
    {
      // Refines `assistant`: an injected workflow completion is a compact
      // status card, not a full markdown reply.
      id: 'workflow_completion',
      roles: ['assistant'],
      match: isWorkflowCompletionMessage,
      render: (m, ctx) => ctx.row(
        <WorkflowCompletionCard
          key={ctx.key}
          message={m}
          onFileOpen={o.onFileOpen}
          onFolderOpen={o.onFolderOpen}
          onSessionOpen={o.onSessionOpen}
          sessions={o.sessions}
          activeSession={o.activeSession}
          messageTs={m.ts}
          peekSlot={peekSlot}
          disclosureKey={ctx.key}
        />,
        true,
      ),
    },
    // Replaces the SDK's `assistant` entry (same id) ONLY for a crewmate's
    // chat: the same AssistantMessage (markdown, option chips, hover actions),
    // placed as a bubble in a run with grouped corners (no author line:
    // the DM header already names the speaker). The
    // run position is derived from the list the pane already filtered, so the
    // neighbours it reads are the rows drawn next to it. The two assistant-role
    // refinements above (system notice, workflow completion) still precede it;
    // the pane's filter has already dropped both for a crewmate anyway.
    ...(crewmate
      ? [{
          id: 'assistant',
          roles: ['assistant', 'streaming'],
          render: (m: ChatMessage, ctx: MessageRenderContext) => {
            // Run position reads turn boundaries off the UNFILTERED transcript
            // (a patrol wake between two replies is filtered from `ctx.messages`).
            const pos = crewmateRunPosition(ctx.messages, ctx.index, crewmateTranscriptOf())
            // The run ends here (single / end): the row after it is a boundary
            // the user sees or the turn ended, so this bubble is the one that
            // carries the hover actions. No "Steered" chip on any bubble: in a
            // DM with one named peer every send while it works is a steer, so
            // the ack kiro-cli emits would close nearly every reply with the
            // mechanics this surface hides (#17838). The marker is still
            // stripped from the prose. No file-change chips either: the
            // mate's writes (notes, scripts, its page) are not what the user
            // reviews here (#30233). No turn stats line either: the chat
            // hides the turn's tool steps, quiet wakes and say-nothing
            // replies, so the model, credits and elapsed time of the whole
            // turn describe work the reader cannot see and read as wrong
            // next to the short reply they do see (#45202).
            const bubble = renderAssistantBubble(m, ctx, crewmateBubbleClass(pos), {
              forceFooter: pos === 'single' || pos === 'end',
              suppressSteerAck: true,
              hideFileChanges: true,
              hideTurnStats: true,
              // A crewmate's reply is prose about the crew's own work, so it
              // names sessions constantly. Same triple the single-chat page
              // hands its bubble, and `m.ts` with it so the SHORT form resolves
              // too -- a host that wires none of it keeps the plain link.
              onSessionOpen: o.onSessionOpen,
              sessions: o.sessions,
              activeSession: o.activeSession,
              messageTs: m.ts,
              redactionSlot: o.revealSlot,
              onSpeak: o.onSpeak,
              revealActions: o.revealActions,
              copyOnSelect: o.copyOnSelect,
              linkPreviews: o.linkPreviews,
              // The heading inside the bubble names the same speaker as the
              // group around it, not the product.
              speakerName: crewmate.label || crewmate.name,
              // Time is a line between messages here (`withTimeBreak`), and
              // the action row sits to the right of the bubble.
              hideTimestamp: true,
              actionsBeside: true,
              ...crewmateRowProps(m, o.rowActions, 'assistant'),
            })
            if (bubble === null) return null
            return withTimeBreak(m, ctx, ctx.row(
              <CrewmateMessage pos={pos} author={crewmate.label || crewmate.name}>{bubble}</CrewmateMessage>,
              true,
            ))
          },
        } satisfies MessageRenderer]
      : []),
    {
      // Replaces the default's bare div: same text, plus the Continue
      // affordance on the LAST error when a turn was interrupted.
      id: 'error',
      roles: ['error'],
      render: (m, ctx) => {
        // A run of identical failures draws one card, on its first row
        // (`errorRuns.ts`): the later rows draw nothing.
        const runs = selectErrorRuns(ctx.messages)
        if (runs.folded.has(m)) return null
        const attempts = runs.attemptsByLead.get(m)
        // A tool-limits row from before `meta.member` names no bot. In a bot's
        // own chat it is that bot's row, so its copy and button follow that
        // bot's settings, as a row that names the bot does.
        const toolLimitsRow = isToolLimitsRefusal(m) && crewmate && !(m.meta as { member?: unknown } | undefined)?.member
          ? { ...m, meta: { ...m.meta, member: crewmate.name } }
          : m
        // A gateway status row draws localized copy keyed on its notice token.
        // A transient-5xx retry the gateway is already running is routine
        // status, not a failure: a soft NoticeCard. Every other family keeps the
        // red ErrorCard, with the localized text.
        const transient = resolveGatewayNotice(toolLimitsRow, ctx.messages, ctx.index)
        if (transient?.card === 'notice') {
          return ctx.row(<NoticeCard content={transient.text} tone={transient.tone} />)
        }
        const unentitled = isModelUnentitled(m)
        // A model the backend refused for capacity or a rollout, after the
        // retry ladder and the fallback chain were spent: the same fix as an
        // unentitled model (pick another one, and change the default if new
        // chats start on it), and never a Resume that re-sends to it.
        const pickModelFix = unentitled || isModelUnavailable(m)
        const authRequired = isAuthRequired(m)
        // A kiro-cli sign-in row is the same signed-out wall, so it never offers
        // Continue either, whether or not this surface draws its sign-in.
        const withholdContinue = authRequired || isKiroCliSignIn(m)
        // An update removed the install this gateway runs from: every start fails
        // the same way until Kiro Crew restarts, so Resume would only repeat it.
        const installRemoved = isInstallRemoved(m)
        const refusal = capabilityRefusal(m)
        const capabilitiesMember = refusal ? String((m.meta as { member?: unknown } | undefined)?.member ?? '') : ''
        // The editor fix opens the named crewmate, so it needs a name to open.
        const refusalFix = refusal?.fix === 'member' && !capabilitiesMember ? undefined : refusal?.fix
        const openCapabilities = refusalFix && o.onOpenCapabilities
          ? () => o.onOpenCapabilities!(capabilitiesMember, refusalFix)
          : undefined
        // The row names the hiding file by basename and its project; the
        // backend found it at `<project>/.kiro/agents/<file>` (`project_agents_dir`).
        // A project that is not absolute joins to nothing, so no button.
        const shadowMeta = refusal?.code === 'private_template_shadowed' ? m.meta as { file?: unknown; project?: unknown } | undefined : undefined
        const shadowRel = typeof shadowMeta?.file === 'string' && shadowMeta.file ? `.kiro/agents/${shadowMeta.file}` : ''
        const shadowPath = shadowRel && typeof shadowMeta?.project === 'string' ? joinProjectRelative(shadowRel, shadowMeta.project) : null
        const openShadowFile = shadowPath && shadowPath !== shadowRel && o.onFileOpen
          ? () => o.onFileOpen!(shadowPath)
          : undefined
        // A bot whose limits its harness cannot apply: the fix is picking an agent
        // harness that can, in that bot's settings, or, for any other chat, in
        // Settings → Agent Harness, where its next new chat starts.
        const toolLimitsMeta = toolLimitsRow.meta as { notice?: unknown; member?: unknown } | undefined
        // Until the harness changes, Resume would be refused the same way; the
        // row's own step (pick a harness, or start a new chat) is the remedy.
        const toolLimitsRefusal = isToolLimitsRefusal(m)
        const toolLimitsMember = toolLimitsRefusal ? String(toolLimitsMeta?.member ?? '') : ''
        const toolLimitsFix: CapabilityFix | undefined = toolLimitsMember
          ? 'profile'
          : toolLimitsRefusal && toolLimitsOpensHarnessSetting(toolLimitsRow) ? 'harness' : undefined
        const openToolLimits = toolLimitsFix && o.onOpenCapabilities
          ? () => o.onOpenCapabilities!(toolLimitsMember, toolLimitsFix)
          : undefined
        // The form is offered on the seeded turn's own refusal and nowhere else:
        // a #4198 refused-send row in the same slot carries no kind (the send
        // never went out, so a retry CAN help); a usage limit under a user row
        // the pill did not stamp is some other turn's; and a limit hit after
        // the user typed on in the same slot belongs to THAT turn, so it keeps
        // today's card, Continue included. The route is the tracker's, fixed
        // for the page load (`feedbackTracker`), never read from the row: the
        // stamp only selects it.
        const featureRequestFormUrl =
          offersFeatureRequestForm(m) && isFeatureRequestRefusal(ctx.messages, ctx.index) ? feedbackTracker().formUrl : undefined
        // A run's card stands for its newest row, the one Resume would rerun.
        const lastError = lastErrorIndex(ctx.messages)
        const newest = !o.inHistory && (attempts ? ctx.messages[lastError] === attempts[attempts.length - 1] : ctx.index === lastError)
        // The same session start failed twice in a row (Resume between them
        // re-issued it): a third press would fail the same way, and the server
        // refuses it (`session_start_repeat`). Only the NEWEST row decides --
        // an older start-failure row is settled history and renders as plain
        // prose like any other -- and the count mirrors the server's scan, so
        // the card never hides a Resume the server would honour. One failure
        // keeps today's card exactly: Resume, same words.
        const sessionStartRepeat =
          newest && isSessionStartFailed(m) && sessionStartFailureStreak(ctx.messages) >= SESSION_START_REPEAT_REFUSAL_AT
        // The install this gateway runs from was removed and a restart from it
        // can run: the remedy is the card's restart press. Only on the newest
        // row, like the repeat above: an older one is settled history.
        const installRemovedRestart =
          newest && installRemoved && installRemovedCanRestart(m) && installRemovedIsNewest(ctx.messages)
        // A context overflow never offers Resume (it re-sends the history that
        // overflowed). The fresh-session press is offered only while this row
        // is the transcript's newest state: an older row, or one a later turn
        // already answered past, is settled and its session may already be new.
        const overflow = isContextOverflow(m)
        const imageRepair = isImageRepair(m)
        // A request sent after this row is the one Resume would rerun.
        const latestSignedOut = authRequired && newest && isKasSignedOut(m) && authRequiredIsNewest(ctx.messages)
        // A rejection the backend says no retry can fix never offers Continue,
        // even when this row is the newest and the turn was interrupted:
        // resuming would replay the identical rejection (or the same
        // signed-out wall, unless it is Kiro's own sign-in and that works
        // again, or the same spent allowance, or the same start that already
        // failed twice, or the same model the backend refused).
        const onContinue =
          !pickModelFix && (!withholdContinue || (!!o.kiroSignedIn && latestSignedOut)) && !overflow && !featureRequestFormUrl && !sessionStartRepeat && !refusal && !toolLimitsRefusal && !installRemoved && !isAppAgentRefused(m) && o.onContinue && o.continuable && o.interrupted && newest
            ? o.onContinue
            : undefined
        // Signed in since this row: Resume, with the kept sign-in button,
        // reruns its turn in this chat, with copy that says so.
        const signInWorks = authRequired && onContinue !== undefined
        // The project switch fixes the chat's current state, so only the newest
        // unresolved project-changed row offers it; an older one is settled.
        const projectSwitch =
          refusal?.code === 'project_identity_changed' && newest && capabilityRefusalIsNewest(ctx.messages)
        const card = (
          <ErrorCard
            content={transient ? transient.text : m.content}
            resumeContent={
              signInWorks
                ? i18nT('pages.chat.errorCard.retry_kas_signed_in')
                : transient?.card === 'error' ? transient.resumeText : undefined
            }
            meta={toolLimitsRow.meta}
            onContinue={onContinue}
            sessionStartRepeat={sessionStartRepeat}
            onRestartGateway={sessionStartRepeat || installRemovedRestart ? o.onRestartGateway : undefined}
            installRemovedRestart={installRemovedRestart}
            continuing={o.continuing}
            onPickModel={pickModelFix ? o.onPickModel : undefined}
            onOpenDefaultModel={pickModelFix ? o.onOpenDefaultModel : undefined}
            onOpenSignIn={authRequired ? o.onOpenSignIn : undefined}
            // The kiro-cli row reads and acts on this gateway's own sign-in, so it is
            // drawn only where the surface offers this gateway's sign-in (onOpenSignIn);
            // a crew window showing a peer's row keeps the row's own text.
            kiroCliSignIn={!!o.onOpenSignIn && isKiroCliSignIn(m)}
            kiroCliCrewSignIn={!!o.onOpenSignIn && kiroCliRowOffersCrewSignIn(m)}
            rawContent={m.content}
            signInWorks={signInWorks}
            signInCheckError={latestSignedOut ? o.kiroSignInCheckError : undefined}
            unentitledElsewhere={pickModelFix}
            featureRequestFormUrl={featureRequestFormUrl}
            // The newest row only, where the gateway's wait lives (it ends once the
            // chat no longer ends on that row). The card offers a new wait only
            // where Resume itself could run, so never on a relay archive
            // (`continuable` is false there), and keeps Cancel while one is held. An answer
            // only worded like a sub-agent card ends the wait, so nothing is offered past it.
            limitContinueSlot={isUsageLimit(m) && newest && !ctx.messages.slice(lastError + 1).some(isUntaggedSubagentCard) ? o.slot : undefined}
            kiroCliMissing={featureRequestFormUrl ? isKiroCliMissing(m) : undefined}
            onOpenCapabilities={openCapabilities}
            onOpenFile={openShadowFile}
            onSwitchProject={projectSwitch ? o.onSwitchProject : undefined}
            onOpenProjectPicker={projectSwitch ? o.onOpenProjectPicker : undefined}
            onOpenToolLimits={openToolLimits}
            onOpenTurnLimit={isTurnTimeout(m) ? o.onOpenTurnLimit : undefined}
            turnLimitSlot={isTurnTimeout(m) ? o.slot : undefined}
            onFreshSession={
              (overflow && newest && contextOverflowIsNewest(ctx.messages)) ||
              (imageRepair && newest && imageRepairIsNewest(ctx.messages))
                ? o.onFreshSession
                : undefined
            }
            freshSession={o.freshSession}
            onRepairImages={imageRepair && newest && imageRepairIsNewest(ctx.messages) ? o.onRepairImages : undefined}
            repairImages={o.repairImages}
            attempts={attempts}
            disclosureKey={ctx.key}
          />
        )
        // Only where the surface acts on this gateway's own sign-in, as the sign-in button is.
        if (!newest || !o.onOpenSignIn || !isKiroProfileGone(m)) return ctx.row(card)
        // A later turn is past this refusal: its profile may be the one just chosen.
        if (ctx.messages.some((_, j) => j > lastError && followsUpError(ctx.messages, lastError, j))) return ctx.row(card)
        // Keyed by the newest attempt: the next refusal folds into this card and opens a new chooser.
        const refused = attempts?.at(-1) ?? m
        const id = typeof refused.meta?.mid === 'string' ? refused.meta.mid : refused.ts
        return ctx.row(<>{card}<KiroProfileGoneChooser key={id} id={id} ts={refused.ts} /></>)
      },
    },
    // Replaces the SDK's `user` entry (same id) ONLY when the host asks for it:
    // identical content path (renderUserContent — paste chips, inline images
    // and file cards included), one or two props different. Two hosts ask: a
    // steer-only surface (no badge) and a crewmate's chat (the accent fill,
    // #17839). The crewmate case is its own trigger, not a consequence of the
    // badge flag: the Members page left `steer-only` in #16684, so gating the
    // accent on `hideSteerBadge` alone left #17918's fill unreachable on the
    // one surface it was built for (#18361). Absent both no entry is emitted,
    // so every other surface keeps the SDK row byte-for-byte.
    ...(o.hideSteerBadge || crewmate
      ? [{
          id: 'user',
          roles: ['user'],
          // A crewmate's chat shows time as a line between messages instead.
          render: (m: ChatMessage, ctx: MessageRenderContext) => (crewmate ? withTimeBreak : keepNode)(m, ctx, ctx.wrapper(
            <>
              <UserMessage
                content={m.content}
                meta={m.meta}
                timestamp={crewmate ? undefined : formatTs(m.ts)}
                timestampTitle={fmtMessageTimeFull(m.ts)}
                // A message another session delivered names its sender as a
                // link; the same gate the body's session chips use.
                sessions={o.onSessionOpen ? o.sessions : undefined}
                onSessionOpen={o.sessions ? o.onSessionOpen : undefined}
                // The session triple mirrors the crewmate bubble above, so a
                // `/chat?sid=…` the USER pasted resolves exactly as the same
                // link does in the reply quoting it back.
                renderContent={(c, mt) => renderUserContent({
                  content: c,
                  meta: mt,
                  onFileOpen: ctx.onFileOpen,
                  onFolderOpen: ctx.onFolderOpen,
                  onArtifactOpen: ctx.onArtifactOpen,
                  onSessionOpen: o.onSessionOpen,
                  sessions: o.sessions,
                  activeSession: o.activeSession,
                  messageTs: m.ts,
                })}
                // Delivery mechanics stay in Sessions, including old scrollback.
                hideSteerBadge={!!crewmate || o.hideSteerBadge}
                steerSlot={o.slot}
                // The accent fill pairs with the crewmate's gray bubble above
                // (#17839); a host that hides the steer badge without a
                // crewmate keeps the neutral surface.
                tone={crewmate ? 'accent' : 'default'}
                continuesRun={continuesAuthorRun(ctx.messages, ctx.index)}
                messageIndex={ctx.index}
                messageTs={m.ts}
                onReplyInThread={replyInThreadFor(m, ctx)}
                onQuoteMessage={quoteMessageFor(m, ctx, 'user')}
                onJumpToQuote={ctx.onJumpToQuote}
                onJumpToQuotedText={ctx.onJumpToQuotedText}
                {...(crewmate ? crewmateRowProps(m, o.rowActions, 'user') : {})}
              />
              {o.slot && o.queuedSend && m.ts && m.ts === o.queuedSend.ts && (
                <QueuedSendLabel
                  slotKey={o.slot}
                  meta={m.meta}
                  admissionQueued={o.queuedSend.admissionQueued}
                  admissionWorkId={o.queuedSend.workId}
                  // No hand-off: only a Bot's pane sets `queuedSend`, and leaving it drops a staged quote.
                  handOff={false}
                  ownsCapabilityRead
                />
              )}
              {threadFooterFor(m, ctx, 'end')}
            </>,
            true,
          )),
        } satisfies MessageRenderer]
      : []),
    // A host showing this gateway's own session (not a crewmate's chat, which
    // has its own entry above) draws the reply with its lock tags and reveal.
    ...(!crewmate && o.revealSlot
      ? [{
          id: 'assistant',
          roles: ['assistant', 'streaming'],
          render: (m: ChatMessage, ctx: MessageRenderContext) => {
            const bubble = renderAssistantBubble(m, ctx, undefined, { redactionSlot: o.revealSlot, messageTs: m.ts, copyOnSelect: o.copyOnSelect, linkPreviews: o.linkPreviews })
            if (bubble === null) return null
            // Workers under the pane's latest conductor reply (Feature Preview, off
            // by default), read from this pane's own rows: split view is one of
            // the places the sidebar row is out of sight.
            const workers = o.onOpenCrewTab && m.role === 'assistant'
              ? <CrewReplyStatus slotKey={o.revealSlot} message={m} messages={ctx.messages} running={ctx.running} askAgent={ctx.handOff !== false} onOpenWorkers={o.onOpenCrewTab} />
              : null
            return ctx.wrapper(workers ? <div className="flex flex-col min-w-0">{bubble}{workers}</div> : bubble)
          },
        } satisfies MessageRenderer]
      : []),
  ]
}
