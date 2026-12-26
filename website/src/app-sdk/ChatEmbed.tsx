/**
 * ChatEmbed — embeddable chat widget using KiroCrew's native rendering.
 *
 * Uses ChatMessageList (shared with ChatPage) for message rendering.
 * Manages its own state via React Query. Every request goes through one
 * `ChatTransport` (chat-core/transport/chatTransport.ts); the embed builds the
 * app-kit one, the dashboard `/api` routes over the app's scoped client
 * (`useAppApi()`, see appKitTransport.ts). No Redux store: the
 * only chat-state imports are the pure queue-hydration helpers, so a queued
 * send renders here exactly as the dashboard's QueueStack shows it.
 *
 * State management: one bounded slot read (useQuery), issued on a push signal
 * when the host has one and on a poll otherwise. A host that passes `slotPush`
 * (slotPush.ts) signals each change to this slot over its realtime channel;
 * the embed re-reads at once, coalescing a burst into at most one read in
 * flight plus one trailing read, and while that channel is up the poll is only
 * a backstop (5s running, 15s idle). Without the channel, or while it is down,
 * it polls faster during streaming (1s), slower when idle (5s). A read that
 * fails always falls back to that cadence, so the stall below is noticed on
 * the same clock with or without push. A poll that keeps
 * failing backs off to at most 30s, and once it has kept failing for
 * EMBED_STALL_MS (counted from its first failure) the page on screen is
 * flagged as stale instead of still reading as running. A poll whose reads
 * have answered 404 for that long in a row backs off on that 404 run, and
 * stops once it reaches EMBED_MISSING_RECHECK_MS.
 *
 * The poll is BOUNDED (chat-core P5-e): it asks the slot-detail endpoint for
 * the newest `EMBED_PAGE_LIMIT` rows, and the transcript's "load earlier" bar
 * widens that window by a page per press, up to the handler's own ceiling. An
 * unbounded poll re-read a whole 10 MB thread every second while it ran; the
 * rows are virtualized too, so the DOM cost no longer grows with history
 * either. Each poll is incremental (chat-core P5-f): it echoes the cursor the
 * last read returned and gets back only the rows after it, or the whole page
 * when anything earlier changed (`embedIncrementalRead`).
 *
 * Sending goes through the chat-core transport (`sendTurn`) over the app-sdk
 * wire, so the receipt contract is the shared one and the host app's
 * `allowedApiPaths` grant for `/api/chat` still gates the POST.
 *
 * The composer is the chat-core `Composer` root with its Editor and Send atoms
 * (`chat-core/composer/atoms.tsx`), both store-free. While a turn runs, Send
 * steers or queues as the person's busy-send choice for the slot says, the
 * same choice the dashboard composer reads (`BusySendButton`). A new line on a
 * markdown list item continues the list, as in the dashboard composer
 * (`chat-input/listContinuation.ts`). The root's Voice atom is off for this
 * surface (`EMBED_CAPABILITIES`).
 * The `/` command and `@` file pickers are the dashboard composer's own
 * (`chat-core/composer/pickers.ts`), reading through the app's scoped client
 * and shown only when the host app declared their endpoints
 * (`useEmbedPickers`).
 * Text selected in a reply offers Quote, and no Ask (`useEmbedSelectionQuote`).
 *
 * `hide` lets a host remove parts (`ChatEmbedHideKey`). Each key gates the one
 * place its part mounts, and a hidden part is not mounted at all. Hiding never
 * adds: every grant check still applies to what stays. `renderers` restyles
 * transcript rows through the list's registry and removes nothing.
 */
import { useRef, useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { useQuery, useMutation, useQueryClient, focusManager } from '@tanstack/react-query'
import { Info, Loader2, Paperclip, X } from 'lucide-react'
import ChatMessageList, { type VirtualTranscriptHandle } from './ChatMessageList'
import { announcementTail, pendingApprovalsOf, useTranscriptAnnouncement } from '../hooks/useTranscriptAnnouncement'
import { useUserRowSpeaker } from '../pages/chat/shared-crew/MessageByline'
import { useEmbedPriorRows } from './embedPriorRows'
import ErrorNotice from '../components/ErrorNotice'
import { FilePreviewStrip } from '../components/chat-input/FilePreviewStrip'
import { buildOutgoingTurn } from '../chat-core/composer/outgoingTurn'
import { storeSentPastes, useComposerPastes } from '../chat-core/composer/composerPastes'
import { usePasteTokens } from '../chat-core/composer/pasteEditor'
import { useUndoHistory } from '../chat-core/composer/undoHistory'
import type { ComposerControl } from '../components/composerControl'
import PasteHighlightLayer from '../components/PasteHighlightLayer'
import PasteHoverLayer from '../components/PasteHoverLayer'
import { isRawPasteChord } from '../components/composerPastePolicy'
import { mergeCarriedDraft, type PasteBlock } from '../utils/pasteTokens'
import type { ResizeInfo } from '../utils/resizeImage'
import { useEmbedAttachments } from './useEmbedAttachments'
import { ComposerAttach } from '../chat-core/composer/Attach'
import { JumpToBottomButton } from './ChatScrollChrome'
import FollowUpBar from '../components/FollowUpBar'
import { useEmbedNoteChips } from './useEmbedNoteChips'
import EmbedQuestionCard, { useEmbedPendingQuestion } from './EmbedQuestionCard'
import ChatFooter from '../pages/chat/ChatFooter'
import { deriveFollowUpOptions } from './protocol'
import { useComposerDraft } from './useComposerDraft'
import { useEmbedDraftPresence } from './draftReport'
import { useStopPress, type StopPhase } from '../chat-core/stop/useStopPress'
import { StopControls } from '../components/chat-input/StopControls'
import { useStopEscapeHatch } from '../hooks/useStopEscapeHatch'
import { useAppApi, useAppInfo } from './index'
import { permissionRowTarget } from '../types/approvalTarget'
import { noPendingApprovalError } from '../api/apiError'
import { useAppKitTransport } from './appKitTransport'
import { sendTurn, mintSendId } from '../chat-core/transport/sendTurn'
import { Composer, type ComposerCapabilities } from '../chat-core/composer/Composer'
import { ComposerEditor, ComposerSend } from '../chat-core/composer/atoms'
import { useBusySendMode } from '../components/BusySendButton'
import { useTextareaListContinuation } from '../components/chat-input/listContinuation'
import { handleTextareaLineEdgeKey } from '../components/lineEdgeKey'
import { ComposerPickerMenus } from '../chat-core/composer/PickerMenus'
import { EMBED_HIDDEN_COMMANDS, useEmbedPickers } from './useEmbedPickers'
import { useEmbedSendRefocus } from './useEmbedSendRefocus'
import { useEmbedSelectionQuote } from './useEmbedSelectionQuote'
import FlyingQuote from '../components/FlyingQuote'
import { useAnsweredReadError, useEmbedStatus } from './useEmbedStatus'
import type { ChatPanelStatus } from './ChatPanel'
import { isMissingSlotError } from '../utils/thunkError'
import { sendFailureCopy, deliveryUnconfirmedCopy } from '../chat-core/transport/receiptCopy'
import { mergeRecoveredDraft } from '../utils/chatDrafts'
import { drainEmbedRecovery, stashEmbedRecovery, subscribeEmbedRecovery, type PendingEmbedRecovery } from './embedSendRecovery'
import { retireSendTail, sendTailProof, hostProofBaseline, calmLineHolds, isPendingAcked, rowKey, type HostSendProof, type SendTail } from './embedSendTails'
import { readEmbedSendTails, writeEmbedSendTails } from './embedSendTailStore'
import type { EmbedCursor } from './embedIncrementalRead'
import { useSlotPush } from './slotPush'
import { readSlotDraft, useEmbedSlotDraft, type SlotDraft } from './embedSlotDraft'
import { useEmbedSlotRead } from './embedSlotRead'
import type { ChatMessage } from '../types'
import type { ChatEmbedHideKey } from './chatEmbedHide'
import type { MessageRenderer } from './messageRenderers'
import { ProseFencesContext, proseFenceSet } from '../components/codeBlockProse'
import { loadChatConfig } from '../pages/chat/ChatSettings'
import { RowDisclosureProvider } from '../pages/chat/rowDisclosure'
import QueueStack, { SubagentDeliveryProgress, splitPaneMessages } from '../components/QueueStack'
import { hydrateQueuedBubbles, normalizeQueueEntries } from '../store/chatSlice'

import { i18nT } from '../i18n/t'
import { fmtList } from '../i18n/format'

/** The `meta` every host `onSend` send carries (see `onSend`). */
export interface ChatEmbedSendMeta {
  /** This send's client-minted id. A host that forwards it as `meta.sendId`
   *  on its own chat POST lets the embed prove delivery by id, as a default
   *  send does (#22061): a rejected `onSend` whose message did land then
   *  clears its notice and takes the handed-back text out of the composer.
   *  Optional so a host-built meta still type-checks; the embed always sets it. */
  sendId?: string
  /** Non-image attachments; `[attached_file N]` in the message names `files[N-1]`. */
  files?: string[]
  /** The collapsed pastes the message expanded, as the main chat sends them:
   *  the message carries each block's full text and these blocks let the
   *  transcript fold it back into its `[ Paste #N · M lines ]` chip. */
  pastes?: PasteBlock[]
}

export interface ChatEmbedProps {
  slotKey: string
  agent?: string
  placeholder?: string
  /**
   * Chrome-less rendering: drop the outer border/rounding/background and the
   * title strip, and make the input row transparent with no top border. Lets a
   * host page (e.g. the Spec Builder app) embed the chat flush inside its
   * own card. Defaults to false — existing embeds are unchanged.
   */
  frameless?: boolean
  /**
   * Jump the scroll to the bottom instantly on the first render (instead of the
   * default smooth scroll), then stay pinned to the bottom as content grows —
   * unless the user scrolls up more than 40px, which releases the pin until they
   * return to the bottom or send a message (a send pins again, unless
   * Settings > Chat turns "Jump to the bottom when you send" off). Defaults to
   * false — existing embeds keep the smooth scroll-into-view behavior.
   */
  startAtBottom?: boolean
  /**
   * Send handler. When supplied, the composer routes through it INSTEAD of
   * `POST /api/chat`.
   *
   * The generic endpoint keys off `slotKey` alone and will CREATE the slot if it
   * is missing, with no app ownership and no project — so a stale tab (its spec
   * deleted elsewhere) could resurrect an unscoped session in which approved
   * tools run from the gateway's own directory. A host app that owns its slots
   * passes its own endpoint here, which can carry the app's identity checks and
   * refuse a stale send. Omitted, behaviour is unchanged.
   *
   * Every send passes a second `meta` argument: its `sendId`, plus the
   * `files` the message's `[attached_file N]` markers name and the collapsed
   * `pastes` it expanded, when it has any. A host forwards it as `meta` on its
   * own chat POST; forwarding `sendId` lets the embed prove by id that a send
   * whose `onSend` rejected did land. A host that ignores `meta` keeps the
   * text-match fallback.
   *
   * The embed cannot tell what a host endpoint does with a send made while a
   * turn runs, so with `onSend` the busy Send says Queue. Without it, the
   * embed's own send follows the person's busy-send choice (Steer or Queue),
   * so a host that set `onSend` only to steer leaves it out.
   */
  onSend?: (message: string, meta?: ChatEmbedSendMeta) => Promise<unknown> | void
  /**
   * Content rendered in normal flow directly ABOVE the composer, inside the
   * embed's own column, so it always sits on top of the input regardless of the
   * composer's height. A host uses this for a docked quote / reference bar
   * instead of absolutely positioning one over the transcript with a brittle
   * fixed offset that breaks whenever the composer's height changes.
   */
  aboveComposer?: ReactNode
  /**
   * Cap for the composer's auto-grow, in px. The textarea grows with the draft
   * up to this height, then keeps it and scrolls. Defaults to the shared
   * `useComposerDraft` cap (240px), which suits a full-height page but not a
   * host that boxes the embed at a fixed height: there a maxed-out draft takes
   * most of the box and the transcript above it is squeezed to a few lines. A
   * fixed-height host passes a proportion of its own box here; the resting
   * (empty) size is unaffected. Omitted, behaviour is unchanged.
   */
  composerMaxHeight?: number
  /**
   * Open a workspace file path the transcript names (a tool row's file chip, a
   * path link in a reply). Handed straight to `ChatMessageList`. Omitted, the
   * file chip is hidden and path links stay plain, as before.
   */
  onFileOpen?: (path: string, opts?: { line?: number; endLine?: number }) => void
  /**
   * Open a saved artifact by slug from a link in a reply. Handed straight to
   * `ChatMessageList`. Omitted, artifact links follow their href as before.
   */
  onArtifactOpen?: (slug: string) => void
  /**
   * Parts of the embed to remove, e.g. `hide={['header', 'stop']}`. A hidden
   * part is not mounted. Hiding only removes: it never shows a part the host
   * lacks the grant for (attach still needs the upload path), and voice input
   * stays off either way. Omitted, every part shows as before.
   */
  hide?: readonly ChatEmbedHideKey[]
  /**
   * Transcript row renderers, handed straight to `ChatMessageList` and merged
   * by `mergeRenderers`: searched after the kind-matched built-ins and before
   * the role-keyed ones. An entry reusing a built-in id replaces it, and with
   * it every role that entry drew; a role claim without `match` outranks that
   * role's built-in refinement rows (an assistant claim takes the compaction
   * notice too). One claiming an undrawn role adds a row type. To restyle the
   * reply, claim exactly what the built-in `assistant` entry resolves and wrap
   * its render (docs/app-kit/api-reference.md, "Restyling rows"). They change
   * how rows look only;
   * the composer, Stop, queue, approvals and follow-ups stay, and removing a
   * part is `hide`'s job. The list memoizes the merged registry on this
   * array's identity, so pass a stable array (a module constant or a
   * `useMemo`): a fresh array every render re-merges and redraws every row.
   * Omitted, the built-in rows render as before.
   */
  renderers?: readonly MessageRenderer[]
  /**
   * Fence tags this chat draws wrapped, as it draws `markdown` and `text`
   * fences: lines soft-wrap at the block's edge instead of scrolling sideways.
   * The tag is the first word of the fence's info string, matched without
   * regard to case. Use it for a fence the app defines to carry prose or a
   * record (a proposed reply, a ticket update), not source code, which keeps
   * its horizontal scroll. The reader's Wrap toggle still works on each block.
   * Omitted, only the built-in prose tags wrap.
   */
  proseFences?: readonly string[]
  /**
   * Called once for each read of the slot that lands, from a push signal or a
   * poll, and never for a failed read. `at` is when the read landed (epoch ms,
   * the query's `dataUpdatedAt`); `running` is the read's own running flag. A
   * page this embed shows from cache on mount reports that page's own, older
   * `at`. A host uses it to hold a card until a read newer than the moment it opened.
   */
  onRead?: (read: ChatEmbedRead) => void
  /** Called once the embed is on screen and again whenever what it shows changes (`ChatPanelStatus`). */
  onStatus?: (status: ChatPanelStatus) => void
}

/** What `onRead` reports about one landed read. */
export interface ChatEmbedRead {
  at: number
  running: boolean
}

/** Stable empty transcript. A fresh `[]` fallback would be a new identity on every
 *  render, so `deriveFollowUpOptions` below would re-run (and hand FollowUpBar a new
 *  options array) on every render of an embed whose poll has not answered yet. */
const EMPTY_MESSAGES: ChatMessage[] = []

/** Stable empty chip list for an offer a note pick spent. */
const NO_FOLLOW_UPS: readonly string[] = []

/** The embed's composer preset. Voice is off: its STT config read uses the
 *  dashboard api client, not this app's scoped api, so it would sidestep the
 *  host's `allowedApiPaths`, and its setup modal needs the dashboard router. */
const EMBED_CAPABILITIES: ComposerCapabilities = { voice: false }

/** The box and font classes the embed's textarea and the paste-chip mirror
 *  behind it share (`PasteHighlightLayer`): any difference moves the chip
 *  backgrounds off the token text. The mirror's border is transparent. */
const EMBED_EDITOR_TYPO = 'px-3 py-2 mc-message-font-text border'

/** Each send's transcript-tail record is `SendTail` (embedSendTails.ts): the
 *  row to show and `sendId`, the client-minted id stamped on the wire
 *  (`meta.sendId`, the same convention ChatPage and ChatPane use), so proof of
 *  delivery can be recognised as THIS message's own user row appearing -- by
 *  identity ONLY, never by text, which a manual resend or a duplicate
 *  injection could share. The server keeps the id on every path a send can
 *  take: a dispatched send persists it on its row directly, and a send that
 *  was queued behind a busy slot carries it on the queue entry so the drain
 *  writes it onto the row (#8853). Records are kept per send and retired
 *  independently, so one late send's proof can never be masked by another's
 *  recovery landing after it. */

/** Minimal shape of the chat-slot payload consumed by this embed. */
interface ChatSlotData {
  messages?: ChatMessage[]
  running?: boolean
  /** Shared Crew: the turn still waits in fair admission and has not started. */
  admission_queued?: boolean
  /** A stop is in flight (the slot's `_stopping`). */
  stopping?: boolean
  /** The stop machine's phase; drives Stop's escalation. */
  stop_state?: StopPhase
  /** A Stop was declined for a compaction moments ago: the next press resets the session. */
  stop_declined?: boolean
  /** The running (or last ended) turn's number; absent before a turn is numbered. */
  turn?: number
  /** The gateway process's generation; with `turn`, names one turn across restarts. */
  turn_gen?: string
  title?: string
  /** Older rows exist beyond the bounded page. */
  has_more?: boolean
  /** Absolute index of the page's first row. */
  next_before?: number
  /** What the next poll echoes to get only the rows after it. */
  cursor?: EmbedCursor
  /** Present when this read carried only the rows after the echoed cursor. */
  delta?: { from: number; since: number }
  /** The session waits on something only the full chat shows or answers: a
   *  change card, a guide offer, a browser ask or an MCP question (the slot list's flag). */
  needs_full_chat?: boolean
  /** Present and true when that wait is only an open MCP question. */
  full_chat_question_only?: boolean
  /** The running turn's reasoning so far; present only while it runs and has some. */
  thinking?: string
  /** Messages waiting for the running turn: sent from this embed while busy,
   *  or from another surface. Rendered read-only above the composer. */
  queue?: unknown[]
}

/** One optimistic send: shown at once and held until the poll shows the
 *  server's copy (see `isPendingAcked`). */
interface PendingSend {
  slot: string
  sendId: string
  row: ChatMessage
  /** Shown as a queued card (the slot was busy, or the receipt said queued). */
  asQueued: boolean
  /** The `queue_id` a `queued` receipt named. */
  queueId?: string
  /** The server's copy has been seen; the optimistic copy stays hidden. */
  seen?: boolean
  viaHost: boolean
  text: string
  before: ReadonlySet<string>
}

/** One send's mutation input. `msg` is the trimmed wire text; `draftText` is
 *  what the composer held, whitespace and all. */
interface EmbedSendVars {
  msg: string
  meta?: ChatEmbedSendMeta
  files: string[]
  /** The resize info of `files`, kept for a restore after `clear` drops it. */
  resized: Record<string, ResizeInfo>
  sentPastes: PasteBlock[]
  draftText: string
  /** A chip send: it never consumed the draft, so nothing is handed back. */
  override: boolean
  sendId: string
  slot: string
  hostProof?: HostSendProof
  /** Ask the gateway to put this send into the running turn (`sendTurn`'s
   *  `steer`). Decided when the send is made, so a turn that ends while it is
   *  in flight does not change what the person pressed. */
  steer: boolean
}

/** Rows per page of the bounded poll — the slot-detail handler's own default,
 *  so an embed asks for exactly what an unqualified read would have returned
 *  had it been bounded. Exported for tests. */
export const EMBED_PAGE_LIMIT = 200
/** The handler clamps `limit` here; a wider ask is silently this. */
export const EMBED_PAGE_LIMIT_MAX = 500
/** Poll cadence while the slot runs (see the query's `refetchInterval`). */
const RUNNING_POLL_MS = 1000
/** The send-time pin waits for the optimistic row to render, as ChatPane's does. */
const SCROLL_AFTER_SEND_MS = 100
/** How long a streaming reply must stay unchanged before the working indicator
 *  takes over from the reply's own caret. The tail only grows once per poll,
 *  so the window spans two polls: one slow read must not flash the indicator
 *  under a reply that is still arriving. */
export const EMBED_STREAM_IDLE_MS = RUNNING_POLL_MS * 2 + 500
/** How long the poll may keep failing, measured from the first failure of the
 *  current run of failed reads (see `embedOutageMs`), before the page on screen
 *  is reported as stale. Shorter outages stay silent so a single dropped poll
 *  does not flash a notice. Exported for tests. */
export const EMBED_STALL_MS = 10_000
/** Ceiling of the failing poll's back-off. Exported for tests. */
export const EMBED_STALL_POLL_MAX_MS = 30_000
/** How long reads may answer 404 in a row before the poll stops for good. A
 *  restarted gateway answers 404 for an open tab until it restores it, one tab
 *  at a time (about 10 s for 130 tabs, plus a pause of up to 10 s after a
 *  crash), so the poll re-checks on its back-off through this window: about
 *  five reads past the stall. shortcut: a restore slower than this still stops
 *  the poll until a push read, Reconnect or a send; a loading answer from the
 *  slot read would remove the window. Exported for tests. */
export const EMBED_MISSING_RECHECK_MS = 120_000
/** Backstop poll while the host's push channel is up and reads succeed: a
 *  change the channel failed to signal still shows within this long. Exported
 *  for tests. */
export const EMBED_PUSH_BACKSTOP_RUNNING_MS = 5000
export const EMBED_PUSH_BACKSTOP_IDLE_MS = 15_000
/** Least time between two push-triggered reads, so a streamed reply's chunks
 *  re-read the slot a few times a second rather than once per chunk. Exported
 *  for tests. */
export const EMBED_PUSH_MIN_GAP_MS = 250

interface PollState {
  status: string
  data?: { running?: boolean }
  error?: unknown
  dataUpdatedAt: number
  errorUpdatedAt: number
}

/** Where the current run of failed reads began, per query key. Keyed on the
 *  last success it follows, so a success starts a fresh run. */
type FailureRuns = Map<string, { after: number; since: number }>

/** How long the current run of failed reads has lasted, in ms; 0 while the
 *  read is healthy. Measured from the run's FIRST failure, not from the last
 *  success: a key that never succeeded has no success time at all, and a tab
 *  that was hidden (the poll pauses there) carries a success time from before
 *  it was hidden, so either would read one dropped request as a long outage.
 *  Exported for tests. */
export function embedOutageMs(runs: FailureRuns, key: string, state: PollState): number {
  if (state.status !== 'error') {
    runs.delete(key)
    return 0
  }
  let run = runs.get(key)
  if (!run || run.after !== state.dataUpdatedAt) {
    run = { after: state.dataUpdatedAt, since: state.errorUpdatedAt }
    runs.set(key, run)
  }
  return state.errorUpdatedAt - run.since
}

/** `embedOutageMs` for `onStatus` only, on its own runs: a retry of a key with no
 *  data runs as `pending`, which keeps the run here and ends the poll's. Exported for tests. */
export function embedStatusOutageMs(runs: FailureRuns, key: string, state: PollState): number {
  const run = state.status === 'pending' ? runs.get(key) : undefined
  return run ? state.errorUpdatedAt - run.since : embedOutageMs(runs, key, state)
}

/** How long the reads have answered 404 in a row, in ms: the poll's stop
 *  clock. The run starts at the first 404, so an earlier outage of another
 *  kind does not count toward it, ends on any other failure or a success, and
 *  survives the `pending` of a retry of a key with no data. Exported for tests. */
export function embedMissingOutageMs(runs: FailureRuns, key: string, state: PollState): number {
  if (state.status === 'error' && !isMissingSlotError(state.error)) {
    runs.delete(key)
    return 0
  }
  return embedStatusOutageMs(runs, key, state)
}

/** The slot's reads have answered 404 for the stall window
 *  (`embedMissingOutageMs`); with a page held, `gone` is reported by then.
 *  From here the poll only re-checks it slowly (`embedPollInterval`); any
 *  other read that succeeds ends the error state and the cadence with it. */
function embedSlotMissing(state: PollState, outage: number): boolean {
  return state.status === 'error' && outage >= EMBED_STALL_MS && isMissingSlotError(state.error)
}

/** Next poll delay, or `false` once the slot has stayed missing
 *  (`embedSlotMissing`) for EMBED_MISSING_RECHECK_MS; until then a missing
 *  slot backs off on its 404 run.
 *  A healthy poll runs at the running/idle cadence, or at the backstop cadence
 *  while `pushed` (the host's push channel is up). A failing one ignores
 *  `pushed`: it keeps the running/idle cadence until the outage reaches
 *  EMBED_STALL_MS (so the stall is noticed on time), then waits as long as the
 *  outage has lasted, up to the ceiling, so a dead endpoint is not hit every
 *  second forever. Exported for tests. */
export function embedPollInterval(
  state: PollState,
  outage: number,
  pushed = false,
  missingOutage = outage,
): number | false {
  const running = state.data?.running
  if (pushed && state.status !== 'error') {
    return running ? EMBED_PUSH_BACKSTOP_RUNNING_MS : EMBED_PUSH_BACKSTOP_IDLE_MS
  }
  const base = running ? RUNNING_POLL_MS : 5000
  if (embedSlotMissing(state, missingOutage)) {
    if (missingOutage >= EMBED_MISSING_RECHECK_MS) return false
    return Math.min(EMBED_STALL_POLL_MAX_MS, Math.max(base, missingOutage))
  }
  if (state.status !== 'error' || outage < EMBED_STALL_MS) return base
  return Math.min(EMBED_STALL_POLL_MAX_MS, Math.max(base, outage))
}

function ChatEmbed({
  slotKey,
  agent,
  placeholder,
  frameless,
  startAtBottom,
  onSend,
  aboveComposer,
  composerMaxHeight,
  onFileOpen,
  onArtifactOpen,
  hide,
  renderers,
  proseFences,
  onRead,
  onStatus,
}: ChatEmbedProps) {
  const api = useAppApi()
  const hidden = (key: ChatEmbedHideKey) => hide?.includes(key) === true
  // Keyed on the tags, not the array, so a host that passes a fresh literal
  // each render does not redraw every code block.
  const proseKey = (proseFences ?? []).join('\n')
  const proseFenceTags = useMemo(() => proseFenceSet(proseKey ? proseKey.split('\n') : []), [proseKey])
  // The parking scope for receipts that outlive this instance: this app's
  // embeds for this slot (see embedSendRecovery).
  const appInfo = useAppInfo()
  const appName = appInfo.name
  // A host that predates the flag leaves it unset: visible.
  const hostActive = appInfo.active !== false
  // Every request this embed makes goes through its transport: today the
  // dashboard `/api` routes over the app's scoped client (`appKitTransport`).
  const transport = useAppKitTransport<ChatSlotData>(api, appName, agent)
  const { stop: stopSlot, approve: approveSlot } = transport
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const lastHashRef = useRef('')
  // The transcript is ChatMessageList's virtualized mount: it owns the scroller
  // and, in startAtBottom mode, the stick-to-bottom follow (the same
  // FollowController semantics as ChatPane and the main chat — re-pin on growth
  // AND collapse, released only by a genuine user scroll up). A top-anchored
  // embed opens at the top and is never pinned; it keeps its own contract
  // below — a deliberate smooth scroll to each NEW MESSAGE regardless of
  // position.
  const listRef = useRef<VirtualTranscriptHandle | null>(null)
  const transcriptScrollerRef = useRef<HTMLDivElement | null>(null)
  const [isAtBottom, setIsAtBottom] = useState(true)
  const scrollToBottom = useCallback(() => { listRef.current?.scrollToBottom() }, [])

  // The bounded window: newest `limit` rows. "Load earlier" widens it by a
  // page. The widening is remembered against the slot it was made for, so a
  // new slot is back at one page on its very first read — no effect-timed
  // reset that would let one wide read of the new slot slip out first.
  const [widened, setWidened] = useState<{ slot: string; limit: number } | null>(null)
  const limit = widened?.slot === slotKey ? widened.limit : EMBED_PAGE_LIMIT

  // An embed is as long-lived as a ChatPane, so a one-shot read would leave it
  // on the old size after the user changes the setting elsewhere (ChatPane.tsx
  // follows the same `mc-config-changed`/`focus` reload).
  // "Show pasted text in full" and "Paste code as a code block" follow the
  // same reload, so a changed setting applies to the next paste without a
  // remount.
  const [messageFontSize, setMessageFontSize] = useState(() => loadChatConfig().messageFontSize)
  const [showFullPastes, setShowFullPastes] = useState(() => loadChatConfig().showFullPastes)
  const [fencePastedCode, setFencePastedCode] = useState(() => loadChatConfig().fencePastedCode)
  useEffect(() => {
    const reload = () => {
      const cfg = loadChatConfig()
      setMessageFontSize(cfg.messageFontSize)
      setShowFullPastes(cfg.showFullPastes)
      setFencePastedCode(cfg.fencePastedCode)
    }
    window.addEventListener('focus', reload)
    window.addEventListener('mc-config-changed', reload)
    return () => { window.removeEventListener('focus', reload); window.removeEventListener('mc-config-changed', reload) }
  }, [])

  // One failure-run record per query key, shared by the poll cadence and the
  // stall notice so both measure the same outage.
  const failureRunsRef = useRef<FailureRuns>(new Map())
  // The stop clock's own runs (embedMissingOutageMs), so it never moves the cadence.
  const missingRunsRef = useRef<FailureRuns>(new Map())
  // The status's own runs (embedStatusOutageMs), so `onStatus` never moves the poll.
  const statusRunsRef = useRef<FailureRuns>(new Map())
  const queryClient = useQueryClient()
  // The host's push channel (slotPush.ts). The poll cadence asks it at each
  // tick whether it signals THIS slot now, so a slot that changes hands, or is
  // listed only after mount, is judged by its owner at that moment. The state
  // only re-renders on a connection change, so the cadence moves at once then.
  const slotPush = useSlotPush()
  const [, setPushLive] = useState(() => slotPush?.connected(slotKey) ?? false)
  const { data: slotData, refetch, isPlaceholderData, isError, isFetching, isFetchedAfterMount, status, dataUpdatedAt, errorUpdatedAt } = useQuery({
    queryKey: ['app-sdk-embed', slotKey, limit],
    // Incremental: the transport folds the read onto the page held (see
    // embedIncrementalRead), so only the rows after it come back.
    queryFn: ({ queryKey }) => {
      const [, key, lim] = queryKey as [string, string, number]
      return transport.readPage(key, lim, queryClient.getQueryData<ChatSlotData>(queryKey))
    },
    // A wider page replaces the narrower one on arrival; until then the rows
    // already on screen stay put instead of blinking through an empty list.
    // Same slot only: a slot change must not paint the previous slot's rows
    // under the new slot's header while its first read is in flight.
    placeholderData: (prev, prevQuery) =>
      prevQuery && (prevQuery.queryKey as unknown[])[1] === slotKey ? prev : undefined,
    refetchInterval: (query) => {
      const key = `${String(query.queryKey[1])}:${String(query.queryKey[2])}`
      return embedPollInterval(
        query.state,
        embedOutageMs(failureRunsRef.current, key, query.state),
        slotPush?.connected(slotKey) ?? false,
        embedMissingOutageMs(missingRunsRef.current, key, query.state),
      )
    },
  })

  // Push-triggered reads. A signal re-reads now; signals that arrive while a
  // read is in flight collapse into one trailing read, spaced at least
  // EMBED_PUSH_MIN_GAP_MS after the last. `cancelRefetch: false` joins a read
  // already in flight instead of aborting it, so a fast stream cannot starve
  // every read. Each connect (reconnects included) re-reads once: a change made
  // while the channel was down was never signalled. Attaching to a channel
  // that is already up re-reads a cached page too, because frames that came
  // while this embed was unmounted refreshed nothing. While the page or the
  // host tab is hidden no push read is sent: signals only mark one read
  // pending, and it is sent once both are visible. The poll pauses only for a
  // hidden page; an inactive host tab keeps its cadence.
  const refetchRef = useRef(refetch)
  refetchRef.current = refetch
  const limitRef = useRef(limit)
  limitRef.current = limit
  const hostActiveRef = useRef(hostActive)
  hostActiveRef.current = hostActive
  const flushHiddenRef = useRef<() => void>(() => {})
  useEffect(() => {
    if (!slotPush) { setPushLive(false); return }
    setPushLive(slotPush.connected(slotKey))
    let disposed = false
    let inFlight = false
    let dirty = false
    let pending = false
    let lastAt = 0
    let timer: ReturnType<typeof setTimeout> | undefined
    const queryState = () => queryClient.getQueryState<ChatSlotData>(['app-sdk-embed', slotKey, limitRef.current])
    const visible = () => hostActiveRef.current && focusManager.isFocused()
    // A failing read is the poll's to retry, on its backing-off cadence: a
    // push read would hit the failing endpoint every gap while frames keep
    // coming. The signal is dropped, not held: the poll's next good read
    // already carries the change. A missing slot's poll only re-checks it
    // slowly, then stops, so its signals and reconnects still read: that is
    // how a slot that answers again comes back at once.
    const failing = () => {
      const state = queryState()
      if (state?.status !== 'error') return false
      const outage = embedMissingOutageMs(missingRunsRef.current, `${slotKey}:${limitRef.current}`, state)
      return !embedSlotMissing(state, outage)
    }
    const run = () => {
      timer = undefined
      if (disposed) return
      if (failing()) return
      if (!visible()) { pending = true; return }
      // A read this loop did not start (a poll) may be in flight. Joining it
      // reuses a request sent before the change, so one more read follows.
      if (queryState()?.fetchStatus === 'fetching') dirty = true
      inFlight = true
      lastAt = Date.now()
      void refetchRef.current({ cancelRefetch: false }).finally(() => {
        inFlight = false
        if (dirty && !disposed) { dirty = false; schedule() }
      })
    }
    const schedule = () => {
      if (failing()) return
      if (!visible()) { pending = true; return }
      if (inFlight) { dirty = true; return }
      if (timer !== undefined) return
      timer = setTimeout(run, Math.max(0, lastAt + EMBED_PUSH_MIN_GAP_MS - Date.now()))
    }
    const flushHidden = () => {
      if (disposed || !pending || !visible()) return
      pending = false
      schedule()
    }
    flushHiddenRef.current = flushHidden
    const unfocus = focusManager.subscribe(flushHidden)
    const unwatch = slotPush.watch(slotKey, {
      onChange: schedule,
      onConnection: (up) => {
        setPushLive(up)
        if (up) schedule()
      },
    })
    // A cached page with no read under way: re-read it. A first read in
    // flight was sent at mount, after anything this embed missed.
    const held = queryState()
    if (slotPush.connected(slotKey) && held?.dataUpdatedAt && held.fetchStatus !== 'fetching') schedule()
    return () => {
      disposed = true
      if (timer !== undefined) clearTimeout(timer)
      unwatch()
      unfocus()
      if (flushHiddenRef.current === flushHidden) flushHiddenRef.current = () => {}
    }
  }, [slotPush, slotKey, queryClient])
  // The host tab coming back sends the read held while it was hidden.
  useEffect(() => { if (hostActive) flushHiddenRef.current() }, [hostActive])

  // A failed read moves only `errorUpdatedAt`, and a placeholder is not a read
  // of its key. Keyed on the read, so a fresh host callback hears it once.
  const readAt = !isPlaceholderData && slotData ? dataUpdatedAt : 0
  const readRunning = readAt > 0 && slotData?.running === true
  const onReadRef = useRef(onRead)
  onReadRef.current = onRead
  const reportedReadRef = useRef('')
  useEffect(() => {
    if (!readAt) return
    const id = [slotKey, limit, readAt].join('\u0000')
    if (reportedReadRef.current === id) return
    reportedReadRef.current = id
    onReadRef.current?.({ at: readAt, running: readRunning })
  }, [slotKey, limit, readAt, readRunning])

  // The last SETTLED page for this slot. A placeholder covers the in-flight
  // window of a widen, but a REJECTED widen leaves the wider key with no data
  // at all — and the transcript must not blank on a failed history fetch. The
  // settled page stays on screen and the bar shows the failure with a retry.
  const settledRef = useRef<{ slot: string; data: ChatSlotData } | null>(null)
  if (slotData && !isPlaceholderData) settledRef.current = { slot: slotKey, data: slotData }
  const settled = settledRef.current?.slot === slotKey ? settledRef.current.data : undefined
  const shown = slotData ?? settled

  // The widen failed: the wider read errored and the rows on screen are still
  // the narrower page. An ambient poll error on a settled page (nothing being
  // widened) is not the bar's to report.
  const widenFailed = isError && limit > EMBED_PAGE_LIMIT && slotData == null && settled != null
  // The poll on the page shown has kept failing for EMBED_STALL_MS, counted
  // from the first failure of the run (gateway restart, deleted session, lost
  // permission). The page is then a stale snapshot: its `running` says nothing
  // about now, so it is not shown as running, and the notice above the
  // composer says so.
  const outage = embedOutageMs(failureRunsRef.current, `${slotKey}:${limit}`, { status, data: slotData, dataUpdatedAt, errorUpdatedAt })
  const stalled = isError && slotData != null && !widenFailed && outage >= EMBED_STALL_MS
  // Reconnect is the same read the poll makes, issued now. While a read is in
  // flight the button is busy, so a click visibly does something; a click
  // whose read fails remounts the notice so its alert is announced again
  // instead of the screen staying exactly as it was.
  const [reconnectFailures, setReconnectFailures] = useState(0)
  const reconnect = useCallback(async () => {
    const result = await refetch()
    if (result.isError) setReconnectFailures((n) => n + 1)
  }, [refetch])

  const serverMessages = shown?.messages ?? EMPTY_MESSAGES
  useEmbedSlotRead(slotKey, serverMessages, dataUpdatedAt, hostActive, transcriptScrollerRef)

  const running = !stalled && (shown?.running ?? false)
  // A stale page's half-written reply must not keep its live caret: render
  // the tail as a settled row while the poll is stalled.
  const listMessages = useMemo(() => {
    const last = serverMessages[serverMessages.length - 1]
    if (!stalled || last?.role !== 'streaming') return serverMessages
    return [...serverMessages.slice(0, -1), { ...last, role: 'assistant' }]
  }, [serverMessages, stalled])
  // A wait only Sessions can answer: the read's flag (nothing drawn here), or
  // an MCP server's question still open, drawn read-only, while its turn runs.
  // The flag counts that question too; when it is the only wait and it is drawn
  // here, the question's own copy is kept.
  const questionWait = running && serverMessages.some(m => m.role === 'elicitation' && !m.meta?.resolved)
  const fullChatWait = !stalled && shown?.needs_full_chat === true
    && !(questionWait && shown?.full_chat_question_only === true)
  const title = shown?.title ?? ''
  // No page yet for this slot and no failure: the title is still unknown.
  const titlePending = shown == null && !isError
  // Only a loaded page with no history, here or beyond the page, is new.
  const isFresh = shown != null && serverMessages.length === 0 && !shown.has_more
  const headerTitle = title
    || (titlePending ? i18nT('appSdk.chatEmbed.loading_session_title')
      : isFresh ? i18nT('appSdk.chatEmbed.untitled_session_title')
        : i18nT('appSdk.chatEmbed.untitled_existing_session_title'))
  // Queued sends, through the same hydration and split the dashboard panes
  // use, so a sub-agent delivery or a recovery continuation never shows as a
  // user card here either. Read-only: the embed offers no cancel/edit, so it
  // adds no write path; the cards retire when the drain lands the row.
  const queueRaw = shown?.queue

  // The just-sent message, shown at once. Without it the composer cleared and
  // the message was missing until the next poll — up to 5 s at the idle
  // cadence. It is shown where the server's copy will appear, so it never
  // jumps: an idle slot gets a user row at the transcript's end, and a slot
  // that is busy at send time gets a queued card in the queue strip (the send
  // will queue behind the running turn). It is held until the poll shows THIS
  // send: its own user row by `sendId` (`isOwnUserRow`), or its queue entry
  // by the `queue_id` a `queued` receipt names; that copy replaces it. Waiting on the poll rather than on the send
  // settling keeps it correct whether the receipt comes back before or after
  // the row is persisted. A send that fails or cannot be confirmed drops it
  // (`deliver` below): its text goes back to the composer, and two copies
  // would invite a duplicate resend.
  // One record PER SEND, oldest first: a second send made before the poll
  // shows the first must not erase the first's copy.
  const [pending, setPending] = useState<PendingSend[]>([])
  const pendingHere = useMemo(() => pending.filter(p => p.slot === slotKey), [pending, slotKey])
  // Latched: once the server's copy has been seen, the optimistic copy stays
  // hidden even if that copy later leaves the poll (a queue entry cancelled
  // from another surface, a row scrolled out of the bounded page) -- else it
  // would come back as a message that is not there.
  const ackedNowIds = useMemo(
    () => pendingHere.filter(p => !p.seen && isPendingAcked(p, serverMessages, queueRaw)).map(p => p.sendId),
    [pendingHere, serverMessages, queueRaw],
  )
  const ackedKey = ackedNowIds.join(',')
  useEffect(() => {
    if (!ackedKey) return
    const ids = new Set(ackedKey.split(','))
    setPending(list => list.map(p => (ids.has(p.sendId) ? { ...p, seen: true } : p)))
  }, [ackedKey])
  // A seen record is kept only while its server queue entry is still on
  // screen, so that entry can keep the card's key; after that it is done.
  const queueIds = useMemo(
    () => new Set((Array.isArray(queueRaw) ? queueRaw : [])
      .map(q => (q as { id?: unknown } | null)?.id)
      .filter((x): x is string => typeof x === 'string')),
    [queueRaw],
  )
  const doneKey = pendingHere
    .filter(p => p.seen && !(p.asQueued && p.queueId != null && queueIds.has(p.queueId)))
    .map(p => p.sendId).join(',')
  useEffect(() => {
    if (!doneKey) return
    const ids = new Set(doneKey.split(','))
    setPending(list => list.filter(p => !ids.has(p.sendId)))
  }, [doneKey])
  const isShown = useCallback(
    (p: PendingSend) => !p.seen && !ackedNowIds.includes(p.sendId),
    [ackedNowIds],
  )
  const messages = useMemo(() => {
    const rows = pendingHere.filter(p => !p.asQueued && isShown(p)).map(p => p.row)
    return rows.length ? [...listMessages, ...rows] : listMessages
  }, [listMessages, pendingHere, isShown])
  const { queuedMessages, systemDeliveryCount } = useMemo(() => {
    const entries = normalizeQueueEntries(queueRaw)
    for (const p of pendingHere) {
      if (!p.asQueued) continue
      // One card for this send from first paint to drain: the server's entry,
      // once it arrives, takes over the optimistic card's key (QueueStack keys
      // by `queueId`), so the card stays put instead of animating out while a
      // second one animates in.
      const key = `optimistic-${p.sendId}`
      const i = p.queueId ? entries.findIndex(e => e.queueId === p.queueId) : -1
      if (i >= 0) entries[i] = { ...entries[i], queueId: key }
      else if (isShown(p)) entries.push({ content: p.text, queueId: key, ts: p.row.ts ?? '', sendId: p.sendId })
    }
    return splitPaneMessages(hydrateQueuedBubbles([], entries))
  }, [queueRaw, pendingHere, isShown])
  // No page at all and the read failed: the transcript is unavailable, which is
  // not the same thing as an empty session — say so, with the retry.
  const loadFailed = isError && shown == null
  const widening = isPlaceholderData && !isError
  const canWiden = ((shown?.has_more ?? false) && limit < EMBED_PAGE_LIMIT_MAX) || widenFailed
  const widen = useCallback(() => setWidened((w) => {
    const current = w?.slot === slotKey ? w.limit : EMBED_PAGE_LIMIT
    return { slot: slotKey, limit: Math.min(current + EMBED_PAGE_LIMIT, EMBED_PAGE_LIMIT_MAX) }
  }), [slotKey])
  // Retry re-issues the read at the limit that failed rather than widening again.
  const retryWiden = useCallback(() => { void refetch() }, [refetch])

  /** Derived from the same helper the main chat and side panel use, so "options only
   *  after the answer settles" and "a later user message clears them" behave identically
   *  here too — an agent's follow-up choices should never be silently dropped just
   *  because the surface embedding them is thinner. */
  /** The slot's pending ask_question card, read through the slot's own question
   *  route (see EmbedQuestionCard). While one is up the follow-up chips stand
   *  down, as on every other surface. */
  const { pending: pendingQuestion, loadFailed: questionLoadFailed } = useEmbedPendingQuestion(transport.questions, slotKey, running)
  const { followUpOptions: offeredOptions, followUpMulti, followUpSourceKey, followUpNotes: offeredNotes } = useMemo(
    () => deriveFollowUpOptions(messages, running, !!pendingQuestion),
    [messages, running, pendingQuestion]
  )
  // A note chip's pick spends the whole offer, as a sent reply does.
  const noteChips = useEmbedNoteChips(transport.note, slotKey, followUpSourceKey)
  const followUpOptions = noteChips.spent ? NO_FOLLOW_UPS : offeredOptions
  const followUpNotes = noteChips.spent ? NO_FOLLOW_UPS : offeredNotes

  /** The composer's draft behaviour, owned by the chat SDK rather than by this file —
   *  see useComposerDraft's own docs. Picking a follow-up option edits the draft
   *  (matching every other surface) instead of sending immediately. The draft
   *  and its paste blocks start from the slot's stored ones (`embedSlotDraft`). */
  const [draftSeed] = useState(() => readSlotDraft(slotKey))
  const { draft, setDraft, textareaRef, picked, toggleOption, composition, submitOnEnter, isComposing } =
    useComposerDraft({ followUpOptions, multi: followUpMulti, sourceKey: followUpSourceKey, maxHeight: composerMaxHeight, initialDraft: draftSeed.text })

  /** What recent sends left behind on the transcript's tail, if anything:
   *  an `error` row for a send that never went out (the same role ChatPage and
   *  ChatPane append into their slot), or a `notice` row for one whose
   *  delivery could not be confirmed. The rows persist by app and slot beside
   *  the restored draft, while receipts landing after unmount are parked by
   *  `embedSendRecovery` until the next instance can apply them.
   *  One record PER SEND, oldest first: a drain can apply several at once, and
   *  each must keep its own id so its own proof of delivery can retire it
   *  (below). A slot's tails clear when the next COMPOSER submit on it starts --
   *  that submit consumes the draft the tails' restores wrote into, so the user has
   *  decided what to do with the handed-back text. An override send (a
   *  follow-up chip's own text) consumes nothing: its tails stay, so a late
   *  send's proof can still retire its notice and take the restored copy
   *  back instead of stranding it in the composer for a duplicate resend. */
  const [sendTails, setSendTails] = useState<SendTail[]>(() => readEmbedSendTails(appName, slotKey))
  const tailScopesRef = useRef(new Map<string, Set<string>>())
  const tailSnapshotsRef = useRef(new Map([
    [JSON.stringify([appName, slotKey]), JSON.stringify(sendTails.filter(tail => tail.slot === slotKey))],
  ]))
  const tailAppRef = useRef(appName)
  const tailReadScopeRef = useRef(JSON.stringify([appName, slotKey]))
  const tailMergedScopeRef = useRef(tailReadScopeRef.current)
  useEffect(() => {
    const scope = JSON.stringify([appName, slotKey])
    if (tailMergedScopeRef.current === scope) return
    tailMergedScopeRef.current = scope
    const stored = readEmbedSendTails(appName, slotKey)
    const appChanged = tailAppRef.current !== appName
    tailAppRef.current = appName
    // An app change drops the in-memory tails, so no slot visited before it may be written again.
    if (appChanged) {
      tailScopesRef.current.clear()
      tailSnapshotsRef.current.clear()
    }
    setSendTails(prev => {
      const seen = new Set(prev.filter(tail => tail.slot === slotKey).map(tail => tail.sendId))
      const added = stored.filter(tail => !seen.has(tail.sendId))
      const next = appChanged ? stored : added.length ? [...prev, ...added] : prev
      tailSnapshotsRef.current.set(scope, JSON.stringify(next.filter(tail => tail.slot === slotKey)))
      return next
    })
  }, [appName, slotKey])
  useEffect(() => {
    const readScope = JSON.stringify([appName, slotKey])
    if (tailReadScopeRef.current !== readScope) {
      tailReadScopeRef.current = readScope
      return
    }
    let slots = tailScopesRef.current.get(appName)
    if (!slots) {
      slots = new Set()
      tailScopesRef.current.set(appName, slots)
    }
    slots.add(slotKey)
    for (const tail of sendTails) if (tail.slot) slots.add(tail.slot)
    for (const slot of slots) {
      const tails = sendTails.filter(tail => tail.slot === slot)
      const scope = JSON.stringify([appName, slot])
      const snapshot = JSON.stringify(tails)
      if (tailSnapshotsRef.current.get(scope) === snapshot) continue
      writeEmbedSendTails(appName, slot, tails)
      tailSnapshotsRef.current.set(scope, snapshot)
    }
  }, [appName, slotKey, sendTails])
  const attachments = useEmbedAttachments(transport.upload, slotKey, hidden('attach'))
  const { restore: restoreFiles, removeFile } = attachments
  /** Set before every change the user makes to the draft (typing, a chip
   *  delete or expand, a picker insert), so the undo history records it even
   *  as the first edit after a slot switch, which it would otherwise take for
   *  the parent restoring that slot's draft (`useUndoHistory`). */
  const draftFromUserRef = useRef(false)
  // Only the person's own edits (this, the editor's `onEdit` and a recovered
  // send) say they are drafting: a slot switch restores a draft too.
  const [noteDraftEdit, draftHoldRefused] = useEmbedDraftPresence(slotKey, hostActive, draft)
  const setDraftFromUser = useCallback((value: string) => { draftFromUserRef.current = true; noteDraftEdit(); setDraft(value) }, [setDraft, noteDraftEdit])
  const { pickers, onFileSelect: onPickedFile, removeFile: removeChip, anchorRef: pickerAnchorRef } = useEmbedPickers({
    source: transport.pickers, slotKey, agent, draft, setDraft: setDraftFromUser, textareaRef, stage: attachments.stage, removeFile,
  })
  const { closePickers, openPickersForText } = pickers
  // A menu open on one session's text must not stay open over the next one's.
  useEffect(() => { closePickers() }, [slotKey, closePickers])
  // A settled tail stays visible while its restored text remains; when persistence dropped
  // that text, its marker keeps the calm line visible until composer submit clears it.
  const shownTails = useMemo(
    () => sendTails.filter(t => t.slot === slotKey && !t.hidden && !(t.settled && !(t.restoreDropped ? draft.trim() : calmLineHolds(t, draft)))),
    [sendTails, slotKey, draft],
  )
  const shownMessages = useMemo<ChatMessage[]>(
    () => shownTails.length === 0 ? messages : [...messages, ...shownTails.map(t => ({ role: t.role, content: t.content, cls: '' }))],
    [messages, shownTails],
  )
  // The status follows the raw state's last answered read, so a retry still out
  // (`pending`, or a widen's placeholder) is not opening.
  const readKey = `${slotKey}:${limit}`
  const readState = queryClient.getQueryState<ChatSlotData>(['app-sdk-embed', slotKey, limit])
  const lastError = useAnsweredReadError(readKey, readState)
  const statusLoadFailed = lastError != null && shown == null
  const statusWidenFailed = lastError != null && limit > EMBED_PAGE_LIMIT && (slotData == null || isPlaceholderData) && settled != null
  const statusOutage = onStatus && readState ? embedStatusOutageMs(statusRunsRef.current, readKey, readState) : 0
  // A 404 with no page is gone at once. A held page is gone once its active
  // query, including a failed widen, has answered 404 for the stall window.
  const gone = (statusLoadFailed || stalled || (statusWidenFailed && statusOutage >= EMBED_STALL_MS)) && isMissingSlotError(lastError)
  useEmbedStatus({
    onStatus, hostActive, gone,
    drawn: shown != null ? shownMessages : null,
    failed: statusLoadFailed ? i18nT('components.chatPane.history_load_failed') : null,
  })
  // Text for the transcript's one live region, the same decision ChatPage makes,
  // with one difference. The embed polls, and the server sends a `streaming`
  // row only while chunks are uncollapsed, so a reply that finishes between two
  // polls goes straight from the user's row to `assistant` and is never seen
  // streaming. The slot's `running` flag spans the whole turn, so its true ->
  // false edge is the landing the embed can always see. Both are read off the
  // page the server last sent, not off the stall's rewrite of it: a stalled
  // poll relabels a half-written reply as settled and drops `running`, and
  // reading those would announce the cut-off text as a finished answer.
  // Send-recovery rows (`shownTails`) are not part of this tail: the embed
  // speaks them through its own status region below, and reading them here too
  // would announce one failure twice.
  const embedTail = announcementTail(messages)
  const embedStreaming = serverMessages[serverMessages.length - 1]?.role === 'streaming' || (shown?.running ?? false)
  const embedApprovals = useMemo(() => pendingApprovalsOf(messages), [messages])
  const embedUserSpeaker = useUserRowSpeaker(embedTail?.meta ?? undefined, slotKey, embedTail?.content)
  // One poll can bring several rows; the messages and replies above the tail
  // are judged too. They are passed only from a page this embed read for the
  // key it shows since it mounted or switched slot, and not while its reads
  // fail: a cached or placeholder page is older than that read, and a stalled
  // poll relabels a half-written reply as settled.
  const embedPriorRows = useEmbedPriorRows(messages, slotKey)
  const embedRead = isFetchedAfterMount && !isError && !isPlaceholderData
  const { announcement, announceSent } = useTranscriptAnnouncement(embedTail, embedStreaming, undefined, slotKey, embedApprovals, messages.length, embedUserSpeaker, shown != null, embedRead ? embedPriorRows.rows : undefined, embedPriorRows.tailSupersedes)
  /** Latest rendered draft, for the async send path to read at settle time
   *  instead of a value closed over at render. */
  const draftRef = useRef(draft)
  draftRef.current = draft

  /** Long-paste collapse, the main chat's own (the chat-core Paste atom): a
   *  large paste becomes a `[ Paste #N · M lines ]` chip in the draft backed
   *  by a block here, the chip deletes and steps as one unit, a double-click
   *  (a tap on touch) expands it, and the send expands it on the wire. The blocks
   *  ride the `Composer` root (`pastes`). Respects the user's "Show pasted
   *  text in full" chat setting (`showFullPastes`, read above), as the main
   *  composer does. */
  const pastes = useComposerPastes(draftSeed.blocks)
  const noteCaret = useCallback(() => {}, [])
  const ime = useMemo(() => ({ isComposing }), [isComposing])
  const pasteEditor = usePasteTokens({
    value: draft, onChange: setDraftFromUser, pasteBlocks: pastes.blocks, onPasteBlocksChange: pastes.set, showFullPastes, fencePastedCode,
    inputRef: textareaRef as React.RefObject<HTMLTextAreaElement>, valueRef: draftRef, valueFromUserRef: draftFromUserRef,
    recordCaret: noteCaret, ime,
  })
  /** `draftRef` moves at once, so a recovery the same re-prop drains (below)
   *  merges onto the new slot's draft, not the old one's. */
  const { install: installPastes } = pastes
  const restoreSlotDraft = useCallback((stored: SlotDraft) => {
    draftRef.current = stored.text
    setDraft(stored.text)
    installPastes(stored.blocks)
  }, [setDraft, installPastes])
  const { flush: flushDraft, sync: syncDraft } = useEmbedSlotDraft({ slotKey, text: draft, blocks: pastes.blocks, seed: draftSeed, restore: restoreSlotDraft })
  useEffect(() => { if (hostActive) syncDraft() }, [hostActive, syncDraft])
  /** Undo/redo over the draft, the main composer's own (`useUndoHistory`).
   *  Each snapshot carries the paste blocks, so Cmd/Ctrl+Z after deleting a
   *  chip brings back its content and not just the token text, which would
   *  otherwise go out on the wire as a literal. */
  const pasteBlocksRef = useRef(pastes.blocks)
  pasteBlocksRef.current = pastes.blocks
  const notOptimizingRef = useRef(false)
  const embedControl = useCallback((): ComposerControl | null => {
    const el = textareaRef.current
    if (!el) return null
    return {
      focus: () => el.focus(),
      getRootElement: () => el,
      getSelection: () => ({ start: el.selectionStart, end: el.selectionEnd }),
      setSelection: (start, end = start, options) => { if (options?.focus) el.focus(); el.setSelectionRange(start, end) },
    }
  }, [textareaRef])
  const setDraftFromUndo = useCallback((value: string) => { noteDraftEdit(); setDraft(value) }, [setDraft, noteDraftEdit])
  const undo = useUndoHistory({
    value: draft, pasteBlocks: pastes.blocks, autoFocusKey: slotKey, composerControl: embedControl, pasteBlocksRef,
    valueFromUserRef: draftFromUserRef, optimizingRef: notOptimizingRef, onChange: setDraftFromUndo, onPasteBlocksChange: pastes.set,
    inputRef: textareaRef as React.RefObject<HTMLTextAreaElement>, ime,
  })
  const { onQuote, quoteFlight, endQuoteFlight } = useEmbedSelectionQuote({ slotKey, setDraft, syncDraft, endUndoBurst: undo.endUndoBurst, draftFromUserRef, noteDraftEdit, textareaRef })
  /** Markdown list continuation, the main composer's own: a new line on a
   *  list item continues it (the next number, the same bullet, an unchecked
   *  task box) and ends it on an empty item, and Backspace where an item's
   *  text begins removes its whole marker. It hooks the textarea's
   *  `beforeinput`, which every new-line path ends in (Shift+Enter, a phone's
   *  Return), so it needs the element itself: the editor gets one callback ref
   *  that feeds both this and the draft's own `textareaRef`. */
  const listContinuation = useTextareaListContinuation(pasteBlocksRef, ime, undo.endUndoBurst)
  const attachListContinuation = listContinuation.ref
  const setEditorRef = useCallback((el: HTMLTextAreaElement | null) => {
    textareaRef.current = el
    attachListContinuation(el)
  }, [textareaRef, attachListContinuation])
  // An "unconfirmed" notice answers the question "did it go out?". Proof is a
  // USER row for THIS send anywhere in the polled window, recognised by
  // identity ONLY: a row carrying this send's `meta.sendId` (or naming it in
  // a merged row's `meta.sendIds`). No positional gate: the poll is BOUNDED
  // (newest `EMBED_PAGE_LIMIT` rows, widened by "load earlier"), so the
  // window's length neither grows with a delivered send once the transcript
  // is past the limit nor stays put when a page is prepended -- only the id
  // is a stable signal, and it is sufficient because nothing else can carry
  // it. The server keeps the id on both paths a send can take -- persisted
  // directly on a dispatched send's row, carried through the queue entry onto the drained
  // row when the slot was busy (#8853) -- so a same-text resend or injection
  // can never be mistaken for it, and there is no text-matching fallback to
  // false-retire on. The one exception is a host `onSend` send whose host did
  // not forward `meta.sendId` (#22061), so no id reaches the wire: its text
  // arriving as a user row after the anchor row (`HostSendProof`, #21686)
  // turns its warning into a calm line and touches nothing else,
  // because text cannot say which send landed. Only the id proof also takes
  // back the text it handed back -- and only if the composer still holds exactly what
  // the restore produced; anything typed or edited since stays. Transcript
  // growth from anything else (a prior turn still streaming, a cron or
  // sub-agent injecting text into the slot, a same-text row under another id,
  // an older backend that drops `meta`) is NOT proof: the send may still be
  // undelivered, so the notice and the restored text both stay -- withdrawing
  // the text on unproven delivery would re-create the silent loss this surface
  // is being fixed for. An `error` tail is never retired here: nothing
  // arriving later makes a refused send less refused. Each notice is judged
  // against ITS OWN id and retired on its own -- two late sends drained
  // together stay two records, so proof of the first cannot be masked by the
  // second's recovery having landed after it, and taking the first's text back
  // rebuilds the composer around the second's (`retireSendTail`).
  useEffect(() => {
    // Server rows only: a pending optimistic row is this embed's own copy,
    // not proof. A host `onSend` send whose host dropped `meta.sendId` carries
    // no id to the server, so its proof is its text (`hostProof`, #21686) -- and text cannot say
    // which send landed, so that proof never touches the composer: the
    // warning becomes a calm line saying the message is in the conversation
    // and its text is kept, so the user sees why the text is still there.
    const slotTails = sendTails.filter(t => t.slot === slotKey)
    const proofs = slotTails
      .filter(t => t.role === 'notice' && !t.settled)
      .map(t => ({ t, by: sendTailProof(t, listMessages, slotKey) }))
      .filter(p => p.by != null)
    if (proofs.length === 0) return
    let tails = slotTails
    let draft = draftRef.current
    for (const { t, by } of proofs) {
      if (by === 'id' && t.restoreDropped) {
        const calm = i18nT('appSdk.chatEmbed.delivery_seen_text_kept') as string
        tails = tails.map(x => (x.sendId === t.sendId
          ? { ...x, content: calm, settled: true, restoreFiles: undefined }
          : x))
        for (const path of t.restoreFiles ?? []) removeFile(path)
        continue
      }
      if (by === 'text') {
        // Settled, not removed: its restore stays in the chain a later
        // id-proven retirement replays, so this send's text is never lost.
        // A chip send kept no text, so it has nothing to explain. Whether
        // the calm line still holds is read at render (`shownTails`).
        const calm = i18nT('appSdk.chatEmbed.delivery_seen_text_kept') as string
        tails = tails.map(x => (x.sendId === t.sendId
          ? { ...x, settled: true, ...(x.restore || x.restoreDropped ? { content: calm } : { hidden: true }) }
          : x))
        continue
      }
      const r = retireSendTail(tails, t.sendId, draft, mergeRecoveredDraft)
      tails = r.tails
      if (r.draft != null) draft = r.draft
      // The send's files were delivered with it: unstage the handed-back
      // copies still in the composer so they are not sent a second time.
      for (const path of t.restoreFiles ?? []) removeFile(path)
    }
    const judged = new Set(slotTails.map(tail => tail.sendId))
    const remaining = new Map(tails.map(tail => [tail.sendId, tail]))
    setSendTails(prev => prev.flatMap(tail => {
      if (tail.slot !== slotKey || !judged.has(tail.sendId)) return [tail]
      const next = remaining.get(tail.sendId)
      return next ? [next] : []
    }))
    if (draft !== draftRef.current) {
      draftRef.current = draft
      setDraft(draft)
    }
  }, [listMessages, slotKey, sendTails, setDraft, removeFile])

  // startAtBottom follow is owned by the virtualizer behind ChatMessageList.
  // Non-startAtBottom embeds keep the message-arrival smooth scroll: it fires
  // on NEW MESSAGES only (not on content growth) and deliberately scrolls
  // regardless of position — a top-anchored embed announcing each reply.
  // Keyed on the TAIL row's identity, not the row count: a "load earlier"
  // press prepends a page, which must not read as a new reply and yank the
  // reader away from the history they just asked for. The send-tail rows (a
  // failed or unconfirmed send, above) count as new messages here: they are
  // the one row that must never land below the fold unannounced, or a failed
  // send looks sent again.
  const tail = messages[messages.length - 1]
  const msgHash = `${(tail?.meta?.mid as string | undefined) ?? tail?.ts ?? ''}:${tail?.content?.length ?? 0}`
    + ':' + shownTails.map(t => t.role + t.content.length).join(',')
  useEffect(() => {
    if (startAtBottom) return
    if (msgHash === lastHashRef.current) return
    lastHashRef.current = msgHash
    listRef.current?.scrollToBottom('smooth')
  }, [msgHash, startAtBottom])

  /** Hand an undelivered message back to the composer. The user may have typed
   *  more since the send cleared it; `mergeRecoveredDraft` owns the rule for
   *  keeping both, for every recovery site in the app. The composer is a
   *  `<textarea>`, so the rule's paragraph break and the user's own line
   *  breaks are kept exactly. Returns the composer
   *  value before and after, so an "unconfirmed" restore can be undone later
   *  if delivery is proven and the user has not touched it since. */
  const { carry: carryPastes } = pastes
  const restoreIntoComposer = useCallback((text: string, sentPastes: readonly PasteBlock[] = []): { text: string; before: string; after: string } => {
    const before = draftRef.current
    // A send's collapsed pastes come back as chips, renumbered past any the
    // composer holds now (the panes' rule, `useComposerPastes().carry`); the
    // text then carries the renumbered tokens.
    const carried = sentPastes.length ? carryPastes(text, sentPastes) : null
    const after = carried ? mergeCarriedDraft(before, carried) : mergeRecoveredDraft(before, text)
    // Advance the ref eagerly: two restores in one tick (a drain of several
    // parked receipts) must each merge on top of the previous one, and the
    // render that would refresh the ref has not happened yet.
    draftRef.current = after
    setDraft(after)
    noteDraftEdit()
    return { text: carried ? carried.text : text, before, after }
  }, [setDraft, carryPastes, noteDraftEdit])

  /** Show a receipt's outcome on THIS embed: its own tail record appended
   *  (never replacing another send's), and the handed-back text merged into
   *  the composer (with the before/after an unconfirmed restore needs so
   *  proven delivery can take it back). One function for the live path and
   *  for a receipt drained after a remount, so the two cannot render the same
   *  outcome differently. */
  const applyRecovery = useCallback((rec: PendingEmbedRecovery) => {
    const restore = rec.restoreText == null ? undefined : restoreIntoComposer(rec.restoreText, rec.restorePastes)
    // Staged files ride back with the text, so a retry needs no new upload.
    if (rec.restoreFiles?.length) restoreFiles(rec.restoreFiles, rec.restoreResized)
    const slot = slotKeyRef.current
    setSendTails(prev => [...prev.filter(t => t.sendId !== rec.tail.sendId || t.slot !== slot), { ...rec.tail, slot, restore, restoreFiles: rec.restoreFiles }])
  }, [restoreIntoComposer, restoreFiles])

  /** Whether this instance is still mounted, and which slot it currently
   *  shows. A receipt is asynchronous: by the time it lands the host may have
   *  unmounted the embed (switched specs, closed a drawer) or re-propped it to
   *  another slot. Writing the recovery into a dead instance would lose the
   *  only copy of a refused send -- the server never took it, so no poll will
   *  ever show it -- and drop the "unconfirmed" warning for a late one. Such a
   *  receipt is parked by slot in `embedSendRecovery` and drained by the next
   *  embed mounted for that slot (below). */
  const mountedRef = useRef(true)
  const slotKeyRef = useRef(slotKey)
  slotKeyRef.current = slotKey
  useEffect(() => {
    mountedRef.current = true
    return () => { mountedRef.current = false }
  }, [])
  useEffect(() => {
    // Drain anything a previous instance parked for this slot -- every record,
    // oldest first, so two overlapping sends that both failed each get their
    // text back -- and keep listening: a receipt can land AFTER this instance
    // mounted (the user came back within the deadline) but be addressed by the
    // instance that sent it, which by then is unmounted and can only park it.
    // The subscription is keyed to the slot it was made for, and this instance
    // can be re-propped to another slot (or unmounted) before this effect's
    // cleanup runs: `slotKeyRef` advances during render, the unsubscribe only
    // on the passive flush. A receipt landing in that gap would fire the
    // still-live listener and drain slot A's only copy into the composer now
    // showing slot B, deleting it from A. So the drain re-checks, at call
    // time, that it is still the instance for THIS slot; otherwise the record
    // stays parked for the embed that actually shows the slot.
    const drain = () => {
      if (!mountedRef.current || slotKeyRef.current !== slotKey) return
      for (const rec of drainEmbedRecovery({ app: appName, slot: slotKey })) applyRecovery(rec)
    }
    drain()
    return subscribeEmbedRecovery({ app: appName, slot: slotKey }, drain)
  }, [appName, slotKey, applyRecovery])

  const wire = transport.send

  // Receipt semantics live in the chat-core transport: `sendTurn` owns the
  // abort deadline and the shared classification, reached here through the
  // app-sdk wire so the host app's `allowedApiPaths` grant still gates the
  // POST. This embed only decides how to REACT per status:
  // - `refused` / `transport-error`: nothing was sent. Say so on the
  //   transcript and hand the text back. The old path reported neither -- it
  //   swallowed the SSE stream's parse error as success and never consumed
  //   `sendMutation.isError`, so a failed send looked sent and the text was
  //   gone. (With the app-sdk wire, a rejected fetch is reported as
  //   `response-late`, not `transport-error`: one POST with no response cannot
  //   tell "never left" from "accepted, then the connection dropped", and the
  //   second means a resend runs the turn twice. The branch stays for the
  //   contract's sake; the wire does not currently produce it.)
  // - `response-late`: the deadline fired with no receipt either way. ChatPane
  //   leaves this alone because its optimistic bubble stays on screen; this
  //   embed drops its optimistic row (it has no failure state to put on it)
  //   and the composer has already cleared, so the user's text has NO
  //   visible copy left -- the case the transport contract
  //   names as the one a caller may recover. Hand the text back and say the
  //   delivery is unconfirmed (a notice, not a failure: the turn may well be
  //   running, and the poll will show it if so).
  // - `unknown`: a 2xx was received -- the server has the message and only
  //   the receipt was mangled. Restoring would invite a duplicate; do nothing.
  // - `dispatched` / `queued`: the server has the message. The optimistic row
  //   stays until the poll renders the server's copy by `sendId`.
  // A host-supplied `onSend` keeps its own endpoint and its rejection proves
  // nothing about delivery (a host may have posted and lost the answer), so
  // it is treated like `response-late`: unconfirmed, text handed back, never
  // reported as a failure.
  //
  // Only a composer submit has anything to hand back: an option send never
  // consumed the draft, so restoring the option label would CLOBBER a draft
  // the user can re-click the chip for any time (the same gate ChatPane and
  // ChatPage keep). The unconfirmed notice says so in its own words for a
  // chip send -- "tap the suggestion again" -- instead of claiming a restore that
  // did not happen.
  /** Where a send's outcome goes: onto this embed if it is still mounted and
   *  still showing the slot the send belonged to; otherwise parked by that
   *  slot for the next embed that shows it. Only a composer submit has text to
   *  hand back -- a chip send never consumed the draft. Shared by the receipt
   *  branches and `onError`, so a send that throws recovers like a refused one. */
  const deliverOutcome = useCallback((
    { files, resized, sentPastes, draftText, override, sendId, slot }: EmbedSendVars,
    tail: PendingEmbedRecovery['tail'],
  ) => {
    // The text is going back to the composer: drop this send's optimistic
    // row so the user never sees two copies of it.
    setPending(list => list.filter(p => p.sendId !== sendId))
    const rec: PendingEmbedRecovery = override
      ? { tail }
      : { tail, restoreText: draftText, ...(files.length ? { restoreFiles: files } : {}), ...(Object.keys(resized).length ? { restoreResized: resized } : {}), ...(sentPastes.length ? { restorePastes: sentPastes } : {}) }
    if (mountedRef.current && slotKeyRef.current === slot) applyRecovery(rec)
    else stashEmbedRecovery({ app: appName, slot }, rec)
  }, [applyRecovery, appName])

  const sendMutation = useMutation({
    // `msg` is the trimmed wire text; `draftText` is what the composer held,
    // whitespace and all -- a recovery must give back what the user typed, not
    // what the wire carried.
    mutationFn: async (vars: EmbedSendVars) => {
      const { msg, meta, override, sendId, slot, hostProof, steer } = vars
      const deliver = (tail: PendingEmbedRecovery['tail']) => deliverOutcome(vars, tail)
      // The copy is the core's (`receiptCopy.ts`, shared with SideChat): a
      // refusal FRAMED as a failed send rather than the server's bare sentence
      // -- the optimistic row is dropped first, leaving no bubble to anchor a raw reason to --
      // and "your text is back" only when the send consumed the draft (a chip
      // send never did).
      const fail = (reason?: string) => {
        deliver({ role: 'error', content: sendFailureCopy(reason, !override), sendId })
      }
      const unconfirmed = () => {
        deliver({ role: 'notice', content: deliveryUnconfirmedCopy(!override), sendId })
      }
      if (onSend) {
        try {
          // The id rides along so a host that forwards it gets the id proof
          // (`isOwnUserRow`) a default send has (#22061).
          await onSend(msg, { ...meta, sendId })
        } catch {
          // A rejection proves nothing either way. The id proof covers a host
          // that forwarded `meta.sendId`; for one that did not, the notice
          // also carries the text proof: its text arriving as a new row.
          deliver({ role: 'notice', content: deliveryUnconfirmedCopy(!override), sendId, hostProof })
        }
        return
      }
      const receipt = await sendTurn({ message: msg, slot, meta: { ...meta, sendId }, ...(steer ? { steer: true } : {}), wire })
      // `transport-error` is not handled: the app-sdk wire never yields it (a raw
      // rejection is indeterminate -> `response-late`), so a clause for it here
      // would be dead code kept for symmetry.
      if (receipt.status === 'queued') {
        // Queued behind a running turn: the server's copy will be a queue
        // card, so the optimistic copy moves there too (it already is one when
        // the slot was busy at send time) and waits for that entry by id.
        const queueId = typeof receipt.body.queue_id === 'string' ? receipt.body.queue_id : undefined
        setPending(list => list.map(p => (p.sendId === sendId ? { ...p, asQueued: true, queueId } : p)))
      }
      if (receipt.status === 'refused') fail(receipt.reason)
      if (receipt.status === 'response-late') unconfirmed()
    },
    // A send that threw instead of returning a receipt (only a bug in the send
    // path: `sendTurn` never rejects) recovers like a refused one: the
    // optimistic row goes, a composer submit's text comes back, and a failure
    // row says the message was not sent. Dropping only the row lost the text.
    onError: (_err, vars) => {
      deliverOutcome(vars, { role: 'error', content: sendFailureCopy(undefined, !vars.override), sendId: vars.sendId })
    },
    onSettled: () => { void refetch() },
  })

  const { rowRef: composerRowRef, armRefocus } = useEmbedSendRefocus(sendMutation.isPending, textareaRef)

  // What a send does while a turn runs: the person's busy-send choice for this
  // slot, the one the dashboard composer's split button writes, else the
  // Settings → Chat default (shipped as Steer). The embed is a dashboard page,
  // so its send is the person's own and the gateway steers it like the main
  // composer's. A steer the gateway cannot make (no live turn client, a turn
  // still waiting for admission, an app-token caller) comes back `queued`, and
  // the receipt branch moves the row to the queue strip. `auto` steers here,
  // as it does in the main composer when the Decisions seam is not offered: the
  // embed cannot ask whether it is. Two cases keep Queue: a host `onSend`,
  // which posts on its own endpoint and carries no steer flag, and a stop
  // under way, where the main composer falls back to a plain send too.
  const [busySendMode] = useBusySendMode(slotKey)
  const stopping = !!shown?.stopping || (shown?.stop_state != null && shown.stop_state !== 'idle')
  const steerWhileBusy = !onSend && running && !stopping && busySendMode !== 'queue'

  /** `override` carries the text a follow-up chip's send arrow supplies (double-click
   *  or the send segment); without it the draft is the source of truth. Every call
   *  site wraps this in an arrow, so a click event can never arrive here as the
   *  override — mirrors SideChat's send(). Guarded on `sendMutation.isPending` so a
   *  chip's send arrow (unlike the composer's own Send button) can't fire a second
   *  turn before the first settles. Only a composer submit owns the composer's
   *  text — an override send carries its own text, so clearing the draft here would
   *  throw away a draft the user has not sent yet — and, for the same reason, only
   *  a composer submit clears the send tails: their restores live in that draft,
   *  and an override send that wiped them would leave a late-accepted send's
   *  restored text with no proof path left to retire it. */
  const send = useCallback((override?: string) => {
    if (sendMutation.isPending) return
    // Staged files belong to the composer, so only a composer submit takes them;
    // a follow-up chip's override send carries its own text alone.
    const files = override == null ? attachments.files : []
    const blocks = override == null ? pastes.read() : []
    // A composer submit (Enter or Send) waits for uploads still in flight, so
    // a file pasted just before Enter is not left behind for the next message.
    if (override == null && attachments.uploading) return
    const draftText = override ?? draft
    const text = draftText.trim()
    if (!text && !files.length) return
    if (override == null) {
      setSendTails(prev => prev.filter(t => t.slot !== slotKey))
      setDraft('')
      closePickers()
      pastes.install([])
      armRefocus()
    }
    // A fresh id and the slot the send belongs to: the yardstick for "did the
    // poll show THIS send", and the address a receipt is delivered to if this
    // embed is gone by then.
    const sendId = mintSendId()
    // The main chat's send shape: image lines inline, other files as
    // `[attached_file N]` markers naming `meta.files`, and each live paste
    // token expanded on the wire with its block on `meta.pastes` (the side
    // table gets the same entry, so a dashboard view of this session folds it
    // back too). Folder tokens stay as typed (`keepFolderTokens`): this
    // surface has no project root, so a marker would name a path nothing
    // travels with -- exactly what the same text sent with nothing staged
    // carries.
    const turn = files.length || blocks.length
      ? buildOutgoingTurn({ text, files, pastes: blocks, keepFolderTokens: true }, 'send')
      : null
    const msg = turn ? turn.wire : text
    const sentPastes = turn?.pastes ?? []
    const meta: ChatEmbedSendMeta | undefined = turn?.meta.files || sentPastes.length
      ? { ...(turn?.meta.files ? { files: turn.meta.files } : {}), ...(sentPastes.length ? { pastes: sentPastes } : {}) }
      : undefined
    const resized = Object.fromEntries(files.filter(p => attachments.resizedInfo[p]).map(p => [p, attachments.resizedInfo[p]]))
    if (files.length) attachments.clear()
    storeSentPastes(turn?.storedPaste, sendId)
    // No `sendId` on the optimistic row's meta: it would read as this send's
    // own server row and falsely prove an unconfirmed notice delivered.
    const ts = new Date().toISOString()
    const before = new Set(serverMessages.filter(m => m.role === 'user').map(rowKey))
    // A host send's text proof needs a loaded page to anchor on; with none,
    // the send gets no text proof and an unconfirmed notice keeps its text.
    const hostBaseline = onSend ? hostProofBaseline(shown) : null
    setPending(list => [...list, {
      slot: slotKey,
      sendId,
      row: { role: 'user', content: msg, cls: 'user', ts, meta: { clientTs: ts, optimistic: true, ...(sentPastes.length ? { pastes: sentPastes } : {}) } },
      // A steer goes into the running turn, so its copy is a transcript row,
      // not a queue card. A steer the gateway demotes is moved to the queue
      // strip by the `queued` receipt.
      asQueued: running && !steerWhileBusy,
      viaHost: onSend != null,
      text: msg,
      before,
    }])
    // A bottom-anchored embed pins to its end on a send, as ChatPane does: a
    // reader who scrolled up sees the message they sent, and the follow is
    // re-armed for the reply. The force-pin goes through the
    // transcript's own handle, the one the jump-to-bottom button uses, and
    // Settings -> Chat can turn it off. A top-anchored embed already scrolls
    // to each new message (the effect above).
    if (startAtBottom && loadChatConfig().scrollOnSend) setTimeout(scrollToBottom, SCROLL_AFTER_SEND_MS)
    // Spoken at the send, as on ChatPage: a user row at the tail is also what a
    // still-running session looks like on first load.
    announceSent(msg)
    sendMutation.mutate({ msg, meta, files, resized, sentPastes, draftText, override: override != null, sendId, slot: slotKey, steer: steerWhileBusy, ...(hostBaseline ? { hostProof: { text: msg, slot: slotKey, ...hostBaseline } } : {}) })
  }, [draft, setDraft, sendMutation, slotKey, onSend, serverMessages, shown, running, steerWhileBusy, attachments, closePickers, pastes, armRefocus, announceSent, startAtBottom, scrollToBottom])

  const pickerLabel = attachments.uploading
    ? i18nT('appSdk.chatEmbed.uploading_files')
    : i18nT('components.chatInput.attach_files')

  // Stop sits where Send does while a turn runs and the draft is empty (a
  // draft mid-turn still sends, which steers or queues it), as in the main composer.
  const refetchNow = useCallback(() => { void refetch() }, [refetch])
  const serverTurn = typeof shown?.turn === 'number' ? `${shown.turn_gen ?? ''}:${shown.turn}` : undefined
  // The main chat's press protocol (chat-core/stop/useStopPress) over the
  // embed's scoped API. The embed learns turns from a poll, so it scopes the
  // press state to the turn, and it reads the backend's compaction decline.
  const sendStop = useCallback(
    (force: boolean) => stopSlot(slotKey, force).finally(refetchNow),
    [stopSlot, slotKey, refetchNow],
  )
  const { stopState, onStop, stopError, stopErrorDetail, stopDeclined } = useStopPress({
    slotKey, busy: running, serverStopState: shown?.stop_state, sendStop,
    turnScoped: true, turnKey: serverTurn, serverStopDeclined: shown?.stop_declined === true,
  })
  // Staged files count as a draft, as in the main composer's
  // `composerHasDraft`: Stop must not take the place of sending them. A file
  // still uploading counts too: it is staged only once it lands, and a press
  // in that gap would stop the turn instead of sending it. The held Send
  // stays disabled until the upload settles.
  // A hidden Stop leaves Send in place: an empty draft cannot send, and a
  // typed one steers or queues, exactly as it does beside a visible Stop.
  const showStop = !hidden('stop') && running && !draft.trim()
    && attachments.files.length === 0 && !attachments.uploading
  // Says what Stop does now, not "again": the warning also shows to a reader
  // who opened or returned to the embed after someone else's press.
  const stopResetHint = (
    <span className="text-[13px] leading-4 text-muted" data-testid="chat-embed-stop-hint">
      {i18nT('appSdk.chatEmbed.stop_restarts_session')}
    </span>
  )
  const { escaped: killingEscaped } = useStopEscapeHatch(stopState)
  // What the next press does, shown only while the Stop button is on screen
  // (a draft swaps it for Send, which steers or queues). It shows beside a failure
  // notice too: a press that never got an answer keeps `soft_pending`, so the
  // next press is a force stop, and its cost must be said before it is made.
  const pressHint = !showStop ? null
    : stopDeclined ? stopResetHint
    : stopState === 'killing' && killingEscaped ? (
      // An instruction, not a status line: the same press re-sends the force stop.
      <span className="text-[13px] leading-4 text-muted" data-testid="chat-embed-stop-hint">
        <span className="text-text">{i18nT('components.chatInput.click_again_to_force_stop')}</span>
        {' · '}
        {i18nT('components.chatInput.taking_longer_than_expected')}
      </span>
    ) : stopState === 'soft_pending' ? (
      // The cost sits beside the instruction, where the user decides,
      // not only in the button's tooltip: force stop drops queued work.
      <span className="text-[13px] leading-4 text-muted" data-testid="chat-embed-stop-hint">
        <span className="text-text">{i18nT('components.chatInput.click_again_to_force_stop')}</span>
        {' · '}
        {i18nT('components.chatInput.force_kill_discards_in_progress_work_and_queued')}
      </span>
    ) : null
  // One status while a stop is under way: the header says "Stopping" with the
  // footer, instead of "streaming". The placeholder stays neutral, so a narrow
  // embed does not say it three times.
  const stopUnderWay = running && (stopState !== 'idle' || !!shown?.stopping)
  // The footer says "Killing…" once the force stop runs; the header and the
  // placeholder follow it rather than keep saying "Stopping…".
  const stopLabel = stopState === 'killing' ? i18nT('components.chatInput.killing') : i18nT('components.chatInput.stopping')

  // Resolve a pending tool approval from inside the embed.
  //
  // Without this the group header rendered a dead "Approval needed" label with
  // no buttons: ChatMessageList only shows the Approve/Reject controls when an
  // onApprove handler is supplied, and the embed supplied none. An embedded
  // agent that hit a permission prompt was therefore unactionable and blocked
  // until the runner's timeout auto-rejected it.
  //
  // Routed through the SLOT approval endpoint, which is the only one that can
  // express all three decisions. /api/approvals/{id}/{action} accepts just
  // approve|reject, so mapping 'trust' onto it silently downgraded a Trust click
  // to a one-shot approve: the card said "Trusted" and the very next tool call
  // prompted again. POST /api/chat/slots/{slot}/approve carries the decision
  // verbatim, so trust sets the owner slot's policy.
  //
  // Every decide is bound to the card's row: it names the row's native target
  // (`origin: 'native'`, the request id and the row's `request_mid`), the form
  // the route resolves only while that very request is pending. The id alone
  // recurs, so a card left up for request A would decide a later request B that
  // took A's id. A row with no native target (no `mid`, or a row the coordinator
  // injected, which an app token never resolves) sends nothing and is refused
  // the way a retired request is, so the row rolls back to "no longer pending".
  //
  // Requires the host app to grant '/api/chat' in its allowedApiPaths.
  const decideRow = useCallback(
    (decision: string, meta: Record<string, unknown> | undefined) => {
      const target = permissionRowTarget(meta, slotKey)
      if (!target || target.origin !== 'native') return Promise.reject(noPendingApprovalError())
      return approveSlot(slotKey, decision, { id: target.id, mid: target.mid })
    },
    [approveSlot, slotKey],
  )
  const approveMutation = useMutation({
    mutationFn: ({ decision, meta }: { decision: string; meta?: Record<string, unknown> }) => decideRow(decision, meta),
    onSettled: () => { void refetch() },
  })

  // mutateAsync, not mutate: the returned promise carries a failed POST to the
  // approval row's rollback (CollapsibleToolGroup.submitDecision catches it and
  // restores the buttons). mutate() returns void, so a failed POST would leave
  // the row optimistically resolved while the agent stays parked on the
  // undelivered decision, with no retry path. The id comes from the row's own
  // meta (the target), so the list's id argument is not read.
  const approve = useCallback(
    (_approvalId: string, decision: string, meta?: Record<string, unknown>) => approveMutation.mutateAsync({ decision, meta }),
    [approveMutation],
  )

  // Batch resolver (Req 4.1-4.4): apply one decision to every pending approval
  // in a group. Each row goes through the SAME row-bound slot decide the single
  // path uses (`decideRow`, with the row's own meta, aligned 1:1 with the ids)
  // — Task 4 mandates the slot-scoped path for batches, never the bare
  // id-scoped one-shot resolve. Uses allSettled, NOT a fail-fast loop: a call
  // whose verdict changed between surfacing and resume (Req 4.3-4.4), or a row
  // with no target, is surfaced as an excluded rejection instead of aborting
  // the batch with earlier ids already approved. Rejects (so the row rolls
  // back) only if EVERY call failed; a partial success settles as resolved and
  // refetch reconciles the still-pending rows.
  const approveBatch = useCallback(
    async (approvalIds: string[], decision: string, metas?: Record<string, unknown>[]) => {
      const results = await Promise.allSettled(approvalIds.map((_id, i) => decideRow(decision, metas?.[i])))
      void refetch()
      const rejected = results.filter(r => r.status === 'rejected')
      if (rejected.length === approvalIds.length) throw (rejected[0] as PromiseRejectedResult).reason
      return results
    },
    [decideRow, refetch],
  )

  return (
    <div
      className={`flex flex-col h-full min-h-0 overflow-hidden ${frameless ? '' : 'border border-border rounded-lg bg-bg'}`}
      style={{ '--mc-message-font-size': `${messageFontSize}px` } as React.CSSProperties}
    >
      {!frameless && !hidden('header') && (
        <div className="flex items-center gap-2 px-3 py-2 border-b border-border bg-card shrink-0">
          {/* Muted while stalled: the idle accent would say the session is fine.
              Danger while a stop is under way, so the dot agrees with the
              "Stopping…"/"Killing…" caption beside it and the footer below
              instead of staying green as if the turn were working normally. */}
          <span data-testid="chat-embed-status-dot" className={`w-2 h-2 rounded-full shrink-0 ${stalled ? 'bg-muted' : stopUnderWay ? 'bg-danger animate-pulse' : running ? 'bg-ok animate-pulse' : 'bg-accent'}`} />
          {/* An untitled session reads a localized label (loading, new, or
              untitled), never the internal slot key; the key stays reachable
              on hover for whoever is debugging. */}
          <span
            className={`text-[13px] font-semibold truncate flex-1 ${titlePending ? 'text-muted' : 'text-text-strong'}`}
            title={slotKey}
            aria-busy={titlePending || undefined}
            data-testid="chat-embed-title"
          >
            {headerTitle}
          </span>
          {agent && <span className="text-[10px] font-mono text-muted">{agent}</span>}
          {running && <span className={`text-[10px] font-mono ${stopUnderWay ? 'text-danger' : 'text-ok'}`}>{stopUnderWay ? stopLabel : i18nT('appSdk.chatEmbed.streaming')}</span>}
        </div>
      )}

      {/* canTrust: this embed's approve routes through the slot approve
          endpoint (above), which records standing trust — the one mount
          allowed to offer the tier (#5434). */}
      {/* A host's own prose fences wrap like the built-in ones (`proseFences`). */}
      <ProseFencesContext.Provider value={proseFenceTags}>
        {/* A row's open state outlives its remount when a poll regroups the turn. */}
        <RowDisclosureProvider resetKey={slotKey}>
        <ChatMessageList
          ref={listRef}
          messages={shownMessages}
          liveThinking={running && !hidden('thinking') ? shown?.thinking : undefined}
          running={running}
          onApprove={approve}
          onApproveBatch={approveBatch}
          canTrust
          toolDetails={!hidden('toolDetails')}
          onFileOpen={onFileOpen}
          onArtifactOpen={onArtifactOpen}
          // A pending send disables the composer, so it could not take the quote's focus.
          onQuote={sendMutation.isPending ? undefined : onQuote}
          renderers={renderers}
          // No hand-off: staged files live only in the embed, so navigation to
          // the main chat would discard them.
          handOff={false}
          transcript={{
            sessionId: `embed:${slotKey}`,
            scrollerRef: transcriptScrollerRef,
            announcement,
            followOutput: !!startAtBottom,
            initialPlacement: startAtBottom ? 'bottom' : 'top',
            onAtBottomChange: setIsAtBottom,
            scrollerStyle: { paddingTop: 16, paddingBottom: 16, minHeight: 0 },
            // No hand-off: staged files live only in the embed, so navigation to
            // the main chat would discard them.
            earlier: { hasMore: canWiden, loading: widening, failed: widenFailed, onLoad: widenFailed ? retryWiden : widen, handOff: false },
            aboveRows: loadFailed ? (
              <div className="mx-4 my-3 flex items-start gap-2">
                <ErrorNotice className="flex-1" testId="chat-embed-load-error" message={i18nT('components.chatPane.history_load_failed')} />
                <button
                  type="button"
                  className="text-[12px] text-accent underline bg-transparent border-none cursor-pointer hover:text-accent-hover"
                  onClick={() => { void refetch() }}
                >
                  {i18nT('components.chatPane.retry')}
                </button>
              </div>
            ) : messages.length === 0 && !running && !titlePending ? (
              <div className="text-center text-muted text-[13px] py-10">{i18nT('appSdk.chatEmbed.session_ready_type_a_message_to_start')}</div>
            ) : undefined,
            // The main chat's working indicator (ChatFooter, shared with ChatPage
            // and ChatPane), after the last row, so a running turn reads as "the
            // reply is coming" where the reply will land. The poll carries the
            // stop phase but no compaction state, so the compaction branch never applies.
            belowRows: (
              <ChatFooter
                running={running}
                admissionQueued={!!shown?.admission_queued}
                stopping={shown?.stopping ?? false}
                stopState={stopState}
                state={running ? 'streaming' : ''}
                lastRole={tail?.role ?? ''}
                streamTick={tail?.role === 'streaming' ? (tail.content?.length ?? 0) : 0}
                streamIdleMs={EMBED_STREAM_IDLE_MS}
              />
            ),
          }}
        />
        </RowDisclosureProvider>
      </ProseFencesContext.Provider>
      {/* The send-tail row is announced visually by the new-message scroll;
          a screen-reader user would otherwise only notice the button
          re-enabling. A polite live region carries the same text. */}
      {/* Announce the NEWEST outcome only: re-reading every live tail would
          replay the first failure each time a second one lands. */}
      <div role="status" aria-live="polite" className="sr-only">{shownTails.length ? shownTails[shownTails.length - 1].content : ''}</div>

      {startAtBottom && (
        <div className="relative">
          <JumpToBottomButton visible={!isAtBottom && messages.length > 0} onClick={scrollToBottom} />
        </div>
      )}

      {/* No hand-off: staged files live only in the embed, so navigation to
          the main chat would discard them. */}
      {stalled && (
        <div className="shrink-0 mx-3 my-2 flex items-start gap-2">
          <ErrorNotice key={reconnectFailures} className="flex-1" testId="chat-embed-stalled" message={i18nT('appSdk.chatEmbed.connection_lost')} />
          <button
            type="button"
            className="text-[12px] text-accent underline bg-transparent border-none cursor-pointer hover:text-accent-hover disabled:cursor-default disabled:opacity-60"
            disabled={isFetching}
            aria-busy={isFetching}
            onClick={() => { void reconnect() }}
          >
            {i18nT('appSdk.chatEmbed.reconnect')}
          </button>
        </div>
      )}

      {aboveComposer && <div className="shrink-0">{aboveComposer}</div>}

      <EmbedQuestionCard
        key={slotKey}
        questions={transport.questions}
        slot={slotKey}
        pending={pendingQuestion}
        loadFailed={questionLoadFailed}
        onRestore={(slot, text, notice) => {
          // Same rule as a refused send: an embed that is gone (or now shows
          // another slot) parks the answer for the next embed of that slot.
          if (mountedRef.current && slotKeyRef.current === slot) { restoreIntoComposer(text); return true }
          stashEmbedRecovery({ app: appName, slot }, { tail: { role: 'error', content: notice, sendId: mintSendId() }, restoreText: text })
          return false
        }}
      />

      {/* Text only: a link would navigate away and discard staged files. */}
      {(fullChatWait || questionWait) && (
        <div
          role="status"
          data-testid="chat-embed-full-chat-notice"
          className="shrink-0 mx-3 my-2 flex items-start gap-2 rounded-md border border-warn/40 bg-warn-subtle px-3 py-2 text-[12px] text-text-strong"
        >
          <Info size={14} className="shrink-0 mt-px text-warn-text" aria-hidden="true" />
          <span>
            {fullChatWait
              ? i18nT('appSdk.chatEmbed.waits_on_full_chat', { page: i18nT('nav.sessions') })
              : i18nT('appSdk.chatEmbed.question_waits_on_full_chat', { page: i18nT('nav.sessions') })}
          </span>
        </div>
      )}

      {/* fuseBelow off: the embed's input row is a flat strip, not the
          dock's glass the front card slides under, so the stack stands as
          whole cards above it. */}
      {!hidden('queue') && (queuedMessages.length > 0 || systemDeliveryCount > 0) && (
        <div className="shrink-0 pt-1 pb-1" data-testid="chat-embed-queue">
          <SubagentDeliveryProgress count={systemDeliveryCount} />
          <QueueStack messages={queuedMessages} fuseBelow={false} />
        </div>
      )}

      {!hidden('followUps') && (followUpOptions.length > 0 || followUpNotes.length > 0) && (
        <div className={`shrink-0 px-3 ${frameless ? '' : 'bg-bg-accent'}`}>
          <FollowUpBar
            options={followUpOptions}
            picked={picked}
            onSelect={option => { noteDraftEdit(); toggleOption(option) }}
            onSend={text => send(text)}
            sourceKey={followUpSourceKey}
            actionScope={slotKey}
            notes={followUpNotes}
            onNote={noteChips.postNote}
          />
        </div>
      )}

      {attachments.notice && (
        <div className={`shrink-0 px-3 pt-2 ${frameless ? '' : 'border-t border-border bg-bg-accent'}`}>
          {/* No hand-off: staged attachments live only in the embed, so the
              hand-off's navigation would discard them. */}
          <ErrorNotice
            testId="chat-embed-attach-notice"
            message={attachments.notice}
            onDismiss={attachments.dismissNotice}
            dismissLabel={i18nT('app.dismiss')}
          />
        </div>
      )}
      {draftHoldRefused && (
        <div className={`shrink-0 px-3 pt-2 ${frameless ? '' : 'border-t border-border bg-bg-accent'}`}>
          {/* No hand-off: the composer draft and staged attachments live only in
              the embed, so the hand-off's navigation would discard them. */}
          <ErrorNotice impact="partial" testId="chat-embed-draft-hold-refused" message={i18nT('appSdk.chatEmbed.draft_hold_refused')} />
        </div>
      )}
      {attachments.files.length > 0 && (
        <div className="shrink-0">
          <FilePreviewStrip files={attachments.files} resizedInfo={attachments.resizedInfo} onRemove={removeChip} />
        </div>
      )}
      {/* What is on its way, from the moment it is picked: a chip only exists
          once the server returns a path, so without this a slow upload looked
          like nothing happened. */}
      {attachments.uploadingNames.length > 0 && (
        <div
          data-testid="chat-embed-uploading"
          className="shrink-0 flex items-center gap-2 px-3 pt-2 text-[12px] text-muted min-w-0"
        >
          <span role="status" className="flex items-center gap-2 min-w-0">
            <Loader2 size={14} className="animate-spin shrink-0" aria-hidden="true" />
            <span className="shrink-0">{i18nT('appSdk.chatEmbed.uploading_files')}</span>
            <span className="truncate" title={fmtList(attachments.uploadingNames)}>{fmtList(attachments.uploadingNames)}</span>
          </span>
          {/* The line unmounts with this button once the aborts settle, so a
              keyboard user's focus moves to the draft first, not to <body>. */}
          <button
            type="button"
            className="shrink-0 grid place-items-center size-5 rounded hover:bg-bg-hover"
            aria-label={i18nT('components.chatInput.cancel_uploading_name', { name: fmtList(attachments.uploadingNames) })}
            onClick={e => {
              if (document.activeElement === e.currentTarget) textareaRef.current?.focus()
              attachments.cancelUploads()
            }}
          >
            <X size={14} aria-hidden="true" />
          </button>
        </div>
      )}

      {/* The press hints describe the Stop button, so they show only while it
          is on screen; typing a draft swaps it for Send, which steers or queues. The
          strip carries the line the composer row would draw, so it reads as
          the top of the composer, not as the transcript's last row; under an
          attachment strip the line is already drawn above. */}
      {(stopError || pressHint) && (
        <div className={`shrink-0 px-3 pt-2 ${frameless ? '' : `${attachments.notice || attachments.files.length || attachments.uploadingNames.length ? '' : 'border-t border-border '}bg-bg-accent`}`}>
          {stopError && (
            // A failed press that leaves a next press with a cost (the reset
            // hatch, or a force stop that drops queued messages) is said
            // without its own "press Stop again": the hint below names what
            // the next press does, so one instruction remains (GPT round 6).
            // No hand-off: staged files live only in the embed, so navigation to the main chat would discard them.
            <ErrorNotice
              testId="chat-embed-stop-error"
              title={!pressHint && stopErrorDetail ? stopError : undefined}
              message={pressHint ? i18nT('appSdk.chatEmbed.stop_did_not_go_through') : (stopErrorDetail || stopError)}
              messagePlacement="below"
            />
          )}
          {pressHint && <div className={stopError ? 'pt-1' : ''}>{pressHint}</div>}
        </div>
      )}

      {/* A selection quote flies from the reply to the composer row. */}
      {quoteFlight && <FlyingQuote text={quoteFlight.text} from={quoteFlight.from} targetRef={composerRowRef} onComplete={endQuoteFlight} />}
      <Composer slotKey={slotKey} value={draft} onChange={setDraft} pastes={pastes} capabilities={EMBED_CAPABILITIES}>
        <div
          ref={composerRowRef}
          className={`flex items-end gap-2 px-3 py-2 shrink-0 ${frameless ? '' : `${attachments.notice || attachments.files.length || attachments.uploadingNames.length || stopError || pressHint ? '' : 'border-t'} border-border bg-bg-accent`}`}
        >
          {attachments.granted && (
            <>
              <ComposerAttach
                ref={fileInputRef}
                multiple
                hidden
                tabIndex={-1}
                aria-hidden="true"
                data-testid="chat-embed-file-input"
                onFiles={attachments.addFiles}
              />
              <button
                type="button"
                className="p-2 rounded-md text-muted hover:text-text hover:bg-bg-elevated disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                onClick={() => fileInputRef.current?.click()}
                // Refused while an upload runs, as the main chat's picker is:
                // the spinner says files are on their way, not that it takes more.
                disabled={sendMutation.isPending || attachments.uploading}
                title={pickerLabel}
                aria-label={pickerLabel}
              >
                {attachments.uploading
                  ? <Loader2 size={16} className="animate-spin" aria-hidden="true" />
                  : <Paperclip size={16} aria-hidden="true" />}
              </button>
            </>
          )}
          {/* The paste-chip mirror sits behind a transparent textarea in one
              box, as in the main composer (`ChatInput`): `block` and the
              reserved scrollbar gutter on the textarea keep the two boxes the
              same size, so a chip background stays on its token text. */}
          <div className="relative flex-1 min-w-0 rounded-md bg-bg-elevated">
            <PasteHighlightLayer ref={pasteEditor.mirrorRef} value={draft} blocks={pastes.blocks} typo={`${EMBED_EDITOR_TYPO} border-transparent rounded-md`} />
            <ComposerEditor
              ref={setEditorRef}
              dir="auto"
              style={{ unicodeBidi: 'plaintext', textAlign: 'start' }}
              rows={1}
              {...composition}
              onFocus={syncDraft}
              onBlur={e => { composition.onBlur(e); pasteEditor.hoverRef.current?.handleMouseLeave(); flushDraft() }}
              aria-label={i18nT('appSdk.chatEmbed.chat_message')}
              aria-describedby={pasteEditor.pastePreviewPanelId ?? undefined}
              className={`relative block w-full min-h-[38px] resize-none overflow-y-auto [scrollbar-gutter:stable] ${EMBED_EDITOR_TYPO} bg-transparent border-border rounded-md text-text outline-hidden focus-visible:border-accent transition-colors`}
              onEdit={(value, caret) => { draftFromUserRef.current = true; noteDraftEdit(); openPickersForText(value, value.slice(0, caret)) }}
              onKeyDown={e => {
                // Tells the list continuation which keydown made the next line
                // break, so an IME's commit Enter does not start a list item.
                listContinuation.onKeyDown(e)
                pasteEditor.noteKeyDown(e)
                // Cmd/Ctrl+Shift+V pastes the text in full, once.
                pasteEditor.rawPasteRef.current = isRawPasteChord(e)
                // Undo/redo first, so a restored chip gets its block back.
                if (undo.handleUndoKey(e)) return
                // A paste chip deletes and steps as one unit, before Enter; then macOS Home / End.
                if (pasteEditor.handleTokenKey(e) || handleTextareaLineEdgeKey(e, pastes.blocks)) return
                submitOnEnter(e, () => send())
              }}
              // Files go to the attach path first; text it leaves alone may collapse.
              onPaste={e => { attachments.onPaste(e); if (!e.defaultPrevented) pasteEditor.handlePaste(e) }}
              onCopy={pasteEditor.handleCopy}
              onCut={pasteEditor.handleCut}
              onClick={pasteEditor.handleTextareaClick}
              onMouseUp={pasteEditor.handleSelectSnap}
              onSelect={pasteEditor.handleSelectSnap}
              onScroll={e => { if (pasteEditor.mirrorRef.current) pasteEditor.mirrorRef.current.scrollTop = e.currentTarget.scrollTop }}
              onMouseMove={e => { if (pastes.blocks.length) pasteEditor.hoverRef.current?.handleMouseMove(e) }}
              onMouseLeave={() => pasteEditor.hoverRef.current?.handleMouseLeave()}
              onDragOver={attachments.onDragOver}
              onDrop={attachments.onDrop}
              placeholder={running ? i18nT('appSdk.chatEmbed.agent_is_working') : (placeholder || i18nT('appSdk.chatEmbed.message'))}
              disabled={sendMutation.isPending}
            />
            {pastes.blocks.length > 0 && (
              <PasteHoverLayer
                ref={pasteEditor.hoverRef}
                value={draft}
                blocks={pastes.blocks}
                mirrorRef={pasteEditor.mirrorRef}
                onActivePanelChange={pasteEditor.setPastePreviewPanelId}
              />
            )}
          </div>
          {showStop ? (
            // The main composer's own Stop control; its hints are drawn above the
            // composer instead of beside the button, where a narrow embed has no
            // room for them.
            <StopControls stopState={stopState} killingEscaped={killingEscaped} stopWithTap={onStop} inlineHints={false} guideTarget={false} />
          ) : (
            <ComposerSend
              className="p-2 min-h-0 rounded-md"
              onSend={() => send()}
              running={running}
              busyAction={steerWhileBusy ? 'steer' : 'queue'}
              pending={sendMutation.isPending}
              hasAttachments={attachments.files.length > 0}
              uploading={attachments.uploading}
              sendLabel={i18nT('appSdk.chatEmbed.send_message')}
              sendTitle={i18nT('appSdk.chatEmbed.send')}
            />
          )}
        </div>
        <ComposerPickerMenus
          pickers={pickers}
          value={draft}
          onChange={setDraftFromUser}
          composerAnchorRef={pickerAnchorRef}
          sendOnEnter="enter"
          hiddenCommands={EMBED_HIDDEN_COMMANDS}
          onFileSelect={onPickedFile}
          filePathTail
          onFileOpen={onFileOpen}
        />
      </Composer>
    </div>
  )
}

export default ChatEmbed
