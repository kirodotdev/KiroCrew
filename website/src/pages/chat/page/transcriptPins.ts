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
import { usePaneOnline } from '../../../lib/offlineReading'
import type { ChatMessage } from '../../../types'
import { i18nT } from '../../../i18n/t'
import { buildMessageToDisplayIdx, supersededSuccessorIdx } from '../groupDisplayItems'
import { userResendText } from '../userMessageText'
import { findQuotedReply } from '../quotedReply'
import { mayEdit } from '../../../api/editRule'
import { useEditRuleViewer } from '../../../hooks/sharedCrew/useSharedCrew'

/**
 * The row a jump to `messages[idx]` should land on. A superseded steer is not
 * drawn; the server names the row that ran in its place (`meta.supersededBy`,
 * `superseded_steer._retire_superseded_steer_row`), so a pin, quote or link saved
 * before the drain lands there. Returns `idx` when the row is not superseded or
 * its successor is not in `messages`, which is exactly when the row is still
 * drawn (`isHiddenSupersededSteer`).
 */
export function drawnSuccessorIdx(messages: ChatMessage[], idx: number): number {
  // The same rule that hides the row, so a jump lands exactly where the row
  // is no longer drawn and nowhere else.
  const at = supersededSuccessorIdx(messages, idx)
  return at >= 0 ? at : idx
}

/** Where the message a jump names sits in `messages`: by `mid` when the jump has one,
 *  else by `ts`. A mid in hand never falls through to ts, which takes a same-tick twin. */
function indexOfMessage(messages: ChatMessage[], ts: string, mid?: string): number {
  return mid
    ? messages.findIndex(m => (m.meta as Record<string, unknown> | undefined)?.mid === mid)
    : messages.findIndex(m => m.ts === ts)
}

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

/** SINGLE writer for the not-found copy, so a new origin cannot reach the reader
 *  wearing another origin's wording. */
const jumpUnavailableNotice = (origin: PendingJumpOrigin): string =>
  origin === 'earlier' ? i18nT('components.chatPane.earlier_messages_unavailable')
    : origin === 'link' || origin === 'search' ? i18nT('pages.chat.deepLink.message_unavailable')
      : origin === 'quote' ? i18nT('pages.chat.quoteCard.message_unavailable')
        : i18nT('pages.chat.pins.message_unavailable')

interface TranscriptPinsOptions {
  embedded?: boolean
  dispatch: AppDispatch
  isMobile: boolean
  activeSlot: string | null
  messages: ChatMessage[]
  messagesRef: MutableRefObject<ChatMessage[]>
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
  /** The top-down layout: turns are drawn newest first. */
  topDown?: boolean
}

/**
 * Navigating the transcript: turn navigation and the Alt+Up/Down stepper, pinned
 * messages (pin, unpin, notices), and the jumps to a pinned, quoted or last-edited
 * message, including paging back until the target loads.
 *
 * Called from ChatPage at the position its statements held, so React registers its effects in the same order.
 */
export function useTranscriptPins({
  embedded, dispatch, isMobile, activeSlot, messages, messagesRef, slotRunning, splitMode, crewWindow, slotHasMore, slotOldestIndex, cursorIsForActiveSlot, loadingOlder, activeViewIsBoundedPage,
  isWelcomeState, activeSlotRemoteBound, scrollerRef, search, navToDisplayIndex, navToMessage, pinnedJumpChrome, scrollToPinnedPrompt, rowOfMessage, markStep, markJump, splitFeatureEnabled, regenerating, setEditLast, editSeqRef,
  renderedDisplayItems, renderedTranscript, rowsTrailList, insertIntoComposer, jumpWalkingRef, topDown = false,
}: TranscriptPinsOptions) {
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
    // Top-down: the composer dock covers the scroller's top edge, and
    // pinnedJumpChrome then measures what the turn must clear.
    navToDisplayIndex(displayIndex, { behavior: opts?.instant ? 'auto' : 'smooth', align: 'start', offset: topDown ? -pinnedJumpChrome() : -24 })
  }, [navToDisplayIndex, topDown, pinnedJumpChrome])

  // The transcript renders the deferred `renderedTranscript` snapshot; while a
  // history page lands, live indexes lead the rows on screen. The minimap's
  // messages and `messageToDisplayIdx` map come from that same rendered frame,
  // so a marker's display index always names the virtualizer row on screen.
  // One per-turn derivation: `sections` feeds the turn minimap; `links` feeds the
  // Navigation tab. Both read the deferred snapshot, so the link list trails a
  // landing history page by one deferred commit -- deliberate, and harmless for
  // a side panel.
  const chatNav = useChatNavigation(renderedTranscript.messages, messageToDisplayIdx)
  // The turns in screen order (ascending display index), as the minimap draws
  // them and Alt+↑ / Alt+↓ steps them. The top-down rows go newest block first,
  // and a steer or parked send stays in its prompt's block after the prompt
  // (`opensTurnBlock`), so that list is sorted by display index: a plain
  // reverse would put the steer above its prompt. Ties keep message order.
  const screenNavSections = useMemo(
    () => (topDown
      ? chatNav.sections.slice().sort((a, b) => a.displayIdx - b.displayIdx || a.msgIdx - b.msgIdx)
      : chatNav.sections),
    [chatNav.sections, topDown],
  )
  // Alt+↑ / Alt+↓ step through the same turns by way of the pinned-prompt jump.
  // Single chat only: split view draws its sessions as panes, a crew window
  // covers this transcript, and an embedded chat is not the page the keyboard
  // drives.
  const turnStepAnnouncement = useTurnStepper({
    active: !embedded && !(splitMode && splitFeatureEnabled) && !crewWindow && !isWelcomeState && !!activeSlot,
    // Screen order, so Alt+↑ still steps toward the turn drawn above.
    // `newestFirst` numbers each turn by its chronological rank, so the
    // announced number still counts from the oldest turn.
    turns: screenNavSections,
    newestFirst: topDown,
    windowed: slotHasMore && cursorIsForActiveSlot,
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
  const [pendingPinnedJump, setPendingPinnedJump] = useState<{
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
  } | null>(null)
  // Async page completions belong to the jump object that started them. A
  // loading-state render keeps that identity; a replacement jump or chat switch
  // does not.
  const pendingPinnedJumpRef = useRef(pendingPinnedJump)
  pendingPinnedJumpRef.current = pendingPinnedJump
  const activeSlotRef = useRef(activeSlot)
  activeSlotRef.current = activeSlot
  const pinnedJumpPageLoadsRef = useRef(0)
  // Reads `messagesRef`, not `messages`: the array is new on every streamed
  // frame, and this resolver sits under `handleJumpToQuote`, a transcript
  // renderers memo dep, so a `messages` dep re-rendered every mounted row on
  // every frame. The pending-jump effect below lists `messages` itself, so it
  // still re-resolves when paged rows land.
  const jumpToLoadedPinnedMessage = useCallback((messageTs: string, mid?: string, fill = false, landed = false, landUnderCard = false): boolean => {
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
    } else if (!navToMessage(messages[msgIdx], { behavior: 'smooth', align: 'center' })) return false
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
    if (fill && m.role === 'user') insertIntoComposer(userResendText(m.content, m.meta))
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
    const msgs = messagesRef.current
    for (let i = msgs.length - 1; i >= 0; i--) {
      if (msgs[i].role !== 'user') continue
      // A steer taken back draws no bubble, so it has nothing to edit.
      if (msgs[i].meta?.steerState === 'retracted') continue
      // Only the viewer's own rows are editable (`api/editRule`): the newest of those.
      if (!mayEdit(editViewer, msgs[i].meta as Record<string, unknown> | undefined)) continue
      if (!navToMessage(msgs[i], { behavior: 'auto', align: 'center' })) return
      setEditLast({ seq: ++editSeqRef.current, ts: msgs[i].ts || '', index: i })
      return
    }
  }, [activeSlot, slotRunning, regenerating, activeSlotRemoteBound, navToMessage, editSeqRef, messagesRef, setEditLast, editViewer])
  /** True when the jump (and its fill) landed now; false when it is pending or unavailable. */
  const handleJumpToPinnedMessage = useCallback((messageTs: string, mid: string | undefined, { origin, fill, landUnderCard }: { origin: PendingJumpOrigin; fill?: boolean; landUnderCard?: boolean }): boolean => {
    // A jump that lands at once replaces a pending one, so its fill cannot fire later.
    if (jumpToLoadedPinnedMessage(messageTs, mid, fill, origin === 'link', landUnderCard)) { setPendingPinnedJump(null); return true }
    // Pending while the message may still turn up: older history to page in, a
    // cursor that still describes another chat, or rows on screen that trail
    // the list, where a loaded message has no row yet (the effect below waits
    // for the rows before it reads the message as gone).
    if (activeSlot && (rowsTrailList || !cursorIsForActiveSlot || (slotHasMore && slotOldestIndex > 0))) {
      pinnedJumpPageLoadsRef.current = 0
      setPinNotice(null)
      setPinLoadError(null)
      setPendingPinnedJump({ slotKey: activeSlot, messageTs, mid, origin, fill, landUnderCard })
      return false
    }
    // Same writer as the async branch below, so the synchronous dead-link case
    // cannot drift into pin wording while the paging case reports the truth.
    setPinNotice(jumpUnavailableNotice(origin))
    return false
  }, [activeSlot, cursorIsForActiveSlot, jumpToLoadedPinnedMessage, rowsTrailList, slotHasMore, slotOldestIndex])
  // A sent quote card jumps to the quoted row through the pinned-message jump,
  // which already pages older history in when the target is off the loaded window.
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
      setPendingPinnedJump(null)
      setQuoteMark({ ts, mid: mid ?? null, quoted })
    }
  }, [messagesRef, jumpToLoadedPinnedMessage])
  // The pins list's own entry point, so pin copy is claimed HERE by a caller that
  // means it rather than inherited by one that passed nothing.
  const handleJumpToPin = useCallback((messageTs: string, mid?: string) => {
    handleJumpToPinnedMessage(messageTs, mid, { origin: 'pin' })
  }, [handleJumpToPinnedMessage])
  // The history search's "Show in chat": the same jump, which pages older
  // history in for a hit the loaded rows do not reach, and flashes the row.
  const handleJumpToSearchHit = useCallback((messageTs: string, mid?: string) => {
    handleJumpToPinnedMessage(messageTs, mid, { origin: 'search' })
  }, [handleJumpToPinnedMessage])
  // Put in composer on a pinned user message: the same jump, plus one composer
  // fill. True only when the fill happened now, so the button claims nothing a
  // pending page-in may still fail to do.
  const handlePutPinInComposer = useCallback((messageTs: string, mid?: string): boolean => (
    handleJumpToPinnedMessage(messageTs, mid, { origin: 'pin', fill: true })
  ), [handleJumpToPinnedMessage])
  // Any pending jump pages its own history and writes the scroll position itself, so a scroll event must not abort the page in flight.
  const jumpPending = !!pendingPinnedJump
  useEffect(() => {
    if (!jumpWalkingRef) return
    jumpWalkingRef.current = jumpPending
    return () => { jumpWalkingRef.current = false }
  }, [jumpPending, jumpWalkingRef])
  useEffect(() => {
    if (!pendingPinnedJump) return
    if (pendingPinnedJump.slotKey !== activeSlot) {
      pinnedJumpPageLoadsRef.current = 0
      setPendingPinnedJump(null)
      return
    }
    // Captured per effect run so the async branches below report the entry point
    // this jump came from, not whichever one ran last.
    const notFoundNotice = jumpUnavailableNotice(pendingPinnedJump.origin)
    // A fetch that errored is transient, so the not-found copy would tell the reader
    // their history is gone. `link` shares the retry copy: it makes no origin claim.
    const loadFailedNotice = pendingPinnedJump.origin === 'earlier' || pendingPinnedJump.origin === 'link' || pendingPinnedJump.origin === 'search'
      ? i18nT('components.chatPane.earlier_messages_load_failed')
      : notFoundNotice
    // Split View and a crew window hide this chat's composer, so a pending fill
    // that lands while either is open is dropped.
    const fill = pendingPinnedJump.fill && !(splitMode && splitFeatureEnabled) && !crewWindow
    if (jumpToLoadedPinnedMessage(pendingPinnedJump.messageTs, pendingPinnedJump.mid, fill, pendingPinnedJump.origin === 'link', pendingPinnedJump.landUnderCard)) {
      pinnedJumpPageLoadsRef.current = 0
      // A jump resolved against the bounded page is provisional: the full
      // transcript prepends older rows, so re-resolve once it has replaced it.
      // The composer fill is not: it happened once, just now.
      if (!activeViewIsBoundedPage) setPendingPinnedJump(null)
      else if (pendingPinnedJump.fill) setPendingPinnedJump({ ...pendingPinnedJump, fill: false })
      return
    }
    // The rows on screen trail the list: a page that just landed, the target
    // with it, has no rows yet. Nothing is decided until the rows catch up,
    // which runs this effect again (`rowsTrailList`). Read as gone here, a
    // message on the oldest page would be reported unavailable one commit
    // before its row draws. A jump to a message that is not loaded yet
    // decides nothing from the rows: it needs the next older page either way.
    const targetLoaded = indexOfMessage(messages, pendingPinnedJump.messageTs, pendingPinnedJump.mid) >= 0
    if (rowsTrailList && targetLoaded) return
    // The cursor still describes the chat we left; wait for the switch to settle
    // rather than read its has-more as this chat's.
    if (!cursorIsForActiveSlot) return
    // Loaded, with the rows caught up, yet no row draws it: the message renders
    // as nothing here. An older page cannot draw it, so walking on would page
    // the whole history in only to give the same answer. A bounded page is the
    // exception: the full transcript has not replaced it yet.
    if (targetLoaded && !activeViewIsBoundedPage) {
      pinnedJumpPageLoadsRef.current = 0
      setPinNotice(notFoundNotice)
      setPendingPinnedJump(null)
      return
    }
    if (!slotHasMore || slotOldestIndex <= 0) {
      pinnedJumpPageLoadsRef.current = 0
      setPinNotice(notFoundNotice)
      setPendingPinnedJump(null)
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
    // about. The real fix for a very distant pin is a server query that fetches
    // AROUND a message id; until that exists, paging is the honest behaviour.
    pinnedJumpPageLoadsRef.current += 1
    if (inspectorOn()) devLog('OLDER', `jump p${pinnedJumpPageLoadsRef.current}`)
    const requestedJump = pendingPinnedJump
    const requestStillOwnsJump = () => (
      pendingPinnedJumpRef.current === requestedJump
      && activeSlotRef.current === requestedJump.slotKey
    )
    void dispatch(loadOlderMessages()).unwrap().then(result => {
      if (requestStillOwnsJump() && result === null) {
        pinnedJumpPageLoadsRef.current = 0
        setPinNotice(notFoundNotice)
        setPendingPinnedJump(null)
      }
    }).catch(err => {
      // Cancelled or refused means the user switched chat, not that the pin is
      // unreachable.
      if (isSupersededPagingRejection(err)) return
      // A replacement jump is stale too: only the request that still owns the
      // pending jump may report failure.
      if (!requestStillOwnsJump()) return
      pinnedJumpPageLoadsRef.current = 0
      setPinLoadError(loadFailedNotice)
      setPendingPinnedJump(null)
    })
  }, [
    activeSlot,
    activeViewIsBoundedPage,
    crewWindow,
    cursorIsForActiveSlot,
    dispatch,
    jumpToLoadedPinnedMessage,
    loadingOlder,
    // The resolver reads the rows through `messagesRef`, so a page of older
    // rows landing must re-run this effect on its own.
    messages,
    pendingPinnedJump,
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
  const pinError = pinLoadError ?? (chatPinsError && chatPinsError !== 'pin_limit'
    ? i18nT(chatPinsError === 'pin' ? 'pages.chat.pins.pin_failed' : 'pages.chat.pins.unpin_failed')
    : null)
  const pinStatus = pinNotice ?? (chatPinsError === 'pin_limit' ? i18nT('pages.chat.pins.pin_limit_reached') : null)
  // While any jump (the pinned card, a search hit, a quote, a link, a pin)
  // waits for older messages and their rows (a far one can take many pages),
  // the transcript's older-messages spinner shows; the reader's own
  // deliberate scroll ends the jump.
  const pageWalkShown = !!pendingPinnedJump
  // Committed at once: the caller aborts the jump's page right after, and the
  // store's update of that abort renders on its own, ahead of a state update a
  // scroll event queued. Left queued, that render still saw the jump waiting
  // with no page in flight and asked for the same page again.
  const cancelPageWalk = useCallback(() => { flushSync(() => setPendingPinnedJump(null)) }, [])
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
    messageToDisplayIdx, navigateToTurn, chatNav, screenNavSections, turnStepAnnouncement, chatPins, chatPinsLoading, isPinned, setPendingPinnedJump, handleEditLastRequest, handleJumpToPinnedMessage, handleJumpToQuote,
    handleJumpToPin, handleJumpToSearchHit, handlePutPinInComposer, handleTogglePinForMessage, handleUnpinById, handleShowPins, pinError, pinStatus, dismissPinStatus, pageWalkShown, cancelPageWalk, quoteJumpFor, quoteMark,
  }
}
