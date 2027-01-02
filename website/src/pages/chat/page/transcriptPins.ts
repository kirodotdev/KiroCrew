import { useMemo, useCallback, useState, useRef, useEffect, type MutableRefObject, type RefObject, type Dispatch, type SetStateAction } from 'react'
import { flushSync } from 'react-dom'
import type { MarkJump, MarkStep } from './jumpMark'
import type { AppDispatch } from '../../../store'
import { loadOlderMessages, isSupersededPagingRejection, openActivityPanel } from '../../../store/chatSlice'
import type { MessageQuote } from '../../../chat-core/composer/messageQuote'
import type { DisplayItem } from '../types'
import type { useChatPageResourcesController } from '../useChatPageResourcesController'
import { inspectorOn, devLog } from '../../../dev/scrollInspector'
import { useTurnStepper } from '../useTurnStepper'
import { offerPanelView, openPanelView } from '../../../hooks/usePanelTabs'
import { useChatNavigation } from '../../../hooks/useChatNavigation'
import { useChatPins } from '../../../hooks/useChatPins'
import { clearScrollAnchor, loadScrollAnchor } from '../../../hooks/virtualizer/ScrollAnchorCache'
import { usePaneOnline } from '../../../lib/offlineReading'
import { hasMessageJumpFor } from '../../../lib/pendingMessageJump'
import type { ChatMessage } from '../../../types'
import { i18nT } from '../../../i18n/t'
import { buildMessageToDisplayIdx } from '../groupDisplayItems'
import { userResendText } from '../userMessageText'
import { findQuotedReply } from '../quotedReply'
import { mayEdit } from '../../../api/editRule'
import { answersDecisionCard } from '../../../utils/decisionCardAnswer'
import { isKasMarkerRow } from '../../../utils/kasMarkerRow'
import { pinNoticeText } from '../pinNotices'
import { useEditRuleViewer } from '../../../hooks/sharedCrew/useSharedCrew'
import { drawnSuccessorIdx, indexOfMessage, type FarJump } from './farJump'

/**
 * Where a jump-to-message came from, because the three entry points owe the
 * reader different copy when the target cannot be found.
 *
 *  - `pin`     the pins list, so pin wording is accurate;
 *  - `earlier` the earlier-messages control, which has its own paging copy;
 *  - `link`    a `?msg=` share link, minted by copy-link-to-message for ANY
 *              message. That reader may never have pinned anything, so naming a
 *              pin would report an action they did not take.
 *  - `search`  the history search's "Show in chat". The search found the
 *              message in this chat's history, so a miss means it left the
 *              conversation since, which is the share link's copy.
 */
type PendingJumpOrigin = 'pin' | 'earlier' | 'link' | 'quote' | 'search'

export { LANDED_HIGHLIGHT_MS } from './jumpMark'
export { drawnSuccessorIdx } from './farJump'

/** SINGLE writer for the not-found copy, so a new origin cannot reach the reader
 *  wearing another origin's wording. */
const jumpUnavailableNotice = (origin: PendingJumpOrigin): string =>
  origin === 'earlier' ? i18nT('components.chatPane.earlier_messages_unavailable')
    : origin === 'link' || origin === 'search' ? i18nT('pages.chat.deepLink.message_unavailable')
      : origin === 'quote' ? i18nT('pages.chat.quoteCard.message_unavailable')
        : i18nT('pages.chat.pins.message_unavailable')

/** A jump that waits for the rows that hold its message. */
interface PendingJump {
  slotKey: string
  messageTs: string
  mid?: string
  // Required, not optional: the entry points render different copy, and a new
  // caller that omitted it would silently show pin wording.
  origin: PendingJumpOrigin
  /** Put in composer: fill the composer with the message once it resolves. */
  fill?: boolean
  /** The pinned card's jump: land the prompt under the card, as its loaded-row jump does. */
  landUnderCard?: boolean
  /** `FarJump.entry` when the jump was made: another value means it brought its own list. */
  entry?: number
  /** This gateway cannot read the rows around a message, so the jump pages back to it. */
  walk?: boolean
  /** Not a jump but a return: the chat was left from old rows, which open again with this
   *  row so far below the top. It says nothing, also when the row is gone. */
  returnTop?: number
}

interface TranscriptPinsOptions {
  embedded?: boolean
  dispatch: AppDispatch
  isMobile: boolean
  activeSlot: string | null
  /** The rows the transcript draws, and their latest-value ref. */
  messages: ChatMessage[]
  messagesRef: MutableRefObject<ChatMessage[]>
  /** The ref of the chat's live rows, whose newest request Cmd/Ctrl+Up edits. Default: `messagesRef`. */
  liveMessagesRef?: MutableRefObject<ChatMessage[]>
  slotRunning: boolean
  splitMode: boolean
  crewWindow: { instanceId: string; key: string; } | null
  slotHasMore: boolean
  slotOldestIndex: number
  cursorIsForActiveSlot: boolean
  loadingOlder: boolean
  activeViewIsBoundedPage: boolean
  isWelcomeState: boolean
  activeSlotRemoteBound: boolean
  scrollerRef: RefObject<HTMLDivElement>
  search: ReturnType<typeof useChatPageResourcesController>['search']
  /** Scroll to a row of the rows on screen by its display index (the minimap). */
  navToDisplayIndex: (idx: number, opts?: { behavior?: ScrollBehavior; align?: ScrollLogicalPosition; offset?: number; }) => void
  /** Scroll to the row that draws a message; false when no row on screen draws it. */
  navToMessage: (msg: ChatMessage, opts?: { behavior?: ScrollBehavior; align?: ScrollLogicalPosition; offset?: number; }) => boolean
  pinnedJumpChrome: () => number
  scrollToPinnedPrompt: (target: number) => void
  /** The display index of the row on screen that draws a message, or -1. */
  rowOfMessage: (msg: ChatMessage) => number
  /** The flash on the prompt an Alt+↑ / Alt+↓ step lands on. */
  markStep: MarkStep
  /** The landing highlight a `link` jump draws instead of the flash. */
  markJump: MarkJump
  splitFeatureEnabled: boolean
  regenerating: boolean
  setEditLast: Dispatch<SetStateAction<{ seq: number; ts: string; index: number; } | null>>
  editSeqRef: MutableRefObject<number>
  renderedDisplayItems: DisplayItem[]
  renderedTranscript: { messages: ChatMessage[]; displayItems: DisplayItem[]; }
  /** True while the rows on screen draw an older list than `messages`: a landed
   *  page waits to render, so a loaded message can have no row yet. */
  rowsTrailList: boolean
  /** Merge text into this chat's composer after anything already typed; never sends. */
  insertIntoComposer: (text: string) => void
  /** Set while a jump to a message is pending: the transcript's scroll events then leave an in-flight older page alone. */
  jumpWalkingRef?: MutableRefObject<boolean>
  /** Set while the chat is on its way back to the place it was left at: ends that. */
  endReturnRef?: MutableRefObject<() => void>
  /** Reaches a message no row on screen shows in one request. Without it a jump pages back. */
  farJump?: FarJump
  /** The message the page's address names, until it is jumped to, and its chat (`useTranscriptJumps`). */
  initialMsgRef?: MutableRefObject<string | null>
  initialSidRef?: MutableRefObject<string | null>
}

/**
 * Navigating the transcript: turn navigation and the Alt+Up/Down stepper, pinned
 * messages (pin, unpin, notices), and the jumps to a pinned, quoted or last-edited
 * message, including the read of the rows around a target that is not loaded.
 *
 * Called from ChatPage at the position its statements held, so React registers its effects in the same order.
 */
export function useTranscriptPins({
  embedded, dispatch, isMobile, activeSlot, messages, messagesRef, liveMessagesRef = messagesRef, slotRunning, splitMode, crewWindow, slotHasMore, slotOldestIndex, cursorIsForActiveSlot, loadingOlder, activeViewIsBoundedPage,
  isWelcomeState, activeSlotRemoteBound, scrollerRef, search, navToDisplayIndex, navToMessage, pinnedJumpChrome, scrollToPinnedPrompt, rowOfMessage, markStep, markJump, splitFeatureEnabled, regenerating, setEditLast, editSeqRef,
  renderedDisplayItems, renderedTranscript, rowsTrailList, insertIntoComposer, jumpWalkingRef, endReturnRef, farJump, initialMsgRef, initialSidRef,
}: TranscriptPinsOptions) {
  const inHistory = !!farJump?.inHistory
  // Who may edit which row, for the Cmd/Ctrl+Up target below.
  const editViewer = useEditRuleViewer()
  // Search, pins, tool focus, and deep links navigate the rows the virtualizer
  // actually renders, including post-defer MCP App coalescing.
  const messageToDisplayIdx = useMemo(
    () => buildMessageToDisplayIdx(renderedDisplayItems),
    [renderedDisplayItems],
  )

  const navigateToTurn = useCallback((displayIndex: number, opts?: { instant?: boolean }) => {
    // instant: used by the minimap's drag-scrub — a smooth glide would lag the
    // pointer and queue easings on every marker crossing.
    navToDisplayIndex(displayIndex, { behavior: opts?.instant ? 'auto' : 'smooth', align: 'start', offset: -24 })
  }, [navToDisplayIndex])

  // The transcript renders the deferred `renderedTranscript` snapshot; while a
  // history page lands, live indexes lead the rows on screen. The minimap's
  // messages and `messageToDisplayIdx` map come from that same rendered frame,
  // so a marker's display index always names the virtualizer row on screen.
  // One per-turn derivation: `sections` feeds the turn minimap; `links` feeds the
  // Navigation tab. Both read the deferred snapshot, so the link list trails a
  // landing history page by one deferred commit -- deliberate, and harmless for
  // a side panel.
  const chatNav = useChatNavigation(renderedTranscript.messages, messageToDisplayIdx)
  // Alt+↑ / Alt+↓ step through the same turns by way of the pinned-prompt jump.
  // Single chat only: split view draws its sessions as panes, a crew window
  // covers this transcript, and an embedded chat is not the page the keyboard
  // drives.
  const turnStepAnnouncement = useTurnStepper({
    active: !embedded && !(splitMode && splitFeatureEnabled) && !crewWindow && !isWelcomeState && !!activeSlot,
    turns: chatNav.sections,
    windowed: inHistory || (slotHasMore && cursorIsForActiveSlot),
    scrollerRef,
    landingInset: pinnedJumpChrome,
    jump: scrollToPinnedPrompt,
    flash: markStep,
  })

  // ── Chat Pins ──────────────────────────────────────────────────────────────
  const {
    pins: chatPins,
    loading: chatPinsLoading,
    error: chatPinsError,
    clearError: clearChatPinsError,
    isPinned,
    pinMessage,
    unpinMessage,
    unpinById,
  } = useChatPins(activeSlot ?? undefined)
  const paneOnline = usePaneOnline()
  const paneOnlineRef = useRef(paneOnline)
  paneOnlineRef.current = paneOnline
  const [pinNotice, setPinNotice] = useState<string | null>(null)
  // The words a jump from a sent `>` quote marks in the reply it landed on.
  const [quoteMark, setQuoteMark] = useState<{ ts: string; mid: string | null; quoted: string } | null>(null)
  // A pinned-message page load that was REFUSED — kept apart from `pinNotice`
  // (which carries the not-found / unavailable answers) so it renders as an
  // error rather than as status text.
  const [pinLoadError, setPinLoadError] = useState<string | null>(null)
  const [pendingPinnedJump, drawPendingJump] = useState<PendingJump | null>(null)
  // Async page completions belong to the jump object that started them. A
  // loading-state render keeps that identity; a replacement jump or chat switch
  // does not. The ref names the newest jump at once: the state does so a render
  // later, and the answer of the jump before it can come in between.
  const pendingPinnedJumpRef = useRef<PendingJump | null>(null)
  const activeSlotRef = useRef(activeSlot)
  activeSlotRef.current = activeSlot
  const pinnedJumpPageLoadsRef = useRef(0)
  // The request for the rows around a pending jump's message, and whose it is.
  const askedRef = useRef<{ jump: PendingJump; cancel: () => void } | null>(null)
  const dropAsk = useCallback(() => { askedRef.current?.cancel(); askedRef.current = null }, [])
  useEffect(() => dropAsk, [dropAsk])
  /** The one writer. A request ends with its jump: rows nobody waits for must not replace the list. */
  const setPendingPinnedJump = useCallback((jump: PendingJump | null) => {
    dropAsk()
    pendingPinnedJumpRef.current = jump
    drawPendingJump(jump)
  }, [dropAsk])
  const endPendingJump = useCallback(() => setPendingPinnedJump(null), [setPendingPinnedJump])
  // Reads `messagesRef`, not `messages`: the array is new on every streamed
  // frame, and this resolver sits under `handleJumpToQuote`, a transcript
  // renderers memo dep, so a `messages` dep re-rendered every mounted row on
  // every frame. The pending-jump effect below lists `messages` itself, so it
  // still re-resolves when paged rows land.
  const jumpToLoadedPinnedMessage = useCallback((messageTs: string, mid?: string, { fill, landed = false, landUnderCard, arrived }: {
    fill?: boolean
    landed?: boolean
    landUnderCard?: boolean
    /** The jump brought these rows: no others lie between there and here, so it does not glide. */
    arrived?: boolean
  } = {}): boolean => {
    const messages = messagesRef.current
    // Mid-based resolution when a mid is known; ts ONLY for legacy pins that carry none.
    // Falling through to ts with a mid in hand takes a same-tick twin, which is the wrong row.
    let msgIdx = indexOfMessage(messages, messageTs, mid)
    if (msgIdx < 0) return false
    msgIdx = drawnSuccessorIdx(messages, msgIdx)
    // By the message, not its index: this list leads the rows on screen while
    // a landed page waits to render. The pinned card's jump lands through the
    // card's own jump (prompt top under the card); every other jump centers.
    if (landUnderCard) {
      const row = rowOfMessage(messages[msgIdx])
      if (row < 0) return false
      scrollToPinnedPrompt(row)
    } else if (!navToMessage(messages[msgIdx], { behavior: arrived ? 'auto' : 'smooth', align: 'center' })) return false
    setPinNotice(null)
    setPinLoadError(null)
    // Any jump drops a quote's words; a quote's own jump sets them again after.
    setQuoteMark(null)
    // A reader sent here from elsewhere gets the landing highlight; a jump they
    // made inside this chat (a pin, a quote) gets the flash.
    const markedMid = (messages[msgIdx].meta as Record<string, unknown> | undefined)?.mid
    markJump(messages[msgIdx].ts ?? messageTs, landed, typeof markedMid === 'string' ? markedMid : undefined)
    // A legacy pin resolves by ts, which can land on a same-tick reply: fill from user rows only.
    const m = messages[msgIdx]
    // A card's answer is the gateway's words: never refilled for a second send.
    if (fill && m.role === 'user' && !answersDecisionCard(m.meta)) insertIntoComposer(userResendText(m.content, m.meta))
    return true
  }, [messagesRef, navToMessage, rowOfMessage, scrollToPinnedPrompt, markJump, insertIntoComposer])
  // ⌘↑ / Ctrl+Up target resolution, placed next to the virtualizer seam it
  // depends on: the transcript is virtualized, so the newest user message can
  // sit OUTSIDE the mounted window (a long agent reply just streamed past it)
  // and no `UserMessage` row would exist to see the rising edge. Scroll the
  // target into view FIRST and raise the request in the same pass — the row
  // then receives the request at mount and acknowledges it on consumption.
  const handleEditLastRequest = useCallback(() => {
    if (!activeSlot || slotRunning || regenerating || activeSlotRemoteBound) return
    const newest = (): number => liveMessagesRef.current.findLastIndex(m => m.role === 'user'
      // A steer taken back, and a workflow's marker row, draw no bubble to edit.
      && m.meta?.steerState !== 'retracted' && !isKasMarkerRow(m)
      // A decision card's answer is not the owner's to edit (`utils/decisionCardAnswer`).
      && !answersDecisionCard(m.meta)
      // Only the viewer's own rows are editable (`api/editRule`): the newest of those.
      && mayEdit(editViewer, m.meta as Record<string, unknown> | undefined))
    let i = newest()
    if (i < 0) return
    if (inHistory) {
      // The newest request is a live row: draw that list first. Its rows can move as it comes back.
      const { ts, meta } = liveMessagesRef.current[i]
      let back = false
      flushSync(() => { back = !!farJump?.backTo({ ts, mid: typeof meta?.mid === 'string' ? meta.mid : undefined }) })
      if (!back) return
      i = newest()
    }
    const target = liveMessagesRef.current[i]
    if (!target || !navToMessage(target, { behavior: 'auto', align: 'center' })) return
    setEditLast({ seq: ++editSeqRef.current, ts: target.ts || '', index: i })
  }, [activeSlot, slotRunning, regenerating, activeSlotRemoteBound, navToMessage, editSeqRef, liveMessagesRef, setEditLast, editViewer, inHistory, farJump])
  /** True when the jump (and its fill) landed now; false when it is pending or unavailable. */
  const handleJumpToPinnedMessage = useCallback((messageTs: string, mid: string | undefined, { origin, fill, landUnderCard }: { origin: PendingJumpOrigin; fill?: boolean; landUnderCard?: boolean }): boolean => {
    // A jump that lands at once replaces a pending one, so its fill cannot fire later.
    if (jumpToLoadedPinnedMessage(messageTs, mid, { fill, landed: origin === 'link', landUnderCard })) { endPendingJump(); return true }
    // Pending while the message may still turn up: older history to read, rows
    // below a window of old ones, a cursor that still describes another chat, or
    // rows on screen that trail the list, where a loaded message has no row yet
    // (the effect below waits for the rows before it reads the message as gone).
    if (activeSlot && (rowsTrailList || !cursorIsForActiveSlot || inHistory || (slotHasMore && slotOldestIndex > 0))) {
      pinnedJumpPageLoadsRef.current = 0
      setPinNotice(null)
      setPinLoadError(null)
      setPendingPinnedJump({ slotKey: activeSlot, messageTs, mid, origin, fill, landUnderCard, entry: farJump?.entry })
      return false
    }
    // Same writer as the async branch below, so the synchronous dead-link case
    // cannot drift into pin wording while the paging case reports the truth.
    setPinNotice(jumpUnavailableNotice(origin))
    return false
  }, [activeSlot, cursorIsForActiveSlot, jumpToLoadedPinnedMessage, rowsTrailList, slotHasMore, slotOldestIndex, inHistory, farJump?.entry, setPendingPinnedJump, endPendingJump])
  // A sent quote card jumps to the quoted row through the pinned-message jump,
  // which reads the rows around a target that is not loaded.
  const handleJumpToQuote = useCallback((q: MessageQuote) => {
    if (!q.ts) return
    handleJumpToPinnedMessage(q.ts, q.mid, { origin: 'quote' })
  }, [handleJumpToPinnedMessage])
  // A `>` quote in a sent message jumps to the reply it was selected from, found
  // by its words (`findQuotedReply`). The words are marked there while that
  // jump's flash lasts (the row draws the mark only while it is the flash target).
  const quoteJumpFor = useCallback((quoted: string, fromTs: string): (() => void) | null => {
    const msgs = messagesRef.current
    const reply = findQuotedReply(msgs, quoted, msgs.findLastIndex(m => m.ts === fromTs))
    if (!reply?.ts) return null
    const { ts } = reply
    const mid = typeof reply.meta?.mid === 'string' ? reply.meta.mid : undefined
    return () => {
      if (!jumpToLoadedPinnedMessage(ts, mid)) {
        setPinNotice(jumpUnavailableNotice('quote'))
        return
      }
      // As in handleJumpToPinnedMessage: landing at once replaces a pending jump.
      endPendingJump()
      setQuoteMark({ ts, mid: mid ?? null, quoted })
    }
  }, [messagesRef, jumpToLoadedPinnedMessage, endPendingJump])
  // The pins list's own entry point, so pin copy is claimed HERE by a caller that
  // means it rather than inherited by one that passed nothing.
  const handleJumpToPin = useCallback((messageTs: string, mid?: string) => {
    handleJumpToPinnedMessage(messageTs, mid, { origin: 'pin' })
  }, [handleJumpToPinnedMessage])
  // The history search's "Show in chat": the same jump, which reads the rows
  // around a hit the loaded rows do not reach, and flashes the row.
  const handleJumpToSearchHit = useCallback((messageTs: string, mid?: string) => {
    handleJumpToPinnedMessage(messageTs, mid, { origin: 'search' })
  }, [handleJumpToPinnedMessage])
  // Put in composer on a pinned user message: the same jump, plus one composer
  // fill. True only when the fill happened now, so the button claims nothing a
  // pending page-in may still fail to do.
  const handlePutPinInComposer = useCallback((messageTs: string, mid?: string): boolean => (
    handleJumpToPinnedMessage(messageTs, mid, { origin: 'pin', fill: true })
  ), [handleJumpToPinnedMessage])
  // Any pending jump reads its own history and writes the scroll position itself, so a scroll event must not abort the read in flight.
  const jumpPending = !!pendingPinnedJump
  useEffect(() => {
    if (!jumpWalkingRef) return
    jumpWalkingRef.current = jumpPending
    return () => { jumpWalkingRef.current = false }
  }, [jumpPending, jumpWalkingRef])
  // Where a chat opens, decided once each time it comes on screen: at the message it is
  // opened for, whichever way that one is named, and only without one at the place in old
  // rows it was left at.
  const shownSlot = farJump ? activeSlot : null
  const returnedToRef = useRef<string | null>(null)
  useEffect(() => {
    if (returnedToRef.current === shownSlot) return
    returnedToRef.current = shownSlot
    if (!shownSlot || pendingPinnedJumpRef.current?.slotKey === shownSlot || hasMessageJumpFor(shownSlot)) return
    if (initialMsgRef?.current && (initialSidRef?.current ?? shownSlot) === shownSlot) return
    const place = loadScrollAnchor(shownSlot)
    if (place?.row) setPendingPinnedJump({ slotKey: shownSlot, messageTs: place.row.ts ?? '', mid: place.row.mid, origin: 'earlier', returnTop: place.top })
  }, [shownSlot, initialMsgRef, initialSidRef, setPendingPinnedJump])
  // Going back there is the page's own idea. The first thing the reader does that says
  // where the page stands ends it, and the place is forgotten: a message they send, the
  // way to the live end, and each scroll to a row (minimap, turn keys, "Show in chat"),
  // which this event announces.
  const returnSlot = pendingPinnedJump?.returnTop === undefined ? null : pendingPinnedJump.slotKey
  useEffect(() => {
    if (!returnSlot || !endReturnRef) return
    const end = () => { endPendingJump(); clearScrollAnchor(returnSlot) }
    endReturnRef.current = end
    window.addEventListener('mc-chat-scroll-jump', end)
    return () => {
      endReturnRef.current = () => {}
      window.removeEventListener('mc-chat-scroll-jump', end)
    }
  }, [returnSlot, endReturnRef, endPendingJump])
  useEffect(() => {
    // This render can trail a jump made since: that one has a render of its own.
    if (!pendingPinnedJump || pendingPinnedJumpRef.current !== pendingPinnedJump) return
    if (pendingPinnedJump.slotKey !== activeSlot) {
      pinnedJumpPageLoadsRef.current = 0
      endPendingJump()
      return
    }
    const { messageTs, mid, landUnderCard, returnTop } = pendingPinnedJump
    const returns = returnTop !== undefined
    // The list opens at the row by itself, and so does the live list when it holds it.
    if (returns && indexOfMessage(messages, messageTs, mid) >= 0) { endPendingJump(); return }
    // Captured per effect run so the async branches below report the entry point
    // this jump came from, not whichever one ran last.
    const notFoundNotice = jumpUnavailableNotice(pendingPinnedJump.origin)
    // A fetch that errored is transient, so the not-found copy would tell the reader
    // their history is gone. `link` shares the retry copy: it makes no origin claim.
    const loadFailedNotice = pendingPinnedJump.origin === 'earlier' || pendingPinnedJump.origin === 'link' || pendingPinnedJump.origin === 'search'
      ? i18nT('components.chatPane.earlier_messages_load_failed')
      : notFoundNotice
    const notFound = () => {
      pinnedJumpPageLoadsRef.current = 0
      if (returns) clearScrollAnchor(pendingPinnedJump.slotKey)
      else setPinNotice(notFoundNotice)
      endPendingJump()
    }
    // Split View and a crew window hide this chat's composer, so a pending fill
    // that lands while either is open is dropped.
    const fill = pendingPinnedJump.fill && !(splitMode && splitFeatureEnabled) && !crewWindow
    const arrived = pendingPinnedJump.entry !== undefined && pendingPinnedJump.entry !== farJump?.entry
    const boundedPage = activeViewIsBoundedPage && !inHistory
    if (jumpToLoadedPinnedMessage(messageTs, mid, { fill, landed: pendingPinnedJump.origin === 'link', landUnderCard, arrived })) {
      pinnedJumpPageLoadsRef.current = 0
      // A jump resolved against the bounded page is provisional: the full
      // transcript prepends older rows, so re-resolve once it has replaced it.
      // The composer fill is not: it happened once, just now.
      if (!boundedPage) endPendingJump()
      else if (pendingPinnedJump.fill) setPendingPinnedJump({ ...pendingPinnedJump, fill: false })
      return
    }
    // The rows on screen trail the list: a page that just landed, the target
    // with it, has no rows yet. Nothing is decided until the rows catch up,
    // which runs this effect again (`rowsTrailList`). Read as gone here, a
    // message on the oldest page would be reported unavailable one commit
    // before its row draws. A jump to a message that is not loaded yet
    // decides nothing from the rows: it needs the next older page either way.
    const targetLoaded = indexOfMessage(messages, messageTs, mid) >= 0
    if (rowsTrailList && targetLoaded) return
    // The cursor still describes the chat we left; wait for the switch to settle
    // rather than read its has-more as this chat's.
    if (!cursorIsForActiveSlot) return
    // Loaded, with the rows caught up, yet no row draws it: the message renders
    // as nothing here. An older page cannot draw it, so walking on would page
    // the whole history in only to give the same answer. A bounded page is the
    // exception: the full transcript has not replaced it yet.
    if (targetLoaded && !boundedPage) { notFound(); return }
    const target = { ts: messageTs, mid, top: landUnderCard ? pinnedJumpChrome() : returnTop }
    if (inHistory) {
      // The message can be one of the live rows that the old rows on screen cover.
      if (farJump?.backTo(target)) return
    } else if (!slotHasMore || slotOldestIndex <= 0) { notFound(); return }
    if (farJump && !pendingPinnedJump.walk) {
      if (!farJump.ready || askedRef.current?.jump === pendingPinnedJump) return
      const jump = pendingPinnedJump
      const { answer, cancel } = farJump.ask(target)
      askedRef.current = { jump, cancel }
      const stillWanted = () => {
        if (askedRef.current?.jump === jump) askedRef.current = null
        return pendingPinnedJumpRef.current === jump && activeSlotRef.current === jump.slotKey
      }
      answer.then(kind => {
        if (!stillWanted()) return
        if (kind === 'missing' || (returns && kind === 'unsupported')) notFound()
        else if (kind === 'unsupported') setPendingPinnedJump({ ...jump, walk: true })
        else if (kind === 'gone') endPendingJump()
        // `page`: the rows are in the list, and their render runs this effect again.
      }).catch(err => {
        if (!stillWanted()) return
        // Ended by another read of this chat, not by the reader: ask again.
        if (isSupersededPagingRejection(err)) { setPendingPinnedJump({ ...jump }); return }
        if (!returns) setPinLoadError(loadFailedNotice)
        endPendingJump()
      })
      return
    }
    if (loadingOlder) return

    // Counted for diagnostics only, deliberately NOT compared against a ceiling:
    // an arbitrary page cap is what made a distant pin in a resumed session report
    // itself "unavailable" when it simply needed more pages, and it was removed for
    // that reason (chatPins.test.ts, 'no arbitrary page-load cap'). The loop is
    // bounded by the history itself -- the target is found, `slotHasMore` goes
    // false, or `slotOldestIndex` reaches 0 -- and it is walking history the reader
    // ASKED for by tapping the pin, which is not the unasked loading this branch is
    // about. Only a gateway that cannot read the rows around a message gets here.
    pinnedJumpPageLoadsRef.current += 1
    if (inspectorOn()) devLog('OLDER', `jump p${pinnedJumpPageLoadsRef.current}`)
    const requestedJump = pendingPinnedJump
    const requestStillOwnsJump = () => (
      pendingPinnedJumpRef.current === requestedJump
      && activeSlotRef.current === requestedJump.slotKey
    )
    void dispatch(loadOlderMessages()).unwrap().then(result => {
      if (requestStillOwnsJump() && result === null) notFound()
    }).catch(err => {
      // Cancelled or refused means the user switched chat, not that the pin is
      // unreachable.
      if (isSupersededPagingRejection(err)) return
      // A replacement jump is stale too: only the request that still owns the
      // pending jump may report failure.
      if (!requestStillOwnsJump()) return
      pinnedJumpPageLoadsRef.current = 0
      setPinLoadError(loadFailedNotice)
      endPendingJump()
    })
  }, [
    activeSlot,
    activeViewIsBoundedPage,
    crewWindow,
    cursorIsForActiveSlot,
    dispatch,
    endPendingJump,
    farJump,
    inHistory,
    jumpToLoadedPinnedMessage,
    loadingOlder,
    setPendingPinnedJump,
    // The resolver reads the rows through `messagesRef`, so a page of older
    // rows landing must re-run this effect on its own.
    messages,
    pendingPinnedJump,
    pinnedJumpChrome,
    // The rows catching up with the list runs it again too.
    rowsTrailList,
    slotHasMore,
    slotOldestIndex,
    splitFeatureEnabled,
    splitMode,
  ])
  const handleTogglePinForMessage = useCallback((mid: string, messageTs: string, role: 'user' | 'assistant', content: string) => {
    // Offline every Pin entry is refused; this catches one that slips past,
    // before the optimistic pin or the first-pin Pins tab.
    if (!paneOnlineRef.current) return
    if (isPinned(mid)) {
      void unpinMessage(mid).catch(() => {}) // useChatPins exposes the localized error state.
      return
    }
    // A session's FIRST pin opens the Pins tab, so the pin has a visible
    // destination -- the same shape as the Issues reveal, and for the same
    // reason: Pins is an on-demand view, so nothing would surface it otherwise.
    // A session pinned earlier reaches it through the + menu (Issues' zero
    // option for pre-existing links), which is what keeps this free of a
    // persisted reveal claim.
    // Read before the mutation so the optimistic insert has not landed yet.
    const isFirstPin = chatPins.length === 0
    void pinMessage({ mid, message_ts: messageTs, role, preview: content }).catch(() => {})
    if (isFirstPin && activeSlot) {
      // Addressed by slot, not through tabsCtl, for the same reason as the
      // source-reveal path: that binding can be a chat being left.
      // Pinning is NOT a navigation request, so it must not cost the user state
      // they are mid-way through. Unlike the source-reveal path this does not
      // end the history search: someone who searched the transcript to FIND the
      // message they are pinning would lose the search and its results on the
      // very click that acts on a result. On desktop the Pins tab is added
      // behind the Search tab, which stays in front. Below the mobile breakpoint
      // the panel opens full width, so opening it would navigate them off the
      // chat entirely; the tab is created and revealed quietly instead.
      if (search.isOpen && !isMobile) offerPanelView(activeSlot, 'pins')
      else openPanelView(activeSlot, 'pins')
      if (!search.isOpen && !isMobile) dispatch(openActivityPanel())
    }
  }, [activeSlot, chatPins.length, dispatch, isMobile, isPinned, pinMessage, search.isOpen, unpinMessage])
  const handleUnpinById = useCallback((id: string) => {
    void unpinById(id).catch(() => {})
  }, [unpinById])
  // A row's pinned mark opens the list of every pin in this session. It is an
  // explicit ask, so unlike a first pin's reveal above it brings the panel up
  // during a search and below the mobile breakpoint too.
  const handleShowPins = useCallback(() => {
    if (!activeSlot) return
    openPanelView(activeSlot, 'pins')
    dispatch(openActivityPanel())
  }, [activeSlot, dispatch])
  // Split by kind. `pinError` is something that FAILED — a refused page load,
  // a pin/unpin request the server rejected (useChatPins keeps that state, so
  // the `.catch(() => {})` at the call sites is not a swallow). `pinStatus` is
  // an answer — the message is not in this history, the pin limit is reached.
  const pinText = pinNoticeText(chatPinsError)
  const pinError = pinLoadError ?? pinText.pinError
  const pinStatus = pinNotice ?? pinText.pinStatus
  // While any jump (the pinned card, a search hit, a quote, a link, a pin)
  // waits for older messages and their rows (a far one can take many pages),
  // the transcript's older-messages spinner shows; the reader's own
  // deliberate scroll ends the jump.
  const pageWalkShown = !!pendingPinnedJump
  // Committed at once: the caller aborts the jump's page right after, and the
  // store's update of that abort renders on its own, ahead of a state update a
  // scroll event queued. Left queued, that render still saw the jump waiting
  // with no page in flight and asked for the same page again.
  const cancelPageWalk = useCallback(() => { flushSync(endPendingJump) }, [endPendingJump])
  const dismissPinStatus = useCallback(() => {
    setPinNotice(null)
    setPinLoadError(null)
    clearChatPinsError()
  }, [clearChatPinsError])
  // Only the answer times out. A failure stays until the user dismisses it or
  // hands it to the agent — an error that vanishes after eight seconds is the
  // toast shape this sweep is removing.
  useEffect(() => {
    if (!pinStatus) return
    const timeout = window.setTimeout(() => {
      setPinNotice(null)
      if (chatPinsError === 'pin_limit') clearChatPinsError()
    }, 8000)
    return () => window.clearTimeout(timeout)
  }, [pinStatus, chatPinsError, clearChatPinsError])

  return {
    messageToDisplayIdx, navigateToTurn, chatNav, turnStepAnnouncement, chatPins, chatPinsLoading, isPinned, setPendingPinnedJump, handleEditLastRequest, handleJumpToPinnedMessage, handleJumpToQuote,
    handleJumpToPin, handleJumpToSearchHit, handlePutPinInComposer, handleTogglePinForMessage, handleUnpinById, handleShowPins, pinError, pinStatus, dismissPinStatus, pageWalkShown, cancelPageWalk, quoteJumpFor, quoteMark,
  }
}
