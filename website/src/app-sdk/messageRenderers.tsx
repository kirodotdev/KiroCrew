/**
 * Message renderer registry — the role → renderer mapping for a chat transcript.
 *
 * Rendering policy lives here as DATA rather than as control flow inside
 * ChatMessageList, so a surface can add a row type (a queued card, a file chip)
 * or replace one (its own approval UI, its own tool row) without forking the
 * transcript. A host passes extra entries; they win over the defaults.
 *
 * This module must stay free of any store, router, or selector reach: the
 * consumers that most need a shared transcript run outside the dashboard's React
 * root and have no Redux store at all, so a renderer that reaches for a selector
 * is unusable to them. Presentational components from `pages/chat/` are fine
 * (this module already imports several); anything that genuinely needs live app
 * state is supplied BY the host as a registry entry instead.
 */
import React, { lazy, memo, Suspense } from 'react'
import { Clock, AppWindow, LoaderCircle, CircleSlash, CircleAlert, CircleDot, Lock, PanelRight, Copy, Check, ChevronDown, ChevronUp, Webhook } from 'lucide-react'
import { i18nT } from '../i18n/t'
import type { MessageQuote } from '../chat-core/composer/messageQuote'
import { isNoteRow } from '../lib/noteContract'
import { parseOptions } from './protocol'
import ErrorNotice from '../components/ErrorNotice'
import { copyToClipboard } from '../utils/clipboard'
import { extractToolFilePath } from '../utils/toolFilePath'
import { deriveToolCallTitle } from '../utils/toolCallTitle'
import { isSafePath } from '../utils/safePath'
import { pathBasename } from '../utils/pathBasename'
import { isHiddenInvisibleAssistantRow, showInvisible } from '../utils/invisibleText'
import AssistantMessage from '../pages/chat/AssistantMessage'
import { type FileChangeEntry } from '../components/FileChangeChips'
import { FileCard } from '../components/FileCard'
import { parseFileRecord } from '../lib/fileRecord'
import UserMessage from '../pages/chat/UserMessage'
import ThinkingBlock from '../pages/chat/ThinkingBlock'
import { continuesAuthorRun } from '../api/sharedCrewUi'
import { renderMcpOAuthMessage } from '../pages/chat/McpOAuthBanner'
import SubagentCompletionCard from '../pages/chat/SubagentCompletionCard'
import NudgeCard from '../pages/chat/NudgeCard'
import ElicitationCard from '../pages/chat/ElicitationCard'
import NoticeCard, { noticeCommands } from '../pages/chat/NoticeCard'
import { isNewestProjectHooksRow, isProjectHooksNotice } from '../pages/chat/projectHooksNoticeMatch'
import SpecHooksRunNowhereNotice, {
  ProjectHookFilesNotice,
  isProjectHookFilesNotice,
  isSpecHooksRunNowhereNotice,
  projectHookFilesNoticeDismissed,
  specHooksRunNowhereDismissed,
} from '../pages/chat/SpecHooksNotice'
import { SystemNoticeRow } from '../pages/chat/CompactionCard'
import { isSystemNoticeRow } from '../lib/systemNotice'
import SectionMarkerRow, { SectionMarkerGate } from '../pages/chat/SectionMarkerRow'
import { replyShowsFooter, replyTurnStats } from '../pages/chat/replyFooter'
import { toolRailColor } from '../utils/toolRailColor'
import { computerCallFailed } from '../utils/computerCallFailed'
import SkillLoadCard, { isSkillLoadRow } from '../pages/chat/SkillLoadCard'
import { ErrorCard } from '../pages/chat/lazyErrorCard'
import { decisionStripFieldOf } from '../pages/chat/decisionRecord'
import { agentNoToolsAgent, resolveGatewayNotice } from '../pages/chat/gatewayNotice'
import AgentNoToolsNotice from '../pages/chat/AgentNoToolsNotice'
import McpClientSecretNeededNotice, { clientSecretNeededServer } from '../pages/chat/McpClientSecretNeededNotice'
import { backendGuardNoticeCopy } from '../pages/chat/backendGuardNoticeMatch'
import StopEventCard from '../pages/chat/StopEventCard'
import RecoveryCard, { resolveNoteCard, resolveWakeCard } from '../pages/chat/RecoveryCard'
import { warmBriefBodyOf } from '../components/chat/WarmBriefCard'
import { grillRowId } from '../components/chat/GrillCard'
import { grillKeysSentAfter } from './protocol/grillMarker'
import { ToolDetails } from '../pages/chat/ToolDetails'
import { isSubagentCompletionMessage } from '../lib/subagentCompletion'
import { REASONING_ROLES, stripAppEnvelope, stripWebhookFrame } from '../pages/chat/groupDisplayItems'
import MarkdownRenderer from '../components/MarkdownRenderer'
import MessageErrorBoundary from '../components/MessageErrorBoundary'
import { renderUserContent } from '../pages/chat/ChatPageMessageContent'
import ThreadFooter from '../pages/chat/ThreadFooter'
import type { ThreadSummary } from '../api/threads'
import type { ChatMessage } from '../types'
import { fmtMessageTime, fmtMessageTimeFull, formatTsPrecise } from '../pages/chat/messageTime'
import { turnHadPolicyBlock } from './turnPolicyBlock'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import { isRejectedDecision } from '../utils/approvalDecision'
import { useReportRowActive } from '../pages/chat/rowActivity'
import { isToolCallRow, stripToolCallLead } from '../lib/toolRowContract'

// Lazy: only a KAS session with a folder agent's hooks ever draws this row, so it
// stays out of the App chunk (Bundle Size Gate).
const ProjectHooksNotice = lazy(() => import('../pages/chat/ProjectHooksNotice'))
// Lazy for the same reason: only a hand-off to an agent whose guards its harness
// does not run draws this row.
const BackendGuardNotice = lazy(() => import('../pages/chat/BackendGuardNotice'))

/** Everything a renderer may read. Passed per row so entries stay pure functions. */
/** What a host that offers reply threads hands the rows: the footer data per
 *  parent `mid`, and the open action. Both are keyed by the message's durable
 *  `meta.mid`, the only identity a thread can hang off. */
export interface ThreadHooks {
  summaryOf: (mid: string) => ThreadSummary | undefined
  onOpen: (mid: string) => void
  /** The crewmate's display name -- the face beside its replies. */
  crewmateName: string
}

export interface MessageRenderContext {
  /** Index of this message in `messages`. Needed by rows that look ahead. */
  index: number
  /** The whole transcript. The assistant footer rule depends on what follows.
   *  Read a `streaming` neighbour by its role, never its text: the list
   *  redraws a row when any other row changes EXCEPT a streaming row's text
   *  growing (chat-core/transcript/transcriptVersion). */
  messages: ChatMessage[]
  /** The session's queued entries, for a host whose `messages` leaves them
   *  out (a split pane draws them in its queue stack). A reply's discussion
   *  card reads them: a queued Start already answered it. */
  queued?: readonly ChatMessage[]
  /** Whether the session is currently producing output. */
  running: boolean
  /** Stable React key the list computed for this row. */
  key: string
  onFileOpen?: (path: string, opts?: { line?: number; endLine?: number }) => void
  /** Open a directory a reply names in the host's side panel. Absent = a
   *  folder chip falls back to the OS file manager, which a remote or
   *  headless host can only answer by copying the path. Capability by
   *  omission, like `onFileOpen`. */
  onFolderOpen?: (path: string) => void
  /** Open an artifact (`/artifacts/<slug>` link in a reply) in the host's side
   *  panel, the way the main chat does. Absent = the link stays a plain
   *  `target="_blank"` anchor to the standalone artifact view, which a
   *  crewmate DM must not do (#18320). Capability by omission, like
   *  `onFileOpen`. */
  onArtifactOpen?: (slug: string) => void
  /** Selection actions the host offers on assistant text (see
   *  chat-core/composer/selectionActions). Absent = Copy only. */
  onQuote?: (text: string, rect: DOMRect) => void
  onAsk?: (text: string) => void
  /** Quote a WHOLE row into the host's next send (`chat-core/composer/messageQuote`).
   *  A host capability, like `onQuote`: absent, no row offers Quote and no
   *  bubble arms its context menu. Receives the row's own fields, so the
   *  renderer never has to know what the host stores. */
  onQuoteMessage?: (role: 'user' | 'assistant', content: string, ts?: string, mid?: string) => void
  /** Fork the chat from an assistant reply, by its `meta.mid`. Absent: the row
   *  offers no fork (a reply with no `mid` offers none either). */
  onForkMessage?: (mid: string) => void | Promise<unknown>
  /** Jump to the message a sent quote card quotes, in the host's own
   *  transcript. A host capability: absent, a sent quote card is a plain
   *  card, not a control. */
  onJumpToQuote?: (quote: MessageQuote) => void
  /** The jump from a `>` quote in a sent message back to the reply it was
   *  selected from (the message sent at `fromTs`), or null when no reply holds
   *  its words. A host capability: absent, a sent `>` quote draws no jump. */
  onJumpToQuotedText?: (quoted: string, fromTs: string) => (() => void) | null
  /** Drop mcp_oauth banners a Connections card already owns. */
  hideCardOwnedOAuth: boolean
  /** Whether a row's error notice may offer the "Ask the agent" hand-off.
   *  `false` when the host holds unsaved local state (a composer draft) that
   *  the hand-off's navigation would drop. Absent = `true`. */
  handOff?: boolean
  /** tool_call_ids whose call a policy or hook blocked. */
  autoDeniedIds: Set<string>
  /** Whether a tool row opens its input/output panel on click. Absent =
   *  `true`; `false` draws the bare status pill (ChatEmbed's
   *  `hide={['toolDetails']}`). A `renderTool` row is the host's own. */
  toolDetails?: boolean
  /** Host-injected tool row, kept as a shorthand for replacing the tool entries. */
  renderTool?: (message: ChatMessage) => React.ReactNode
  /** Reply threads on this transcript's messages (a crewmate's chat). Absent
   *  on every other surface: no footer, no "Reply in thread" action. */
  threads?: ThreadHooks
  /** Bubble layout used by conversational rows. `isUser` right-aligns. */
  wrapper: (children: React.ReactNode, isUser?: boolean) => React.ReactNode
  /** Full-width row layout used by cards, pills and banners. */
  row: (children: React.ReactNode, tight?: boolean) => React.ReactNode
}

export interface MessageRenderer {
  /** Stable identity. A host entry with the same id replaces the default. */
  id: string
  /** Roles this entry claims. `'*'` considers every role, gated by `match`. */
  roles: readonly string[]
  /** Extra guard, for the roles whose rendering depends on message content. */
  match?: (m: ChatMessage) => boolean
  /** Returning null draws nothing. That an ENTRY EXISTS is what separates a
   *  deliberately undrawn role from one no renderer claims. */
  render: (m: ChatMessage, ctx: MessageRenderContext) => React.ReactNode
}

/**
 * Delegates to the shared footer formatter so an embedded app's transcript reads
 * IDENTICALLY to the main chat's. `fmtMessageTime` elides the year only when it
 * is safe, so a message from a previous year is never dated to the current one.
 */
export function formatTs(ts?: string): string | undefined {
  if (!ts) return undefined
  return fmtMessageTime(ts) || undefined
}

/** The durable id a thread hangs off, or `undefined` for a row that has none
 *  (a pre-id transcript row cannot carry a thread). */
export function threadMidOf(m: ChatMessage): string | undefined {
  const mid = (m.meta as Record<string, unknown> | undefined)?.mid
  return typeof mid === 'string' && mid ? mid : undefined
}

/** The footer under a bubble whose thread has replies, or null. `align` follows
 *  the bubble: the user's sits on the right. */
export function threadFooterFor(m: ChatMessage, ctx: MessageRenderContext, align: 'start' | 'end'): React.ReactNode {
  const hooks = ctx.threads
  const mid = threadMidOf(m)
  if (!hooks || !mid) return null
  const summary = hooks.summaryOf(mid)
  if (!summary || summary.count <= 0) return null
  return <ThreadFooter summary={summary} crewmateName={hooks.crewmateName} align={align} onOpen={() => hooks.onOpen(mid)} />
}

/** The row action that opens (or starts) the thread on this message, or undefined. */
export function replyInThreadFor(m: ChatMessage, ctx: MessageRenderContext): (() => void) | undefined {
  const hooks = ctx.threads
  const mid = threadMidOf(m)
  if (!hooks || !mid) return undefined
  return () => hooks.onOpen(mid)
}

/**
 * When the expanded tool panel is worth offering a "show more" on.
 *
 * MEASURED, not derived from the class name: the panel is `border-box`, so
 * `max-h-40` is 160px INCLUDING its `p-2` (16px) and its 1px borders (2px),
 * leaving 142px of content at `leading-4` (16px) -- EIGHT full lines. A 9-line
 * output already overflows (scrollHeight 192 against clientHeight 158), so a
 * ten-line threshold left 9- and 10-line output clipped with no cue, which is
 * the very defect #5984 reports.
 *
 * A wrapped line cannot be counted without a measured width, and `scrollHeight`
 * is 0 under jsdom, so these two budgets are the test-visible half of the cue.
 * The char budget is WIDTH-BLIND, and honestly so: 800 chars over 8 lines is
 * ~100 mono columns, which only holds above roughly 660px of content width. On a
 * narrower surface -- the companion-chat sidebar this same pill ships on -- a
 * ~500-char single-line blob wraps past 8 lines and neither budget fires, which
 * is why the collapsed panel is ALSO measured at runtime below. BOTH budgets err
 * toward OFFERING the control: expanding a panel that did not need it costs the
 * reader nothing, while withholding it leaves the clip invisible.
 */
const TOOL_PANEL_COLLAPSED_LINES = 8
const TOOL_PANEL_COLLAPSED_CHARS = 800
/**
 * Expanded height, taken from the main-chat sibling rather than chosen here:
 * `pages/chat/ToolDetails.tsx`'s `PayloadView` renders tool OUTPUT at
 * `max-h-[500px]` in its non-compact form. Raising the cap mounts no new text —
 * the whole string is already a single text child at 160px, `overflow-auto`
 * merely scrolls it — so this cannot grow the transcript's render cost. The cap
 * is kept rather than removed so one long tool call cannot own the viewport.
 */
const TOOL_PANEL_EXPANDED_MAX_H = 'max-h-[500px]'

/** Prop-driven tool row. The store-connected variant is a host entry.
 *  `expandable={false}` draws the pill as a plain status label: no toggle and
 *  no input/output panel. */
export const ToolCallPill = memo(function ToolCallPill({ message, running, onFileOpen, autoDenied, askAgent = true, expandable = true }: { message: ChatMessage; running: boolean; onFileOpen?: (path: string) => void; autoDenied?: boolean; askAgent?: boolean; expandable?: boolean }) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const [expanded, setExpanded] = React.useState(false)
  // Second axis, deliberately separate from `expanded`: the pill toggles whether
  // the panel exists, this toggles how tall it is. Collapsing the pill and
  // re-opening it returns to the short form, which is the cheaper default.
  const [showAll, setShowAll] = React.useState(false)
  // Losing the toggle closes the panel for good, so a host that hides details
  // and then shows them again gets a collapsed pill, not the panel it hid.
  React.useEffect(() => { if (!expandable) setExpanded(false) }, [expandable])
  type CopyOutcome = 'idle' | 'copied' | 'failed'
  const [copyOutcome, setCopyOutcome] = React.useState<CopyOutcome>('idle')
  const copyResetTimer = React.useRef<ReturnType<typeof setTimeout> | null>(null)
  React.useEffect(() => () => { if (copyResetTimer.current) clearTimeout(copyResetTimer.current) }, [])
  // A finished call is NOT re-roled: the backend writes the result onto the Tool:
  // row's own `meta.output` (`_on_tool_result` in dashboard/chat_turn/tool_results.py; '' for a
  // terminal frame with no renderable output), so the role alone left every
  // completed call in a polled transcript on the loader. Same rule as the
  // store-connected ToolCallLine: a result arrived, or the session is idle and
  // nothing further will run.
  const isDone = message.role === 'tool_result' || message.meta?.output != null || !running
  const isRejected = isRejectedDecision(message.meta?.resolved)
  const hasPendingPerm = message.role === 'permission' && !message.meta?.resolved
  // A running or opened pill never folds into its turn's fold (rowActivity).
  useReportRowActive(!isDone || hasPendingPerm || (expandable && expanded))

  // Prefer the backend-stamped purpose ("Add teams_data dict guard…") over the
  // raw command, matching the main chat. The raw label is the fallback, and is
  // not hard-truncated — CSS truncation keeps one line without destroying the
  // text for the expanded panel or the file probe.
  const rawLabel = stripToolCallLead(message.content).split('\n')[0]
  const purpose = typeof message.meta?.purpose === 'string' ? message.meta.purpose : ''
  // Without a purpose, the title the main chat shows by default (simplified
  // tool names): the transport title `Running: <cmd>` is a LIVE verb, so on a
  // finished row it would contradict the done icon. Same derivation, same
  // persisted meta (`_tool_meta`), as ToolCallLine.
  const metaStr = (k: string) => (typeof message.meta?.[k] === 'string' ? message.meta[k] as string : '')
  const derivedTitle = React.useMemo(() => rawLabel ? deriveToolCallTitle({
    title: rawLabel,
    kind: metaStr('kind'),
    rawInput: message.meta?.input,
    isShell: message.meta?.is_shell === true,
    toolName: metaStr('tool_name'),
    mcpServer: metaStr('mcp_server'),
  }).title : '',
  // eslint-disable-next-line react-hooks/exhaustive-deps -- metaStr reads message.meta
  [rawLabel, message.meta])
  const label = purpose || derivedTitle || rawLabel || message.role

  // Status icon + colour mirror the store-connected tool row so an embedded
  // transcript reads with the same visual grammar as a main session: spinner
  // while running, green dot when done, amber alert for auto-denied (a policy or
  // hook block, detected by the HOST from the hidden Refused: sibling message and
  // passed in, since this pill only ever renders the visible Tool: message), red
  // slash when user-rejected, amber lock when awaiting approval.
  const isAutoDenied = !isRejected && !!autoDenied
  // Auto-denied is TERMINAL even though the Tool: message never becomes a
  // tool_result (isDone) — the gate blocked the call, nothing further runs —
  // so it must escape both the loader icon and the spin animation.
  // A computer-use call that failed or answered with an error did nothing either (amber, as in the main chat).
  const notCarriedOut = isAutoDenied || (isDone && !isRejected
    && computerCallFailed({ mcpServer: metaStr('mcp_server'), trustedToolName: metaStr('tool_name'), output: metaStr('output'), failed: message.meta?.tool_failed === true }))
  const Icon = isRejected ? CircleSlash : notCarriedOut ? CircleAlert : isDone ? CircleDot : hasPendingPerm ? Lock : LoaderCircle
  const tone = isRejected
    ? 'text-danger-text bg-danger-subtle'
    : notCarriedOut
      ? 'text-warn-text bg-warn-subtle'
      : isDone
        ? 'text-ok-text bg-ok/5'
        : hasPendingPerm
          ? 'text-warn-text bg-warn-subtle'
          : 'text-accent bg-accent/5'
  // Animate ONLY while the session is actually running, so a tool call left
  // un-terminated by a dropped turn does not spin forever and make an idle
  // transcript look busy — the loading state reflects the session, not the role.
  const iconClass = !isDone && !hasPendingPerm && !isRejected && !isAutoDenied && running ? 'animate-spin' : ''

  // File affordance: same pure helpers the main chat uses (no store needed).
  const filePath = React.useMemo(() => {
    const src = typeof message.meta?.input_preview === 'string' ? message.meta.input_preview : rawLabel
    const p = extractToolFilePath(src)
    return p && isSafePath(p) ? p : null
  }, [message.meta?.input_preview, rawLabel])

  // Hoisted out of the JSX so the panel and the copy button cannot drift: what
  // gets copied is exactly what the panel shows, not the portion the 160px box
  // happens to have scrolled into view.
  // The backend persists the call's `input` and its `output` on the tool row's
  // meta (`_tool_meta` in chat_turn/tool_rows.py / `_on_tool_result` in
  // chat_turn/tool_results.py), and the
  // embed's transcript response carries them. `message.content` is only the
  // "Tool: title" line, so when either payload is present the expanded row renders
  // the main chat's own `ToolDetails` (Input/Output tabs) instead of repeating
  // the title. The content panel below stays as the fallback for rows that
  // predate the persisted payloads.
  const metaInput = typeof message.meta?.input === 'string' ? message.meta.input : ''
  const metaOutput = typeof message.meta?.output === 'string' ? message.meta.output : ''
  const hasPayload = !!(metaInput || metaOutput)
  // With a payload, Copy takes both halves (input, blank line, output) rather
  // than whichever tab is showing: `ToolDetails` owns its tab state, and a copy
  // that silently follows a hidden tab would be a guess about what was meant.
  const panelText = hasPayload
    ? [metaInput, metaOutput].filter(Boolean).join('\n\n')
    : purpose && rawLabel && purpose !== rawLabel
      ? rawLabel + '\n\n' + (message.content || '')
      : (message.content || '')
  const detailsId = React.useId()
  // Rail colour mirrors the pill's status tone, through the mapping the main
  // chat's tool row uses too.
  const detailsRail = {
    color: toolRailColor({ isRejected: !!isRejected, isAutoDenied: notCarriedOut, isDone: !!isDone, hasPendingPerm: !!hasPendingPerm }),
  }
  // The two budgets above are width-blind, so the collapsed box is also measured
  // once it is on screen: a real browser then detects the wrap case exactly,
  // while jsdom reports 0 for both heights and falls back to the budgets.
  //
  // Deliberately measured ONLY while collapsed. Measuring the expanded box would
  // report "fits" at 500px and take the toggle away mid-interaction, stranding
  // the reader in the expanded state with no way back — so when `showAll` is on,
  // the last collapsed reading is what stands.
  const panelRef = React.useRef<HTMLPreElement | null>(null)
  const [measuredOverflow, setMeasuredOverflow] = React.useState(false)
  React.useEffect(() => {
    const el = panelRef.current
    if (!el || showAll) return
    setMeasuredOverflow(el.scrollHeight > el.clientHeight)
  }, [panelText, expanded, showAll])
  const panelOverflows = panelText.length > TOOL_PANEL_COLLAPSED_CHARS
    || panelText.split('\n').length > TOOL_PANEL_COLLAPSED_LINES
    || measuredOverflow

  const copyPanel = React.useCallback(() => {
    // `copyToClipboard` resolves false on a refused write and never rejects, so
    // a resolved false must land on 'failed' — read as success it is how a copy
    // button lies about an empty clipboard.
    const settle = (ok: boolean) => {
      setCopyOutcome(ok ? 'copied' : 'failed')
      if (copyResetTimer.current) clearTimeout(copyResetTimer.current)
      // Only the SUCCESS tick self-clears. A failure is an error surface the
      // user has to be able to read and act on, so it stays until dismissed —
      // a banner that erases itself after 1.5s is not a report.
      if (ok) copyResetTimer.current = setTimeout(() => setCopyOutcome('idle'), 1500)
    }
    copyToClipboard(panelText).then(settle)
  }, [panelText])
  // A payload row's Copy carries visible text, and that text is also its name.
  // It never turns into the failure string: `ErrorNotice` below reports a
  // refused write, and the retry control keeps saying what it copies.
  const copyTitle = copyOutcome === 'copied'
    ? i18nT('appSdk.chatMessageList.copied')
    : hasPayload
      ? i18nT('appSdk.chatMessageList.copy_input_and_output')
      : copyOutcome === 'failed'
        ? i18nT('appSdk.chatMessageList.copy_failed')
        : i18nT('appSdk.chatMessageList.copy')

  const pillBody = (
    <>
      <Icon size={12} className={iconClass} />
      <span className="truncate">{hasPendingPerm ? showInvisible(label) : label}</span>
    </>
  )

  // The two pill shapes repeat their classes inline: a class string held in a
  // variable is read as copy by the i18n gate.
  return (
    <div className="animate-scale-in flex items-center gap-2 flex-wrap">
      {expandable ? (
        <button
          onClick={() => setExpanded(e => !e)}
          aria-expanded={expanded}
          className={`inline-flex items-center gap-2 text-[13px] leading-5 font-mono px-2 py-0.5 rounded-md cursor-pointer transition-all max-w-[min(600px,90%)] hover:brightness-110 ${tone}`}
        >
          {pillBody}
        </button>
      ) : (
        <span
          className={`inline-flex items-center gap-2 text-[13px] leading-5 font-mono px-2 py-0.5 rounded-md transition-all max-w-[min(600px,90%)] ${tone}`}
          data-testid="tool-pill-static"
        >
          {pillBody}
        </span>
      )}
      {filePath && onFileOpen && (
        <button
          onClick={() => onFileOpen(filePath)}
          title={i18nT('appSdk.chatMessageList.open_path', { path: hasPendingPerm ? showInvisible(filePath) : filePath })}
          aria-label={i18nT('appSdk.chatMessageList.open_path', { path: filePath })}
          className="inline-flex items-center gap-1 text-[12px] leading-5 font-mono px-1.5 py-0.5 rounded-md border border-border text-muted cursor-pointer hover:text-text hover:border-border-strong transition-all"
        >
          {hasPendingPerm ? showInvisible(pathBasename(filePath)) : pathBasename(filePath)}
          <PanelRight size={11} />
        </button>
      )}
      {/* Gated on `expandable` too, not only through the missing toggle: a
          host that turns details off while a panel is open must close it. */}
      {expandable && expanded && (hasPayload || message.content) && (
        <div className="w-full mt-1 ml-4" data-testid={hasPayload ? 'tool-pill-details' : undefined}>
          {/* Not `compact`: that form caps the payload at 160px, which is what
              the main transcript reserves for the composer's approval mirror.
              The full form scrolls at the main chat's own 400/500px caps, so
              no Show-more toggle is needed on this branch. */}
          {hasPayload ? (
            <ToolDetails
              purpose={purpose}
              pillLabel={label}
              toolName={rawLabel}
              input={metaInput}
              output={metaOutput}
              auto={false}
              pending={hasPendingPerm}
              ts={0}
              hasEntry
              fmtTime={() => ''}
              barColor={detailsRail.color}
              layoutId={`embed-tool-detail-${detailsId}`}
              flush
            />
          ) : (
            <pre ref={panelRef} className={`w-full text-[11px] leading-4 font-mono text-muted bg-bg-elevated rounded-md p-2 ${showAll ? TOOL_PANEL_EXPANDED_MAX_H : 'max-h-40'} overflow-auto whitespace-pre-wrap break-all border border-border`}>
              {hasPendingPerm ? showInvisible(panelText) : panelText}
            </pre>
          )}
          {/* A row of its OWN, below the panel. `website/AUTOSDE.yaml`'s
              `max-two-buttons-per-row` caps a horizontal action group at two and
              does not count "controls in a genuinely different row or a
              separated region", so these two are not siblings of the pill's own
              toggle and file chip — and this row itself holds exactly two. */}
          {/* On a payload row the controls start on the payload box's left edge:
              the rail is a 2px border plus a pl-3 inset (`ROW_RAIL_CLASS`). */}
          <div className={`flex items-center gap-1 mt-1 ${hasPayload ? 'pl-[14px]' : ''}`}>
            <button
              type="button"
              onClick={copyPanel}
              title={copyTitle}
              aria-label={copyTitle}
              aria-live="polite"
              className={`inline-flex items-center rounded text-muted hover:text-text hover:bg-bg-hover cursor-pointer transition-colors ${hasPayload ? 'gap-1 px-1 py-0.5 min-w-0 text-left text-[11px] leading-4' : 'p-0.5 shrink-0'}`}
            >
              {copyOutcome === 'copied' ? <Check size={11} className="text-ok shrink-0" /> : <Copy size={11} className="shrink-0" />}
              {/* A payload row's Copy takes both halves, not the tab on screen,
                  so it says so in words: a tooltip never reaches a touch
                  reader. */}
              {hasPayload && <span data-testid="tool-panel-copy-label">{copyTitle}</span>}
            </button>
            {!hasPayload && panelOverflows && (
              <button
                type="button"
                onClick={() => setShowAll(s => !s)}
                aria-expanded={showAll}
                className="inline-flex items-center gap-0.5 text-[11px] leading-4 px-1 py-0.5 rounded text-muted hover:text-text hover:bg-bg-hover cursor-pointer transition-colors"
              >
                {showAll ? <ChevronUp size={11} /> : <ChevronDown size={11} />}
                {showAll ? i18nT('appSdk.chatMessageList.show_less') : i18nT('appSdk.chatMessageList.show_more')}
              </button>
            )}
          </div>
          {/* A refused clipboard write is the outcome of something that FAILED, so
              `AUTOSDE.yaml`'s `errors-use-error-notice` puts it through
              `ErrorNotice` rather than an icon of our own. Its own row, below the
              controls: the hand-off is a button, and `max-two-buttons-per-row`
              counts per visual group, so putting it here keeps that group at two.
              `askAgent` follows the host: this panel is a log surface holding no
              unsaved input, and the agent has a real recovery to offer (re-emit
              the output the copy failed to take), so it is on by default.
              No hand-off when the host passes `askAgent={false}`: the navigation
              would drop the host's own staged files (ChatEmbed).
              ErrorNotice is safe in this module: it reaches no store and no
              router, only lucide, `AskAgentButton` and `i18nT`. */}
          {copyOutcome === 'failed' && (
            <ErrorNotice
              message={i18nT('appSdk.chatMessageList.copy_failed')}
              variant="inline"
              askAgent={askAgent}
              onDismiss={() => setCopyOutcome('idle')}
              className={`mt-1 ml-0.5 ${hasPayload ? 'pl-[14px]' : ''}`}
              testId="tool-panel-copy-error"
            />
          )}
        </div>
      )}
    </div>
  )
})

function toolRow(m: ChatMessage, ctx: MessageRenderContext, autoDenied?: boolean): React.ReactNode {
  return ctx.row(
    ctx.renderTool
      ? ctx.renderTool(m)
      : <ToolCallPill message={m} running={ctx.running} onFileOpen={ctx.onFileOpen} autoDenied={autoDenied} askAgent={ctx.handOff !== false} expandable={ctx.toolDetails !== false} />,
    true,
  )
}

/** Host overrides for `renderAssistantBubble`. */
export interface AssistantBubbleOptions {
  /** Draw the footer whatever the next row is. A host whose rows are grouped
   *  into runs (a crewmate's chat) knows the run ended here — a five-minute
   *  gap or a boundary row the user sees — even when the next drawn row is
   *  another reply, which the SDK's own rule reads as "the turn goes on".
   *  Streaming rows never draw a footer, whatever this says. */
  forceFooter?: boolean
  /** Never draw the "Steered" chip, whatever the reply's `[STEERING …]` ack
   *  says. A host whose every busy send IS a steer (a crewmate's chat: one
   *  named peer, no queue) sets it — there the chip would end nearly every
   *  reply with the very mechanics the surface hides (#17838). Off (default)
   *  the SDK rule applies: the chip draws unless the turn's steer was a
   *  system policy notice rather than the user's (`turnHadPolicyBlock`). The
   *  raw marker is stripped from the prose either way. */
  suppressSteerAck?: boolean
  /** Never draw the "N files changed" chips, whatever `meta.file_changes`
   *  holds. A host whose replies are not file work the reader reviews (a
   *  crewmate's chat: its notes, scripts and page writes) sets it. Off
   *  (default) the chips draw as on every other surface. */
  hideFileChanges?: boolean
  /** Never draw the turn stats line (model, credits, elapsed), whatever the
   *  turn's `meta.turn_stats` holds. A host whose drawn transcript omits the
   *  work those figures describe (a crewmate's chat: tool steps, quiet wakes
   *  and say-nothing replies are filtered out) sets it, since there the
   *  figures read as wrong next to the short reply the reader sees. Off
   *  (default) the line draws as on every other surface. */
  hideTurnStats?: boolean
  /** Session routing for the reply's markdown: open a session chip, plus the
   *  roster and the active key the chip resolver needs. All three or none — the
   *  renderer gates on (`onSessionOpen` AND `sessions`), so a half-wired host
   *  gets today's plain link rather than a dead affordance. Absent on a host
   *  that cannot switch sessions, where a `/chat?sid=…` link stays an ordinary
   *  navigating link. */
  onSessionOpen?: (key: string) => void
  sessions?: ReadonlyMap<string, string>
  activeSession?: string
  /** When this row was written, ISO — the fourth member of the session bundle
   *  above, not an independent knob. Only the SHORT-name form (`chat-1380`) uses
   *  it, to refuse a slot minted after the text naming it; without it the full
   *  key and a `?sid=` link still resolve. It reaches `MarkdownRenderer`'s
   *  `messageTs`, which also versions this row's local image URLs, so a host
   *  passes it with the triple rather than on its own. */
  messageTs?: string
  /** The bubble's own Regenerate action (its hover row), for the host that
   *  can regenerate this reply. Absent: no Regenerate. */
  onRegenerate?: (version: number) => void
  /** The LOCAL slot these rows belong to. Set, the reply draws its lock tags
   *  from `meta.redactions` and their card offers the owner's reveal of the
   *  removed value, and its Blocked link card can allow the host for this
   *  slot. A host drawing another gateway's rows leaves it unset; its links
   *  still draw as Blocked link chips from `meta.link_blocks`, with no Allow. */
  redactionSlot?: string
  /** The reply menu's Read aloud, for a host that can read this reply aloud
   *  (a crewmate's chat). Absent: no Read aloud item. */
  onSpeak?: (content: string) => void
  /** Show the reply's action row without hover, for a host whose playback the
   *  browser blocked (the recovery notice points at More → Read aloud). */
  revealActions?: boolean
  /** Copy a mouse selection in the reply as the drag ends (Settings -> Chat ->
   *  Copy on Select). Absent: off. */
  copyOnSelect?: boolean
  /** Draw link previews under the reply's links (Settings -> Chat -> Link
   *  Previews). Absent: off. */
  linkPreviews?: boolean
  /** Who the reply's offscreen speaker heading names (a crewmate's chat: the
   *  crewmate). Absent: the product name, as on the main chat. */
  speakerName?: string
  /** Draw no time in the reply's action row: the host shows time elsewhere
   *  (a Bot's chat draws a time line between messages). Absent: shown. */
  hideTimestamp?: boolean
  /** Put the action row to the right of the bubble on a wide screen
   *  (a Bot's chat). Absent: under the bubble. */
  actionsBeside?: boolean
  /** The selection toolbar's Quote hint, for a host whose `ctx.onQuote` fills
   *  a composer other than the main chat's (the Side Chat). Absent: the
   *  main-chat hint. */
  quoteHint?: string
  /** The reply menu's Copy link, Pin and Mark unread, for a host that can land
   *  on the reply again (a Bot's chat). Each is AssistantMessage's own prop of
   *  the same name; absent, that item is not offered. */
  slotKey?: string
  pinned?: boolean
  onTogglePin?: () => void
  onShowPins?: () => void
  markedUnread?: boolean
  onToggleUnread?: () => void
}

/**
 * The assistant reply as the SDK draws it, minus the row layout: the footer
 * rule (`replyShowsFooter`: a finished reply shows its footer once its turn is
 * over) and every prop the bubble takes off the message. Exported so a host
 * that places the reply differently (a crewmate's chat draws it as a bordered
 * bubble in a run) renders the SAME bubble rather than a second copy of this
 * logic.
 * Returns null for a say-nothing row (bare U+200B): invisible-only content
 * would draw as an empty bubble.
 */
/** The row's Quote handler, bound to its own fields; undefined while the row
 *  streams (nothing final to quote) or when the host offers no Quote.
 *
 *  `shown` is the text the bubble is DISPLAYING when the caller knows it
 *  differs from `m.content`: an assistant row browsing its variants locally
 *  renders `variants[i].content`, and quoting must take what the reader sees,
 *  never the stored default (fork GPT review). A caller with nothing to add
 *  passes nothing and the row's own content is quoted. */
export function quoteMessageFor(m: ChatMessage, ctx: MessageRenderContext, role: 'user' | 'assistant'): ((shown?: string) => void) | undefined {
  const fn = ctx.onQuoteMessage
  if (!fn || m.role === 'streaming' || !m.content.trim()) return undefined
  const mid = typeof m.meta?.mid === 'string' && m.meta.mid ? m.meta.mid : undefined
  // Typed check, not `??`: a user row wires this straight to `onClick`, which
  // hands over the click event, and an event must never become the quote.
  return (shown?: string) => fn(role, typeof shown === 'string' ? shown : m.content, m.ts, mid)
}

/** The fork props of a finished reply whose host offers `onForkMessage`. */
function forkPropsFor(m: ChatMessage, ctx: MessageRenderContext): { onFork?: () => void | Promise<unknown>; forkIndex?: number; forkMessageId?: string } {
  const fn = ctx.onForkMessage
  const mid = typeof m.meta?.mid === 'string' && m.meta.mid ? m.meta.mid : undefined
  if (!fn || !mid || m.role === 'streaming') return {}
  return { onFork: () => fn(mid), forkIndex: ctx.index, forkMessageId: mid }
}

export function renderAssistantBubble(
  m: ChatMessage,
  ctx: MessageRenderContext,
  bubbleClassName?: string,
  opts: AssistantBubbleOptions = {},
): React.ReactNode {
  // A quiet monitor-loop cycle replies with a bare zero-width space
  // (U+200B): invisible-only content would draw as an empty bubble.
  // Same skip as ChatPage's inline chain — see utils/invisibleText. A row
  // whose only content is chips or a steering note this bubble does not draw
  // is just as empty here.
  if (isHiddenInvisibleAssistantRow(m)) return null
  const suppressSteerAck = opts.suppressSteerAck || turnHadPolicyBlock(ctx.messages, ctx.index)
  if (isHiddenInvisibleAssistantRow(m, { fileChips: !opts.hideFileChanges, steerChip: !suppressSteerAck })) return null
  const isStreaming = m.role === 'streaming'
  // The footer belongs to a FINISHED reply, by the rule every surface shares
  // (`replyShowsFooter`); a host that groups rows into runs claims it at the
  // run's end (`forceFooter`).
  const showFooter = !isStreaming && (opts.forceFooter === true || replyShowsFooter(m, ctx.messages, ctx.index, ctx.running))
  const bubble = (
    <AssistantMessage
      content={m.content}
      isStreaming={isStreaming}
      timestamp={opts.hideTimestamp ? undefined : formatTs(m.ts)}
      timestampTitle={fmtMessageTimeFull(m.ts)}
      showFooter={showFooter}
      slotRunning={ctx.running}
      onFileOpen={ctx.onFileOpen}
      onFolderOpen={ctx.onFolderOpen}
      onArtifactOpen={ctx.onArtifactOpen}
      onQuote={ctx.onQuote}
      onAsk={ctx.onAsk}
      quoteHint={opts.quoteHint}
      // Session routing, from the host or absent. `MarkdownRenderer` gates on
      // (`onSessionOpen` AND `sessions`), so a host that wires neither keeps the
      // plain navigating link it has today.
      onSessionOpen={opts.onSessionOpen}
      sessions={opts.sessions}
      activeSession={opts.activeSession}
      messageTs={opts.messageTs}
      slotKey={opts.slotKey}
      pinned={opts.pinned}
      onTogglePin={opts.onTogglePin}
      onShowPins={opts.onShowPins}
      markedUnread={opts.markedUnread}
      onToggleUnread={opts.onToggleUnread}
      variants={m.variants}
      variantIdx={m.variant_idx}
      turnStats={opts.hideTurnStats ? undefined : replyTurnStats(m, ctx.messages, ctx.index)}
      decisionsStrip={decisionStripFieldOf(m)}
      fileChanges={opts.hideFileChanges ? undefined : (m.meta as Record<string, unknown> | undefined)?.file_changes as FileChangeEntry[] | undefined}
      fileChangesOmittedFiles={opts.hideFileChanges ? undefined : (m.meta as Record<string, unknown> | undefined)?.file_changes_omitted_files}
      engineSubagents={(m.meta as Record<string, unknown> | undefined)?.engine_subagents}
      onRegenerate={opts.onRegenerate}
      onSpeak={opts.onSpeak}
      revealActions={opts.revealActions}
      copyOnSelect={opts.copyOnSelect}
      linkPreviews={opts.linkPreviews}
      redactions={opts.redactionSlot ? (m.meta as Record<string, unknown> | undefined)?.redactions : undefined}
      // The Blocked link chip and its card on every host: whether a link
      // renders live is the server's decision about the text, whoever draws
      // it. Only the card's Allow needs a local slot (`redactionSlot`).
      blockedLinks={(m.meta as Record<string, unknown> | undefined)?.link_blocks}
      redactionSlot={opts.redactionSlot}
      speakerName={opts.speakerName}
      actionsBeside={opts.actionsBeside}
      suppressSteerAck={suppressSteerAck}
      bubbleClassName={bubbleClassName}
      onReplyInThread={isStreaming ? undefined : replyInThreadFor(m, ctx)}
      onQuoteMessage={quoteMessageFor(m, ctx, 'assistant')}
      {...forkPropsFor(m, ctx)}
      // A structured warm brief draws as a fixed card in place of the markdown,
      // inside this same bubble, so it keeps the timestamp and row actions.
      body={warmBriefBodyOf(m)}
      grillRowId={grillRowId(m)}
      grillMid={threadMidOf(m)}
      grillSent={grillKeysSentAfter(ctx.messages, ctx.index, ctx.queued)}
    />
  )
  // The column's child is the bubble itself unless this message has a thread
  // footer to hang under it, so a host reading the bubble finds it in place.
  const footer = threadFooterFor(m, ctx, 'start')
  return <div className="flex flex-col gap-0">{footer ? <>{bubble}{footer}</> : bubble}</div>
}

/**
 * The built-in registry, in resolution order. Skill loads, stop events and
 * sub-agent completions are recognised by shape rather than by a broad role,
 * so they gate on `match` before generic role entries.
 */
export const defaultMessageRenderers: readonly MessageRenderer[] = [
  {
    id: 'skill_load',
    roles: ['system'],
    match: isSkillLoadRow,
    render: (m, ctx) => ctx.row(
      <SkillLoadCard message={m} disclosureKey={ctx.key} onArtifactOpen={ctx.onArtifactOpen} />,
    ),
  },
  {
    id: 'stop_event',
    roles: ['*'],
    match: m => m.kind === 'stop_event' || m.meta?.kind === 'stop_event',
    // The shared StopEventCard, which reads `meta.state` and draws the stop's
    // actual outcome. It deliberately ignores `content`: a stop row's content is
    // the card's own JSON envelope, mirrored there by the gateway for consumers
    // that read only `content`
    // (`{"kind":"stop_event","id":…,"state":"stopping","outcome":null,…}`), so
    // the hand-rolled row this replaced printed that envelope into the
    // transcript verbatim. The label is the only human-readable rendering there
    // has ever been.
    render: (m, ctx) => ctx.row(<StopEventCard message={m} />),
  },
  {
    id: 'subagent_completion',
    roles: ['*'],
    match: isSubagentCompletionMessage,
    render: (m, ctx) => ctx.row(
      <SubagentCompletionCard
        key={ctx.key}
        message={m}
        onFileOpen={ctx.onFileOpen}
        onFolderOpen={ctx.onFolderOpen}
        onArtifactOpen={ctx.onArtifactOpen}
        disclosureKey={ctx.key}
      />,
      true,
    ),
  },
  {
    id: 'live_thinking',
    roles: ['*'],
    match: m => typeof m.meta?.liveThinking === 'string',
    render: (m, ctx) => ctx.row(
      <ThinkingBlock content={m.content} disclosureKey={String(m.meta?.liveThinking)} />,
    ),
  },
  {
    id: 'user',
    roles: ['user'],
    match: m => resolveWakeCard(m) === null,
    // The user bubble's CONTENT is drawn by the same helper ChatPage uses
    // (pastes re-collapsed to chips, attachments as inline images and file
    // cards, folder chips), so a member DM or split pane shows exactly what
    // the main chat shows for the same row. The registry used to carry its
    // own copy that knew pastes only: an attached image — present on the row
    // as `![image](dest)` markdown, or, on older pane rows, only on
    // `meta.files` — rendered as nothing, though the same row drew fine on
    // ChatPage. A host that opens files supplies `ctx.onFileOpen` (#9487);
    // without it the cards and chips still render, without an opener.
    render: (m, ctx) => {
      const bubble = (
        <UserMessage
          content={m.content}
          meta={m.meta}
          timestamp={formatTs(m.ts)}
          timestampTitle={fmtMessageTimeFull(m.ts)}
          renderContent={(c, mt) => renderUserContent({ content: c, meta: mt, onFileOpen: ctx.onFileOpen, onFolderOpen: ctx.onFolderOpen, onArtifactOpen: ctx.onArtifactOpen })}
          continuesRun={continuesAuthorRun(ctx.messages, ctx.index)}
          messageIndex={ctx.index}
          messageTs={m.ts}
          onReplyInThread={replyInThreadFor(m, ctx)}
          onQuoteMessage={quoteMessageFor(m, ctx, 'user')}
          onJumpToQuote={ctx.onJumpToQuote}
          onJumpToQuotedText={ctx.onJumpToQuotedText}
        />
      )
      // The bubble alone on every surface without a thread footer to draw, so
      // the row's shape (and what a host reads off it) is unchanged there.
      const footer = threadFooterFor(m, ctx, 'end')
      return ctx.wrapper(footer ? <>{bubble}{footer}</> : bubble, true)
    },
  },
  {
    // Refines `assistant`, so it must precede it: a gateway system notice
    // (kind=compaction / kind=session_reload — the set lib/systemNotice.ts
    // already skips in the last-real-message scans) is a status row, not a
    // reply. The compaction row's content is the backend's whole context
    // summary; folded behind a one-line card here so an embed surface
    // (ChatEmbed, SideChat) never paints it as a reply either. The dashboard
    // row set (pages/chat/transcriptRenderers) registers the same id and
    // replaces this entry with an identical row.
    id: 'system_notice',
    roles: ['assistant'],
    match: isSystemNoticeRow,
    render: (m, ctx) => ctx.row(<SystemNoticeRow message={m} disclosureKey={ctx.key} />),
  },
  {
    id: 'assistant',
    roles: ['assistant', 'streaming'],
    render: (m, ctx) => {
      const bubble = renderAssistantBubble(m, ctx)
      return bubble === null ? null : ctx.wrapper(bubble)
    },
  },
  {
    id: 'tool',
    roles: ['tool'],
    // A tool role also carries the hidden Refused: deny sibling, which is read for the
    // auto-denied flag and never drawn.
    match: m => isToolCallRow(m.content),
    render: (m, ctx) => {
      const tcid = m.meta?.tool_call_id as string | undefined
      return toolRow(m, ctx, !!tcid && ctx.autoDeniedIds.has(tcid))
    },
  },
  {
    id: 'tool_lifecycle',
    roles: ['tool_call', 'tool_result'],
    render: (m, ctx) => toolRow(m, ctx),
  },
  {
    // Shape-matched (`'*'` plus a role check) so a host's role-keyed `inject`
    // row, such as ChatPage's bubble, cannot outrank the card.
    id: 'recovery_inject',
    roles: ['*'],
    match: m => resolveNoteCard(m) !== null,
    render: (m, ctx) => {
      const parsed = resolveNoteCard(m)
      if (!parsed) return null
      return ctx.row(<RecoveryCard parsed={parsed} disclosureKey={ctx.key} />)
    },
  },
  {
    // Model-only: the refusal's own `notice` row already shows the person.
    // Shape-matched for the same reason as `recovery_inject`.
    id: 'automation_notice_inject',
    roles: ['*'],
    match: m => m.role === 'inject' && (m.meta as { injectKind?: unknown } | undefined)?.injectKind === 'automation_notice',
    render: () => null,
  },
  {
    id: 'inject',
    roles: ['inject'],
    render: (m, ctx) => {
      const cronLabel = (m.meta?.cronLabel as string) || ''
      const appLabel = (m.meta?.appLabel as string) || ''
      const webhookLabel = m.meta?.injectKind === 'webhook' ? String(m.meta.webhookLabel || i18nT('nav.webhooks')) : ''
      const stripped = cronLabel
        ? m.content.replace(/^\[Cron notification from ".*"\]\n/, '').replace(/\n\[End of cron notification\]$/, '')
        : appLabel
          ? stripAppEnvelope(m.content)
          : webhookLabel
            ? stripWebhookFrame(m.content)
            : m.content
      // A note's marker is consumed into the pill row, so rendering it too would show the
      // same choices twice. Non-note inject rows keep it: there it is prose, not syntax.
      const cleanContent = isNoteRow(m) ? parseOptions(stripped).text : stripped
      return ctx.wrapper(
        <>
          {cronLabel && <span className="text-muted text-[11px] leading-4 font-medium px-1 mb-1"><Clock size={11} className="inline mr-0.5" />{cronLabel}</span>}
          {webhookLabel && <span className="text-muted text-[11px] leading-4 font-medium px-1 mb-1" data-testid="webhook-message-label"><Webhook size={11} className="inline mr-0.5" aria-hidden="true" />{webhookLabel}</span>}
          {!cronLabel && appLabel && <span className="text-muted text-[11px] leading-4 font-medium px-1 mb-1 cursor-help" title={i18nT('components.mcpApp.from_app_tooltip')}><AppWindow size={11} className="inline mr-0.5" />{i18nT('components.mcpApp.from_app', { app: appLabel.split('/')[0] })}</span>}
          <div className="mc-message-font-scope msg-content px-4 py-3 leading-relaxed rounded-lg bg-warn-subtle text-text ring-1 ring-inset forced-colors:border ring-warn/30 rounded-bl-[4px] overflow-hidden min-w-0" style={{ overflowWrap: 'anywhere', wordBreak: 'break-word', fontSize: 'var(--mc-message-font-size, 14px)' }}>
            <MessageErrorBoundary rawContent={cleanContent}><MarkdownRenderer content={cleanContent} onArtifactOpen={ctx.onArtifactOpen} softBreaks claimChatLinks /></MessageErrorBoundary>
          </div>
        </>,
      )
    },
  },
  {
    id: 'error',
    roles: ['error'],
    // The shared ErrorCard, deliberately without `onContinue`: omitting the
    // handler selects its settled (non-continuable) shape, and the app-sdk
    // surface has no turn to resume, so it must never grow the affordance.
    // Same gateway-notice split as transcriptRenderers: a pending gateway
    // retry is a soft localized NoticeCard, not a red error.
    render: (m, ctx) => {
      const transient = resolveGatewayNotice(m, ctx.messages, ctx.index)
      if (transient?.card === 'notice') {
        return ctx.row(<NoticeCard content={transient.text} tone={transient.tone} />)
      }
      return ctx.row(<ErrorCard content={transient ? transient.text : m.content} meta={m.meta} />)
    },
  },
  {
    id: 'warm_task_brief_claim',
    roles: ['*'],
    match: m => m.meta?.kind === 'warm_task_brief_claim',
    render: () => null,
  },
  {
    // Where a reset_conversation landed: the gateway's replay boundary, not a message.
    id: 'conversation_reset',
    roles: ['*'],
    match: m => m.meta?.kind === 'conversation_reset',
    render: () => null,
  },
  {
    // The notice that a backend runs none of the agent spec's hooks, with its
    // Dismiss link. Shape-matched, so a host claiming the notice role does not
    // take the link away; once dismissed, the row draws nothing anywhere.
    id: 'spec_hooks_run_nowhere',
    roles: ['*'],
    match: isSpecHooksRunNowhereNotice,
    render: (m, ctx) => specHooksRunNowhereDismissed()
      ? null
      : ctx.row(<SpecHooksRunNowhereNotice content={m.content} askAgent={ctx.handOff !== false} />),
  },
  {
    // The notice that a folder's own .kiro/hooks files do not run, with its
    // per-folder Dismiss link. Shape-matched like the row above; a row whose
    // folder mark was dismissed draws nothing anywhere.
    id: 'spec_hooks_project_hook_files',
    roles: ['*'],
    match: isProjectHookFilesNotice,
    render: (m, ctx) => projectHookFilesNoticeDismissed(m)
      ? null
      : ctx.row(<ProjectHookFilesNotice message={m} askAgent={ctx.handOff !== false} />),
  },
  {
    // A KAS session's notice about a folder agent's own hooks, with its Turn on
    // or Turn off link. Shape-matched, like the row above.
    id: 'project_hooks',
    roles: ['*'],
    match: isProjectHooksNotice,
    render: (m, ctx) => ctx.row(
      <Suspense fallback={null}>
        <ProjectHooksNotice message={m} askAgent={ctx.handOff !== false} live={isNewestProjectHooksRow(m, ctx.messages)} />
      </Suspense>,
    ),
  },
  {
    // A new chat's notice that its agent lists no tools, with a link to that
    // agent's page under Customize. Matched on its token, like the rows above.
    id: 'agent_no_tools',
    roles: ['*'],
    match: m => agentNoToolsAgent(m) !== null,
    render: (m, ctx) => {
      const notice = resolveGatewayNotice(m, ctx.messages, ctx.index)
      return ctx.row(
        <AgentNoToolsNotice content={notice?.text ?? m.content} agent={agentNoToolsAgent(m) ?? ''} />,
      )
    },
  },
  {
    // MCP servers that wait for a client secret, with a link to the first one's
    // MCP Servers row, where the secret is entered.
    id: 'mcp_client_secret_needed',
    roles: ['notice'],
    match: m => clientSecretNeededServer(m) !== null,
    render: (m, ctx) => {
      const notice = resolveGatewayNotice(m, ctx.messages, ctx.index)
      return ctx.row(
        <McpClientSecretNeededNotice content={notice?.text ?? m.content} server={clientSecretNeededServer(m) ?? ''} />,
      )
    },
  },
  {
    // The notice that an agent's own guards do not run on its harness, with a
    // link to Settings > Agent Harness. Matched on its tags, like the rows above.
    id: 'backend_guards',
    roles: ['*'],
    match: m => backendGuardNoticeCopy(m) !== null,
    render: (m, ctx) => ctx.row(
      <Suspense fallback={null}>
        <BackendGuardNotice message={m} />
      </Suspense>,
    ),
  },
  {
    id: 'notice',
    roles: ['notice'],
    // A gateway notice row (empty response, model fallback) draws localized
    // copy keyed on its token; any other notice keeps its own text.
    render: (m, ctx) => {
      const notice = resolveGatewayNotice(m, ctx.messages, ctx.index)
      if (notice?.card === 'notice') return ctx.row(<NoticeCard content={notice.text} tone={notice.tone} />)
      return ctx.row(<NoticeCard content={m.content} commands={noticeCommands(m.meta)} />)
    },
  },
  {
    // A pinned-memory change is a `card` row; a host without the card stores
    // draws its one-line text the way a notice is drawn.
    id: 'pinned_memory_card',
    roles: ['card'],
    match: m => (m.meta?.card as { surface?: unknown } | undefined)?.surface === 'pinned' && !!m.content,
    render: (m, ctx) => ctx.row(<NoticeCard content={m.content} />),
  },
  {
    // Grouped and lifecycle-only roles have no row of their own: a thinking or
    // permission message is displayed by the group's own summary UI, and
    // system/done/queued carry state rather than something to read here.
    id: 'undrawn',
    // Reasoning roles derive from the shared classification (see
    // pages/chat/groupDisplayItems.ts) so this default cannot drift from the
    // surfaces that DO draw them; the lifecycle roles are local to this entry.
    // `card` is a change card / guide offer: drawn only by a host that
    // has the card stores (pages/chat/transcriptRenderers), never as a bubble.
    roles: [...REASONING_ROLES, 'system', 'done', 'queued', 'card'],
    render: () => null,
  },
  {
    // A file_send delivery: the same player / download card ChatPage draws.
    // FileCard is store-free and links to `/api/outbox/<name>` as a plain
    // same-origin URL, so any surface (ChatEmbed included) can draw it. A row
    // whose content is not a file record draws nothing rather than a card for
    // a file named "undefined"; ChatPage overrides this entry, with the same
    // record check, to show those as text.
    id: 'file',
    roles: ['file'],
    render: (m, ctx) => {
      const file = parseFileRecord(m.content)
      return file ? ctx.row(<FileCard file={file} onFileOpen={ctx.onFileOpen} />) : null
    },
  },
  {
    id: 'mcp_oauth',
    roles: ['mcp_oauth'],
    render: (m, ctx) => {
      const banner = renderMcpOAuthMessage(m, ctx.hideCardOwnedOAuth, ctx.handOff !== false)
      if (!banner) return null
      return ctx.row(banner)
    },
  },
  {
    // An MCP server's own question to the person. The default has no slot to
    // answer on, so it draws the ask read-only (buttons disabled); a host that
    // knows its slot replaces this entry by id, as ChatPage does.
    id: 'elicitation',
    roles: ['elicitation'],
    render: (m, ctx) => ctx.row(<ElicitationCard message={m} slot={null} />),
  },
  {
    // Auto-nudge cycle marker. `onOpenLoop` (jump to the loop popover) is
    // ChatPage chrome and is deliberately absent here: the card renders its
    // full content without it, only the affordance is page-specific.
    id: 'nudge',
    roles: ['nudge'],
    render: (m, ctx) => ctx.row(<NudgeCard message={m} disclosureKey={ctx.key} />),
  },
  {
    // In the DEFAULT registry, not a host override: an unclaimed role resolves
    // to undefined here and draws NOTHING, so a host entry would miss surfaces.
    id: 'section_marker',
    roles: ['section_marker'],
    // The gate wraps the WHOLE row, so with the setting off the surface gets no
    // element at all: no padded wrapper, and no fall-through to another entry.
    render: (m, ctx) => {
      const label = m.meta?.label as string | undefined
      return (
        <SectionMarkerGate key={ctx.key}>
          {ctx.row(
            <SectionMarkerRow
              label={label}
              fallback={m.content}
              time={formatTsPrecise(m.ts)}
              timeTitle={fmtMessageTimeFull(m.ts)}
              at={m.ts}
            />,
            true,
          )}
        </SectionMarkerGate>
      )
    },
  },
]

/**
 * First entry that claims the role and passes its guard. Host entries are
 * searched before the defaults, so replacing a row is a matter of reusing its
 * id — or claiming a role the defaults leave undrawn.
 */
export function resolveRenderer(
  m: ChatMessage,
  renderers: readonly MessageRenderer[],
): MessageRenderer | undefined {
  return renderers.find(r =>
    (r.roles.includes('*') || r.roles.includes(m.role)) && (!r.match || r.match(m)),
  )
}

/**
 * Roles assembled into a collapsible group BEFORE per-row resolution, so the
 * transcript shows "worked through N steps" instead of a wall of rows.
 *
 * Frozen, and an array rather than a Set, because this crosses into apps through
 * the vendored SDK surface: a `ReadonlySet` is only a compile-time promise, and an
 * app is plain JavaScript that never sees our types — one `delete('permission')`
 * on a shared Set would stop the host grouping permissions and take the pending
 * approval UI with it. Two entries, so `includes` costs nothing.
 *
 * Consequence worth knowing when you register an entry: an entry claiming one of
 * these roles is still consulted, but its row renders INSIDE the group, and the
 * group keeps its own summary and approval affordance. Replacing the group itself
 * is not an extension point today — see the limitation note in
 * docs/app-kit/api-reference.md.
 */
export const GROUPED_ROLES: readonly string[] = Object.freeze([...REASONING_ROLES, 'permission'])

/**
 * Host entries sit between the SHAPE-matched defaults and the role-keyed ones.
 *
 * A shape-matched entry recognises a message by what it IS (`kind`), not by the
 * role carrying it — a stop event travels as role `system`, so a host claiming
 * `system` would otherwise swallow the stop card and Stop would draw the host's
 * row instead. A role claim cannot know about kind, so it must not outrank a
 * kind check. Overriding a shape-matched row stays possible, and stays explicit:
 * reuse its id.
 */
export function mergeRenderers(
  extra: readonly MessageRenderer[] | undefined,
): readonly MessageRenderer[] {
  if (!extra?.length) return defaultMessageRenderers
  const overridden = new Set(extra.map(r => r.id))
  const kept = defaultMessageRenderers.filter(r => !overridden.has(r.id))
  const shapeMatched = kept.filter(r => r.roles.includes('*'))
  const roleKeyed = kept.filter(r => !r.roles.includes('*'))
  return [...shapeMatched, ...extra, ...roleKeyed]
}
