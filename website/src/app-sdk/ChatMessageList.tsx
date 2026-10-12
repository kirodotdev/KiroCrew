/**
 * ChatMessageList — shared message rendering for every chat surface but the
 * main page: the split/DM pane, the side panel, and the app-SDK embed.
 *
 * Renders messages with the same turn grouping, collapsible tool groups,
 * and component hierarchy as ChatPage. No Redux, no React Router.
 *
 * Two mounting modes, chosen by the `transcript` prop:
 * - With `transcript`, the list OWNS its scroller: rows go through
 *   `VirtualTranscript` (chat-core P5-e), so only the viewport window is in the
 *   DOM and stick-to-bottom follow, row identity, and the earlier-history bar
 *   come with it. This is what the dashboard hosts mount.
 * - Without it, the list is a bare fragment of rows inside a scroller the
 *   host supplies — the original SDK shape, kept for embeds that own their
 *   own scroll container.
 * ChatPage keeps its inline virtualizer wiring for now (P5-f).
 */
import React, { useMemo, useCallback, useLayoutEffect, useRef, memo, forwardRef } from 'react'
import VirtualTranscript, {
  type TranscriptEarlierPaging,
  type VirtualTranscriptHandle,
} from '../chat-core/transcript/VirtualTranscript'
import { createTranscriptVersioner } from '../chat-core/transcript/transcriptVersion'
import { leadMessage, msgIdentityKey, uniqueRowKeys } from '../chat-core/transcript/rowKeys'
import { useStableMessageKey } from '../chat-core/transcript/useStableMessageKey'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import CollapsibleToolGroup from '../pages/chat/CollapsibleToolGroup'
import TurnBlock from '../pages/chat/TurnBlock'
import { createDisplayItemReconciler, CREWMATE_MCP_APP_ROLE, hasToolStep, isSynthesisInjection, opensDisplayTurn, parkedTurnEnds, REASONING_ROLES } from '../pages/chat/groupDisplayItems'
import { isSubagentCompletionMessage } from '../lib/subagentCompletion'
import { isHiddenSupersededSteer } from '../pages/chat/groupDisplayItems'
import { isJumpTarget, useJumpReveal } from '../hooks/JumpRevealContext'
import { quoteMarkRef } from '../pages/chat/quotedReply'
import { MessageSearchScope } from '../hooks/SearchHighlightContext'
import { endsParkedRow, isParkedRow, opensTurnBlock, orderTurnsNewestFirst } from '../pages/chat/orderTurnsNewestFirst'
import {
  type MessageRenderer,
  type MessageRenderContext,
  type ThreadHooks,
  GROUPED_ROLES,
  mergeRenderers,
  resolveRenderer,
} from './messageRenderers'
import type { ChatMessage } from '../types'
import type { TurnItem, DisplayItem } from '../pages/chat/types'
import { durableMessageId, type UnreadRun } from '../chat-core/transcript/caughtUpMarker'
import NewMessagesDivider from './NewMessagesDivider'
import { withLiveThinking } from './liveThinking'
import type { DrivingRun } from '../types/drivingRun'
import { useTurnLive, type TurnLive } from '../pages/chat/turnLiveCards'
import { RowLiveCards } from '../pages/chat/ComputerUseLiveCard'
import { useChatSetting } from '../hooks/useChatSetting'
import { isSectionMarkerRow } from '../pages/chat/SectionMarkerRow'
import { isToolRefusedRow } from '../lib/toolRowContract'
import { spawnHoldReason } from '../utils/spawnApprovalText'

// ── Types ──

export interface ChatMessageListProps {
  messages: ChatMessage[]
  /** The running turn's reasoning, the slot read's `thinking`: drawn as one
   *  reasoning row where the turn's open burst sits. */
  liveThinking?: string
  /** The session's queued entries when `messages` leaves them out; handed to
   *  the renderers as `ctx.queued`. */
  queued?: readonly ChatMessage[]
  running: boolean
  contentWidth?: string
  /** Resolve a pending approval. MUST return the request's promise: rejection
   *  reaches the approval row's rollback and the buttons come back. The type
   *  deliberately has no `void` arm so a fire-and-forget handler — the exact
   *  shape behind #5524 — cannot compile against this boundary.
   *
   *  The third argument is the pending row's `meta`, which names the exact
   *  request the card showed (`permissionRowTarget` in types/approvalTarget.ts):
   *  the id recurs, so a host that decides by the id alone can resolve a later
   *  request that took it over. A host that ignores it keeps working. */
  onApprove?: (approvalId: string, decision: string, meta?: Record<string, unknown>) => Promise<unknown>
  /** Resolve EVERY pending approval in a permission group with one decision
   *  (batch multi-select, Req 4.1-4.4). The host receives all pending approval
   *  ids and MUST route each through the SLOT-scoped approve endpoint (the same
   *  path `onApprove` uses when it records trust) — never the bare id-scoped
   *  one-shot resolve, which matches slot futures by bare id with no session
   *  check. Like `onApprove`, MUST return the settle promise so the row's
   *  rollback restores the buttons; it settles per id and surfaces any excluded
   *  call rather than aborting the whole batch. Wired only by hosts whose
   *  approve path is slot-scoped; left unset elsewhere. The third argument is
   *  each pending row's `meta`, aligned 1:1 with `approvalIds`, so the host can
   *  bind every decide to its row the way `onApprove` does. */
  onApproveBatch?: (approvalIds: string[], decision: string, metas?: Record<string, unknown>[]) => Promise<unknown>
  /** Offer the standing-trust tier on pending-approval rows. FAIL-CLOSED: set it
   *  only when `onApprove` routes to an endpoint that RECORDS standing trust
   *  (the slot approve endpoint carries the decision verbatim). Hosts resolving
   *  through the one-shot `/api/approvals/{id}/{action}` endpoint must leave it unset — that
   *  path has no trust verb, so a Trust offer there overstates the grant
   *  (#5400, #5434). */
  canTrust?: boolean
  /** Whether error notices inside the list (a failed approval decision, a
   *  refused tool-output copy) offer the "Ask the agent" hand-off. The hand-off
   *  navigates to the main chat, so a host holding unsaved local state the
   *  navigation would drop (ChatEmbed's staged files) passes `false`.
   *  Default `true`. Renderers read it as `ctx.handOff`. */
  handOff?: boolean
  /** Whether a tool row opens its input/output panel on click. Default
   *  `true`; `false` leaves each tool row a status pill with no panel.
   *  Renderers read it as `ctx.toolDetails`; a `renderTool` row ignores it. */
  toolDetails?: boolean
  onFileOpen?: (path: string, opts?: { line?: number; endLine?: number }) => void
  /** Open a directory in the host's side panel; see
   *  `MessageRenderContext.onFolderOpen`. */
  onFolderOpen?: (path: string) => void
  /** Open an artifact link in the host's side panel; see
   *  `MessageRenderContext.onArtifactOpen`. */
  onArtifactOpen?: (slug: string) => void
  /** Selection actions offered on assistant text, next to Copy. Host
   *  capabilities, not list behaviour: Quote needs the host's composer, Ask
   *  needs a Side Chat surface the host can bring on screen. Either absent
   *  hides its action (see chat-core/composer/selectionActions). */
  onQuote?: (text: string, rect: DOMRect) => void
  onAsk?: (text: string) => void
  /** Quote a whole row into the host's next send. Host capability; absent
   *  hides the action on every row (see `MessageRenderContext.onQuoteMessage`). */
  onQuoteMessage?: MessageRenderContext['onQuoteMessage']
  /** Fork from an assistant reply by its id (see `MessageRenderContext.onForkMessage`). */
  onForkMessage?: MessageRenderContext['onForkMessage']
  /** Jump to the message a sent quote card quotes, in this host's transcript.
   *  Host capability; absent, no sent quote card is a control (see
   *  `MessageRenderContext.onJumpToQuote`). */
  onJumpToQuote?: MessageRenderContext['onJumpToQuote']
  /** The jump from a sent `>` quote back to the reply it quotes, in this
   *  host's transcript. Host capability; absent, a sent `>` quote draws no jump
   *  (see `MessageRenderContext.onJumpToQuotedText`). */
  onJumpToQuotedText?: MessageRenderContext['onJumpToQuotedText']
  /** Reply threads on this transcript's messages (a crewmate's chat): footer
   *  data per `mid` and the open action. Absent on every other surface. */
  threads?: ThreadHooks
  /** Optional host-injected renderer for tool messages (role 'tool'/'tool_call'/
   *  'tool_result'). Lets a Redux-connected host (e.g. the dashboard's split-view
   *  ChatPane) render the full slot-aware ToolCallLine while this component stays
   *  dependency-free for the embed SDK. When omitted, the bare ToolCallPill is used. */
  renderTool?: (message: ChatMessage) => React.ReactNode
  /** Drop mcp_oauth messages a Connections card owns (`meta.card_owned`). A prop
   *  rather than a config read so this component stays query-free for the embed
   *  SDK; the dashboard host passes its `connections_ui` flag. Default renders
   *  every banner, which is correct for any surface with no cards. */
  hideCardOwnedOAuth?: boolean
  /** Extra renderer entries, searched before the built-ins. An entry reusing a
   *  built-in id replaces it; one claiming an undrawn role adds a row type. */
  renderers?: readonly MessageRenderer[]
  /** Reports the grouped display items this component computed, in the order
   *  the rows' `data-display-index` numbers them — what the pinned-prompt
   *  banner (`usePinnedPrompt`) reads to find the prompt above the fold.
   *  Supplying it (or `hiddenRow`) is what turns row indexing ON: every display
   *  item is then wrapped in a `data-display-index` block. Off otherwise —
   *  the wrapper is one extra div per row, and a host that does not read the
   *  indices should not pay for it (the embed SDK's DOM stays byte-identical).
   *  Fired from a layout effect, so by the time the host reads it the rows
   *  carrying those indices are in the DOM — a scroll rAF between commit and a
   *  passive effect could otherwise read fresh DOM indices against a stale
   *  list (the same ordering ChatPage keeps for its own `displayItemsRef`). */
  onDisplayItems?: (items: DisplayItem[]) => void
  /** The one indexed row to hide: the row whose bubble the pinned-prompt
   *  banner is currently standing in for. Hidden by `visibility`, not
   *  `display` — the row must keep its height or the transcript reflows under
   *  the reader. Matched by message IDENTITY (`ts`) when the row has one, and
   *  by display index only as the fallback for a message with no ts: the
   *  index is computed in a scroll frame against a list that a streaming
   *  append or a turn regroup can shift before this render, so matching on it
   *  first hid the wrong row (the "two stacked boxes" bug the main chat fixed).
   *  Deliberately a single hidden-row key, not a per-row style hook: one
   *  consumer needs exactly this, and the ts-vs-index rule lives here once
   *  instead of in every host. `stripUncovered` says the row's action strip is
   *  still on screen below the card standing in for its bubble (the host's
   *  pinned state derives it from the strip's own rect against the card's
   *  resting bottom): the row is then marked `data-pinned-standin="folding"`,
   *  the value index.css keys the row's re-shown action strip on, and the bare
   *  marker otherwise — once the strip has slid under the card or behind the
   *  header it must not be visible (nor focusable) there. */
  hiddenRow?: { ts?: string | null; index: number; stripUncovered?: boolean }
  /** The run of messages the reader has not seen yet (`findUnreadRun`): a
   *  "N new messages" divider is drawn above the message whose
   *  `durableMessageId` is `startId`, inside that message's own row so the
   *  virtualizer measures the two together. The host decides when a run exists
   *  and lands on the divider (`data-unread-divider`); the list only draws it. */
  unreadRun?: UnreadRun | null
  /** Fold each finished turn's working steps behind its summary row, leaving
   *  the reply (TurnBlock's `collapseAll`). A dashboard host passes the user's
   *  Settings -> Chat -> Show Thinking Inline choice (its inverse,
   *  `collapseAllSteps`), as the Sessions chat does; default false, so an
   *  embedded chat keeps showing every step. */
  collapseAllSteps?: boolean
  /** The session these rows belong to, for a host that shows the Computer Use live
   *  card (it needs the dashboard's query client): each turn that drives the desktop
   *  draws that card as the chat page does (TurnBlock's `desktopLiveSessionKey`).
   *  Absent, a turn renders as before. */
  liveSessionKey?: string
  /** That session's sub-agents that drove a window, for a host that sets `liveSessionKey`:
   *  each has its live card in the turn that started it. Absent, there are none. */
  drivingRuns?: readonly DrivingRun[]
  /** Tell each row its index in `messages`, so a Find in chat the host runs
   *  (its own `SearchHighlightContext` over this list) can mark the current
   *  match. Set only by a host that supplies that context: under another
   *  surface's context the indices would point at that surface's messages. */
  searchRows?: boolean
  /** Mount the rows inside the list's own virtualized scroller. Supplying it
   *  is what makes this component the scroll container: the host drops its
   *  `overflow-y-auto` div and its follow hook, and reaches the scroller
   *  through `ref` (a `VirtualTranscriptHandle`) or `transcript.scrollerRef`.
   *  Without it the component has no scroller, so `ref` stays null. */
  transcript?: TranscriptMount
}

/** The host-side wiring of a virtualized mount — everything about the scroller
 *  that is not "which rows": identity for the height/anchor caches, what is
 *  live, what sits above and below the rows, and how earlier history loads. */
export interface TranscriptMount {
  /** Partitions the persisted height cache and scroll anchor; prefix per host. */
  sessionId: string
  /** Share the scroll container with a host hook (usePinnedPrompt). */
  scrollerRef?: React.MutableRefObject<HTMLDivElement | null>
  onScroll?: () => void
  onAtBottomChange?: (atBottom: boolean) => void
  scrollerStyle?: React.CSSProperties
  aboveRows?: React.ReactNode
  belowRows?: React.ReactNode
  earlier?: TranscriptEarlierPaging
  /** Level-triggered older-history walk (an alternative to `earlier` for a host
   *  that drives an automatic walk). Supply one older-history model, not both. */
  onTopReached?: () => void
  /** Prefetch lead for the older-history walk; only meaningful with `onTopReached`. */
  prefetchStartIndex?: number
  /** Pin to the bottom on appends. Default true. */
  followOutput?: boolean
  /** Where the list opens with no saved anchor. Default 'bottom'. */
  initialPlacement?: 'top' | 'bottom'
  /** Text for the transcript's one live region (`useTranscriptAnnouncement`).
   *  Absent: the region stays silent. */
  announcement?: string
  /** 'newest-first': the top-down chat layout. Rows are reordered by turn
   *  block, newest first (prompt then reply inside each block), the list
   *  follows its TOP edge, and the earlier bar renders after the rows.
   *  `onDisplayItems` then reports the rows in that drawn order, so an index
   *  in it is the row's `data-display-index`. Default 'chronological', the
   *  bottom-follow chat every other host uses, where `onDisplayItems` reports
   *  the rows oldest first. */
  order?: 'chronological' | 'newest-first'
}

export type { TranscriptEarlierPaging, VirtualTranscriptHandle }

// ── Stable helpers (outside component) ──

const NO_DRIVING_RUNS: readonly DrivingRun[] = []

/** An MCP App's row in a Bot's chat: its iframe holds what the person typed. */
const isMcpAppRow = (item: DisplayItem): boolean => item.kind === 'single' && item.msg.role === CREWMATE_MCP_APP_ROLE

/** One virtualized row's content. memo(): a settled row gets the SAME `item`
 *  object back from the reconcile and the same `renderItem` while nothing it
 *  draws from has moved, so a streaming flush or a keystroke in the host's
 *  composer re-renders only the row that changed. Produces no DOM of its own:
 *  the measured `data-display-index` wrapper around it is VirtualTranscript's. */
const ListRow = memo(function ListRow({ item, index, renderItem, collapseAllSteps, liveSessionKey, live }: {
  item: DisplayItem
  index: number
  renderItem: (item: TurnItem, i: number) => React.ReactNode
  collapseAllSteps: boolean
  liveSessionKey?: string
  live?: TurnLive
}) {
  // Every row draws translated text and app-language dates, and a language
  // switch reaches a memo boundary only through its own subscription.
  useLanguageGeneration()
  return item.kind === 'turn'
    ? <TurnBlock turn={item} renderItem={renderItem} collapseAll={collapseAllSteps} desktopLiveSessionKey={liveSessionKey} live={live} />
    : <>{renderItem(item, index)}<RowLiveCards sessionKey={liveSessionKey} live={live} /></>
})

// ── Main component ──

const ChatMessageList = memo(forwardRef<VirtualTranscriptHandle, ChatMessageListProps>(function ChatMessageList({
  messages: rows,
  liveThinking,
  queued,
  running,
  contentWidth = '900px',
  onApprove,
  onApproveBatch,
  canTrust,
  handOff = true,
  toolDetails = true,
  onFileOpen,
  onFolderOpen,
  onArtifactOpen,
  onQuote,
  onAsk,
  onQuoteMessage,
  onForkMessage,
  onJumpToQuote,
  onJumpToQuotedText,
  threads,
  renderTool,
  hideCardOwnedOAuth = false,
  renderers,
  onDisplayItems,
  hiddenRow,
  unreadRun,
  collapseAllSteps = false,
  liveSessionKey,
  drivingRuns = NO_DRIVING_RUNS,
  searchRows = false,
  transcript,
}: ChatMessageListProps, ref) {
  useLanguageGeneration()
  const messages = useMemo(() => withLiveThinking(rows, liveThinking), [rows, liveThinking])
  // Row indexing is inferred from the props that consume it, not a separate
  // flag: a host that reads indices supplies onDisplayItems (and hides through
  // hiddenRow); one that supplies neither gets the unwrapped DOM. A virtualized
  // mount always indexes: its measured wrapper is the indexed block.
  const indexRows = onDisplayItems != null || hiddenRow != null
  const newestFirst = transcript?.order === 'newest-first'

  // Every streaming flush hands this list a new `messages` array, so the
  // grouping below re-runs and mints fresh objects for every row. The reconcile
  // gives each row that describes the same message references its previous
  // object back -- ChatPage's createTurnGrouper does the same for the main chat.
  const reconcileRows = useMemo(() => createDisplayItemReconciler(), [])

  // Phase 1: Build raw items — skip permissions, group thinking
  const displayItems = useMemo<DisplayItem[]>(() => {
    const raw: TurnItem[] = []
    let group: ChatMessage[] = []
    let groupStart = 0

    for (let i = 0; i < messages.length; i++) {
      // A sub-agent completion the card cannot parse stays internal — the model
      // sees it, the reader does not.
      if (messages[i].role === 'subagent' && !isSubagentCompletionMessage(messages[i])) continue
      if (isHiddenSupersededSteer(messages, i)) continue
      if (GROUPED_ROLES.includes(messages[i].role)) {
        if (!group.length) groupStart = i
        group.push(messages[i])
      } else {
        if (group.length) { raw.push({ kind: 'group', msgs: group, startIdx: groupStart }); group = [] }
        raw.push({ kind: 'single', msg: messages[i], idx: i })
      }
    }
    if (group.length) raw.push({ kind: 'group', msgs: group, startIdx: groupStart })

    // Phase 2: Group into turns (user message = boundary)
    const turns: DisplayItem[] = []
    let turnItems: TurnItem[] = []

    const hasWorkingSteps = (items: TurnItem[]) =>
      items.some(t =>
        (t.kind === 'single' && (t.msg.role === 'tool' || t.msg.role === 'assistant' || t.msg.role === 'streaming')) ||
        t.kind === 'group'
      )

    const flushTurn = (complete: boolean) => {
      if (!turnItems.length) return
      // A tool call wraps at any length, so a one-tool turn folds (#23017).
      if (hasToolStep(turnItems) || (hasWorkingSteps(turnItems) && turnItems.length > 2)) {
        turns.push({ kind: 'turn', items: turnItems, complete })
      } else {
        turns.push(...turnItems)
      }
      turnItems = []
    }

    const closeAfter = newestFirst ? parkedTurnEnds(raw) : null
    for (const item of raw) {
      // A row opens a turn by the rule the Sessions chat groups by
      // (`opensDisplayTurn`): a user message, an auto-nudge cycle, a sub-agent
      // completion, or a turn-dispatching inject (a cron delivery, an app
      // message). Each is the prompt of the turn below it, so the reply belongs
      // below the row and the row stays out of the turn above: a nudge folded
      // into the previous cycle's steps would take that cycle's answer with it.
      // A synthesis row also starts a new turn, but it leads the batch that
      // carries its answer, where the main chat draws it.
      if (item.kind === 'single' && isSynthesisInjection(item.msg)) {
        flushTurn(true)
        turnItems.push(item)
      } else if (item.kind === 'single' && (opensDisplayTurn(item.msg) || item.msg.role === CREWMATE_MCP_APP_ROLE)) {
        flushTurn(true)
        turns.push(item)
      } else {
        turnItems.push(item)
        // Newest-first: a turn end with a parked prompt waiting closes the batch,
        // so the parked turn's own rows do not fold into it (parkedTurnEnds).
        if (closeAfter?.has(item)) flushTurn(true)
      }
    }
    flushTurn(!running)

    return reconcileRows(turns)
  }, [messages, running, reconcileRows, newestFirst])

  const turnLive = useTurnLive(displayItems, running && !!liveSessionKey, drivingRuns)

  // THE ROWS' VIEW OF `messages`: a new object exactly when the transcript
  // version moves (chat-core/transcript/transcriptVersion), which is on every
  // change to `messages` except a streaming row's text growing -- the one
  // change no other row reads. The row renderers below read the list through
  // it, never from `messages` directly, so their identity, and with it every
  // memoized row's props, moves only when a row's output can change; every
  // other input they close over sits in their own dependency arrays. The list
  // is read through a ref, so a row that does render always sees the newest
  // messages.
  const messagesRef = useRef(messages)
  messagesRef.current = messages
  const transcriptVersionOf = useMemo(() => createTranscriptVersioner(), [])
  const transcriptVersion = transcriptVersionOf(messages)
  const versioned = useMemo(
    () => ({ version: transcriptVersion, get messages() { return messagesRef.current } }),
    [transcriptVersion],
  )

  // tool_call_ids whose call was blocked by a security-policy deny rule or
  // hook. The gateway appends a hidden "Refused: …" tool message sharing the visible
  // Tool: pill's tool_call_id; the pill itself never sees it (only Tool: messages
  // render), so the host computes the set once and passes a flag down. A
  // user-rejected call also has a Refused: sibling but carries meta.resolved =
  // 'rejected' on its permission/pill state, which the pill checks first.
  const autoDeniedIds = useMemo(() => {
    const ids = new Set<string>()
    for (const m of versioned.messages) {
      const tcid = m.meta?.tool_call_id as string | undefined
      if (m.role === 'tool' && tcid && isToolRefusedRow(m.content)) ids.add(tcid)
    }
    return ids
  }, [versioned])

  // Resolve each row through the registry. Host entries are searched first, so
  // the same lookup serves a plain embed and a store-connected dashboard.
  const activeRenderers = useMemo(() => mergeRenderers(renderers), [renderers])
  const showSectionMarkers = useChatSetting('showSectionMarkers')

  // The row the host's JumpRevealContext names wears the landing ring, and
  // the words of the sent `>` quote that jumped there.
  const { ts: revealTs, mid: revealMid, quoted: revealQuoted } = useJumpReveal()

  // React keys from each message's own identity, never its position: loading
  // earlier history prepends rows and renumbers every index, and a positional
  // key remounts each row, an open Edit & Resend editor and its unsent draft
  // with it. Keyed on `versioned`, so a streaming flush keeps the same keys.
  // A server-built streaming row carries no ts or clientTs, and a refetch hands
  // it back as a new object, so a minted id would remount it on every flush.
  // Only the tail streams: it holds one fixed key until it settles.
  const messageIdentity = useStableMessageKey()
  const stableKey = useCallback((m: ChatMessage) => (
    m.role === 'streaming' && !m.ts && !m.meta?.clientTs ? 'streaming-tail' : messageIdentity(m)
  ), [messageIdentity])
  const messageKeys = useMemo(
    () => uniqueRowKeys(versioned.messages.map((msg, idx): DisplayItem => ({ kind: 'single', msg, idx })), stableKey),
    [versioned, stableKey],
  )
  // A turn at the top row, its opener above the loaded rows, takes one key
  // that stays latched to it. A host that re-reads the newest page slides the
  // list's start through it as its streamed text settles, and a row landing
  // below closes it; each renames a lead- or tail-derived key, which would
  // remount it, closing an open step fold and dropping focus inside it. The
  // holder is the first turn row drawing any message the last holder drew,
  // wherever a landing puts it, so a turn landing above it keys on its own.
  // The fixed streaming key moves to whichever row streams next, so it never
  // names the holder. With no such row, a turn at the top row takes a new key
  // named by its own lead.
  const topTurn = useRef<{ key: string; msgs: ReadonlySet<string> } | null>(null)
  const rowKeys = useMemo(() => {
    const held = topTurn.current
    const drewIt = (m: ChatMessage) => held?.msgs.has(stableKey(m)) === true
    let at = held ? displayItems.findIndex((it) => it.kind === 'turn'
      && it.items.some((t) => (t.kind === 'single' ? drewIt(t.msg) : t.msgs.some(drewIt)))) : -1
    let key = held?.key
    if (at < 0) {
      const top = displayItems[0]?.kind === 'turn' ? leadMessage(displayItems[0]) : null
      at = top ? 0 : -1
      key = top ? `top-${msgIdentityKey(top, stableKey)}` : undefined
    }
    const row = at < 0 ? undefined : displayItems[at]
    const msgs = new Set(row?.kind === 'turn'
      ? row.items.flatMap((t) => (t.kind === 'single' ? [t.msg] : t.msgs)).map(stableKey).filter((k) => k !== 'streaming-tail')
      : [])
    topTurn.current = key && msgs.size ? { key, msgs } : null
    return uniqueRowKeys(displayItems, stableKey, (_it, i) => (i === at ? key : undefined))
  }, [displayItems, stableKey])
  const renderMessage = useCallback((m: ChatMessage, i: number) => {
    const key = messageKeys[i]
    const ring = isJumpTarget(m, revealTs, revealMid) ? ' animate-msg-highlight rounded-lg' : ''
    // What TurnBlock scrolls to once its step fold opens onto this row.
    const jumpTarget = ring ? m.ts : undefined
    const markRef = ring && revealQuoted ? quoteMarkRef(revealQuoted) : undefined
    const wrapper = (children: React.ReactNode, isUser = false) => (
      <div key={key} className="px-4 mx-auto w-full py-1" style={{ maxWidth: `var(--mc-content-width, ${contentWidth})` }} data-chat-scope="">
        <div ref={markRef} data-jump-target={jumpTarget} className={`group flex flex-col min-w-0 ${isUser ? 'items-end has-[[data-user-side=start]]:items-start' : ''}${ring}`}>
          <div className={`chat-message-body flex flex-col gap-0.5 min-w-0 overflow-clip max-w-full pb-1 -mb-1 ${isUser ? 'items-end has-[[data-user-side=start]]:items-start' : ''}`}>
            {children}
          </div>
        </div>
      </div>
    )
    const row = (children: React.ReactNode, tight = false) => (
      <div key={key} ref={markRef} data-jump-target={jumpTarget} className={`px-4 mx-auto w-full ${tight ? 'py-0' : 'py-1'}${ring}`} style={{ maxWidth: `var(--mc-content-width, ${contentWidth})` }} data-chat-scope="">
        {children}
      </div>
    )

    if (!showSectionMarkers && isSectionMarkerRow(m)) return null
    const entry = resolveRenderer(m, activeRenderers)
    if (!entry) return null

    // The unread divider rides inside the first unseen message's own output,
    // ahead of it, so a turn row that holds both seen and unseen messages is
    // still split at the right message and the row's measured height carries
    // the divider.
    const leadsUnread = unreadRun != null && durableMessageId(m) === unreadRun.startId
    const withDivider = (node: React.ReactNode) => (
      leadsUnread && node != null
        ? <React.Fragment key={key}><NewMessagesDivider count={unreadRun.count} contentWidth={contentWidth} />{node}</React.Fragment>
        : node
    )

    const ctx: MessageRenderContext = {
      index: i,
      messages: versioned.messages,
      queued,
      running,
      key,
      onFileOpen,
      onFolderOpen,
      onArtifactOpen,
      onQuote,
      onAsk,
      onQuoteMessage,
      onForkMessage,
      onJumpToQuote,
      onJumpToQuotedText,
      threads,
      hideCardOwnedOAuth,
      handOff,
      toolDetails,
      autoDeniedIds,
      renderTool,
      wrapper,
      row,
    }
    const node = withDivider(entry.render(m, ctx))
    return searchRows && node != null
      ? <MessageSearchScope key={key} messageIdx={i}>{node}</MessageSearchScope>
      : node
  }, [versioned, queued, running, contentWidth, onFileOpen, onFolderOpen, onArtifactOpen, onQuote, onAsk, onQuoteMessage, onForkMessage, onJumpToQuote, onJumpToQuotedText, revealTs, revealMid, revealQuoted, threads, renderTool, autoDeniedIds, hideCardOwnedOAuth, handOff, toolDetails, activeRenderers, unreadRun, searchRows, messageKeys, showSectionMarkers])


  // Render a TurnItem (single or group)
  const renderItem = useCallback((item: TurnItem, _i: number) => {
    if (item.kind === 'single') {
      return renderMessage(item.msg, item.idx)
    }
    // Group of thinking/permission messages
    const nonPerm = item.msgs.filter(m => m.role !== 'permission')
    const perms = item.msgs.filter(m => m.role === 'permission')
    const unresolvedPerms = perms.filter(m => !m.meta?.resolved)
    // A group of only RESOLVED permissions has nothing to show: its pill would
    // claim "0 tool calls" over an empty expansion (permission rows render
    // null), which after a stop cancels a call sits right under the turn
    // summary's own count — two disagreeing counts for one stopped call
    // (#9556). ChatPage's renderTurnItem already skips all-permission groups;
    // this host keeps a group with a PENDING permission because, with no
    // pinned ApprovalBar in the embed, the group IS the approval surface.
    if (nonPerm.length === 0 && unresolvedPerms.length === 0) return null
    const lastPerm = unresolvedPerms[unresolvedPerms.length - 1]

    const handleApprove = onApprove && lastPerm?.meta?.approval_id
      ? (decision: string) => onApprove(lastPerm.meta!.approval_id as string, decision, lastPerm.meta)
      : undefined

    // Batch resolver over EVERY pending id in this group (Req 4.1-4.4). Only
    // offered when the host supplied onApproveBatch AND there is MORE THAN ONE
    // pending approval — a single-id "batch" is never invoked (CollapsibleToolGroup
    // batches only when pendingPermCount > 1) yet a > 0 handler still flips the
    // (onApprove || onApproveBatch) render gates, so the gate matches its one
    // real trigger by requiring > 1 here. TOOL_DENY calls never surface as
    // pending permissions (backend gate; locked by the T5-guard test), so this
    // id list is deny-free.
    // The rows behind those ids, kept beside them by the same filter so the
    // host receives each id with its own row's meta.
    const batchRows = unresolvedPerms.filter(m => !!m.meta?.approval_id)
    const batchIds = batchRows.map(m => m.meta!.approval_id as string)
    const batchRowMetas = batchRows.map(m => m.meta!)
    // A spawn prompt that carries a reason is decided on its own, never in a batch.
    const batchHoldsReason = batchRows.some(m => spawnHoldReason(m.meta?.approval_id, m.content || ''))
    const handleApproveBatch = onApproveBatch && batchIds.length > 1 && !batchHoldsReason
      ? (decision: string) => onApproveBatch(batchIds, decision, batchRowMetas)
      : undefined
    // Every pending call's meta, so the batch row can preview ALL N commands the
    // one click will approve — not just the newest (permissionMeta). The human
    // gate against an untrusted agent must show each command being approved.
    // Map 1:1 over unresolvedPerms (NO filter): a meta-less pending perm becomes
    // an empty {} so CollapsibleToolGroup renders its "No preview available"
    // placeholder row for it. Filtering here would make permissionMetas.length <
    // pendingPermCount, so the "Review all N" note would promise more rows than
    // render — the silent-row gap the placeholder exists to prevent.
    const batchMetas = unresolvedPerms.map(m => m.meta ?? {})

    return (
      <div key={'grp-' + messageKeys[item.startIdx]} className="px-4 mx-auto w-full py-0" style={{ maxWidth: `var(--mc-content-width, ${contentWidth})` }} data-chat-scope="">
        <CollapsibleToolGroup
          count={nonPerm.length}
          // This host groups only reasoning rows and permissions, so the rows it
          // counts are reasoning steps, not tool calls; the pill says so.
          reasoningOnly={nonPerm.length > 0 && nonPerm.every(m => (REASONING_ROLES as readonly string[]).includes(m.role))}
          autoExpand={(running && item.startIdx >= versioned.messages.length - 5) || !!handleApproveBatch}
          hasPermission={unresolvedPerms.length > 0}
          isRunning={running}
          permissionMeta={lastPerm?.meta}
          permissionMetas={batchMetas}
          pendingPermCount={unresolvedPerms.length}
          onApprove={handleApprove}
          onApproveBatch={handleApproveBatch}
          canTrust={canTrust}
          askAgent={handOff}
        >
          {/* Grouped messages (thinking, permission) return null from renderMessage
              intentionally — CollapsibleToolGroup handles their display via its
              own summary/expand UI, not via individual message rendering. */}
          {item.msgs.map((m, mi) => renderMessage(m, item.startIdx + mi))}
        </CollapsibleToolGroup>
      </div>
    )
  }, [renderMessage, running, versioned, contentWidth, onApprove, onApproveBatch, canTrust, handOff, messageKeys])

  // Render a DisplayItem (single, group, or turn)
  const renderDisplayItem = useCallback((item: DisplayItem, i: number) => {
    const key = rowKeys[i]
    const node = item.kind === 'turn'
      ? <TurnBlock key={key} turn={item} renderItem={renderItem} collapseAll={collapseAllSteps} desktopLiveSessionKey={liveSessionKey} live={turnLive(item)} />
      : <>{renderItem(item, i)}<RowLiveCards sessionKey={liveSessionKey} live={turnLive(item)} /></>
    if (!indexRows) return <React.Fragment key={key}>{node}</React.Fragment>
    const hidden = hiddenRow != null && (hiddenRow.ts != null
      ? (item.kind === 'single' && item.msg.ts === hiddenRow.ts)
      : hiddenRow.index === i)
    // A plain block wrapper: it takes the row's own box (padding included), so
    // its rect IS the row's rect for the geometry that reads it, and it adds no
    // class of its own so the theming contract on the inner row is untouched.
    // `data-pinned-standin` marks the hidden row for index.css, which re-shows
    // the message's action strip beneath the card standing in for its bubble —
    // only while the value is `folding`, i.e. while that strip is still uncovered.
    return (
      <div key={key} data-display-index={i} data-image-turn="" data-pinned-standin={hidden ? (hiddenRow?.stripUncovered ? 'folding' : '') : undefined} style={hidden ? { visibility: 'hidden' } : undefined}>
        {node}
      </div>
    )
  }, [renderItem, indexRows, hiddenRow, collapseAllSteps, liveSessionKey, rowKeys, turnLive])

  // Newest-first (virtualized mounts only): same row objects, turn blocks
  // reversed. Identity per row survives, so height caches stay warm.
  const ordered = useMemo(
    () => (newestFirst
      ? orderTurnsNewestFirst(displayItems, opensTurnBlock, isParkedRow, endsParkedRow)
      : { rows: displayItems, headBlockEnd: displayItems.length - 1, chrono: undefined }),
    [displayItems, newestFirst],
  )
  const orderedItems = ordered.rows
  // Layout effect, not passive: see `onDisplayItems`. The rows in the order
  // their `data-display-index` numbers them: newest block first in the
  // newest-first order, and `displayItems` itself in the default order.
  useLayoutEffect(() => { onDisplayItems?.(orderedItems) }, [orderedItems, onDisplayItems])

  // The row's content alone: the virtualized mount supplies the measured,
  // indexed wrapper, so the fragment path's wrapper must not stack under it.
  // `renderItem` keeps its identity across a flush that only grew the
  // streaming row and across a keystroke in the host's composer (see
  // `versioned`), so every other mounted row bails out of the redraw.
  const renderRowContent = useCallback((item: DisplayItem, i: number) => (
    <ListRow item={item} index={i} renderItem={renderItem} collapseAllSteps={collapseAllSteps} liveSessionKey={liveSessionKey} live={turnLive(item)} />
  ), [renderItem, collapseAllSteps, liveSessionKey, turnLive])
  const isRowHidden = useCallback((item: DisplayItem, i: number) => (
    hiddenRow != null && (hiddenRow.ts != null
      ? (item.kind === 'single' && item.msg.ts === hiddenRow.ts)
      : hiddenRow.index === i)
  ), [hiddenRow])

  // The row whose tail message is streaming: its growth applies to the offset
  // math immediately instead of through the debounced sync. Gated on the
  // streaming ROLE, not the run flag — a tool phase or an auto-height widget
  // in that row must keep the debounce. Chronologically it is the last row;
  // newest-first it is the last row of the newest block.
  const streamingIndex = useMemo(() => {
    const at = newestFirst ? ordered.headBlockEnd : displayItems.length - 1
    const last = orderedItems[at]
    if (!last) return undefined
    const tailOf = (t: TurnItem): ChatMessage | undefined =>
      t.kind === 'single' ? t.msg : t.msgs[t.msgs.length - 1]
    const tail = last.kind === 'turn' ? (last.items.length ? tailOf(last.items[last.items.length - 1]) : undefined) : tailOf(last)
    return tail?.role === 'streaming' ? at : undefined
  }, [displayItems, orderedItems, ordered.headBlockEnd, newestFirst])

  if (transcript) {
    return (
      <VirtualTranscript
        ref={ref}
        items={orderedItems}
        renderRow={renderRowContent}
        sessionId={transcript.sessionId}
        running={running}
        streamingIndex={streamingIndex}
        followOutput={transcript.followOutput}
        initialPlacement={transcript.initialPlacement}
        scrollerRef={transcript.scrollerRef}
        onScroll={transcript.onScroll}
        onAtBottomChange={transcript.onAtBottomChange}
        scrollerStyle={transcript.scrollerStyle}
        aboveRows={transcript.aboveRows}
        belowRows={transcript.belowRows}
        earlier={transcript.earlier}
        onTopReached={transcript.onTopReached}
        prefetchStartIndex={transcript.prefetchStartIndex}
        announcement={transcript.announcement}
        keepMounted={displayItems.some(isMcpAppRow) ? isMcpAppRow : undefined}
        isRowHidden={hiddenRow != null ? isRowHidden : undefined}
        hiddenRowStripUncovered={hiddenRow?.stripUncovered === true}
        {...(newestFirst ? { followEdge: 'top' as const, rowChrono: ordered.chrono } : null)}
      />
    )
  }

  return (
    <>
      {displayItems.map(renderDisplayItem)}
    </>
  )
}))

export default ChatMessageList
