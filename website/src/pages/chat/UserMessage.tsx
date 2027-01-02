import { memo, useState, useRef, useEffect, useCallback, useMemo, type ReactNode, type RefObject } from 'react'
import { offlineMenuRow, offlineProps } from '../../utils/offline'
import { usePaneOnline } from '../../lib/offlineReading'
import { parseSessionSeed } from '../../lib/crewSeed'
import { MessageByline, OtherSenderBubble, SpeakerHeading, useSeedSender } from './shared-crew/MessageByline'
import { QueuedSendLabel } from './shared-crew/QueuedSendLabel'
import { readRelay } from './sessionRelay'
import { pasteBlocksOf, unseededUserText } from './userMessageText'
import SenderAvatar from './SenderAvatar'
import { motion } from 'framer-motion'
import { Pencil, Send, Copy, Check, Link2, MessageSquare, Target, Pin, PinOff, X, Clock, Quote, MoreHorizontal, Undo2, ArrowUpFromLine, ChevronRight, type LucideIcon } from 'lucide-react'
import { useDoneFlash } from '../../hooks/useDoneFlash'
import QuotedMark, { QUOTED_BTN_CLS } from './QuotedMark'
import { copyToClipboard } from '../../utils/clipboard'
import { copySessionLink } from '../../utils/shareUrl'
import { ICON_ACTION_ROW_CLS } from '../../utils/touchActions'
import { useSearchHighlight, useCurrentOcc, useRevealMatch } from '../../hooks/SearchHighlightContext'
import { useImeGuard } from '../../hooks/useImeGuard'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { useReturnInsertsNewline } from '../../hooks/useComposerSendMode'
import { applySearchHighlights, clearSearchHighlights } from '../../utils/domHighlight'
import { containedSelectionRange } from '../../utils/selectionContainment'
import { type PasteBlock, expandAll as expandPasteTokens, formatToken } from '../../utils/pasteTokens'

import { i18nT } from '../../i18n/t'
import { useLanguageGeneration } from '../../i18n/useLanguageGeneration'
import InfoTip from '../../components/InfoTip'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn } from '../../components/ui'
import SteerDecisionLine from './SteerDecisionLine'
import EditSkillPicker, { type EditFieldBinding, type EditSkillPickerTarget } from './EditSkillPicker'
import EditResendCodeView, { type EditResendCodeViewHandle } from './EditResendCodeView'
import { draftHasCode } from './editDraftParts'
import { isMacOSPlatform } from '../../utils/platform'
import QuoteCard from './QuoteCard'
import { AnsweredCard, answeredFaceOf } from '../../decisionCards/AnsweredCard'
import { cardLook } from '../../decisionCards/cardLook'
import { DECLINED_ANSWER_ID } from '../../api/decisionCards'
import PinnedMark from './PinnedMark'
import { QuoteJumpCtx } from '../../components/markdown/contexts'
import MessageContextMenu, { type MessageMenuItem } from './MessageContextMenu'
import { useMenuOpensDialog } from '../../hooks/useMenuOpensDialog'
import MessageActionMenuItems, { NO_ACTIONS, useMessageActionsFor } from '../../messageActions/MessageActionMenuItems'
import { prependQuote, quoteBlock, readMessageQuote, stripQuoteBlock, type MessageQuote } from '../../chat-core/composer/messageQuote'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuContent, DropdownMenuItem } from '../../components/ui/dropdown-menu'
import { readSteerRecord } from './decisionRecord'
import { useRowDisclosure } from './rowDisclosure'
import { revealComposer } from './composerFocus'
import type { SteerRetractAction, SteerRetractRefusalNotice } from '../../hooks/useSteerRetract'
import { useChatSetting } from '../../hooks/useChatSetting'
import { useSteerLabelKey } from '../../hooks/useSteerWaitingLabel'
import { registerModuleStateReset } from '../../lib/moduleStateReset'
// Steer bubbles play a one-shot entrance (slide-in + ring pulse) when they land.
// The chat transcript is virtualized, so a row can remount when scrolled away and
// back; without this guard the entrance would replay every time. Module-level set
// persists for the app session — each steered message animates exactly once.
const animatedSteers = new Set<string>()
// The same guard for the flash a requeued steer's own row plays when it lands
// (`meta.landedFromSteer`): each such row flashes at most once per app session.
const landedSteerFlashes = new Set<string>()
/** Test seam: no steer has played its entrance or flash yet, as at load. */
function __resetSteerAnimationsForTests(): void {
  animatedSteers.clear()
  landedSteerFlashes.clear()
}
registerModuleStateReset(__resetSteerAnimationsForTests)
// The flash's length, `--animate-steer-landed` in `tailwind-theme.css`.
const LANDED_FLASH_MS = 1200

/* Each take-back notice names the action that was picked. The keys stay full
 * literals so the dead-key and dynamic-key checks can see every one of them. */
const STEER_UNSUPPORTED_KEY: Record<SteerRetractAction, string> = {
  unsend: 'pages.chat.userMessage.steer_unsend_unsupported',
  edit: 'pages.chat.userMessage.steer_edit_unsupported',
  queue: 'pages.chat.userMessage.steer_queue_unsupported',
}
const STEER_FAILED_KEY: Record<SteerRetractAction, string> = {
  unsend: 'pages.chat.userMessage.steer_unsend_failed',
  edit: 'pages.chat.userMessage.steer_edit_failed',
  queue: 'pages.chat.userMessage.steer_queue_failed',
}
const STEER_UNCONFIRMED_KEY: Record<SteerRetractAction, string> = {
  unsend: 'pages.chat.userMessage.steer_unsend_unconfirmed',
  edit: 'pages.chat.userMessage.steer_edit_unconfirmed',
  queue: 'pages.chat.userMessage.steer_queue_unconfirmed',
}

// One icon per take-back action, shared by the in-flight line and the settled
// note, so a person sees the same mark from the click to the result.
const STEER_ACTION_ICON: Record<SteerRetractAction, LucideIcon> = {
  unsend: Undo2,
  edit: Pencil,
  queue: ArrowUpFromLine,
}

const STEER_IN_FLIGHT_KEY = {
  unsend: 'pages.chat.userMessage.steer_unsend_in_flight',
  edit: 'pages.chat.userMessage.steer_edit_in_flight',
  queue: 'pages.chat.userMessage.steer_queue_in_flight',
} as const satisfies Record<SteerRetractAction, string>

function SteerActionIcon({ action }: { action: SteerRetractAction }) {
  const Icon = STEER_ACTION_ICON[action]
  return <Icon size={12} className="shrink-0" aria-hidden="true" />
}

interface UserMessageProps {
  content: string
  meta?: Record<string, unknown>
  timestamp?: string
  timestampTitle?: string
  /** `messageTs` is handed over because the session chip's short-name form needs
   *  to know WHEN the text was written: a bare `chat-1380` resolves against the
   *  live roster, and slot numbers are reused, so without a write time it cannot
   *  tell the session that name meant from the one that later took its number. */
  renderContent: (content: string, meta: Record<string, unknown> | undefined, messageTs?: string) => React.ReactNode
  canEdit?: boolean
  messageIndex?: number
  messageTs?: string
  /** Returns `false` when the host could not take the edit right now: the
   *  editor then stays open with the text, so nothing typed is lost. */
  onEditResend?: (index: number, ts: string, newContent: string) => void | boolean
  /** Opt-in: a double-click on the read-only bubble opens the editor. Off by
   *  default because the gesture replaces native double-click word selection
   *  on the bubble. The pencil button is the edit path for everyone. Wired
   *  from Settings → Chat → "Double-click to edit your messages". */
  doubleClickToEdit?: boolean
  slotKey?: string
  slotTitle?: string
  /** Opt-in: typing `$` in the Edit & Resend field opens the composer's skill
   *  menu for this chat, agent and project. A host that cannot name them (a
   *  remote crew's window, an embed) leaves it out and the field stays plain. */
  editSkillPicker?: EditSkillPickerTarget
  /** Session titles by key, and the opener for one. Both given, a message
   *  another session delivered (`meta.relay`) names its sender's title as a
   *  link beside the "From …" label; either absent, the label alone. */
  sessions?: ReadonlyMap<string, string>
  onSessionOpen?: (key: string) => void
  mode?: string
  pinned?: boolean
  onTogglePin?: () => void
  /** Open the session's Pins tab from the row's pinned mark. Absent: the mark is a plain label. */
  onShowPins?: () => void
  /** Open (or start) the reply thread on this message. Only a crewmate's chat offers it. */
  onReplyInThread?: () => void
  /** Whether the slot currently has a running turn. Gates the pending-steer
   *  indicator: the backend settle is best-effort, so a row can be stranded in
   *  `written` forever, and a perpetual "Steering…" pulse on an idle slot
   *  (including one re-read from history days later) would assert in-flight
   *  work that ended (#9037 UX review). Fail-closed: no claim without a
   *  running turn. */
  slotRunning?: boolean
  /** Shared Crew: this row owns the turn waiting in fair admission, so it
   *  carries the queued line and Cancel. A parked follow-up may add a later
   *  queue-stack row; the slot's admission fields keep Start now on this turn. */
  showQueuedSend?: boolean
  admissionQueued?: boolean
  admissionWorkId?: string
  /** Shared Crew: the message above is the same person's, so this one's byline
   *  is left off and the run is named once (`continuesAuthorRun`). */
  continuesRun?: boolean
  /** Draw a steer as an ORDINARY user message in every lifecycle state: no
   *  "Steered into the running turn" badge, no accent tint, no entrance ring,
   *  no "Steering…" pulse, no requeued note. For a surface that
   *  has no queue/steer concept to explain (a member DM thread, where every
   *  send while the member works is a steer), the badge would label every
   *  such send with the mechanics the surface exists to hide. */
  hideSteerBadge?: boolean
  /** The slot whose turn a pending mid-turn message waits on, for a host that
   *  has the slot but must not turn on the row's slot-keyed controls (copy link,
   *  queued label) by passing `slotKey`. Display only: it picks the pending
   *  row's label. Defaults to `slotKey`. */
  steerSlot?: string
  /** Bubble colour. `default` is the single-chat page's neutral `bg-card`
   *  surface. `accent` fills the bubble with the theme accent and sets its text
   *  to `--accent-fg` — the iMessage pairing a crewmate's chat uses (#17839),
   *  where the crewmate's gray bubble sits opposite. The `user-bubble-accent`
   *  hook recolours inline code and links onto `--accent-fg` (index.css), since
   *  the message-wide code and link colours assume the neutral surface. */
  tone?: 'default' | 'accent'
  /** ⌘↑ / Ctrl+Up edit request: a monotonically increasing sequence
   *  number. ChatPage passes a NEW value when the keyboard requests an edit of
   *  THIS row (the session's last user message); the rising edge opens the
   *  existing Edit & resend editor with the caret at the end — the same state
   *  the hover affordance drives. */
  editRequest?: number
  /** Acknowledgement for the ⌘↑ request above: called exactly once when this
   *  row consumes a request, so ChatPage can drop it. A consumed request must
   *  never persist — a remount would replay the rising edge and re-open the
   *  editor over the user's dismissed draft. */
  onEditConsumed?: () => void
  /** Stage THIS whole message as the quote of the next send. Offering it
   *  changes the row's shape: Quote takes the first seat, Copy follows, then
   *  Edit & Resend while the message can be edited; link and pin fold into a
   *  More menu. It also arms the bubble's right-click / long-press menu,
   *  which lists Quote first and the same actions after it. Absent, the row
   *  and the bubble are byte-for-byte what they were. Receives the text this
   *  bubble SHOWS -- collapsed pastes expanded from `meta.pastes` -- so a
   *  quoted paste carries the pasted text, never its `[ Paste #N ]` token. */
  onQuoteMessage?: (shownContent: string) => void
  /** Scroll to the message this row quotes (`meta.quote`). Absent, the card is
   *  drawn but is not a control. */
  onJumpToQuote?: (quote: MessageQuote) => void
  /** The jump from a `>` quote in this message back to the reply it was
   *  selected from (sent at `fromTs`), or null when no reply holds its words.
   *  Absent, the quotes draw no jump control. */
  onJumpToQuotedText?: (quoted: string, fromTs: string) => (() => void) | null
  /** Take this steer back before the running turn reads it, by its row `mid`.
   *  The controls are drawn only on a pending steer whose row says it can be taken
   *  back (`meta.steerRetract`), which the gateway stamps where the harness can. */
  onSteerAction?: (mid: string, action: SteerRetractAction) => void
  /** The take-back in flight for this row: its controls give way to a progress line. */
  steerActionPending?: SteerRetractAction
  /** Why this row's last take-back did not happen. */
  steerActionRefusal?: SteerRetractRefusalNotice
  /** The take-back request failed before its outcome was known. */
  steerActionRequestFailed?: boolean
  /** Why Edit & resend is refused for THIS message right now (a Kiro Workflows
   *  run started from it or after it is still live). Set, the edit control
   *  stays visible but disabled, with this as its tooltip / menu hint, and no
   *  gesture opens the editor. */
  editBlockedReason?: string
  /** One line shown in the editor beside Send, for what the edit will NOT do
   *  (a workflow run from this message on has ended: editing does not undo it). */
  editNote?: string
}

const UserMessage = memo(function UserMessage({ content, meta, timestamp: timestampProp, timestampTitle, renderContent, canEdit, messageIndex, messageTs, onEditResend, doubleClickToEdit = false, slotKey, slotTitle, editSkillPicker, sessions, onSessionOpen, mode, pinned, onTogglePin, onShowPins, onReplyInThread, slotRunning, showQueuedSend, admissionQueued, admissionWorkId, continuesRun, hideSteerBadge, steerSlot, tone = 'default', editRequest, onEditConsumed, onQuoteMessage, onJumpToQuote, onJumpToQuotedText, onSteerAction, steerActionPending, steerActionRefusal, steerActionRequestFailed, editBlockedReason, editNote }: UserMessageProps) {
  const paneOnline = usePaneOnline()
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  // Settings -> Chat -> Show Timestamps, read here so every surface that draws
  // this bubble follows it, as AssistantMessage does.
  const timestamp = useChatSetting('showTimestamps') ? timestampProp : undefined
  const [editing, setEditing] = useState(false)
  const moreLayer = useMenuOpensDialog()
  const ime = useImeGuard()
  const returnInsertsNewline = useReturnInsertsNewline()
  const [draft, setDraft] = useState(content)
  // Set while the open draft holds code: the editor shows code parts.
  const [codeEdit, setCodeEdit] = useState(false)
  const codeViewRef = useRef<EditResendCodeViewHandle>(null)
  // Outcome of the last Copy / Copy-link press, shown on the icon for 1.5s.
  // `failed` is the refused clipboard write (permission, insecure context):
  // previously the icon simply never flipped, so the person could not tell
  // whether the text was copied. Not an ErrorNotice — a clipboard refusal has
  // no journal context and is not something the agent can fix.
  type CopyOutcome = 'idle' | 'ok' | 'failed'
  const [copied, setCopied] = useState<CopyOutcome>('idle')
  const [linkCopied, setLinkCopied] = useState<CopyOutcome>('idle')
  // Open state of the More menu the row shows once Quote is offered.
  const [moreOpen, setMoreOpen] = useState(false)
  // A refused clipboard write is reported through ErrorNotice under the row
  // (the same surface AssistantMessage uses), not only by the icon flip.
  const [copyFailed, setCopyFailed] = useState(false)
  // Whether this row is the pinned banner's stand-in at the moment a menu
  // opens. index.css hides the inline pencil there (`[data-pinned-standin]
  // [data-message-edit]{display:none}`) because Edit would mount the editor
  // inside a `visibility: hidden` row; a menu item is portaled out of that
  // subtree, so the same rule cannot reach it -- the item is withheld here
  // instead, read off the DOM when the menu opens (fork Opus review).
  const [standIn, setStandIn] = useState(false)
  const readStandIn = (open: boolean) => setStandIn(open && !!userRef.current?.closest('[data-pinned-standin]'))
  // A scripted send's short label (`meta.banner`): the bubble shows it, and the
  // full message the agent received opens behind a disclosure. Copy and Quote
  // still act on the full text.
  const rowBanner = typeof meta?.banner === 'string' && meta.banner.trim() ? meta.banner : ''
  const [bannerExpanded, setBannerExpanded] = useRowDisclosure(
    rowBanner && messageTs ? `user-banner:${messageTs}` : undefined,
    false,
  )
  const copyOutcomeIcon = (state: CopyOutcome, idle: ReactNode) =>
    state === 'ok' ? <Check size={14} className="text-ok" />
      : state === 'failed' ? <X size={14} className="text-danger" />
        : idle
  const copyOutcomeLabel = (state: CopyOutcome, idle: string) =>
    state === 'ok' ? i18nT('pages.chat.userMessage.copied')
      : state === 'failed' ? i18nT('pages.chat.userMessage.copy_failed')
        : idle
  const taRef = useRef<HTMLTextAreaElement>(null)
  // The edit bubble: the `$` skill menu anchors to it, as the composer's does.
  const editBubbleRef = useRef<HTMLDivElement>(null)
  // Track the copy-reset timer so it can be cleared on unmount.  Without this,
  // the 1.5 s setTimeout below survives test teardown and fires after jsdom
  // has been disposed, throwing "ReferenceError: window is not defined" from
  // React's `getCurrentEventPriority` and failing the build under vitest 3.x.
  const copyResetTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => {
    if (copyResetTimerRef.current) clearTimeout(copyResetTimerRef.current)
  }, [])

  // A steered message was injected into the running turn (meta.steer set by the
  // steer_push WS echo). Render it distinctly and animate it in exactly once.
  //
  // The badge asserts the message reached the RUNNING turn, so only a state the
  // backend has confirmed may render it. `written` means the bytes were accepted
  // and nothing more, and `requeued` means the turn ended without taking them and
  // the message runs as its own turn -- neither is an injection, so both render as
  // an ordinary user message (#7246).
  //
  // A row with no `steerState` is treated as legacy and keeps the original
  // rendering -- EXCEPT the client's own optimistic bubble, which is minted with
  // `{ steer: true, optimistic: true }` and no state before the server has
  // answered at all. That is the least confirmed a steer can be, so letting it
  // fall through to the legacy case would show the success badge at exactly the
  // moment nothing is known, which is the claim this change exists to stop.
  // The receipt for a send whose mid-turn handling Jev chose (`steer: "auto"`,
  // `decisions/points/message_steer.py`). Read off this row's own meta, which is
  // what both doors carry -- the live `steer_push` / `queue_push` reconcile and a
  // row reloaded from history -- so the line survives a reload without a fetch.
  // Absent on every ordinary send, and that absence is what draws nothing.
  const steerDecision = hideSteerBadge ? null : readSteerRecord((meta as { decisions_strip?: unknown } | undefined)?.decisions_strip)
  const steerState = (meta as { steerState?: string } | undefined)?.steerState
  const steerOptimistic = !!(meta as { optimistic?: boolean } | undefined)?.optimistic
  const isSteer = !hideSteerBadge
    && !!(meta && (meta as { steer?: boolean }).steer)
    && steerState !== 'written'
    && steerState !== 'requeued'
    && steerState !== 'superseded'
    && !(steerOptimistic && !steerState)
  // The two honest intermediate states get their own MUTED treatment (#8069),
  // so a steer never looks identical to an ordinary send while unconfirmed.
  // `pendingSteer` is a steer the backend has not confirmed yet: bytes accepted
  // (`written`), or the client's own optimistic bubble before any server answer.
  // `requeuedSteer` is the redirect that failed -- the turn ended without taking
  // it and the message runs as its own turn. Both are mutually exclusive with
  // `isSteer` by construction: every state that makes one of these true is
  // excluded from `isSteer` above, so the accent badge's confirmed-only gating
  // (#7997) is untouched.
  const steerMeta = !!(meta && (meta as { steer?: boolean }).steer)
  // `hideSteerBadge` silences all three lifecycle indicators, not just the
  // confirmed badge: "Steering…" and "runs as its own message" are the same
  // steer/queue vocabulary the steer-only surface exists to hide.
  const pendingSteer = !hideSteerBadge && steerMeta && !!slotRunning && (steerState === 'written' || (steerOptimistic && !steerState))
  const steerLabelKey = useSteerLabelKey(steerSlot ?? slotKey, pendingSteer)
  // `superseded` keeps the requeued label: the shared turn grouping skips that
  // row, and a surface that still draws it shows what main showed.
  const requeuedSteer = !hideSteerBadge && steerMeta
    && (steerState === 'requeued' || steerState === 'superseded')
  // These rows run as their own message, not as a steer into a running turn: a
  // steer the turn ended before confirming (`requeued`, then `superseded` once
  // its new row lands), or a row with no `meta.steer` that carries the receipt
  // (the row the drain writes for a requeued steer, or the queued row of a steer
  // that was unavailable). Where the requeued line already says the text runs as
  // its own message, the receipt only says who chose (`short`), so the row does
  // not say the same thing twice.
  const steerOwnMessage: 'short' | 'full' | undefined = !steerMeta
    ? 'full'
    : steerState === 'requeued' || steerState === 'superseded'
      ? (requeuedSteer ? 'short' : 'full')
      : undefined
  // Taken back before the turn read it: the row keeps its place in the transcript
  // and says what became of the text, but draws no bubble -- the agent never saw it.
  const retractedAction = steerMeta && steerState === 'retracted'
    ? ((meta as { steerRetractAction?: string }).steerRetractAction || 'unsend')
    : null
  const steerMid = typeof (meta as { mid?: unknown } | undefined)?.mid === 'string' ? (meta as { mid: string }).mid : ''
  const steerTakeBack = pendingSteer && !!onSteerAction && !!steerMid
    && (meta as { steerRetract?: unknown } | undefined)?.steerRetract === true
  // Fired from an EFFECT rather than a `useState` initializer, because the state
  // this depends on arrives AFTER mount. The optimistic bubble mounts with
  // `{ steer: true, optimistic: true }` and no `steerState`, so `isSteer` is
  // false at that instant by design -- and a mount-only initializer would freeze
  // `playSteer` at false, then never re-run when `steerState: 'consumed'` is
  // patched onto the SAME row (the transition carries no key change, so React
  // reuses the instance and there is no remount to re-evaluate it). The entrance
  // would simply never play. Keyed on the effect's own guard so it still plays
  // exactly once.
  const [playSteer, setPlaySteer] = useState(false)
  useEffect(() => {
    if (!isSteer || playSteer) return
    // Stable identity across the steer lifecycle: the optimistic bubble mounts
    // with a client ts (messageTs), then the steer_push reconcile stashes that
    // client ts as meta.clientTs and swaps messageTs to the server ts. Keying
    // the guard on clientTs first keeps the identity constant, so a
    // virtualization remount after the reconcile still hits the set and the
    // entrance animation plays exactly once.
    const key = ((meta as { clientTs?: string })?.clientTs) || messageTs || content
    if (animatedSteers.has(key)) return
    animatedSteers.add(key)
    setPlaySteer(true)
  }, [isSteer, playSteer, meta, messageTs, content])

  // A PLAIN send whose receipt never came. `markSendUnconfirmed` stamps
  // `deliveryUnconfirmed` on the bubble when the transport deadline fires with
  // no echo, and the receipt or echo that finally proves delivery clears it.
  // Keyed on that mark, never on `optimistic` alone: the flag also survives a
  // `refused` or `transport-error` send (whose error row and restored composer
  // already say what happened) and a `queued` receipt (whose card owns the
  // text), and a line on those rows would claim a wait nobody is waiting on.
  // Carried on the row itself, not left to the WARN notice the same receipt
  // posts under it: that notice is an ordinary transcript row, not an
  // always-visible one like an error row, so once a later inject-dispatched
  // turn (a cron prompt, a queued continuation) lands in this bubble's turn,
  // a transcript that collapses reasoning folds the notice behind the steps
  // toggle while the bubble stays on screen. No running-turn gate either,
  // unlike `pendingSteer`: the mark is client-minted and never persisted, so
  // a row re-read from history cannot carry it, and the send that most needs
  // the line is one whose local turn has already ended. A steer bubble never
  // carries it (the steer path drops its bubble on this receipt), so the two
  // pending treatments stay disjoint.
  const pendingSend = !!(meta as { deliveryUnconfirmed?: boolean } | undefined)?.deliveryUnconfirmed

  useEffect(() => {
    if (editing && taRef.current) {
      const ta = taRef.current
      ta.focus()
      ta.selectionStart = ta.selectionEnd = ta.value.length
    }
  }, [editing])

  // The quote this row CARRIES (`meta.quote`): drawn as a card at the top of the
  // bubble, and the matching `>` block is dropped from the rendered body so the
  // same text is not shown twice. See `messageQuote.ts`.
  const carriedQuote = readMessageQuote(meta)
  const answered = useMemo(() => answeredFaceOf(meta), [meta])
  // A message another session delivered: its `[sent by session <key> ...]` line
  // is for the agent, so the bubble shows the text under who sent it, by role.
  // The gateway-set `meta.relay` (only the delivery path writes it) names the
  // sender structurally, so it wins over the key the line spells, and says where
  // each provenance line sits (one per send on a merged drain), so the bubble
  // drops them by position. A row with no such positions shows as it always did.
  const seed = parseSessionSeed(content, meta as Record<string, unknown> | undefined)
  const relay = readRelay(meta)
  const senderKey = relay?.senderKey ?? seed?.sender
  const seedFrom = useSeedSender(senderKey, slotKey)
  const senderTitle = relay && sessions && onSessionOpen ? sessions.get(relay.senderKey) : undefined
  const unseeded = unseededUserText(content, meta)
  const startEdit = useCallback(() => {
    // Refused for this message (editBlockedReason): no gesture opens the editor.
    if (editBlockedReason) return
    // Expand any collapsed paste tokens into their original content so the
    // user can actually edit the pasted text. Once edited, the message is
    // resent as plain expanded text — no chip reconstruction. The carried
    // quote's block comes off too: the editor shows what the bubble shows,
    // and `submit` puts the block back on the head.
    const pastes = (meta?.pastes as PasteBlock[] | undefined) || []
    const body = carriedQuote ? stripQuoteBlock(content, carriedQuote) : content
    const initial = pastes.length ? expandPasteTokens(body, pastes) : body
    setDraft(initial)
    setCodeEdit(draftHasCode(initial))
    setEditing(true)
  }, [content, meta, carriedQuote, editBlockedReason])

  // ⌘↑ / Ctrl+Up edit request: fire on the rising edge only, so a
  // re-render that re-delivers the same seq (or a memo-compare miss elsewhere)
  // does not re-open the editor over the user's in-progress draft.
  const lastEditRequestRef = useRef(0)
  useEffect(() => {
    if (!editRequest || editRequest === lastEditRequestRef.current) return
    lastEditRequestRef.current = editRequest
    if (editing) {
      // Already open with a draft in progress — restart would overwrite it
      // with the original content. Just refocus, no re-fetch: the text box,
      // or in the code view the field last focused there.
      if (taRef.current) taRef.current.focus()
      else codeViewRef.current?.focus()
      onEditConsumed?.()
    } else if (canEdit && onEditResend) {
      // A refused edit (editBlockedReason) opens nothing but still consumes the request.
      startEdit()
      onEditConsumed?.()
    }
  }, [editRequest, editing, canEdit, onEditResend, onEditConsumed, startEdit])
  const cancel = useCallback(() => setEditing(false), [])
  const submit = useCallback(() => {
    // A block that arrived while the editor was open (a run started): send
    // nothing and keep the editor open on the draft.
    if (editBlockedReason) return
    const trimmed = draft.trim()
    if (!trimmed) { setEditing(false); return }
    // The block the editor hid goes back on the head, so the resent text
    // still carries the quoted message the user wrote the reply to.
    const resend = carriedQuote && content.startsWith(quoteBlock(carriedQuote)) ? prependQuote(trimmed, carriedQuote) : trimmed
    if (onEditResend?.(messageIndex ?? 0, messageTs ?? '', resend) === false) return
    setEditing(false)
  }, [draft, onEditResend, messageIndex, messageTs, carriedQuote, content, editBlockedReason])

  const userRef = useRef<HTMLDivElement>(null)
  const { term, caseSensitive } = useSearchHighlight()
  const currentOcc = useCurrentOcc()
  const revealMatch = useRevealMatch()

  // Search matches the full message, so a banner row opens its body for the
  // active match; the label and toggle are skipped when counting occurrences.
  useEffect(() => {
    if (rowBanner && currentOcc >= 0 && !bannerExpanded) setBannerExpanded(true)
  }, [rowBanner, currentOcc, bannerExpanded, setBannerExpanded])

  useEffect(() => {
    const el = userRef.current
    if (!el) return
    applySearchHighlights(el, term, caseSensitive, currentOcc)
    // Converge-center the exact occurrence when a find action asked for it,
    // once per action (see useRevealMatch and scrollCurrentMatchIntoView).
    // Cancel on re-run/unmount so rapid navigation doesn't accumulate loops.
    const cancelScroll = revealMatch(el)
    // The ranges live on a page-wide CSS.highlights entry (see domHighlight):
    // withdraw this bubble's on unmount so a virtualized row that scrolls away
    // is not kept alive through them.
    return () => { cancelScroll?.(); clearSearchHighlights(el) }
  }, [term, caseSensitive, currentOcc, content, rowBanner, bannerExpanded, revealMatch])

  /** Native select+copy from a sent bubble gives the literal chip label
   *  ("Paste #1 · 5 lines") — worthless on the other end. Intercept the
   *  copy event, clone the selected DOM, swap each `[data-paste-seq]` chip
   *  for its expanded content, and write that to the clipboard instead. */
  const handleCopy = useCallback((e: React.ClipboardEvent<HTMLDivElement>) => {
    const pastes = (meta?.pastes as PasteBlock[] | undefined) || []
    if (!pastes.length) return
    const sel = window.getSelection()
    if (!sel || sel.rangeCount === 0 || sel.isCollapsed) return
    const range = sel.getRangeAt(0)
    // A multi-click of the bubble's LAST line normalizes to a boundary point
    // past the bubble, so ancestor containment alone would bail here and ship
    // the chip label this handler exists to replace (#7891). The clamped range
    // keeps the whitespace overhang out of the cloned fragment.
    const contained = userRef.current && containedSelectionRange(range, userRef.current)
    if (!contained) return
    const frag = contained.cloneContents()
    // A chip carries its full path as visually-hidden `sr-only` text, so a
    // screen reader reads the path rather than the short visible label. That
    // text is a real node in the clone, and the `textContent` serialization
    // below does not consult CSS — so `user-select: none`, which does keep the
    // path out of the browser's OWN copy, cannot keep it out of this one, and
    // the path would land in the clipboard glued to the label beside it. Drop
    // every visually-hidden node from the clone first, so what is written is
    // what the bubble shows. Done here rather than per chip shape: any
    // visually-hidden text inside a bubble belongs to a reader, not a paste.
    frag.querySelectorAll('.sr-only').forEach(n => n.remove())
    const chips = frag.querySelectorAll('[data-paste-seq]')
    if (!chips.length) return
    const bySeq = new Map(pastes.map(p => [p.seq, p]))
    chips.forEach(chip => {
      const seq = Number(chip.getAttribute('data-paste-seq'))
      const block = bySeq.get(seq)
      if (block) chip.replaceWith(document.createTextNode(formatToken(block)))
    })
    const tmp = document.createElement('div')
    tmp.appendChild(frag)
    const text = expandPasteTokens(tmp.textContent ?? '', pastes)
    if (!text) return
    e.clipboardData.setData('text/plain', text)
    e.preventDefault()
  }, [meta])

  // The gesture is attached only when the user opted in: it takes the
  // double-click that would otherwise select a word in the bubble.
  const dblClickEdits = !!(canEdit && onEditResend && doubleClickToEdit && !editBlockedReason)

  // Declared before the editing early-return so hook order stays stable across
  // the read-only and editing renders.
  const handleDoubleClick = useCallback(() => { startEdit() }, [startEdit])

  // A take-back settles the row in place: the bubble the person was looking at
  // shrinks away and the note fades in at the same spot, so the row reads as one
  // element changing. The server clears a retracted row's text, so the bubble
  // the collapse draws is the body this row last showed while it was pending.
  // Only a row that was mounted pending plays it; a row read back already
  // retracted (history, reload) is drawn as the note from the start.
  const reducedMotion = useReducedMotion()
  // A requeued steer's text that now runs as its own row: the queue_pop reducer
  // stamps the client-only `meta.landedFromSteer`, and the bubble flashes the
  // accent ring once so the row reads as the steer above it moving rather than
  // as a new send. One-shot by the module guard above, keyed on the identity
  // the steer entrance uses, so a virtualized remount finds the key and draws
  // nothing. The class drops on its own `animationend`, so a re-render that
  // rebuilds the bubble does not run it again. Under reduced motion the row
  // still claims its key and draws nothing. A surface that hides the steer
  // mechanics (`hideSteerBadge`) draws nothing either.
  // The mark is the drained card's `queue_id` (or `true` when the pop had none),
  // and that id is the one-shot key: two steers requeued in the same clock tick
  // get cards with one shared `ts`.
  const landedMark = hideSteerBadge ? undefined : (meta as { landedFromSteer?: unknown } | undefined)?.landedFromSteer
  const landedFromSteer = landedMark === true || (typeof landedMark === 'string' && landedMark !== '')
  const [playLanded, setPlayLanded] = useState(false)
  useEffect(() => {
    if (!landedFromSteer) return
    const key = typeof landedMark === 'string' ? `queue:${landedMark}` : ((meta as { clientTs?: string })?.clientTs) || messageTs || content
    if (landedSteerFlashes.has(key)) return
    landedSteerFlashes.add(key)
    if (!reducedMotion) setPlayLanded(true)
  }, [landedFromSteer, landedMark, meta, messageTs, content, reducedMotion])
  const landedFlash = playLanded && !reducedMotion
  const endLandedFlash = useCallback((e: React.AnimationEvent<HTMLDivElement>) => {
    if (e.target === e.currentTarget) setPlayLanded(false)
  }, [])
  // A cancelled animation fires no `animationend`: hiding the pane
  // (`display: none` when another instance is selected) cancels it, and the
  // flag would then replay the flash when the pane shows again. A timer the
  // length of the flash clears it whether or not the pane is drawn.
  useEffect(() => {
    if (!playLanded) return
    const timer = setTimeout(() => setPlayLanded(false), LANDED_FLASH_MS)
    return () => clearTimeout(timer)
  }, [playLanded])
  const [mountedRetracted] = useState(() => !!retractedAction)
  const [collapseDone, setCollapseDone] = useState(false)
  const lastBubbleBodyRef = useRef(carriedQuote ? stripQuoteBlock(content, carriedQuote) : content)
  useEffect(() => {
    if (!retractedAction) lastBubbleBodyRef.current = carriedQuote ? stripQuoteBlock(content, carriedQuote) : content
  }, [retractedAction, content, carriedQuote])

  // Read before any early return: a hook.
  const userRoleActions = useMessageActionsFor('user')
  const quoteJumpFor = useMemo(
    () => (onJumpToQuotedText && messageTs ? (quoted: string) => onJumpToQuotedText(quoted, messageTs) : null),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- a new messageIndex means earlier rows loaded, so the memo'd quotes must look for their reply again
    [onJumpToQuotedText, messageTs, messageIndex],
  )
  // Every branch's row sits under the same `OtherSenderBubble`, so a steer
  // settling into its note or a bubble opening its editor keeps the one row
  // element. `other` decides the row's side (see the last return).
  const sideOf = (draw: (other: boolean, held: boolean) => ReactNode) => (
    <OtherSenderBubble meta={meta} slotKey={slotKey}>{draw}</OtherSenderBubble>
  )
  // Quote's done state. The quote lands in the composer, which can sit far
  // from this row (a search preview beside the chat), so the row says it took
  // for a moment. Above the early returns: it is a hook.
  const [quoted, flashQuoted] = useDoneFlash()
  if (retractedAction) {
    const settleAnimated = !mountedRetracted && !reducedMotion
    // The meta field is free text from the transcript; anything unknown reads as
    // an unsend, the same fallback the label below takes.
    const retractedKind: SteerRetractAction = retractedAction === 'edit' || retractedAction === 'queue' ? retractedAction : 'unsend'
    const retractedIcon = <SteerActionIcon action={retractedKind} />
    const retractedLabel = retractedAction === 'edit'
      ? i18nT('pages.chat.userMessage.steer_retracted_edit')
      : retractedAction === 'queue'
        ? i18nT('pages.chat.userMessage.steer_retracted_queue')
        : i18nT('pages.chat.userMessage.steer_retracted_unsend')
    // Edit and Queue instead put the text somewhere the person can go: the
    // message box, or the queue stack in the composer dock above it. The note
    // is the way there. Unsend put it nowhere, so its note is plain text.
    const note = retractedAction === 'unsend'
      ? (
        <div className="inline-flex items-center gap-1 text-[12px] leading-5 text-muted pr-1" data-testid="steer-retracted">
          {retractedIcon}
          {retractedLabel}
        </div>
      )
      : (
        <Btn
          type="button"
          onClick={revealComposer}
          className="inline-flex items-center gap-1 border-none bg-transparent text-[12px] leading-5 font-normal text-muted hover:text-text underline decoration-dotted underline-offset-2 rounded px-1 py-0 transition-colors"
          data-testid="steer-retracted"
        >
          {retractedIcon}
          {retractedLabel}
        </Btn>
      )
    return sideOf(() => (
      <div data-role="user" data-steer-settle={settleAnimated ? 'animated' : 'static'} className="flex flex-col items-end max-w-full">
        {settleAnimated && !collapseDone && (
          <motion.div
            aria-hidden="true"
            data-testid="steer-retract-collapse"
            className="w-fit max-w-full overflow-hidden origin-top-right"
            initial={{ opacity: 1, height: 'auto', scale: 1 }}
            animate={{ opacity: 0, height: 0, scale: 0.96 }}
            transition={{ duration: 0.28, ease: 'easeOut' }}
            onAnimationComplete={() => setCollapseDone(true)}
          >
            <div className={`message-bubble mc-message-font-scope msg-content px-4 py-2 leading-relaxed rounded-xl flow-root overflow-clip min-w-0 w-fit max-w-full ${tone === 'accent' ? 'user-bubble user-bubble-accent bg-accent text-accent-fg' : 'user-bubble bg-card text-card-fg'}`} style={{ overflowWrap: 'anywhere', wordBreak: 'break-word', fontSize: 'var(--mc-message-font-size, 14px)' }}>
              {renderContent(lastBubbleBodyRef.current, meta, messageTs || ((meta as { clientTs?: string })?.clientTs))}
            </div>
          </motion.div>
        )}
        <motion.div
          className="flex flex-col items-end max-w-full"
          initial={settleAnimated ? { opacity: 0 } : false}
          animate={{ opacity: 1 }}
          transition={{ duration: 0.2, delay: 0.16, ease: 'easeOut' }}
        >
          {note}
        </motion.div>
      </div>
    ))
  }

  if (editing) {
    // One field for both paths: with `editSkillPicker` the `$` menu supplies
    // its change and focus handlers, without it the draft is all there is.
    // The code view draws one per text part, each with its own value and ref.
    const editField = (value: string, onValue: (next: string) => void, ref: RefObject<HTMLTextAreaElement>) => {
      const renderField = (bind: EditFieldBinding) => (
        <textarea
          ref={ref}
          dir="auto"
          rows={1}
          aria-label={i18nT('pages.chat.userMessage.edit_message')}
          // focus-cue-ok: the cue is the wrapping .edit-grow frame above, which
          // paints a 2px accent outline for the whole edit session; a second
          // ring on the textarea would double-paint the one control.
          className="bg-transparent text-card-fg resize-none overflow-hidden focus:outline-hidden leading-relaxed"
          style={{ fontSize: 'var(--mc-message-font-size, 14px)', unicodeBidi: 'plaintext', textAlign: 'start' }}
          value={value}
          onChange={bind.onChange}
          {...ime.bindComposition<HTMLTextAreaElement>({ onFocus: bind.onFocus, onBlur: bind.onBlur })}
          onKeyDown={e => {
            // Rule 1: textarea — claim the key, so a declined (IME) Enter is
            // still consumed instead of inserting a newline into the draft.
            // An open `$` menu takes Enter and Escape first (its document
            // capture listener), so a pick never sends and never cancels.
            if (e.key === 'Enter' && !e.shiftKey && !returnInsertsNewline) { if (ime.claimEnter(e)) submit() }
            if (e.key === 'Escape') { ime.reset(); cancel() }
          }}
        />
      )
      return editSkillPicker
        ? <EditSkillPicker target={editSkillPicker} value={value} onValueChange={onValue} textareaRef={ref} anchorRef={editBubbleRef} renderField={renderField} />
        : renderField({ onChange: e => onValue(e.target.value) })
    }
    const sendTitle = codeEdit
      ? i18nT('pages.chat.userMessage.send_enter_code', { shortcut: isMacOSPlatform() ? '⌘Enter' : 'Ctrl+Enter' })
      : i18nT('pages.chat.userMessage.send_enter')
    const editActions = (
      <>
        {/* Send rewinds: say what it costs, beside the button that does it. */}
        {editNote ? <span className="text-[12px] leading-4 text-muted" data-testid="edit-note">{editNote}</span> : null}
        <span className="text-[12px] leading-4 text-muted">{i18nT('pages.chat.userMessage.edit_replaces_below')}</span>
        <button onClick={cancel} className="px-3 py-1 text-[13px] leading-5 text-muted hover:text-text rounded border border-border hover:bg-bg-hover transition-colors" title={i18nT('pages.chat.userMessage.cancel_esc')}>
          {i18nT('pages.chat.userMessage.cancel')}
        </button>
        <button onClick={submit} disabled={!!editBlockedReason} className="flex items-center gap-1 px-3 py-1 text-[13px] leading-5 bg-accent text-accent-fg rounded hover:bg-accent/80 transition-colors disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:bg-accent" title={editBlockedReason || sendTitle} {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.edit_messages')))}>
          <Send size={10} /> {i18nT('pages.chat.userMessage.send')}
        </button>
      </>
    )
    return sideOf(() => (
      // `data-message-editing`: usePinnedPrompt reads this off the row it is about
      // to hide and refuses to pin it. The stand-in state hides the whole row and
      // the card copies only a bubble, so an edit opened before the row reached
      // the fold would otherwise continue inside an invisible textarea, with its
      // Send out of reach. The editor stays visible; the banner is simply absent.
      <div data-role="user" data-message-editing={codeEdit ? 'code' : ''} className={`group/msg flex flex-col items-end max-w-full ${codeEdit ? 'w-full' : ''}`}>
        {/* Offscreen heading: the transcript is a flat run of bubbles, so a
            screen reader arriving mid-conversation has nothing to navigate by
            and no cue to who is speaking — the right/left alignment that says
            it visually is announced as nothing. A heading per message makes the
            turns the page's heading outline, which is how the H key steps
            through a conversation. Offscreen because the visual design already
            carries the speaker. */}
        <SpeakerHeading meta={meta} slotKey={slotKey} relayedFrom={seed || relay ? (senderTitle || seedFrom || undefined) : undefined} />
        {codeEdit ? (
          <EditResendCodeView
            ref={codeViewRef}
            draft={draft}
            onDraftChange={setDraft}
            bubbleRef={editBubbleRef}
            renderTextField={editField}
            plainField={editField(draft, setDraft, taRef)}
            onSubmit={submit}
            actions={editActions}
          />
        ) : (
          <>
            {/* `edit-grow` is a CSS grid auto-sizer: a hidden ::after mirror (fed by
                data-replicated-value) drives the grid track so the textarea grows
                with its own content — width AND height — exactly like the read-only
                bubble it replaces, capped at the content column (Settings → Chat →
                Content Width, via the row's --mc-content-width). No JS measurement. */}
            <div
              ref={editBubbleRef}
              className="edit-grow user-bubble px-4 py-2 leading-relaxed rounded-xl bg-card text-card-fg overflow-hidden min-w-0 w-fit max-w-full outline-solid outline-2 -outline-offset-2 outline-accent/60 focus-within:outline-accent"
              data-replicated-value={draft}
              style={{ overflowWrap: 'anywhere', wordBreak: 'break-word', fontSize: 'var(--mc-message-font-size, 14px)' }}
            >
              {editField(draft, setDraft, taRef)}
            </div>
            {/* Actions sit BELOW the bubble (like the read-only action row) so they
                never impose a min-width floor on the auto-sized bubble. */}
            <div className="flex justify-end items-center gap-2 mt-1">{editActions}</div>
          </>
        )}
      </div>
    ))
  }

  // Collapsed pastes expanded: the text this bubble stands for, which is what
  // Copy copies and what Quote quotes.
  const pasteBlocks = pasteBlocksOf(meta)
  const shownContent = pasteBlocks.length ? expandPasteTokens(content, pasteBlocks) : content
  const renderedBody = carriedQuote ? stripQuoteBlock(unseeded, carriedQuote) : unseeded
  // What Quote quotes: the body as shown -- a carried quote's block excluded,
  // so quoting a quoting message never nests the old block and its attribution
  // inside the new one (fork Opus review) -- with collapsed pastes expanded.
  const quotableContent = pasteBlocks.length ? expandPasteTokens(renderedBody, pasteBlocks) : renderedBody
  const copyMessage = () => {
    const flash = (outcome: CopyOutcome) => {
      setCopied(outcome)
      setCopyFailed(outcome === 'failed')
      if (copyResetTimerRef.current) clearTimeout(copyResetTimerRef.current)
      copyResetTimerRef.current = setTimeout(() => {
        copyResetTimerRef.current = null
        setCopied('idle')
      }, 1500)
    }
    // `copyToClipboard` resolves `false` (legacy execCommand fallback
    // refused) as well as rejecting — both are a copy that did not happen.
    copyToClipboard(shownContent).then(ok => flash(ok ? 'ok' : 'failed'), () => flash('failed'))
  }
  const quoteShown = () => { onQuoteMessage?.(quotableContent); flashQuoted(true) }
  const copyLink = () => {
    if (!messageTs || !slotKey) return
    // Same error surface as Copy: a refused write is reported under the row,
    // not only on an icon that a closed menu no longer shows.
    const flash = (outcome: CopyOutcome) => { setLinkCopied(outcome); setCopyFailed(outcome === 'failed'); setTimeout(() => setLinkCopied('idle'), 1500) }
    copySessionLink(slotKey, slotTitle, messageTs, mode).then(ok => flash(ok ? 'ok' : 'failed'), () => flash('failed'))
  }
  const canCopyLink = !!(messageTs && slotKey)
  const canPin = !!(messageTs && onTogglePin)
  // Pin writes to the gateway: offline its row and button dim, name why and
  // refuse, as the reply's do.
  const pinOffline = paneOnline ? {} : offlineProps(false, i18nT('utils.offline.change_pin'))
  const canEditResend = !!(canEdit && onEditResend)
  // Row shape with Quote offered: seat + Copy + More. The seat is Reply in
  // thread on a surface that offers it, else Quote. Copy always follows the
  // seat and never moves into More: one control over the max-two-buttons
  // rule, a deliberate product ruling, because Copy is the most-used action.
  // While the message can be edited, Edit & Resend follows Copy as a second
  // control over the rule, a maintainer ruling for this row only (#29979): it
  // is the action people reach for most on their own message, and Quote keeps
  // the seat because it is how a later message answers this one, in the main
  // chat and in a crewmate DM alike. Same shape as a reply's seat + Copy +
  // Fork.
  // More lists only what the row does not show, as it always did for Copy, so
  // no action appears twice on one strip. The right-click menu stays the full
  // list: it is a different surface with no row beside it.
  // A message that is ONLY a carried quote has no body of its own to quote:
  // `quoteFromMessage` refuses empty text, so the action would be a silent
  // no-op. Withheld from the row and both menus instead (fork Opus review).
  const quoteOffered = !!onQuoteMessage && quotableContent.trim().length > 0
  const compactRow = !!onQuoteMessage
  const editInRow = compactRow && canEditResend && !onReplyInThread
  const quoteInRow = quoteOffered && !onReplyInThread
  const quoteInMore = quoteOffered && !quoteInRow
  const editInMore = canEditResend && !editInRow && !standIn
  // Copy is a row button, so a message with nothing else to offer (a bare
  // carried quote on a surface without link, pin or edit) shows no empty More.
  // App message actions the owner approved for the user's own messages (their
  // own `user` role grant): rows at the end of More, on the rows that have one.
  const appActions = compactRow && !standIn && quotableContent.trim().length > 0 ? userRoleActions : NO_ACTIONS
  const moreHasItems = quoteInMore || canCopyLink || canPin || editInMore || appActions.length > 0
  const menuItems: MessageMenuItem[] = onQuoteMessage ? [
    ...(quoteOffered ? [{ id: 'quote', label: i18nT('pages.chat.userMessage.quote_message'), icon: <Quote size={14} />, onSelect: quoteShown, movesFocus: true }] : []),
    // "Copy text", the words the reply's menus use, so the same action reads
    // the same on both rows (UX review).
    { id: 'copy', label: i18nT('pages.chat.assistantMessage.copy_text'), icon: <Copy size={14} />, onSelect: copyMessage, separatorBefore: quoteOffered },
    ...(canCopyLink ? [{ id: 'copy-link', label: i18nT('pages.chat.userMessage.copy_link_to_message'), icon: <Link2 size={14} />, onSelect: copyLink }] : []),
    ...(canPin ? [{ id: 'pin', label: pinned ? i18nT('pages.chat.userMessage.unpin_message') : i18nT('pages.chat.userMessage.pin_message'), icon: pinned ? <PinOff size={14} /> : <Pin size={14} />, onSelect: () => onTogglePin?.(), offlineVerb: paneOnline ? undefined : i18nT('utils.offline.change_pin') }] : []),
    ...(canEditResend && !standIn ? [{ id: 'edit', label: i18nT('pages.chat.userMessage.edit_resend'), icon: <Pencil size={14} />, onSelect: startEdit, ...(editBlockedReason ? { hint: editBlockedReason } : {}) }] : []),
  ] : []

  // `outlined`: a Shared Crew teammate wrote this, or it is not known yet whose
  // it is (`OtherSenderBubble`'s `other` and `held`, the byline's own rule), so
  // the bubble is outlined rather than filled and reads apart from the viewer's.
  // It wins over the accent fill; a steer keeps its own surface.
  const bubble = (outlined: boolean) => answered ? (
    // An answered decision card stands as the card it was, not as the line that went to the Bot.
    <div ref={userRef} data-hl-scope="" onCopy={handleCopy} className={`message-bubble relative ${answered.chosen === DECLINED_ANSWER_ID ? 'w-fit' : 'mt-4 w-[420px]'} max-w-full min-w-0 rounded-[var(--card-radius,14px)] border border-border bg-card text-card-fg`} style={cardLook(answered)}>
      <AnsweredCard face={answered} meta={meta} ts={messageTs} slotKey={steerSlot ?? slotKey} />
    </div>
  ) : (
    // 'message-bubble' is a stable theming hook — see website/docs/theming-contract.md
    // `max-w-full`, not a pixel cap: the bubble's maximum is the content column
    // the transcript row clamps to --mc-content-width, so Settings → Chat →
    // Content Width governs it exactly as it governs agent output (#8398), while
    // `w-fit` keeps a short message hugging its text.
    // `flow-root overflow-clip`, not `overflow-hidden`: the same clip and
    // margin containment without a scroll container, so a code block's sticky
    // header (CodeBlock) sticks to the transcript's scroller.
    // A carried quote gives the bubble a FIXED floor (16rem), because the card
    // inside takes no intrinsic width (see QuoteCard) and a quoted "why?" would
    // otherwise draw a 60px card. Fixed, not a percentage: every box between
    // here and the column is fit-content, so a percentage min-width has no
    // definite containing block and resolves to 0. 16rem is under the
    // narrowest column the transcript renders (a 390px phone gives 358px).
    // Disable is safe: the keyboard-accessible edit path is the aria-labelled
    // pencil button in the action row below, not this bubble.
    // eslint-disable-next-line jsx-a11y/no-static-element-interactions
    <div ref={userRef} data-hl-scope="" onCopy={handleCopy} onDoubleClick={dblClickEdits ? handleDoubleClick : undefined} onAnimationEnd={landedFlash ? endLandedFlash : undefined} data-landed-from-steer={landedFlash ? '' : undefined} className={`message-bubble mc-message-font-scope msg-content px-4 py-2 leading-relaxed rounded-xl flow-root overflow-clip min-w-0 w-fit max-w-full ${carriedQuote ? 'min-w-64' : ''} ${landedFlash ? 'animate-steer-landed' : ''} ${isSteer ? 'bg-accent-subtle text-text' : outlined ? 'user-bubble user-bubble-other text-text ring-1 ring-inset ring-border-strong forced-colors:border' : tone === 'accent' ? 'user-bubble user-bubble-accent bg-accent text-accent-fg' : 'user-bubble bg-card text-card-fg'}`} style={{ overflowWrap: 'anywhere', wordBreak: 'break-word', fontSize: 'var(--mc-message-font-size, 14px)' }}>
      {/* `messageTs` FIRST, `clientTs` only as a fallback. The opposite order is
          correct for the audio key above, which wants the optimistic bubble's own
          identity, but this value is COMPARED against server-clock slot mint
          epochs: `clientTs` is the client's clock, retained through reconcile, so
          an ahead-skewed one would let a reused slot pass the mint check and open
          the wrong conversation, silently. The fallback still covers a bubble that
          has no server ts yet. */}
      {(seed || relay) && (
        <p className="mb-1 text-[11px] font-semibold uppercase tracking-wide" data-testid="session-seed-from">
          <span className="opacity-70">{seedFrom}</span>
          {senderTitle && onSessionOpen && relay ? (
            <>
              <span className="opacity-70" aria-hidden="true"> · </span>
              {/* In the colour the person gave the sender session, never a
                  second per-session colour. */}
              <SenderAvatar senderKey={relay.senderKey} title={senderTitle} />
              <button
                type="button"
                // A link at rest, not only on hover: underlined, and in the accent
                // colour except on the accent-filled bubble, where it keeps the
                // bubble's own text colour so it stays readable.
                className={`inline max-w-full break-all text-left normal-case tracking-normal bg-transparent border-none p-0 font-semibold cursor-pointer underline underline-offset-2 hover:decoration-2 focus-visible:decoration-2 ${tone === 'accent' && !isSteer && !outlined ? '' : 'text-accent'}`}
                onClick={() => onSessionOpen(relay.senderKey)}
                title={i18nT('pages.chat.sessionMessageCard.open_session', { name: senderTitle })}
                aria-label={i18nT('pages.chat.sessionMessageCard.open_session', { name: senderTitle })}
                data-testid="session-seed-sender-link"
              >
                {senderTitle}
              </button>
            </>
          ) : null}
        </p>
      )}
      {rowBanner && <p className="mb-1 text-[11px] font-semibold uppercase tracking-wide opacity-70" data-testid="user-message-banner-from" data-message-search-skip>{i18nT('pages.chat.userMessage.sent_by_script')}</p>}
      {carriedQuote && <QuoteCard quote={carriedQuote} variant="sent" onJump={carriedQuote.ts ? onJumpToQuote : undefined} />}
      {rowBanner ? (
        <>
          <p className="whitespace-pre-wrap" data-testid="user-message-banner" data-message-search-skip>{rowBanner}</p>
          <button
            type="button"
            onClick={() => setBannerExpanded(v => !v)}
            aria-expanded={bannerExpanded}
            className="mt-1 inline-flex items-center gap-0.5 text-[12px] leading-5 opacity-70 hover:opacity-100 hover:underline underline-offset-2"
            data-testid="user-message-banner-toggle"
            data-message-search-skip
          >
            {bannerExpanded ? i18nT('pages.chat.userMessage.hide_full_message') : i18nT('pages.chat.userMessage.show_full_message')}
            <ChevronRight size={11} className={`lucide-inline shrink-0 transition-transform ${bannerExpanded ? 'rotate-90' : ''}`} aria-hidden="true" />
          </button>
          {bannerExpanded && (
            <div className="mt-1" data-testid="user-message-banner-full">
              {renderContent(renderedBody, meta, messageTs || ((meta as { clientTs?: string })?.clientTs))}
            </div>
          )}
        </>
      ) : renderContent(renderedBody, meta, messageTs || ((meta as { clientTs?: string })?.clientTs))}
    </div>
  )
  // The right-click menu wraps the bubble only when Quote is offered (the
  // menu's reason to exist) on a pointer device; otherwise `MessageContextMenu`
  // renders the bubble bare.
  const bubbleWithMenu = (outlined: boolean) => (
    <QuoteJumpCtx.Provider value={quoteJumpFor}>
      <MessageContextMenu items={menuItems} onOpenChange={readStandIn} onCopyFailed={() => setCopyFailed(true)}>{bubble(outlined)}</MessageContextMenu>
    </QuoteJumpCtx.Provider>
  )

  // The row's side follows its sender (`OtherSenderBubble`, the byline's own
  // rule): the viewer's own message on the end side, someone else's on the
  // start side with the agent's replies, its byline, actions and timestamp
  // with it. `data-user-side` lets the transcript's row wrappers, which align
  // every user row to the end, follow (`has-[[data-user-side=start]]`). A chat
  // only one person writes to never sets it. A `held` row (nobody knows yet
  // whose it is) keeps the end side every user row starts on and is outlined,
  // so it is not moved before its sender is known and never reads as the
  // viewer's own.
  return sideOf((other, held) => (
    // Every box between the content column and the bubble is a fit-content flex
    // item, so a percentage cap only bites once ALL of them carry one.
    <div data-role="user" data-user-side={other ? 'start' : undefined} className={`group/msg flex flex-col ${other ? 'items-start' : 'items-end'} max-w-full`}>
      {/* Offscreen heading — see the editing branch above for why. */}
      <SpeakerHeading meta={meta} slotKey={slotKey} relayedFrom={seed || relay ? (senderTitle || seedFrom || undefined) : undefined} />
      {/* User-typed line breaks (Shift+Enter) are preserved at the markdown
          level, NOT via container `white-space: pre-wrap`. renderUserContentCb
          renders user content through MarkdownRenderer with `softBreaks`, which
          turns lone source newlines (CommonMark soft breaks) into hard breaks
          (<br>). Container pre-wrap is avoided because react-markdown emits
          literal "\n" text nodes between block elements; under pre-wrap those
          render as visible blank lines and inflate the gaps between list
          items and paragraphs. Agent replies pass `softBreaks` too
          (AssistantMessage), so both sides keep their lines. */}
      {isSteer ? (
        <>
          {/* Injected into the RUNNING turn — badge + accent bubble + one-shot
              entrance so the steer is visibly distinct from a normal message. */}
          <div className="inline-flex items-center gap-1 text-[12px] leading-5 font-semibold text-accent mb-1 pr-1">
            <Target size={12} className="shrink-0" /> {i18nT('pages.chat.userMessage.steered_into_the_running_turn')}
          </div>
          {/* WHICH app sent it, or WHO on a Shared Crew: a steered answer is still
              not the owner's typing, and a teammate's steer is their message too. */}
          <MessageByline meta={meta} slotKey={slotKey} continuesRun={continuesRun} />
          {/* WHO chose this, when the sender did not. Below the badge that says
              what happened, because the badge is the outcome and this is the
              decision behind it. */}
          {steerDecision && <SteerDecisionLine record={steerDecision} ownMessage={steerOwnMessage} />}
          <motion.div
            /* Same width cap as the bubble (the column, `max-w-full`): this
               wrapper sits between the content column and the bubble, and a
               percentage cap only bites once EVERY box in that chain carries
               one (see the root's comment). During intrinsic sizing a
               percentage max-width is treated as none, so a wrapper whose cap
               differed from the bubble's would inflate to the full column and
               the capped bubble inside would land at its LEFT edge while the
               badge stays right; one shared cap resolves both to one width. */
            className="relative w-fit max-w-full"
            initial={playSteer ? { opacity: 0, x: 16 } : false}
            animate={{ opacity: 1, x: 0 }}
            transition={{ duration: 0.32, ease: 'easeOut' }}
          >
            {bubbleWithMenu(other || held)}
            {playSteer && (
              <motion.div
                aria-hidden="true"
                /* The ring is drawn INSIDE the bubble box (inset-0, opacity
                   fade only). The row wrapper is overflow-hidden and hugs the
                   bubble's edges, so anything drawn outside (-inset-*) or
                   scaled outward is clipped flat on the right. */
                className="pointer-events-none absolute inset-0 rounded-xl border-2 border-accent"
                initial={{ opacity: 0.55 }}
                animate={{ opacity: 0 }}
                transition={{ duration: 0.9, ease: 'easeOut' }}
              />
            )}
          </motion.div>
        </>
      ) : (
        <>
          {/* Honest intermediate states (#8069). Both lines sit where the accent
              badge would, at a deliberately lower visual weight: muted color, no
              entrance animation, no accent -- the celebratory treatment stays
              exclusive to backend-confirmed injection (#7997). Rendering in the
              badge's slot keeps the pending -> consumed / requeued hand-off a
              content change in one place rather than a layout jump. */}
          {/* Shared Crew: who sent this, when it was someone other than the viewer. */}
          <MessageByline meta={meta} slotKey={slotKey} continuesRun={continuesRun} />
          {/* Shared Crew: the host is holding this send for capacity. */}
          {showQueuedSend && slotKey && (
            <QueuedSendLabel
              slotKey={slotKey}
              meta={meta}
              admissionQueued={admissionQueued}
              admissionWorkId={admissionWorkId}
            />
          )}
          {pendingSend && (
            /* The plain send's counterpart to the steer line below: same slot,
               same muted weight, same pulse for a wait still open (a late echo
               can still settle it), its own glyph so the two pending states
               never read as one. No explainer of its own: the WARN notice the
               same receipt posts directly under the bubble says what to do.
               `role="status"` lets a screen reader hear that the message is
               unconfirmed. */
            <div role="status" className="inline-flex items-center gap-1 text-[12px] leading-5 font-medium text-muted mb-1 pr-1" data-testid="send-pending">
              <span className="inline-flex items-center gap-1 animate-pulse">
                <Clock size={12} className="shrink-0" aria-hidden="true" /> {i18nT('pages.chat.userMessage.delivery_pending')}
              </span>
            </div>
          )}
          {pendingSteer && (
            /* animate-pulse (a simple loading indicator, per the animation
               conventions) marks it as in-flight; it must NOT touch
               animatedSteers -- the consumed transition still owns the one-shot
               entrance. The InfoTip explains the steer vocabulary for
               first-time users (UX review on #9037): a bare title attribute is
               hover-only and unreachable on touch or keyboard, so the
               explainer rides the focusable click-to-open pattern (#3626). */
            <div className="flex flex-col items-end mb-1 pr-1">
              <div className="inline-flex flex-wrap items-center justify-end gap-1 text-[12px] leading-5 font-medium text-muted">
                <span className="inline-flex items-center gap-1" data-testid="steer-pending-status">
                  <span className="inline-flex items-center gap-1 animate-pulse" role={steerActionPending ? 'status' : undefined}>
                    {steerActionPending
                      ? <><SteerActionIcon action={steerActionPending} /> {i18nT(STEER_IN_FLIGHT_KEY[steerActionPending])}</>
                      : <><Target size={12} className="shrink-0" /> {i18nT(steerLabelKey)}</>}
                  </span>
                  {!steerActionPending && <InfoTip text={i18nT('pages.chat.userMessage.redirecting_the_running_turn_not_yet_confirmed')} />}
                </span>
                {steerTakeBack && !steerActionPending && (
                  /* Two controls: Queue instead, the redirect a person most often
                     meant to send as a queued message, as text; Edit and Unsend one
                     menu deep, so the row keeps its two-control limit. A take-back
                     races the agent, so the most used one is the one-click one. The
                     divider makes these actions a separate region from status/help. */
                  <span className="inline-flex items-center gap-0.5 border-l border-border pl-1 ml-0.5" data-testid="steer-take-back">
                    <Btn type="button" onClick={() => onSteerAction?.(steerMid, 'queue')} className="px-1 py-0 border-none bg-transparent text-[12px] font-medium text-muted hover:text-text hover:bg-bg-hover rounded transition-colors" title={i18nT('pages.chat.userMessage.steer_queue_instead_hint')} data-testid="steer-queue-instead" {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.stop_or_steer_replies')))}>
                      {i18nT('pages.chat.userMessage.steer_queue_instead')}
                    </Btn>
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <Btn
                          type="button"
                          className="p-0.5 border-none bg-transparent text-[12px] text-muted hover:text-text rounded hover:bg-bg-hover transition-colors"
                          title={i18nT('pages.chat.userMessage.steer_take_back_more')}
                          aria-label={i18nT('pages.chat.userMessage.steer_take_back_more')}
                          data-testid="steer-take-back-more"
                          {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.stop_or_steer_replies')))}
                        >
                          <MoreHorizontal size={14} aria-hidden="true" />
                        </Btn>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end" className="min-w-[180px]">
                        <DropdownMenuItem data-testid="steer-edit" {...offlineMenuRow(paneOnline, i18nT('utils.offline.stop_or_steer_replies'), i18nT('pages.chat.userMessage.steer_edit'), () => onSteerAction?.(steerMid, 'edit'))}>
                          <Pencil size={14} aria-hidden="true" /> {i18nT('pages.chat.userMessage.steer_edit')}
                        </DropdownMenuItem>
                        <DropdownMenuItem data-testid="steer-unsend" {...offlineMenuRow(paneOnline, i18nT('utils.offline.stop_or_steer_replies'), i18nT('pages.chat.userMessage.steer_unsend'), () => onSteerAction?.(steerMid, 'unsend'))}>
                          <Undo2 size={14} aria-hidden="true" /> {i18nT('pages.chat.userMessage.steer_unsend')}
                        </DropdownMenuItem>
                      </DropdownMenuContent>
                    </DropdownMenu>
                  </span>
                )}
              </div>
              {/* No hand-off: the composer may hold a draft the person has not
                  sent, and the hand-off's navigation would discard it (the same
                  ruling as the copy-failure notice below). */}
              <ErrorNotice
                message={steerActionPending && steerActionRequestFailed
                  ? i18nT(STEER_UNCONFIRMED_KEY[steerActionPending])
                  : steerActionRefusal && !steerActionPending
                    ? steerActionRefusal.refusal === 'busy'
                      ? i18nT('pages.chat.userMessage.steer_take_back_busy')
                      : steerActionRefusal.refusal === 'unsupported'
                        ? i18nT(STEER_UNSUPPORTED_KEY[steerActionRefusal.action])
                        : i18nT(STEER_FAILED_KEY[steerActionRefusal.action])
                    : null}
                variant="inline"
                className="mt-1"
              />
            </div>
          )}
          {requeuedSteer && (
            /* The redirect failed: the turn ended before the steer applied and
               the message ran as its own turn -- exactly the Queue semantics the
               user declined, so say it instead of staying silent. Same Target
               icon as the pending/consumed treatments so all three lifecycle
               states read as one indicator family (UX review on #9037). */
            <div className="inline-flex items-center gap-1 text-[12px] leading-5 text-muted mb-1 pr-1">
              <Target size={12} className="shrink-0" /> {i18nT('pages.chat.userMessage.turn_ended_before_this_applied_runs_as_its_own_message')}
            </div>
          )}
          {/* A queued send has no badge of its own here, so on this arm the line
              is the only thing that says the handling was decided rather than
              chosen. Drawn in both arms rather than above them: the confirmed-steer
              arm wraps its bubble in an animated box, and a line inside that box
              would slide in with it as though it were part of the message. */}
          {steerDecision && <SteerDecisionLine record={steerDecision} ownMessage={steerOwnMessage} />}
          {bubbleWithMenu(other || held)}
        </>
      )}
      {/* Directly under the bubble, above the hover-revealed strip, as the
          reply's mark sits above its footer. */}
      {pinned && <PinnedMark onShowPins={onShowPins} />}
      {/* Where the pointer cannot hover the footer is always visible and its
          descendant overrides grow every action to a 40px touch target (20px
          icon + 10px padding); hover-capable pointers keep the reveal-on-hover
          behavior and the compact 14px icons untouched.
          `data-message-actions` is the hook index.css uses while this row is
          the pinned banner's stand-in (`[data-pinned-standin]`): the row is
          `visibility: hidden` and the card copies only the bubble, so the strip
          is re-shown in place — visible outright, because the card lives in an
          overlay outside this row and its hover can never be `group-hover/msg`. */}
      <div data-message-actions="" className={`flex items-center gap-y-1 mt-1 opacity-0 transition-opacity duration-300 delay-100 group-hover/msg:opacity-100 group-hover/msg:delay-300 group-focus-within/msg:opacity-100 group-focus-within/msg:delay-300 has-[[data-state=open]]:opacity-100 ${ICON_ACTION_ROW_CLS}`}>
        {onReplyInThread && (
          <button
            onClick={onReplyInThread}
            className="text-muted hover:text-text p-0.5 rounded transition-colors"
            data-testid="reply-in-thread"
            title={i18nT('pages.chat.thread.reply_in_thread')}
            aria-label={i18nT('pages.chat.thread.reply_in_thread')}
          >
            <MessageSquare size={14} />
          </button>
        )}
        {quoteInRow && (
          <button
            onClick={quoteShown}
            className={`inline-flex items-center gap-1 text-muted hover:text-text p-0.5 rounded transition-colors ${quoted ? QUOTED_BTN_CLS : ''}`}
            data-testid="quote-message"
            title={i18nT('pages.chat.userMessage.quote_message')}
            aria-label={i18nT('pages.chat.userMessage.quote_message')}
          >
            {quoted ? <QuotedMark /> : <Quote size={14} />}
          </button>
        )}
        {quoted && !quoteInRow && <span className="inline-flex items-center gap-1 p-0.5" data-testid="quote-done"><QuotedMark /></span>}
        <button
          onClick={copyMessage}
          className="text-muted hover:text-text p-0.5 rounded transition-colors"
          title={i18nT('pages.chat.userMessage.copy')}
          aria-label={copyOutcomeLabel(copied, i18nT('pages.chat.userMessage.copy'))}
        >
          {copyOutcomeIcon(copied, <Copy size={14} />)}
        </button>
        {editInRow && (
          <button
            onClick={startEdit}
            // `data-message-edit`: dropped while the row is the pinned
            // banner's stand-in, like the pencil on the row without More below.
            data-message-edit=""
            className="text-muted hover:text-text p-0.5 rounded transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
            data-testid="edit-message"
            disabled={!!editBlockedReason}
            title={editBlockedReason || i18nT('pages.chat.userMessage.edit_resend')}
            aria-label={i18nT('pages.chat.userMessage.edit_resend')}
            {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.edit_messages')))}
          >
            <Pencil size={14} />
          </button>
        )}
        {compactRow && moreHasItems && (
          /* The actions the row does not show, one menu deep.
             A copy outcome keeps flashing on its item so the person can still
             tell whether the write happened; `preventDefault` on select holds
             the menu open long enough to read it. */
          <DropdownMenu open={moreOpen} onOpenChange={open => { readStandIn(open); setMoreOpen(open) }}>
            <DropdownMenuTrigger asChild>
              <button
                className="text-muted hover:text-text p-0.5 rounded transition-colors"
                title={i18nT('pages.chat.userMessage.more_actions')}
                aria-label={i18nT('pages.chat.userMessage.more_actions')}
                data-testid="user-more-actions"
              >
                <MoreHorizontal size={14} />
              </button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="min-w-[210px]" onCloseAutoFocus={moreLayer.onCloseAutoFocus}>
              {quoteInMore && (
                <DropdownMenuItem data-testid="quote-message-menu-item" onSelect={() => moreLayer.openLayer(quoteShown)}>
                  {/* Layout and the touch floor live on this span: the primitive owns its own classes (shadcn/no-restyle). */}
                  <span className="flex items-center gap-2 [@media(hover:none)]:min-h-7">
                    <Quote className="lucide-inline shrink-0" /><span>{i18nT('pages.chat.userMessage.quote_message')}</span>
                  </span>
                </DropdownMenuItem>
              )}
              {canCopyLink && (
                <DropdownMenuItem data-testid="copy-link-menu-item" onSelect={e => { e.preventDefault(); copyLink() }}>
                  {/* Layout and the touch floor live on this span: the primitive owns its own classes (shadcn/no-restyle). */}
                  <span className="flex items-center gap-2 [@media(hover:none)]:min-h-7">
                    {copyOutcomeIcon(linkCopied, <Link2 className="lucide-inline shrink-0" />)}<span>{copyOutcomeLabel(linkCopied, i18nT('pages.chat.userMessage.copy_link_to_message'))}</span>
                  </span>
                </DropdownMenuItem>
              )}
              {canPin && (
                <DropdownMenuItem data-testid="pin-menu-item" aria-pressed={!!pinned} {...pinOffline} offline={!paneOnline || undefined} onSelect={(e) => { if (!paneOnline) { e.preventDefault(); return } onTogglePin?.() }}>
                  {/* Layout and the touch floor live on this span: the primitive owns its own classes (shadcn/no-restyle). */}
                  <span className="flex items-center gap-2 [@media(hover:none)]:min-h-7">
                    {pinned ? <PinOff className="lucide-inline shrink-0" /> : <Pin className="lucide-inline shrink-0" />}<span>{pinned ? i18nT('pages.chat.userMessage.unpin_message') : i18nT('pages.chat.userMessage.pin_message')}</span>
                  </span>
                </DropdownMenuItem>
              )}
              {editInMore && (
                <DropdownMenuItem data-testid="edit-menu-item" disabled={!!editBlockedReason} title={editBlockedReason} onSelect={startEdit}>
                  {/* Layout and the touch floor live on this span: the primitive owns its own classes (shadcn/no-restyle). */}
                  <span className="flex items-center gap-2 [@media(hover:none)]:min-h-7">
                    <Pencil className="lucide-inline shrink-0" /><span>{i18nT('pages.chat.userMessage.edit_resend')}</span>
                  </span>
                  {editBlockedReason ? <span className="block text-[11.5px] text-muted whitespace-normal" data-testid="edit-blocked-reason">{editBlockedReason}</span> : null}
                </DropdownMenuItem>
              )}
              <MessageActionMenuItems actions={appActions} messageRole="user" markdown={quotableContent} anchor={() => userRef.current} />
            </DropdownMenuContent>
          </DropdownMenu>
        )}
        {!compactRow && messageTs && slotKey && (
          <button
            onClick={copyLink}
            className="text-muted hover:text-text p-0.5 rounded transition-colors"
            title={i18nT('pages.chat.userMessage.copy_link_to_message')}
            aria-label={copyOutcomeLabel(linkCopied, i18nT('pages.chat.userMessage.copy_link_to_message'))}
          >
            {copyOutcomeIcon(linkCopied, <Link2 size={14} />)}
          </button>
        )}
        {!compactRow && messageTs && onTogglePin && (
          <button
            onClick={onTogglePin}
            className="text-muted hover:text-text p-0.5 rounded transition-colors"
            title={pinned ? i18nT('pages.chat.userMessage.unpin_message') : i18nT('pages.chat.userMessage.pin_message')}
            aria-label={pinned ? i18nT('pages.chat.userMessage.unpin_message') : i18nT('pages.chat.userMessage.pin_message')}
            aria-pressed={!!pinned}
            {...pinOffline}
          >
            {pinned ? <PinOff size={14} /> : <Pin size={14} />}
          </button>
        )}
        {!compactRow && canEdit && onEditResend && (
          <button
            onClick={startEdit}
            // `data-message-edit`: index.css drops this control while the row is
            // the pinned banner's stand-in. Editing replaces the bubble with the
            // textarea + Cancel/Send tree above, which is not part of the strip
            // and so would open inside the row's `visibility: hidden` — an editor
            // no one can see, focus or leave. Edit is offered again once the row
            // scrolls back below the fold.
            data-message-edit=""
            className="text-muted hover:text-text p-0.5 rounded transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
            disabled={!!editBlockedReason}
            title={editBlockedReason || i18nT('pages.chat.userMessage.edit_resend')}
            aria-label={i18nT('pages.chat.userMessage.edit_resend')}
          >
            <Pencil size={14} />
          </button>
        )}
        {/* No `font-mono`: see the twin in AssistantMessage's footer — a
            formatted date is prose, and `font-mono` pinned `var(--mono)`, which
            the Font Family setting never writes. */}
        {timestamp && <span className="text-muted text-[12px] leading-5 tabular-nums" title={timestampTitle}>{timestamp}</span>}
      </div>
      {/* No hand-off: the row's own inline editor and the composer draft are
          unsaved text a navigation would discard (same ruling as AssistantMessage). */}
      <ErrorNotice
        message={copyFailed ? i18nT('pages.settings.remoteCrewPanel.copy_failed') : null}
        onDismiss={() => setCopyFailed(false)}
        className="mt-1 [@media(hover:none)]:[&_button]:min-h-10 [@media(hover:none)]:[&_button]:min-w-10"
      />
    </div>
  ))
})

export default UserMessage
