import { useState, useRef, useCallback, useEffect, useMemo } from 'react'
import KeyboardChatViewport from './chat-input/KeyboardChatViewport'
import { conductorDefaultPicker, crewApprovalDecidableHere, crewModeRoot, crewRootOf, showsAsCrewMode } from '../lib/crewMode'
import CrewApprovalCards, { MateApprovalCards } from './crew/CrewApprovalCards'
import MateWorkerQuestions from './crew/MateWorkerQuestions'
import { CrewSteerUnrecordedNotice, CrewWorkerComposerGate } from './crew/CrewWorkerComposerGate'
import { CrewModeComposerChip } from './crew/CrewModeMarks'
import { useChatPaneCrewModeChip } from './ChatPaneCrewModeChip'
import { useChatPaneMemorySwitch } from './useChatPaneMemorySwitch'
import { useCrewRoot } from './crew/useCrewRoot'
import { X } from 'lucide-react'
import { SplitGlyph } from './SplitGlyph'
import { useQuery } from '@tanstack/react-query'
import ChatMessageList from '../app-sdk/ChatMessageList'
import ChatPaneHistorySearch from './chatHistorySearch/ChatPaneHistorySearch'
import JumpRevealContext from '../hooks/JumpRevealContext'
import { useMessageSearch } from '../hooks/useMessageSearch'
import { RunInTerminalOriginSlot } from './runInTerminalScope'
import type { VirtualTranscriptHandle } from '../app-sdk/ChatMessageList'
import { EdgeFade, JumpToBottomButton } from '../app-sdk/ChatScrollChrome'
import { createTranscriptVersioner } from '../chat-core/transcript/transcriptVersion'
import { DOCK_CLEARANCE_PX, DOCK_PRECARDS_ATTR, TOP_DOWN_DOCK_MIN_H, topDownDockMaxHeight, topDownDockTop, useComposerDockMetrics, useDockOverflowMark } from '../pages/chat/composerDockMetrics'
import ComposerFocusOrder from '../pages/chat/ComposerFocusOrder'
import { TOP_OVERLAY_ATTR, TOP_OVERLAY_GROWS } from '../pages/chat/browserLiveClearance'
import ChatInput from './ChatInput'
import { DeliveryWarningStrip } from './DeliveryWarningStrip'
import { useDeliveryWarningStrip, type RecoveredSends } from './useDeliveryWarningStrip'
import { mergePaneSends, paneRestoreText, parsePaneSent, type PaneSentRestore } from './useChatPaneSend'
import { busySteerFlag } from './chat-input/busySend'
import { stagedProjectTurnKey } from './chat-input/stagedProject'
import { withQueuedAsBubbles } from './chat/crewmateBubbles'
import { filterCrewmateChatWithLiveCards, withAgentCardRows } from './chat/crewmateLiveCards'
import { useDrivingRuns, useForgetGoneRuns } from '../pages/chat/turnLiveCards'
import { useShowingVersion } from '../hooks/useComputerUseFrame'
import { crewmateFollowUps } from './chat/crewmateChips'
import { AWAITING_REPLY_ACTIVITY, useCrewmateAwaitingReply } from './chat/useCrewmateAwaitingReply'
import { preparingCaption as preparingCaptionFor } from './chat/preparingCaption'
import CrewmateLiveActivity from './chat/CrewmateLiveActivity'
import { currentThinking, thoughtLine } from './chat/liveThought'
import PreparingReplyBubble from './chat/PreparingReplyBubble'
import { deliveredByOthers, useUnreadLanding } from './chat/useUnreadLanding'
import { useSenderTest } from '../pages/chat/shared-crew/MessageByline'
import { isSectionMarkerRow } from '../pages/chat/SectionMarkerRow'
import { useChatSetting } from '../hooks/useChatSetting'
import { useRedactionHostsReload } from './chat/useRedactionHostsReload'
import ErrorNotice from './ErrorNotice'
import { useNoticeHidden } from '../hooks/useOutageStand'
import { GUIDE_KEEP_CLEAR } from '../guide/trustRoot'
import VoicePlaybackNotice from './VoicePlaybackNotice'
import StatusNotice from './StatusNotice'
import { Btn } from './ui'
import ChatDropOverlay from './ChatDropOverlay'
import { ReadOnlyCodeCtx } from './markdown/contexts'
import PaneDim from './PaneDim'
import PendingQuestionCard from './PendingQuestionCard'
import QueueStack, { SubagentDeliveryProgress, splitPaneMessages } from './QueueStack'
import McpLoadingBar from '../pages/chat/McpLoadingBar'
import { ChatTranscriptSkeleton } from './ChatTranscriptSkeleton'
import SubagentProgressBar from '../pages/chat/SubagentProgressBar'
import ActivityDock from '../pages/chat/backgroundTasks/ActivityDock'
import ChatFooter, { allToolCallsReturned, transcriptActivityKey, turnSentHere } from '../pages/chat/ChatFooter'
import { useChatProjectDir, useChatRunsHere, useEnvironmentStartLabel, useSlotRunsHere } from './sessionEnvironmentHooks'
import { ChatProjectDirCtx, ChatRunsHereCtx } from './markdown/contexts'
import PinnedPrompt from '../pages/chat/PinnedPrompt'
import SessionTitleControl from '../pages/chat/SessionTitleControl'
import { pinCandidateKey, usePinnedPrompt } from '../pages/chat/usePinnedPrompt'
import { useChatPanePromptAbove } from './useChatPanePromptAbove'
import { PROMPT_ABOVE_IDX } from '../utils/pinnedPrompt'
import { useJevAutoSend } from '../pages/chat/useJevAutoSend'
import { useConnected } from '../hooks/useConnected'
import { useProjectGit } from '../hooks/useProjectGit'
import type { DisplayItem } from '../pages/chat/types'
import { viewSubagentSlots } from '../lib/subagentReplayScope'
import { useSlotActivity } from '../pages/members/useSlotActivity'
import { agentOrDefaultLabel } from '../utils/agentLabel'
import { sessionMemoryTag } from '../lib/agentMemorySource'
import { SlotProvider } from '../providers/SlotContext'
import { useProvider } from '../providers'
import { useConnectionsUiEnabled } from '../hooks/useConnectionsUi'
import { useSessionPalette } from '../hooks/useSessionPalette'
import { announcementTail, pendingApprovalsOf, useTranscriptAnnouncement } from '../hooks/useTranscriptAnnouncement'
import { useUserRowSpeaker } from '../pages/chat/shared-crew/MessageByline'
import { resolveSessionColor, headerBandStyle } from '../utils/sessionColors'
import { legacyCodexEffort } from '../hooks/useInteractiveModels'
import { selectionCapabilitiesFailed } from '../lib/effort'
import { isUnpinnedModel } from '../lib/jevRoute'
import { useQueuedMessageActions } from '../hooks/useQueuedMessageActions'
import { usePinnedScrollOrigin } from '../hooks/usePinnedScrollOrigin'
import { useAppSelector, useAppDispatch, useAppStore, store } from '../store'
import { PANE_HYDRATE_LIMIT, selectPageLoaded, selectSlotMessages, selectSlotStreamState, selectSlotToolLog, selectComposerBusy, hydrateSlotMessages, clearSlotHydrated, holdHydratedSlotPane, appendSlotMessage, loadOlderMessages, loadOlderSlotMessages, stageToMainComposer, pendingQuestionFor } from '../store/chatSlice'
import { takeHeldText, useHeldText } from '../utils/composerRestore'
import { useHeldWindowWarm } from './chat/useHeldWindowWarm'
import { deriveFollowUpOptions } from '../app-sdk/protocol'
import { useShownFollowUps } from '../app-sdk/chatPanelHideContext'
import { appendFollowUpOption, removeFollowUpOption, selectSingleFollowUpOption, type OwnedSuffix } from '../lib/followUpToggle'
import { CONTENT_WIDTH, loadChatConfig, type ChatConfig } from '../pages/chat/ChatSettings'
import { chatColumnWidth } from '../pages/chat/contentWidth'
import { useIsMobile } from '../hooks/useIsMobile'
import { tryQuickSend } from '../lib/quickSend'
import { mergeReplyIntoDraft } from '../utils/chatDrafts'
import { COMPOSE_SEND_EVENT, type ComposeSendDetail } from './chat/GrillCard'
import { expandAll, mergeCarriedDraft } from '../utils/pasteTokens'
import { useSelectionQuoteAsk } from '../chat-core/composer/selectionActions'
import FlyingQuote from './FlyingQuote'
import { revealComposer } from '../pages/chat/composerFocus'
import { api } from '../api/client'
import { useNoteChips } from './chat/noteChips'
import { releaseUnobservedPaneSlot, slotMessagesQueryKey } from '../api/slotMessagesQuery'
import { Composer, type ComposerHandle, type ComposerVoiceOptions } from '../chat-core/composer/Composer'
import { PANE_DICTATION_SCOPE, markDictated, noteComposerEdit } from '../chat-core/composer/dictationProvenance'
import { slotApprovalMode } from '../utils/slotApprovalMode'
import { isUntitledSession, sessionDisplayTitle } from '../utils/sessionDisplayTitle'
import { isComposerSendHeld } from '../utils/composerSendHolds'
import { i18nT } from '../i18n/t'
import { answerRejectedMessage } from '../utils/questionAnswers'
import { fetchDashboardConfig } from '../api/dashboardConfigQuery'
import type { ChatPaneProps } from './ChatPaneProps'
import { useChatPaneDraft } from './useChatPaneDraft'
import { useSentPromptHistory } from './useSentPromptHistory'
import { useChatPaneUploads } from './useChatPaneUploads'
import { useChatPanePickerModels, useChatPanePickerActions } from './useChatPanePickers'
import { ChatPaneAgentMenu, ChatPaneModelMenu, ChatPaneProjectMenu } from './ChatPanePickerMenus'
import { useChatPaneSend } from './useChatPaneSend'
import { useChatPaneStop, useChatPaneRunSync } from './useChatPaneTurnControl'
import { useChatPaneContinue } from './useChatPaneContinue'
import { useChatPaneScrollerTop } from './useChatPaneScrollerTop'
import { READ_ONLY_DROP, READ_ONLY_RESUME, ReadOnlyApprovalCard, useReadOnlyTranscriptGuard } from './ChatPaneReadOnly'
import { useChatPaneRenderers, ChatPaneAboveRows, ChatPaneOpenFullLink } from './ChatPaneTranscript'
import { useQuoteJump } from '../pages/chat/useQuoteJump'
import { useSearchHitWalk } from '../pages/chat/useSearchHitWalk'
import SearchHighlightContext from '../hooks/SearchHighlightContext'
import type { ChatHistoryHit } from '../api/client'
import { slotRowByKey } from '../store/slotIndex'
import { slotIsRemoteBound } from '../store/slotIdentity'
import { isChatPageSurface } from '../utils/channelOrigin'
import { useMarkTranscriptShown } from '../hooks/useAckCronNotesInView'
import { platformShortcut } from '../utils/platform'
import { showsSubagentWork } from '../pages/chat/sessionLane'
import { useChatPaneSessionControls } from './ChatPaneSessionControls'
import { useMoveToBackgroundShortcut } from '../pages/chat/backgroundTasks/moveAllToBackground'

export type { PaneLeading } from './ChatPaneProps'
// Side Chat runs the same upload flow under a key of its own.
export { useChatPaneUploads } from './useChatPaneUploads'

/**
 * ChatPane — one live chat session in the native session grid.
 *
 * Renders the REAL native <ChatInput> inside <SlotProvider> with the full
 * per-slot composer (model/agent/approval-mode pickers, attachments, QueueStack).
 * Messages stream live from the store; per-slot metadata comes from
 * s.dashboard.slots. Server reads/writes go through React Query + the api client.
 */

/** Older pages a crewmate pane fetches on its own while looking for the
 *  crewmate's last words (about a thousand rows at the older-page size). */
const CREWMATE_AUTO_WALK_MAX_PAGES = 10
/** What a spent offer shows: nothing, with one identity across renders. */
const NO_PANE_FOLLOW_UPS: readonly string[] = Object.freeze([])


export default function ChatPane({
  slotKey,
  focused,
  onFocus,
  onRemove,
  onSplitRight,
  onSplitDown,
  onOpenFull,
  onReplaceSession,
  carryHostDraft,
  draftHost,
  agentLocked,
  composerInput: ComposerInput = ChatInput,
  frameless,
  topInset = 0,
  followContentWidth,
  pushToTalk = false,
  findInChat = false,
  historySearchHost,
  onHistorySearchOpenChange,
  onHistorySearchOpener,
  hideEmptyHint,
  noSignIn = false,
  openSideChat,
  leading,
  onFileOpen,
  onFolderOpen,
  onOpenCrewTab,
  onOpenCapabilities,
  onArtifactOpen,
  busyMode = 'split',
  crewmate,
  crewmateShown = true,
  onOpenCrewWorkLog,
  appInPanel,
  onOpenApp,
  historyKnown = false,
  threads,
  onSessionOpen,
  sessions,
  activeSession,
  foldBefore,
  appSessionControls = false,
  readOnly = false,
  readOnlyFooter,
}: ChatPaneProps) {
  const dispatch = useAppDispatch()
  const provider = useProvider()
  // Same gate the main chat uses: hide a Connections-owned OAuth banner only
  // while the card that owns that flow is reachable.
  const connectionsUiOn = useConnectionsUiEnabled()
  const draft = useChatPaneDraft(slotKey, draftHost)
  const {
    input, setInput, pendingFiles, setPendingFiles, pendingDirs, composerPastes, carryIntoComposer,
    slotKeyRef, inputRef, pendingFilesRef, mountedRef, restoreIntoComposer, isApplied,
  } = draft
  // Read only, the unsent draft shown to copy: its text with each collapsed
  // paste spelled out, then its attached files, one per line.
  const readOnlyKept = readOnly ? [input.trim() ? expandAll(input, composerPastes.blocks) : '', ...pendingFiles].filter(Boolean).join('\n') : ''
  // In-pane report of a title rename / regenerate that did not land (#9727):
  // the main header routes the same failure into its action banner.
  const [titleError, setTitleError] = useState<{ title: string; message: string } | null>(null)
  // A search jump can page beyond this pane's held transcript. A rejected page
  // stays as an error until dismissed or the reader tries another jump.
  const [historyLoadError, setHistoryLoadError] = useState<{ slot: string; message: string } | null>(null)
  // The transcript is virtualized (chat-core P5-e): ChatMessageList owns the
  // scroller and the stick-to-bottom follow through VirtualTranscript. The pane
  // keeps the element ref for the pinned-prompt hook, a handle for the jump
  // pill, and the rendered at-bottom state that shows it.
  const scrollerRef = useRef<HTMLDivElement | null>(null)
  const paneRootRef = useRef<HTMLDivElement | null>(null)
  useReadOnlyTranscriptGuard(scrollerRef, readOnly, slotKey)
  // A read-only pane draws no composer, so text handed back to it (a card
  // answer whose wait ended or whose send was refused, by any path) shows in the
  // footer to copy. Hiding the notice leaves the draft as it is.
  const [hiddenDraft, setHiddenDraft] = useState<string | null>(null)
  usePinnedScrollOrigin(paneRootRef)
  const listRef = useRef<VirtualTranscriptHandle | null>(null)
  const [isAtBottom, setIsAtBottom] = useState(true)
  const scrollToBottom = useCallback(() => { listRef.current?.scrollToBottom() }, [])
  // A wheel or touch move on the pinned prompt card is forwarded to the
  // scroller, so the scroller's own listeners never see it. Tell the pane's
  // older-history walk it was the reader, or a flick on the card that reaches
  // the top would never load earlier messages.
  const noteReaderInput = useCallback(() => { listRef.current?.noteReaderInput?.() }, [])
  // Follow-up bar layout: the same persisted setting ChatPage reads, kept live
  // the same way (ChatPage.tsx's reload listener) — a pane is long-lived, so a
  // one-shot read would leave it on the old layout after the user changes the
  // setting while split view is open.
  const [chatConfig, setChatConfig] = useState<ChatConfig>(loadChatConfig)
  const phoneLayout = useIsMobile()
  // The top-down layout. Phones keep the bottom composer, as on the main chat
  // page. So does a crewmate's chat (the Members page DM): its unread landing
  // (useUnreadLanding) reads the bottom geometry, the plain `pane:<slot>`
  // anchor and chronological rows. Read before the pinned-prompt hook, whose
  // jumps (the quote jump below) land clear of the top dock with it on.
  const topDown = chatConfig.topDownLayout && !phoneLayout && !crewmate
  // Pinned-prompt banner — the same hook the main chat's transcript controller
  // wears (chat-core P5-d). The list to index comes from ChatMessageList
  // (`onDisplayItems` turns its row indexing on); with only the viewport
  // window mounted, a gap at the hand-off line is unmounted spacer, so the
  // hook must wait for the row (`requiresMountedHandoff`) exactly as the main
  // chat does.
  const pin = usePinnedPrompt({ scrollerRef, requiresMountedHandoff: true, liveEdgeAtTop: topDown })
  const { displayItemsRef: pinItemsRef, updatePinnedPrompt, onScrollPin, setPinned, setPinExpanded } = pin
  const onDisplayItems = useCallback((items: DisplayItem[]) => {
    pinItemsRef.current = items
    // A new turn shifts geometry with no scroll event of its own (ChatPage
    // recomputes on its rendered list for the same reason). Layout-effect
    // timing: the rows carrying the new indices are already in the DOM.
    updatePinnedPrompt()
  }, [pinItemsRef, updatePinnedPrompt])
  // A different session starts collapsed with nothing pinned.
  useEffect(() => { setPinned(null); setPinExpanded(false) }, [slotKey, setPinned, setPinExpanded])
  // This pane draws the slot's subagent cards, so the gateway's durable replay is asked for it.
  useEffect(() => (slotKey ? viewSubagentSlots([slotKey]) : undefined), [slotKey])
  const getDisplayItems = useCallback(() => pinItemsRef.current, [pinItemsRef])
  // Which slot's authoritative page has landed in the store. A live frame can
  // put a partial transcript in `slotMessages` before this fetch resolves; the
  // unread landing waits for this rather than reading that partial list.
  const [hydratedSlot, setHydratedSlot] = useState<string | null>(null)
  const mountRowIndex = useCallback((index: number) => { listRef.current?.mountIndex(index) }, [])
  const transcriptRestoreOwned = useCallback(() => listRef.current?.restoreGate ?? false, [])

  const allMessages = useAppSelector((s) => selectSlotMessages(s, slotKey))
  // ↑/↓ prompt history for this pane's composer, on the same terms as ChatPage.
  const sentMessages = useSentPromptHistory(allMessages, slotKey)
  const activeSlot = useAppSelector((s) => s.chat.activeSlot)
  // Consume a Side Chat → composer hand-off staged for THIS pane's slot. Keyed
  // by slot so a member's hand-off merges into that member's own composer and
  // is never picked up by the dashboard ChatPage (which guards on its active
  // slot too). Merge into the live composer — never replace — mirroring the
  // pane's own draft-recovery seam; the user sends when they choose.
  const mainComposerAppend = useAppSelector((s) => s.chat.mainComposerAppend)
  useEffect(() => {
    if (!mainComposerAppend || mainComposerAppend.slot !== slotKey) return
    const text = mainComposerAppend.text
    dispatch(stageToMainComposer(null))
    const carried = carryIntoComposer(text, [])
    setInput((cur) => mergeCarriedDraft(cur, carried))
  }, [mainComposerAppend, slotKey, dispatch, carryIntoComposer, setInput])
  // Text `keepInComposer` held for this slot (the browser would not store it) enters through that hand-off.
  // Read the live store, not this render's value: another host may have staged
  // its own held text earlier in this same commit.
  const reduxStore = useAppStore()
  const heldText = useHeldText(slotKey)
  useEffect(() => {
    if (heldText === undefined || reduxStore.getState().chat.mainComposerAppend) return
    const text = takeHeldText(slotKey)
    if (text !== undefined) dispatch(stageToMainComposer({ slot: slotKey, text }))
  }, [heldText, mainComposerAppend, slotKey, dispatch, reduxStore])
  const streamState = useAppSelector((s) => selectSlotStreamState(s, slotKey))
  const toolsReturned = useAppSelector((s) => allToolCallsReturned(selectSlotToolLog(s, slotKey)))
  const running = streamState !== 'idle'
  // Per-slot context-window usage for the input-bar ring (mirrors ChatPage; the
  // store keys these by slot). Undefined until the slot has a reading: the ring
  // still renders, as unknown rather than a measured 0%.
  const contextPct = useAppSelector((s) => s.chat.slotContextPct[slotKey])
  const contextTokens = useAppSelector((s) => s.chat.slotContextTokens?.[slotKey])
  // Prefer the warm's value: this pane's own query is staleTime:Infinity, so its
  // has_more freezes at mount while a later bounded warm can truncate the cache.
  const warmHasMore = useAppSelector((s) => s.chat.slotPaneHasMore?.[slotKey])
  const paneSlot = useAppSelector((s) => slotRowByKey(s.dashboard.slots, slotKey))
  // Children accepted but still queued behind the spawn caps: delegated work the
  // slots frame's `subagents_running` does not count. Read only as the pill
  // seam's `delegatedOnly` input, so this caption and the header pill resolve
  // one moment the same way. The caption itself shows only while the crewmate's
  // own turn runs (`crewmateTyping`); delegated work after the turn, started or
  // queued, is the header pill's and the roster's to show.
  const paneQueued = useAppSelector((s) => (s.chat.subagentQueued?.[slotKey] ?? 0) > 0)
  const paneRunsHere = useSlotRunsHere(paneSlot && paneSlot.executor !== 'remote' ? paneSlot.key : null)
  const paneProjectDir = useChatProjectDir(paneSlot)
  const paneChatRunsHere = useChatRunsHere(paneSlot)
  // A Split View pane holding a Crew Mode worker follows the main pane's rule:
  // its approval is decided only on the conductor's card (no band here), and a
  // closed conductor turns its composer off. A pane holding the conductor keeps
  // its approval cards (edge review R3 G3, Z1).
  const paneCrewRoot = crewRootOf(paneSlot)
  const { rootClosed: paneCrewRootClosedRaw } = useCrewRoot(paneCrewRoot)
  const paneCrewRootClosed = !!paneCrewRoot && paneCrewRootClosedRaw
  const noSend = useCallback(() => {}, [])
  // A stop is under way on this pane's turn: the stream state's own `stopping`
  // phase, or a Stop pressed from another tab that reaches this pane only as
  // the slots frame's `stopping` flag. This is the footer's and composer's
  // signal unchanged (`<ChatFooter stopping=...>` / `isQueued=` below), so a
  // stop that arrives while this pane's own stream state is still idle keeps
  // showing "Stopping…" there as it always did.
  const stopUnderWay = streamState === 'stopping' || !!paneSlot?.stopping
  // The HEADER (dot + caption) additionally requires `running`: the caption is
  // rendered only while running, so gating the dot the same way keeps the two
  // consistent — a stale `paneSlot.stopping` on an idle pane can never paint a
  // red dot beside an absent caption (#20397).
  const headerStopUnderWay = running && stopUnderWay
  // Older history for the ACTIVE slot. That slot reads the store's main list,
  // which `switchSlot` loads one bounded page of; the full chat page walks the
  // rest with `loadOlderMessages`, and a pane showing the active slot (the
  // crewmate DM on the Members page) must offer the same walk or it is stuck
  // on the newest page -- a patroller's page filters down to a few bubbles.
  // Gated on the cursor key exactly like the thunk, so a mid-switch cursor
  // that still describes the previous chat never draws the bar.
  const pagesActiveSlot = useAppSelector((s) => slotKey === s.chat.activeSlot && s.chat.slotCursorKey === slotKey)
  const activeHasMore = useAppSelector((s) => s.chat.slotHasMore)
  const activeOldestIndex = useAppSelector((s) => s.chat.slotOldestIndex)
  const loadingOlder = useAppSelector((s) => s.chat.loadingOlder)
  const olderFailed = useAppSelector((s) => !!s.chat.slotOlderError)
  const loadOlder = useCallback(() => {
    if (store.getState().chat.loadingOlder) return
    void dispatch(loadOlderMessages())
  }, [dispatch])
  // Older history for a BACKGROUND slot, from the pane's own cursor. The
  // Members page never makes a DM the active slot, so this is the door a warm
  // DM pane actually has; the active branch above covers the other case.
  const paneCursor = useAppSelector((s) => s.chat.slotPaneNextBefore?.[slotKey] ?? 0)
  const paneLoadingOlder = useAppSelector((s) => !!s.chat.slotPaneLoadingOlder?.[slotKey])
  const paneOlderFailed = useAppSelector((s) => !!s.chat.slotPaneOlderError?.[slotKey])
  const pagesPane = slotKey !== activeSlot && warmHasMore === true && paneCursor > 0
  const loadOlderPane = useCallback(() => {
    void dispatch(loadOlderSlotMessages(slotKey))
  }, [dispatch, slotKey])
  // The composer is a `Composer` root around the ChatInput preset (chat-core
  // P3-b). Its Voice atom is what gives the pane a microphone: the pane wires no
  // voice props, only the two things the atom cannot know — the endpointer's
  // auto-submit, and (through the root) that a pane's composer IS its slot's, so
  // the atom's default on-screen predicate is exact. Push-to-talk only when the
  // host says so (`pushToTalk`): the key binding is document-wide, so exactly
  // one composer may hold it. In split view that is the focused pane (the
  // grid moves it with focus, and a pane that loses it mid-hold commits what
  // was said); the Members page's single DM pane holds it while nothing
  // covers the chat. The pane's steer-not-queue rule
  // (#8852) stays on `canSteer` below until the Send atom exists.
  const composerRef = useRef<ComposerHandle>(null)
  // In split view the grid's focused pane answers the move-to-background chord:
  // the main chat's composer, its owner elsewhere, is not mounted there.
  // Read only, the pane moves nothing.
  useMoveToBackgroundShortcut(focused && !readOnly ? slotKey : null)
  const autoSubmitRef = useRef<(() => void) | null>(null)
  const composerVoiceOptions = useMemo<ComposerVoiceOptions>(() => ({
    onAutoSubmit: () => { autoSubmitRef.current?.() },
    pushToTalk,
    // The pane's draft is its own, apart from the main chat's for the same
    // session, so its dictation record is too.
    dictationScope: PANE_DICTATION_SCOPE,
  }), [pushToTalk])
  // Shared composer-busy rule (chatSlice.selectComposerBusy): main turn
  // streaming OR sub-agents running (dual signal). Drives the queue affordance
  // and skips the optimistic user bubble (the backend returns a "queued"
  // message instead, so an optimistic bubble would render a duplicate).
  const busy = useAppSelector((s) => selectComposerBusy(s, slotKey))
  // Parent link for the "↳ fork of <parent>" tag. forked_from is the parent's
  // history key: dashboard:<slot>, or a channel parent's linked key (slack:<ts>),
  // which matches that slot's linked_session_key instead of its slot key.
  const forkedFrom = paneSlot?.forked_from
  const parentKey = forkedFrom ? forkedFrom.replace(/^dashboard:/, '') : null
  const parentSlot = useAppSelector((s) =>
    forkedFrom && parentKey
      ? slotRowByKey(s.dashboard.slots, parentKey) ?? s.dashboard.slots.find((x) => x.linked_session_key === forkedFrom)
      : undefined,
  )
  // An untitled parent reads "Untitled session", never its slot key; the tag's
  // hover keeps the key so two untitled parents stay tellable apart. A parent
  // missing from the slot list (closed) has an unknown title, so it keeps its key.
  const parentTitle = parentSlot ? sessionDisplayTitle(parentSlot) : (parentKey ?? '')
  const parentHoverName = parentSlot && isUntitledSession(parentSlot)
    ? `${parentTitle} · ${parentKey}`
    : parentTitle
  const approvalMode = useAppSelector((s) => s.dashboard.approvalMode)
  const title = paneSlot?.title || slotKey
  const displayMode = slotApprovalMode(approvalMode, paneSlot)
  // Queued messages render in the QueueStack, not inline in the message list.
  // System injections are excluded from the interactive stack (isNonInteractiveQueued):
  // sub-agent deliveries collapse into one progress line, and synthetic
  // turn-recovery injections drain automatically and render as a RecoveryCard.
  // Mirrors ChatPage — split view (⌘D) is a second live QueueStack consumer.
  //
  // Memoized on `allMessages`: this pane OWNS the composer `input` state, so it
  // re-renders on every keystroke. Recomputing these in the render body would
  // hand `messages` a fresh array identity per character, defeating the memo()
  // on ChatMessageList and re-running its O(N) turn grouping while the user
  // types.
  const { messages: paneMessages, queuedMessages, systemDeliveryCount } = useMemo(
    () => splitPaneMessages(allMessages),
    [allMessages],
  )
  // Whether the person has sent this chat a message: the gateway refuses to move
  // a Crew Mode chat off its conductor from then on.
  const paneHasUserMessage = useMemo(() => paneMessages.some(m => m.role === 'user'), [paneMessages])
  // A crewmate's chat draws only what the crewmate says (see the `crewmate`
  // prop). Filtered HERE, above the list, so the run positions the assistant
  // rows compute from their neighbours see the drawn list, and so the pinned
  // prompt, the earlier-messages anchor and the empty hint all agree with what
  // is on screen. Same array identity back when nothing is dropped. The turn
  // in flight is filtered like any other: what the crewmate is doing right now
  // is the status line above the footer (`liveActivity`), not a transcript
  // row, so the working indicator holds still while steps come and go.
  const crewmateLive = running || !!paneSlot?.running
  // The typing bubble shows from the person's Send, not only once the turn
  // that answers is live (useCrewmateAwaitingReply).
  const { awaitingReply, markSent: markCrewmateSent } = useCrewmateAwaitingReply(!!crewmate, slotKey, allMessages, crewmateLive, paneSlot)
  // The gateway is preparing a message for this slot outside any turn (a
  // background reply such as the warm task brief). It shows a pending reply
  // bubble holding the caption, but is not a turn: the composer stays idle.
  const preparing = !!paneSlot?.preparing
  const crewmateTyping = crewmateLive || awaitingReply
  // The only background message today is the warm catch-up (warm_task_brief.py).
  // Resolved per render, not as a module constant, so the caption follows a
  // language switch; the held caption compares by content, not identity.
  // The gateway's own caption, when it sent one, names what is being checked.
  const preparingCaption = preparingCaptionFor(paneSlot)
  // The composer agrees with the typing bubble: from the person's Send it is
  // busy (Stop while empty), not idle, though the answering turn's first frame
  // can be seconds away. `busy` alone is the store's word, and the store has
  // no pending-turn mark for a slot that is not the active one.
  const composerBusy = busy || awaitingReply
  // A crewmate's chat draws a queued message as the person's own bubble, which
  // the next drain sends. A held entry (`meta.held`) or sign-in put-back
  // (`meta.withdrawable`) is the exception: it keeps the queue card and its send, edit
  // and cancel controls.
  const crewmateHeldQueue = useMemo(() => (crewmate ? queuedMessages.filter(m => m.meta?.held === true || m.meta?.withdrawable === true) : []), [crewmate, queuedMessages])
  const crewmateBubbleQueue = useMemo(() => queuedMessages.filter(m => !crewmateHeldQueue.includes(m)), [queuedMessages, crewmateHeldQueue])
  // Queued rows are drawn in place from the slot's full row list, so a parked
  // message sits where it was sent (`withQueuedAsBubbles`).
  // A crewmate's sub-agents get their card rows before the filter drops the rows that
  // started them.
  const drivingRuns = useDrivingRuns(slotKey)
  useForgetGoneRuns(slotKey, drivingRuns, allMessages)
  const showing = useShowingVersion()
  const messages = useMemo(
    () => (crewmate ? filterCrewmateChatWithLiveCards(withAgentCardRows(withQueuedAsBubbles(allMessages, crewmateBubbleQueue), drivingRuns)) : paneMessages),
    // `showing` moves when a card's picture comes or goes, which `withAgentCardRows` reads.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [crewmate, allMessages, paneMessages, crewmateBubbleQueue, drivingRuns, showing],
  )
  // A queued turn opens without the composer going idle (#20350).
  const projectTurnKey = useMemo(() => stagedProjectTurnKey(messages), [messages])
  // This pane shows the chat's transcript once it has rows; a bell note for a
  // cron run is read against that, and a closed pane drops out (#23564).
  // The scroller is what the on-screen backstop probes.
  useMarkTranscriptShown(slotKey, messages.length > 0, () => scrollerRef.current)
  // A crewmate's thread re-opens on the last message the reader saw, with the
  // unseen run below a divider; the pill carries the count. Only the crewmate
  // thread: a split pane keeps the transcript's default entry placement.
  const unreadOlder = useMemo(() => ({
    hasMore: pagesActiveSlot ? activeHasMore : warmHasMore === true,
    loading: pagesActiveSlot ? loadingOlder : paneLoadingOlder,
    load: pagesActiveSlot ? loadOlder : pagesPane ? loadOlderPane : null,
  }), [pagesActiveSlot, activeHasMore, warmHasMore, loadingOlder, paneLoadingOlder, loadOlder, pagesPane, loadOlderPane])
  const showSectionMarkers = useChatSetting('showSectionMarkers')
  const sender = useSenderTest()
  const { unreadRun, unreadCount } = useUnreadLanding({
    enabled: !!crewmate,
    slotKey,
    // The transcript mount's own `sessionId` below, under which the reader's
    // saved position lives.
    anchorSessionId: `pane:${slotKey}`,
    hydrated: hydratedSlot === slotKey,
    // The same older-history walk the quiet hint uses, so a marker beyond the
    // hydrated page is paged back to rather than written off.
    older: unreadOlder,
    shown: crewmateShown,
    messages,
    isAtBottom,
    scrollerRef,
    getDisplayItems,
    mountIndex: mountRowIndex,
    restoreOwned: transcriptRestoreOwned,
    undrawn: showSectionMarkers ? undefined : isSectionMarkerRow,
    // App and cross-session deliveries never count as the reader's typing.
    // For other user rows, wait on the bubble's sender rule if it changes the run.
    ownRow: (m) => !deliveredByOthers(m) && sender(m.meta) === 'own',
    ownHeld: (m) => !deliveredByOthers(m) && sender(m.meta) === 'held',
  })
  // What the crewmate is doing right now, for the status line above the
  // working indicator: read through the SAME seam the DM header's identity
  // pill reads (`useSlotActivity` over the slot's live status record), so the
  // two can never name one moment differently (same `delegatedOnly` input).
  // The slots frame's `stopping` flag goes in as a seam input (the footer this
  // caption replaces read it beside the stream state; a Stop from another tab
  // reaches this pane only as the flag), so the header pill and this caption
  // keep resolving one moment from one seam.
  const liveActivity = useSlotActivity(crewmate ? slotKey : '', {
    running: crewmateLive,
    delegatedOnly: (showsSubagentWork(paneSlot) || paneQueued) && !paneSlot?.running,
    stopping: !!paneSlot?.stopping,
  })
  // What it is thinking about, for the caption's thinking line: read from the
  // live reasoning rows the slot keeps and this chat does not draw. The
  // reasoning text follows the main chat's own choice for reasoning rows
  // (Settings → Chat → Show Thinking Inline, stored inverted as
  // `collapseAllSteps`): with it off, the default, the line keeps its step and
  // count and shows no reasoning text.
  const reasoningInline = !useChatSetting('collapseAllSteps')
  const liveThought = useMemo(
    () => (crewmate && crewmateLive && reasoningInline ? thoughtLine(currentThinking(allMessages)) : ''),
    [crewmate, crewmateLive, reasoningInline, allMessages],
  )
  // The host declares the conversation surface; only the gateway decides
  // how to prioritize the human's message on the validated member DM.
  const composerBusyMode = crewmate ? 'responsive' : busyMode
  // A reply on record means this session's environment connected before, so a
  // later engine restart is a reconnect, not setup (see useEnvironmentStartLabel).
  const paneHasReplied = useMemo(() => paneMessages.some(m => m.role === 'assistant'), [paneMessages])
  const paneEnvironmentStart = useEnvironmentStartLabel(slotKey, !!paneSlot?.running, paneHasReplied)
  // The unfiltered rows, handed to the row set for the one read that must see
  // what the filter dropped (the steer-chip decision reads the policy-block
  // inject row). `undefined` for an ordinary chat, so its renderer set does not
  // rebuild on every appended message.
  //
  // Handed as a GETTER, not the array: every streaming flush replaces
  // `paneMessages`, and a new array here would rebuild the renderer set -- and
  // with it every row ChatMessageList has mounted -- once per streamed token.
  // The getter reads the newest rows whenever a row renders. The set itself
  // moves with the transcript version (chat-core/transcript/transcriptVersion):
  // on every change to these rows except a streaming row's text growing, which
  // `crewmateRunPosition` never reads (a streaming row continues a run by its
  // role alone).
  const crewmateTranscriptRef = useRef<typeof paneMessages | undefined>(undefined)
  crewmateTranscriptRef.current = crewmate ? paneMessages : undefined
  const transcriptVersionOf = useMemo(() => createTranscriptVersioner(), [])
  const transcriptVersion = crewmate ? transcriptVersionOf(paneMessages) : 0
  const crewmateTranscript = useMemo(
    () => (crewmate ? () => crewmateTranscriptRef.current : undefined),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the transcript version is the dependency, see above
    [crewmate, transcriptVersion],
  )
  // EVERY queued row, cards and hidden system deliveries alike. A reorder
  // submits the full sequence — see useQueuedMessageActions — so the
  // non-interactive rows `splitPaneMessages` strips out are still needed here.
  const allQueuedMessages = useMemo(
    () => allMessages.filter(m => m.role === 'queued'),
    [allMessages],
  )
  // The same rows for the transcript's discussion cards (`ctx.queued`), kept at
  // one reference while the queue's rows are unchanged. A streaming flush
  // replaces `allMessages` but not its queued rows, and a new array here would
  // redraw every mounted row, since the list's row renderer depends on it.
  const cardQueuedRef = useRef<typeof allQueuedMessages>([])
  const cardQueued = useMemo(() => {
    const prev = cardQueuedRef.current
    if (prev.length !== allQueuedMessages.length || prev.some((m, i) => m !== allQueuedMessages[i])) cardQueuedRef.current = allQueuedMessages
    return cardQueuedRef.current
  }, [allQueuedMessages])

  // Follow-up [OPTIONS:] pills for this pane's composer — the same
  // derive-and-pass wiring ChatPage uses, adapted to the pane's own signals.
  // Derived from `allMessages`, NOT the queued-stripped `messages` above:
  // deriveFollowUpOptions short-circuits on a `queued` row (the user already
  // acted), and splitPaneMessages removes exactly those rows, so deriving from
  // the filtered list would keep stale pills alive past a queued send.
  // The pane's composer-busy rule (main turn streaming OR sub-agents running)
  // stands in for ChatPage's isStreaming as the mid-turn gate: the pane already
  // treats `busy` as its one busy signal everywhere else (queue affordance,
  // optimistic-bubble skip), so the pills follow the same rule rather than
  // introducing a second busy variant. A pending question card suppresses them
  // for the same reason as ChatPage: both would offer the same choices, and
  // only the card can answer the blocked tool call.
  const pendingQuestion = useAppSelector((s) => pendingQuestionFor(s.chat.pendingQuestions, slotKey))
  // A crewmate chat never offers a chip that asks it for a card (crewmateChips).
  const { followUpOptions: offeredOptions, followUpSourceKey, followUpMulti, followUpNotes: offeredNotes } = useMemo(() => {
    const derived = deriveFollowUpOptions(allMessages, busy, !!pendingQuestion)
    return crewmate ? crewmateFollowUps(derived) : derived
  }, [allMessages, busy, pendingQuestion, crewmate])
  // A note chip's pick spends the whole offer, as a sent reply does.
  const noteChips = useNoteChips(slotKey, followUpSourceKey)
  const followUpOptions = noteChips.spent ? NO_PANE_FOLLOW_UPS : offeredOptions
  const followUpNotes = noteChips.spent ? NO_PANE_FOLLOW_UPS : offeredNotes
  const shownFollowUpOptions = useShownFollowUps(followUpOptions)
  const shownFollowUpNotes = useShownFollowUps(followUpNotes)
  // Visual-only highlight state; the composer text is the source of truth for
  // what gets sent. Cleared whenever the options list changes (new assistant
  // message) or the pane is re-bound to another slot — both signal a fresh turn.
  const [followUpPicked, setFollowUpPicked] = useState<Set<string>>(() => new Set())
  // Read by the option handler instead of the state: two clicks landing before
  // a re-render would both see the same set and both take the append branch.
  const followUpPickedRef = useRef(followUpPicked); followUpPickedRef.current = followUpPicked
  // Ownership of the appended suffix, not content-matching (#7616). See
  // lib/followUpToggle: the chips own a recorded (base, options) span of the
  // draft, options kept as an ARRAY so a comma-bearing label is one element.
  // Advanced SYNCHRONOUSLY in the click handler (never in a render-time state
  // updater), so React StrictMode's double-invocation cannot rebase it on stale
  // state (the #7616 F2 defect).
  const followUpInsertedRef = useRef<OwnedSuffix | null>(null)
  // Any DIRECT user edit of the composer invalidates chip ownership (#7616):
  // the recorded span describes a draft the chips produced, and once the user
  // types the span no longer maps to the live text. Clearing here — the single
  // path a user keystroke takes into `input` — means the un-toggle path can
  // never act on a stale span, even one the user edited and then restored
  // byte-for-byte. Chip append/remove set the ref themselves and go through
  // setInput directly, not this handler, so they are unaffected.
  const handleUserInput = useCallback((next: string | ((prev: string) => string)) => {
    followUpInsertedRef.current = null
    // An emptied composer holds no dictated words, so this slot's next message
    // starts unmarked (`dictationProvenance`).
    if (typeof next === 'string') noteComposerEdit(slotKey, next, PANE_DICTATION_SCOPE)
    setInput(next)
  }, [setInput, slotKey])
  const followUpOptionsKey = followUpOptions.join('\x00')
  // A single-select offer is keyed on its source row too: a newer reply can repeat
  // the same labels, and a single-select pick must not replace text the user picked
  // from the older offer. Multi-select rows keep the label-only reset.
  const singleSourceKey = followUpMulti ? null : followUpSourceKey
  useEffect(() => { setFollowUpPicked(new Set()); followUpInsertedRef.current = null }, [followUpOptionsKey, singleSourceKey, followUpMulti, slotKey])
  // Quick Send parity with ChatPage: same query key, so the cache is shared
  // with the page and no extra request is made for a pane.
  const { data: dashCfg, error: dashCfgError } = useQuery<{ quick_send?: boolean; decisions_enabled?: boolean; upload_max_mb?: number; link_previews?: boolean }>({ queryKey: ['dashboardConfig'], queryFn: fetchDashboardConfig, staleTime: 30_000 })
  // Whether the split send button may offer `Auto (decision model)`: the fleet ceiling and
  // the owner's consent, both the gateway's answers (see useJevAutoSend).
  const jevAutoConsented = useJevAutoSend()
  const connected = useConnected()
  const column = chatColumnWidth(CONTENT_WIDTH[chatConfig.contentWidth], chatConfig.contentWidth, chatConfig.messageFontSize, phoneLayout)
  useEffect(() => {
    const reload = () => { const next = loadChatConfig(); setChatConfig(prev => JSON.stringify(prev) === JSON.stringify(next) ? prev : next) }
    window.addEventListener('focus', reload)
    window.addEventListener('mc-config-changed', reload)
    return () => { window.removeEventListener('focus', reload); window.removeEventListener('mc-config-changed', reload) }
  }, [])
  // Top-down, the status stack and the card box above the composer scroll at
  // the dock's cap: the mark makes each scrollbar a hit target while it overflows.
  const statusStackRef = useDockOverflowMark(topDown)
  const precardsRef = useDockOverflowMark(topDown)
  // Same enablement the main chat honours (Settings → Chat → pin last prompt),
  // read through the hook's ref so the scroll recompute never closes over a
  // stale config. Never in a crewmate's chat (#18346): the banner is for long
  // agent runs where the question scrolls away while the answer streams; a DM
  // with a colleague has short turns, the user's bubble is one row back, and
  // under the floating glass header (#18325) a second floating card read as
  // clutter. Ordinary chats and split panes keep it. Off in the top-down
  // layout too, which gives the top fold to the composer.
  const pinOn = chatConfig.pinLastPrompt && !crewmate && !topDown
  useEffect(() => {
    pin.pinEnabledRef.current = pinOn
    if (!pinOn) setPinned(null)
  }, [pinOn, pin.pinEnabledRef, setPinned])
  // Top-down layout: the scroller's top in the pane, where the dock starts.
  const scrollerTop = useChatPaneScrollerTop(scrollerRef, topDown)
  // The transcript row whose bubble the banner is standing in for. The list
  // hides it (ts-keyed, index fallback — see ChatMessageList.hiddenRow);
  // memoised so the memo'd list does not re-render on every pane render.
  // `stripUncovered` is the hook's BOOLEAN "the row's action strip is still on
  // screen below the card" (derived from occlusion, see usePinnedPrompt), not
  // the fold height: liveH moves every scroll frame of the fold, and keying the
  // memo on it would re-render the list per frame for a marker that only flips
  // at its two edges.
  const pinnedState = pin.pinned
  const pinnedTs = pinnedState?.ts
  const pinnedIdx = pinnedState?.idx
  const pinnedStripUncovered = pinnedState?.stripUncovered === true
  const pinHiddenRow = useMemo(
    () => (pinnedIdx == null || pinnedIdx === PROMPT_ABOVE_IDX ? undefined : { ts: pinnedTs, index: pinnedIdx, stripUncovered: pinnedStripUncovered }),
    [pinnedTs, pinnedIdx, pinnedStripUncovered],
  )

  const pickerModels = useChatPanePickerModels({ slotKey, paneSlot, provider, dispatch, dashCfg })
  // The project chip's branch, read through the main chat's own query.
  const { projectGit, projectGitError, projectBranch } = useProjectGit(paneSlot?.project ?? '')
  const {
    installedAgents, displayAgents, agentChoices, defaultAgent, paneAgentName, queryClient, navigate, agentDD, selectionCapabilitiesQ, codexPairModels,
    jevRouteOn, modelDD, anchorAgentBtn, anchorModelBtn, shownModel, effortSupported, defaultEffort, effectiveEffort, effortNotOffered,
    chipDefault, modelMarker,
  } = pickerModels
  const appControls = useChatPaneSessionControls(slotKey, paneSlot, appSessionControls, installedAgents, topDown)
  // The pane header carries the same session colour as the sidebar row, read
  // from the display roster so a scope switch does not blank it.
  const headerPalette = useSessionPalette()
  const headerColor = resolveSessionColor(
    paneSlot,
    headerPalette.paletteColors,
    paneSlot?.agent ? displayAgents.find(a => a.name === paneSlot.agent)?.session_color : null,
  )
  const headerBand = headerPalette.headerBand !== false
  const headerColorStyle = headerColor ? headerBandStyle(headerColor, headerPalette.boost, headerPalette.boostFor, headerBand) : undefined

  // One-time hydrate of this slot's message history via React Query + the api
  // client (caching + cross-pane dedup; staleTime Infinity keeps it one-shot —
  // live updates arrive through the WS store routing, not a refetch).
  // Bounded whether or not the slot is running. The handler collapses chunk runs
  // BEFORE it computes total and slices, even mid-stream, so a limit cannot cut
  // a streaming response apart, and the page's `has_more` still marks older
  // history. The rows a turn produces arrive over the WS routing, not this
  // fetch. Lifting the bound for a running slot pulled its WHOLE transcript on
  // every open: on a long, busy session that froze the renderer, and the crash
  // recovery reopened the same chat into the same freeze (#12907).
  const hydrateLimit = PANE_HYDRATE_LIMIT
  // A crewmate's chat that filters a BOUNDED window down to no speech has
  // proved nothing: the last thing it said may sit just behind the window,
  // under fifty newer patrol rows. The never-spoken hint and the live region's
  // baseline are claims about the whole history, so both wait while the pane
  // walks back one older page at a time (the same loaders the "earlier" bar
  // uses) until a bubble shows or the history runs out. Never one unbounded
  // read: a long patroller's whole transcript is slow to fetch and parse.
  const olderHasMore = pagesActiveSlot ? activeHasMore : warmHasMore === true
  // The prompt above the loaded rows (useChatPanePromptAbove): recorded under
  // the page start the pane's rows begin at, and reached by the pane's own walk.
  const pinJumpSteer = useMemo(() => ({
    mountIndex: (index: number, opts?: { unionOnly?: boolean }) => listRef.current?.mountIndex(index, opts) ?? false,
    estimateRowTop: (index: number) => listRef.current?.estimateRowTop(index) ?? null,
  }), [])
  const jumpToPinnedPrompt = useChatPanePromptAbove({
    slotKey, pin, messages: paneMessages, steer: pinJumpSteer,
    pageStart: pagesActiveSlot ? (activeHasMore ? activeOldestIndex : null) : (pagesPane ? paneCursor : null),
    older: { hasMore: olderHasMore, loading: pagesActiveSlot ? loadingOlder : paneLoadingOlder, failed: pagesActiveSlot ? olderFailed : paneOlderFailed, load: pagesActiveSlot ? loadOlder : pagesPane ? loadOlderPane : null },
  })
  const crewmateQuietUnproven = !!crewmate && olderHasMore && paneMessages.length > 0 && messages.length === 0
  const walkFailed = pagesActiveSlot ? olderFailed : paneOlderFailed
  const walkLoading = pagesActiveSlot ? loadingOlder : paneLoadingOlder
  const canWalk = pagesActiveSlot || pagesPane
  // Bounds the automatic walk for a crewmate that never spoke; past it the
  // "earlier" bar stays for the reader to page by hand.
  const autoPages = useRef({ slot: slotKey, n: 0 })
  if (autoPages.current.slot !== slotKey) autoPages.current = { slot: slotKey, n: 0 }
  useEffect(() => {
    if (!crewmateQuietUnproven || !canWalk || walkLoading || walkFailed) return
    if (autoPages.current.n >= CREWMATE_AUTO_WALK_MAX_PAGES) return
    autoPages.current.n += 1
    if (pagesActiveSlot) loadOlder()
    else loadOlderPane()
  }, [crewmateQuietUnproven, canWalk, walkLoading, walkFailed, pagesActiveSlot, loadOlder, loadOlderPane])
  // The hydrate is refused while this pane's slot is the active one, so it runs
  // again when the slot stops being active: a split pane left on an empty or
  // still-loading active slot has no page marker for the hold below to read,
  // and this re-run is what places its page and flags it.
  const paneIsActive = slotKey === activeSlot
  // A held window is re-read by a warm instead of this pane's hydrate, which
  // would discard its page (see useHeldWindowWarm).
  const heldWarm = useHeldWindowWarm(slotKey, paneIsActive)
  const { data: slotDetail, isLoading: slotDetailLoading, isError: slotDetailQueryFailed, refetch: refetchSlotDetailQuery } = useQuery({
    queryKey: slotMessagesQueryKey(slotKey, hydrateLimit),
    queryFn: () => api.chatSlotDetail(slotKey, hydrateLimit),
    staleTime: Infinity,
    enabled: !heldWarm.warm,
  })
  // On the warm path the warm stands in for the hydrate read: its Retry runs the warm again.
  const refetchSlotDetail = heldWarm.warm ? heldWarm.retry : refetchSlotDetailQuery
  // ...and its landed page sets the hydrated latch the unread landing waits on.
  useEffect(() => {
    if (heldWarm.settled) setHydratedSlot(slotKey)
  }, [heldWarm.settled, slotKey])
  // The transcript skeleton, on the same terms as the Sessions chat's slot
  // load: only while this slot's first page is in flight and nothing of it is
  // in the store yet. A cached revisit has its page at once, so it never shows
  // on a later refresh; a host that cannot vouch for history never sees it.
  const firstPageLoading = historyKnown && slotDetailLoading && allMessages.length === 0
  useEffect(() => {
    if (slotDetail?.messages) {
      dispatch(hydrateSlotMessages({ slot: slotKey, messages: slotDetail.messages, queue: slotDetail.queue, hasMore: slotDetail.has_more, bounded: hydrateLimit !== undefined, total: slotDetail.total, running: slotDetail.running, nextBefore: slotDetail.next_before }))
      setHydratedSlot(slotKey)
    }
  }, [slotDetail, slotKey, dispatch, hydrateLimit, paneIsActive])
  // A Blocked link card's Allow / Undo on this slot: re-read it so the link
  // shows in place of the chip.
  useRedactionHostsReload(slotKey)
  // Whether this pane's transcript is its loaded page, for the footer's stall
  // watch and the live region's baseline: the active slot's page comes from the slot switch; a background
  // slot's is any page the store has described (its `slotPaneHasMore` marker),
  // written by the hydrate above, a warm, or the park of a once-active
  // transcript, so the watch does not drop when the active slot moves away.
  const activePageLoaded = useAppSelector((s) => selectPageLoaded(s, slotKey))
  const transcriptLoaded = paneIsActive ? activePageLoaded : warmHasMore !== undefined
  // A page that landed by another read (the reconnect or return catch-up warms every
  // mounted pane) answers the failed hydrate, as it clears the chat page's own load notice.
  // On the warm path the warm stands in for the hydrate read: its failure shows the same notice.
  const slotDetailFailed = heldWarm.warm ? heldWarm.failed : slotDetailQueryFailed && !transcriptLoaded
  // While the ConnectionBanner stands for that notice, the pane still reads as loading.
  const historyAway = useNoticeHidden(slotDetailFailed ? 'history' : null, true)
  const firstPageSkeleton = firstPageLoading || (historyAway && allMessages.length === 0)
  // That page also sets the hydrated latch, which only a later successful hydrate (the hidden Retry) would otherwise set.
  const failedHydrateAnswered = !heldWarm.warm && slotDetailQueryFailed && transcriptLoaded
  useEffect(() => {
    if (failedHydrateAnswered) setHydratedSlot(slotKey)
  }, [failedHydrateAnswered, slotKey])
  // A conductor mode root on a conductor that is the default agent keeps its picker
  // until its first message (a transcript still loading or with older rows counts
  // as one) and while no turn runs.
  const panePickerKept = conductorDefaultPicker(paneSlot, defaultAgent) && transcriptLoaded && !paneHasUserMessage && !olderHasMore && !paneSlot?.running
  // A turn this pane sent is watched without a loaded page. Kept after the
  // send is confirmed, which clears the row's `optimistic` mark.
  // Dropped when the pane moves to another slot, as the footer resets per session.
  const sentSlotRef = useRef<string | null>(null)
  if (sentSlotRef.current !== slotKey) sentSlotRef.current = null
  if (turnSentHere(messages)) sentSlotRef.current = slotKey
  const paneSentTurn = sentSlotRef.current === slotKey
  // `slotHydrated` means "a pane shows this slot NOW": set at mount (or by the
  // hydrate above), cleared once the last pane showing the slot is gone, so
  // `boundSlotWindow` reaches a monitor pane that was opened and then left in
  // the background. The release is deferred one microtask so the observer
  // counts it reads are settled: a pane mounting the same slot in this commit
  // (a layout change, StrictMode's re-run) still holds it, and the slot stays
  // flagged. The cleanup releases the slot this effect ran for, not a later one.
  // The hold is refused for the active slot, so the effect re-runs when this
  // pane's slot stops being active: a split pane left on screen after the
  // reader switches to another chat is flagged the moment its slot is parked.
  // That re-run's cleanup releases nothing, because this pane still observes
  // the slot.
  useEffect(() => {
    const slot = slotKey
    dispatch(holdHydratedSlotPane(slot))
    return () => {
      queueMicrotask(() => {
        if (releaseUnobservedPaneSlot(queryClient, slot)) dispatch(clearSlotHydrated(slot))
      })
    }
  }, [slotKey, paneIsActive, dispatch, queryClient])

  // Scroll follow (auto-pin, release, jump pill) is owned by the virtualizer
  // inside ChatMessageList — growth on EARLIER rows (a tool result updating, a
  // thinking block expanding) and turn-collapse shrink re-pin too.


  const pickerActions = useChatPanePickerActions({ slotKey, paneSlot, dispatch, queryClient, codexPairModels, agentDD, modelDD, templatesOnly: pickerModels.templatesOnly })
  const { switchError, setSwitchError } = pickerActions
  const memorySwitch = useChatPaneMemorySwitch({ slotKey, paneSlot, dispatch, replace: onReplaceSession, carryHostDraft: carryHostDraft && draft.handOver(carryHostDraft), readDraft: draft.readDraft, mountedRef, showError: setSwitchError })
  const crewChip = useChatPaneCrewModeChip({ paneSlot, defaultAgent, switchAgent: pickerActions.switchAgent, newSession: transcriptLoaded && allMessages.length === 0 && !olderHasMore && !running && !pendingQuestion, hasUserMessage: !transcriptLoaded || olderHasMore || paneHasUserMessage, memory: onReplaceSession ? memorySwitch : undefined })

  const {
    uploadError, setUploadError, uploadHint, setUploadHint, sendHeld, uploadMutation,
    uploadFiles, dragOver, dropTargetProps,
  } = useChatPaneUploads({ slotKey, slotKeyRef, mountedRef, setInput, dashCfg, dashCfgError })


  // Text for the transcript's one live region, the same decision ChatPage
  // makes; a crewmate's replies are spoken under the crewmate's name.
  const paneTail = messages[messages.length - 1]
  const paneApprovals = useMemo(() => pendingApprovalsOf(messages), [messages])
  const paneUserSpeaker = useUserRowSpeaker(
    paneTail?.meta ?? undefined,
    slotKey,
    paneTail?.content,
    onSessionOpen ? sessions : undefined,
  )
  const { announcement, announceSent } = useTranscriptAnnouncement(
    announcementTail(messages), paneTail?.role === 'streaming' || running, crewmate ? (crewmate.label || crewmate.name) : undefined, slotKey, paneApprovals, messages.length, paneUserSpeaker, transcriptLoaded && !crewmateQuietUnproven,
  )
  const { messageQuote, paneHiddenCommands, slashError, setSlashError, doSend, doSteer, onDirectQuestionSend } = useChatPaneSend({
    slotKey, crewmate, dispatch, draft, composerRef, busy, running, paneSlot, scrollToBottom, openSideChat, agentLocked, paneAgentName, pendingQuestion, markCrewmateSent, announceSent,
  })
  const { recoverInto: recoverQuoteInto } = messageQuote
  // A Bot's conversation starters stand in an empty chat only: nothing said (the
  // transcript is loaded and holds no row, the Bot's own filter included), no turn
  // running or awaited, and no notice owning the pane. A press sends that prompt.
  const startersShown = !!crewmate?.starters?.length && transcriptLoaded && paneMessages.length === 0
    && messages.length === 0 && !crewmateTyping && !slotDetailFailed && !hideEmptyHint && !paneCrewRootClosed


  const { stopError, stopErrorDetail, dismissStopError, paneStopState, onStop } = useChatPaneStop({ slotKey, busy: composerBusy, paneSlot, dispatch })
  // The endpointer auto-submit (handed to the Voice atom above) is an Enter
  // press: the composer's default busy decision with this pane's own composer
  // inputs (never the flipped chord), so it steers where Send would steer.
  autoSubmitRef.current = () => {
    // A box that is off (a crew member of a closed conductor, or held for a chip's switch)
    // sends nothing: stop the dictation and keep its text, as an upload hold does in doSend.
    if (paneCrewRootClosed || crewChip.hold !== undefined) { composerRef.current?.voice()?.disarmForSend(); return }
    // An attachment still uploading holds the composer: doSend owns that hold
    // (it ends the dictation and sends nothing) and doSteer has no copy of it.
    if (isComposerSendHeld(slotKey)) { doSend(); return }
    const flag = busySteerFlag({ slotKey, busy, turnRunning: running, stopState: paneStopState, jevAutoConsented, busyMode: composerBusyMode })
    if (flag) doSteer(flag === 'auto' ? { auto: true } : undefined)
    else doSend()
  }
  // A reply card's Start / No thanks (GrillCard) in this pane: a deliberate
  // press, so it sends whatever Quick Send says. While busy it takes this pane's
  // default busy decision (steer, or queue behind the turn). Offline, or during
  // a force stop (which clears the queue), the text goes into this pane's box.
  // A send reports what it came to through the card's `onOutcome`. A card for
  // another chat is left alone.
  useEffect(() => {
    const handler = (e: Event) => {
      const d = (e as CustomEvent<ComposeSendDetail>).detail
      if (!d || d.result || d.slot !== slotKey || typeof d.text !== 'string' || !d.text || typeof d.onOutcome !== 'function' || paneCrewRootClosed) return
      // A read-only pane sends nothing: the card hears it did not go out.
      if (readOnly) { d.result = 'pending'; d.onOutcome('refused'); return }
      const text = d.text
      const files = Array.isArray(d.files) ? d.files.filter((f): f is string => typeof f === 'string' && !!f) : []
      if (!connected || paneStopState === 'killing') {
        setInput(cur => mergeReplyIntoDraft(cur, text))
        // The card's own uploaded files join this pane's box (it is the card's chat).
        if (files.length) setPendingFiles(cur => [...cur, ...files.filter(f => !cur.includes(f))])
        d.result = 'staged'
        return
      }
      // A `queue` send (the MCP sign-in notice's button) never steers.
      const flag = d.queue === true ? false : busySteerFlag({ slotKey, busy, turnRunning: running, stopState: paneStopState, jevAutoConsented, busyMode: composerBusyMode })
      d.result = 'pending'
      doSend(text, flag, d.onOutcome, files, d.queue === true)
    }
    window.addEventListener(COMPOSE_SEND_EVENT, handler)
    return () => window.removeEventListener(COMPOSE_SEND_EVENT, handler)
  }, [slotKey, paneCrewRootClosed, connected, paneStopState, busy, running, jevAutoConsented, composerBusyMode, doSend, setInput, setPendingFiles, readOnly])
  useChatPaneRunSync({ slotKey, paneSlot, dispatch })
  // Resume for a turn that ended on an error or never answered, as the main chat
  // offers it: in the composer and on the newest error row. This pane's slot is
  // rarely the active one (a crewmate's chat on the Members page never is), so
  // the hook reads THIS slot's rows and run state. `paneSlot.running` joins the
  // stream state because a background slot only hears about a turn from frames
  // this tab was connected for.
  const resume = useChatPaneContinue({ slotKey, messages, turnRunning: busy || !!paneSlot?.running, sendPending: awaitingReply })
  // The same queue-card recipe the single-chat surface runs (#5891), owned once
  // so the two cannot drift again the way #2240 found them drifted.
  //
  // Restore is this pane's own composer helper, which MERGES rather than
  // assigns: a pane's composer is local state with no per-slot draft store, so
  // clobbering it would destroy whatever the user had started typing. Before
  // this, cancelling here restored nothing at all and the text was simply gone.
  const {
    onCancel: onCancelQueued,
    onCancelAll: onCancelAllQueued,
    onInterrupt: onInterruptQueued,
    onEdit: onEditQueued,
    onEditOpen: onEditOpenQueued,
    onReorder: onReorderQueued,
    pendingIds: queuePendingIds,
  } = useQueuedMessageActions({
    slot: slotKey,
    allQueued: allQueuedMessages,
    // The cards the stack draws, so a reorder moves among the cards on screen.
    visibleQueued: crewmate ? crewmateHeldQueue : queuedMessages,
    dictationScope: PANE_DICTATION_SCOPE,
    // Adapter: the hook's third argument is the queued send's mention-alias
    // snapshot, which only ChatPage's composer can re-adopt (pendingFileTokens
    // and the reconciliation effect live there). This pane's composer has no
    // alias store -- restoreIntoComposer's own third parameter is its
    // paste-block list -- so the adapter pins the two-argument call and the
    // alias map is dropped here by construction rather than misread as pastes.
    restoreDraft: (text, files, _aliases, quote) => restoreIntoComposer(recoverQuoteInto(text, quote ?? null), files),
    // restoreIntoComposer merges, so a mention written back must not share a
    // spelling with a file this pane's composer already stages.
    stagedFiles: () => pendingFilesRef.current,
    // Spell a mention for a file in this pane's project the way the pane's
    // picker inserts it, relative to that project.
    project: () => paneSlot?.project,
  })
  // The Crew Mode dispatch-notice reveal is the host's single `onOpenCrewTab`
  // (one reveal path: switch to the card's slot so the panel it opens is that
  // chat's, select Workers, open the dock, end the history search). It is threaded down from
  // ChatPage so a split pane uses the SAME reveal as the single-chat surface,
  // with no second copy here.
  // The slot whose playback the browser blocked, as the crewmate's
  // VoicePlaybackNotice reports it; its replies reveal their action rows.
  const [voiceRecoverySlot, setVoiceRecoverySlot] = useState<string | null>(null)
  // A project-changed row's fixes go through this pane's own project picker, under
  // the main chat's guards: not an embedded or popout host, an unlocked project, and
  // a local chat confirmed to run here (`useSlotRunsHere(null)` reads true, so a
  // remote or read-only cron-run pane is ruled out here, as the main chat does).
  const paneProjectSwitchOff = noSignIn || !paneSlot || slotIsRemoteBound(paneSlot)
    || pickerModels.projectLocked || paneRunsHere !== true
  const { switchProject } = pickerActions
  const { anchorProjectBtn, setProjectPickerOpen } = pickerModels
  const onSwitchProject = useMemo(
    () => (paneProjectSwitchOff ? undefined : (path: string) => { void switchProject(path) }),
    [paneProjectSwitchOff, switchProject],
  )
  const onOpenProjectPicker = useMemo(
    () => (paneProjectSwitchOff ? undefined : () => {
      const chip = paneRootRef.current?.querySelector<HTMLElement>('[data-testid="composer-project-chip"]') ?? null
      const rect = chip?.getBoundingClientRect() ?? new DOMRect(16, Math.max(0, window.innerHeight - 96), 160, 28)
      anchorProjectBtn(rect, chip)
      setProjectPickerOpen(true)
    }),
    [paneProjectSwitchOff, anchorProjectBtn, setProjectPickerOpen],
  )
  const { listMessages, renderers, unfold, liveSessionKey } = useChatPaneRenderers({ slotKey, busyMode, onFileOpen, onFolderOpen, onOpenCrewTab, onOpenCapabilities, crewmate, crewmateTranscript, appInPanel, onOpenApp, onSessionOpen, sessions, activeSession, messages, foldBefore, resume: readOnly ? READ_ONLY_RESUME : resume, noSignIn, revealActions: voiceRecoverySlot === slotKey, linkPreviews: dashCfg?.link_previews === true, onSwitchProject: readOnly ? undefined : onSwitchProject, onOpenProjectPicker: readOnly ? undefined : onOpenProjectPicker, readOnly })
  // ⌘F / Ctrl+F opens the chat's history search while this pane offers it.
  const search = useMessageSearch(slotKey, findInChat)
  const { open: openSearch, close: closeSearch } = search
  useEffect(() => {
    if (!onHistorySearchOpener) return
    onHistorySearchOpener(openSearch, closeSearch)
    return () => onHistorySearchOpener(null)
  }, [onHistorySearchOpener, openSearch, closeSearch])
  // A sent quote card lands its row in THIS pane's transcript, through the
  // pinned prompt's virtualized glide (the row may not be mounted). Exact: the
  // quoted row itself, never the head of the prompt run above it.
  const quoteJump = useQuoteJump({
    messages: listMessages,
    getDisplayItems,
    land: (index) => pin.jumpToPinnedPromptInPlace(index, {
      mountIndex: (i, opts) => listRef.current?.mountIndex(i, opts) ?? false,
      estimateRowTop: (i) => listRef.current?.estimateRowTop(i) ?? null,
    }, { exact: true }),
    resetKey: slotKey,
    fold: { messages, open: unfold },
    scrollerEl: () => scrollerRef.current,
    claimScroll: pin.cancelJumpInPlace,
  })
  // The history search's "Show in chat": a held row lands through the quote
  // jump above (unfold, glide, ring); one not held yet pages older history in
  // through the pane's own walk until it arrives.
  const { jumpToMessage: landHit, say: sayHitNotice } = quoteJump
  const { showHit } = useSearchHitWalk({
    messages,
    older: {
      hasMore: olderHasMore,
      loading: (pagesActiveSlot ? loadingOlder : paneLoadingOlder) || !transcriptLoaded,
      failed: pagesActiveSlot ? olderFailed : paneOlderFailed,
      load: pagesActiveSlot ? loadOlder : pagesPane ? loadOlderPane : null,
    },
    land: landHit,
    miss: why => {
      if (why === 'failed') {
        setHistoryLoadError({ slot: slotKey, message: i18nT('components.chatPane.earlier_messages_load_failed') })
        return
      }
      sayHitNotice(i18nT('pages.chat.deepLink.message_unavailable'))
    },
    resetKey: slotKey,
  })
  const showHitInChat = useCallback((hit: ChatHistoryHit) => {
    setHistoryLoadError(null)
    showHit({ ts: hit.ts, mid: hit.mid })
  }, [showHit])
  // The search's text, marked in this pane's rows while the search is open.
  const [historyTerm, setHistoryTerm] = useState('')
  const historyHighlight = useMemo(() => ({
    term: search.isOpen ? historyTerm : '', caseSensitive: false, currentMessageIdx: -1, currentOccurrenceIdx: -1,
  }), [search.isOpen, historyTerm])

  // The composer dock floats over the bottom of the scroller (ChatPage's
  // layout, shared measurement): `dockH` is what the scroller pays below its
  // last row, `inputAreaRef` the quote flight's landing box.
  const { inputAreaRef, dockH, dockGutter, dockRef } = useComposerDockMetrics(scrollerRef, topDown)
  // The Bot dock's capped scroll box catches input only while it overflows
  // (`data-overflowing`, the `.dock-inert` rule in liquid-glass.css), as the chat
  // page's band does (useChatPageTranscriptController.tsx).
  const botDockObserverRef = useRef<ResizeObserver | null>(null)
  const markOverflowing = useCallback((el: HTMLDivElement | null) => {
    botDockObserverRef.current?.disconnect()
    botDockObserverRef.current = null
    if (!el || typeof ResizeObserver === 'undefined') return
    const measure = () => { el.dataset.overflowing = el.scrollHeight > el.clientHeight ? 'true' : 'false' }
    const ro = new ResizeObserver(measure)
    // The bar's entrance slides it up without a resize, so measure once it lands.
    el.addEventListener('animationend', measure)
    ro.observe(el)
    // The list inside too: at the cap the box keeps its size while the list grows.
    if (el.firstElementChild) ro.observe(el.firstElementChild)
    botDockObserverRef.current = ro
  }, [])
  // Quote / Ask on selected assistant text — the same chat-core seam the main
  // chat uses (chat-core/composer/selectionActions), bound to THIS pane's
  // composer and slot. Before this the pane's selection toolbar offered Copy
  // only: the SDK's assistant row draws the actions the host hands it, and no
  // host but ChatPage handed any.
  const { onQuote, onAsk, quoteFlight, endQuoteFlight } = useSelectionQuoteAsk({ slot: slotKey, setInput, revealComposer, openSideChat })

  const currentPaneSlot = useCallback(() => slotKeyRef.current, [slotKeyRef])
  const restorePaneSend = useCallback((forSlot: string, sent: PaneSentRestore, recovered?: RecoveredSends) => {
    if (sent.dictated) markDictated(forSlot, PANE_DICTATION_SCOPE)
    return restoreIntoComposer(paneRestoreText(sent, recoverQuoteInto, mountedRef.current && forSlot === slotKeyRef.current, recovered), sent.files, sent.pastes, forSlot, recovered)
  }, [restoreIntoComposer, recoverQuoteInto, mountedRef, slotKeyRef])
  const deliveryStrip = useDeliveryWarningStrip<PaneSentRestore>({
    slot: slotKey, surface: 'pane', currentSlot: currentPaneSlot, restore: restorePaneSend, applied: isApplied, merge: mergePaneSends, disabled: !!crewmate,
    ready: hydratedSlot === slotKey, parse: parsePaneSent,
  })

  /* The working indicator. Inside the scroll container, after the last
     message (above the newest turn in the top-down layout), so it reads as
     "the reply is coming" exactly where the reply will land. Stop/regenerate
     chrome stays page-level: the pane derives the indicator's inputs from its
     own per-slot stream state.
     A crewmate's chat draws a typing bubble (three dots in the crewmate's own
     bubble) with its current step as the one-line caption under it, mounted
     for the whole live turn so nothing moves while steps come and go (#18238,
     #19997); the chat page's ghost-pose carousel is NOT mounted beside it, or
     two things would move at once. Keyed by the slot: the caption holds each
     step briefly (useHeldActivity), and the Members page rebinds this one pane
     to another crewmate without remounting it, so without the key B's chat
     would open on A's held step. A new key is a fresh mount: B's reading at
     once.
     Every other pane — a split pane of an ordinary chat — shows the same
     indicator the full chat page shows (the ghost-pose carousel,
     theme-swappable via themeBranding): a running turn was otherwise
     invisible between tool steps. */
  const paneFooter = (
    <>
    {crewmate
      ? (
        <>
        {/* Kept mounted so it folds out in place as the welcome lands. */}
        <PreparingReplyBubble caption={preparingCaption} shown={preparing && !crewmateLive && !awaitingReply} testId="chat-pane-preparing-catch-up" />
        {crewmateTyping && (
        <CrewmateLiveActivity
          key={slotKey}
          // Before the answering turn runs there is no live reading
          // to name (the slot's status record is the last turn's),
          // so the caption says it is working on it.
          activity={crewmateLive ? liveActivity : AWAITING_REPLY_ACTIVITY}
          thought={liveThought}
          reasoning={reasoningInline}
          streamingText={messages[messages.length - 1]?.role === 'streaming' && streamState === 'streaming'}
          streamTick={
            messages[messages.length - 1]?.role === 'streaming'
              ? (messages[messages.length - 1]?.content.length ?? 0)
              : 0
          }
        />
        )}
        </>
      )
      : (
        <>
        <ChatFooter
          statusLabel={paneEnvironmentStart}
          running={running || !!paneSlot?.running}
          admissionQueued={!!paneSlot?.admission_queued}
          stopping={stopUnderWay}
          state={streamState}
          lastRole={messages[messages.length - 1]?.role ?? ''}
          streamTick={
            messages[messages.length - 1]?.role === 'streaming'
              ? (messages[messages.length - 1]?.content.length ?? 0)
              : 0
          }
          // Not while only preparing a catch-up: that is no turn to stop.
          activityKey={(running || paneSlot?.running) && (transcriptLoaded || paneSentTurn) ? transcriptActivityKey(messages) : undefined}
          sentHere={turnSentHere(messages)}
          browserSessionKey={slotKey}
          waitingOnUser={!!paneSlot?.pending_approval || !!paneSlot?.needs_input}
          toolsReturned={toolsReturned}
        />
        <PreparingReplyBubble caption={preparingCaption} shown={preparing && !crewmateLive} testId="chat-pane-preparing-catch-up" />
        </>
      )}
    </>
  )
  // The link to the full session points at older history, so it sits at the
  // history end: last in the leading slot in the bottom layout, as on main,
  // and after the oldest row (`belowRows`) in the top-down layout.
  const openFullLink = (
    <ChatPaneOpenFullLink slotKey={slotKey} activeSlot={activeSlot} messages={messages} warmHasMore={warmHasMore} pagesPane={pagesPane} onOpenFull={onOpenFull} />
  )

  return (
    <SlotProvider slotId={slotKey}>
      <KeyboardChatViewport
        ref={paneRootRef}
        onMouseDownCapture={onFocus}
        /* Focus capture keeps the grid's focused-pane state true under
           KEYBOARD navigation: tabbing into a pane (or into its portaled
           pickers, whose React events propagate through this component tree
           even though their DOM lives in the body-level overlay root) claims grid focus
           exactly like a click. Without it only mousedown moved the marker,
           and a keyboard user could type into one pane while another stayed
           marked focused. */
        onFocusCapture={onFocus}
        /* Stable pane boundary for focus scoping: `queryComposer()` resolves
           the composer inside the pane that owns `document.activeElement` via
           this attribute, and falls back to the value "focused" — the grid's
           focused pane — when the active element has no pane ancestor (the
           pane's pickers portal to the body-level overlay root). A data hook, not a class
           name: classes here are styling and can churn without anyone
           auditing focus behaviour. */
        data-chat-pane={focused ? 'focused' : ''}
        /* WHICH session this pane sends to, for a lookup that already knows
           the slot it wants -- a quick-search open in split view
           (`queryComposerForSlot` in pages/chat/composerFocus.ts, #15937).
           `data-chat-pane` above answers a different question (is this the
           grid-focused pane), and the grid's focus never follows
           `activeSlot`, so without this nothing in the DOM could say which
           pane renders the session the user just opened. */
        data-pane-slot={slotKey}
        data-chat-scope=""
        aria-busy={firstPageSkeleton || undefined}
        /* The host band floating over the pane's top (see `topInset`), for the
           approval card's cap (requestRegionCap.ts), which must stay under it. */
        data-pane-top-inset={topInset || undefined}
        {...(readOnly ? READ_ONLY_DROP : dropTargetProps)}
        /* No background of its own, like the single chat page's pane: each
           host paints `bg-bg` under it (the split grid, the side panel, the
           shell under a Bot's chat), and where that host is the shell a
           `layer: "behind"` theme overlay shows through the chat. */
        className={`relative flex flex-col h-full min-h-0 overflow-hidden ${
          frameless
            ? ''
            : `rounded-lg border transition-colors ${focused ? 'border-accent' : 'border-border'}`
        }`}
        style={{
          '--mc-content-width': followContentWidth ? column.messages : '100%',
          // Split-view panes leave --mc-input-width UNSET so ChatInput keeps
          // its own fallback — byte-for-byte the pre-prop behavior.
          ...(followContentWidth ? { '--mc-input-width': column.input } : {}),
          // Unlike content width, message font size is not a follow/independent
          // choice per pane — it is one reading preference, so every pane gets it.
          '--mc-message-font-size': `${chatConfig.messageFontSize}px`,
        } as React.CSSProperties}
      >
        {!frameless && (
        <div data-pane-title-row style={headerColorStyle} className={`@container/panehead group/header relative z-50 flex items-center gap-2 pr-3 py-2 group-data-[split-top-right]/split-pane:pr-rail-offset-3 border-b border-border bg-card shrink-0 ${headerColorStyle && headerBand ? 'chat-header-colored' : ''} transition-[padding-left] duration-[240ms] [transition-timing-function:cubic-bezier(.32,.72,0,1)] ${leading?.inset ? 'pl-[49px]' : 'pl-3 group-data-[split-top-left]/split-pane:pl-rail-offset-3'}`}>
          {/* Leading edge (#10585): in split view this pane may stand in for
              the single-chat title row at the surface's top-left. `inset`
              clears the shell's stationary sidebar toggle: the pane starts at
              container x 3 (2px grid inset + 1px border) and the toggle spans
              container x 8..36 (TOGGLE_RECT), so the hairline sits at
              container 44 = pane 41 and the title starts at container 52 =
              pane 49 — the same columns the single-chat row uses (its
              left-[52px] / pl-[60px] are measured from container x -8).
              Absolute, so the divider never joins the row's flex layout.
              `control` renders the toggle inline ahead of the title. */}
          {leading?.inset && <span aria-hidden="true" data-pane-leading-divider className="absolute left-[41px] top-1/2 -translate-y-1/2 w-px h-5 bg-border" />}
          {leading?.control}
          {/* Danger while a stop is under way, so the dot agrees with the
              footer's "Stopping…" caption and the composer instead of staying
              green as if the turn were working normally (#20397). */}
          <span data-testid="chat-pane-status-dot" className={`w-2 h-2 rounded-full shrink-0 ${headerStopUnderWay ? 'bg-danger animate-pulse' : running ? 'bg-ok animate-pulse' : 'bg-accent'}`} />
          {/* A separate dot: a red session colour must never read as the stopping dot. */}
          {headerColor && <span data-testid="chat-pane-session-dot" className="chat-header-dot" aria-hidden="true" />}
          {/* Same rename / regenerate control as the single-session header
              (#9727): the title row is the `group/header` hover target that
              reveals the Pen and the Sparkles button. */}
          <SessionTitleControl
            slotKey={slotKey}
            title={title}
            compact
            onError={(message, lead) => setTitleError({ title: lead, message })}
            onAttempt={() => setTitleError(null)}
          />
          {parentKey && (
            // A link only when the parent is a session this host can open; a parent that
            // is gone or out of reach keeps the plain tag. The link is its own group behind
            // a divider so the title control's group keeps its two buttons (max-two-buttons-per-row).
            onSessionOpen && parentSlot && isChatPageSurface(parentSlot.surface ?? parentSlot.mode) ? (
              <span data-testid="chat-pane-fork-parent-group" className="shrink-0 min-w-0 max-w-[38%] pl-2 border-l border-border flex items-center">
                <button
                  type="button"
                  data-testid="chat-pane-fork-parent"
                  className="shrink-0 text-[10px] text-accent bg-accent/10 hover:bg-accent/20 rounded-full px-1.5 py-0.5 truncate max-w-full border-none cursor-pointer"
                  title={i18nT('components.chatPane.forked_from', { name: parentHoverName })}
                  onClick={() => onSessionOpen(parentSlot.key)}
                >
                  ↳ {parentTitle}
                </button>
              </span>
            ) : (
              <span
                className="shrink-0 text-[10px] text-accent bg-accent/10 rounded-full px-1.5 py-0.5 truncate max-w-[38%]"
                title={i18nT('components.chatPane.forked_from', { name: parentHoverName })}
              >
                ↳ {parentTitle}
              </span>
            )
          )}
          <span className="flex-1" />
          {running && (
            headerStopUnderWay
              // While a stop is under way the caption reads a localized
              // "Stopping…" ("Killing…" once the force stop runs) in danger,
              // so it agrees with the dot beside it and stays in step with the
              // footer and ChatEmbed through both phases, instead of showing
              // the green run-state token (#20397).
              ? <span data-testid="chat-pane-status-caption" className="shrink-0 text-[10px] text-danger font-mono">{i18nT(paneStopState === 'killing' ? 'components.chatInput.killing' : 'pages.chat.chatFooter.stopping')}</span>
              : <span data-testid="chat-pane-status-caption" className="shrink-0 text-[10px] text-ok font-mono">{streamState}</span>
          )}
          {onSplitRight && (
            <button onClick={onSplitRight} title={i18nT('components.chatPane.split_right_d', { shortcut: platformShortcut('Cmd+D') })} aria-label={i18nT('components.chatPane.split_right')} className="shrink-0 p-1 rounded text-muted hover:text-text hover:bg-bg-hover cursor-pointer bg-transparent border-none transition-colors">
              <SplitGlyph />
            </button>
          )}
          {onSplitDown && (
            <button onClick={onSplitDown} title={i18nT('components.chatPane.split_down')} aria-label={i18nT('components.chatPane.split_down')} className="shrink-0 p-1 rounded text-muted hover:text-text hover:bg-bg-hover cursor-pointer bg-transparent border-none transition-colors">
              <SplitGlyph down />
            </button>
          )}
          {onRemove && (
            <button onClick={onRemove} title={i18nT('components.chatPane.close_pane')} aria-label={i18nT('components.chatPane.close_pane')} className="shrink-0 rounded text-muted hover:text-danger-text hover:bg-danger/10 cursor-pointer p-1 transition-colors bg-transparent border-none">
              <X size={15} />
            </button>
          )}
        </div>
        )}

        {/* Split view only: `focused` is a boolean from the grid. A pane that
            owns the whole surface (undefined) is never dimmed. Sits above the
            title row (z-10) and the message chrome, below the drop overlay
            (z-[60]) and every shell layer (>= 46). */}
        {focused !== undefined && <PaneDim dimmed={!focused} />}
        <ChatDropOverlay active={dragOver && !readOnly} />

        {/* Zero-height anchor so the top fade overlays the scroller's first
            24px, dissolving content under the header edge (shared chrome —
            see ChatScrollChrome's layout contract). */}
        <div className="relative z-[1]">
          <EdgeFade side="top" />
        </div>
        {/* Pinned-prompt band. Zero-height in flow, so the banner OVERLAYS the
            scroller's top exactly as the main chat's does under its title row;
            the fold sentinel's top edge is the line the banner sticks to — the
            scroller's own top edge here, directly under the pane's title bar,
            or under the HOST's header in frameless mode (the Members DM), where
            the pane root is what this band is anchored to, so it can never
            paint over that header. right-1.5 keeps it off the scrollbar
            track, as on the main chat. */}
        {/* `top: topInset` (a relative offset, no flow height) moves the fold
            sentinel — the line the banner sticks to, read by its
            getBoundingClientRect — and the banner with it under a host band
            floating over the pane's top, so the pinned prompt never hides
            under that band. */}
        {/* The chat's history search, in the host's side panel tab. It reads
            the transcript from the server, so the rows this pane holds stay as
            they are. */}
        <ChatPaneHistorySearch
          isOpen={search.isOpen}
          focusNonce={search.focusNonce}
          onClose={search.close}
          host={historySearchHost}
          onOpenChange={onHistorySearchOpenChange}
          slotKey={slotKey}
          bot={crewmate ? { name: crewmate.label || crewmate.name, seed: crewmate.name, avatar: crewmate.avatar } : undefined}
          onQuoteMessage={readOnly ? undefined : messageQuote.quoteMessage}
          onQueryChange={setHistoryTerm}
          onShowInChat={showHitInChat}
        />
        <div className="relative z-[2]" style={topInset ? { top: topInset } : undefined}>
          <div ref={pin.pinFoldRef} aria-hidden className="h-0" />
          {pinnedState && (
            <div className="absolute top-0 left-0 right-1.5 pointer-events-none">
              <PinnedPrompt
                text={pinnedState.text}
                fullText={pinnedState.full}
                images={pinnedState.images}
                bodyBeyondPreview={pinnedState.bodyBeyondPreview}
                meta={pinnedState.meta}
                pushUp={pinnedState.push}
                liveH={pinnedState.liveH}
                maxH={pinnedState.maxH}
                bannerH={pinnedState.bannerH}
                expanded={pin.pinExpanded}
                onToggleExpanded={() => setPinExpanded(p => !p)}
                onJump={() => jumpToPinnedPrompt(pinnedState.idx)}
                cardRef={pin.pinCardRef}
                onCollapsedHeight={pin.onPinCollapsedHeight}
                promptKey={pinCandidateKey(pinnedState.idx, pinnedState.ts)}
                scrollTranscriptBy={pin.scrollTranscriptBy}
                onReaderInput={noteReaderInput}
              />
            </div>
          )}
        </div>

        {/* The scroller (theming hook 'chat-container', overflow contract,
            sentinels/spacers) is ChatMessageList's virtualized mount — see
            TranscriptScrollShell for the style contract it enforces. */}
        <ComposerFocusOrder
          topDown={topDown}
          transcript={(
        <>
        <ChatProjectDirCtx.Provider value={paneProjectDir}>
          <ChatRunsHereCtx.Provider value={paneChatRunsHere}>
          <RunInTerminalOriginSlot.Provider value={slotKey}>
          <JumpRevealContext.Provider value={quoteJump.reveal}>
          <SearchHighlightContext.Provider value={historyHighlight}>
          {/* Read only, a code block keeps Copy and offers no Run in terminal. */}
          <ReadOnlyCodeCtx.Provider value={readOnly}>
          <ChatMessageList
            ref={listRef}
            messages={listMessages}
            queued={cardQueued}
            // The slot's own liveness too, not only this session's stream: a
            // DM/member pane observing a turn driven elsewhere still follows.
            running={running || !!paneSlot?.running}
            renderers={renderers} liveSessionKey={liveSessionKey} drivingRuns={crewmate ? undefined : drivingRuns}
            hideCardOwnedOAuth={connectionsUiOn}
            // No "Ask the agent" on this list's notices: the hand-off navigates
            // away and unmounts the pane. Its composer text, files and pastes are
            // parked per slot (useChatPaneDraft), but a staged message quote
            // (useMessageQuote) lives only in this pane's state and would be lost.
            handOff={false}
            onDisplayItems={onDisplayItems}
            hiddenRow={pinHiddenRow}
            unreadRun={unreadRun}
            // Show Thinking Inline, as the Sessions chat reads it. Not in a Bot's
            // chat: it draws messages only (docs/decisions/2026-10-09), so it
            // has no working steps, and folding would hide the Bot's own words.
            collapseAllSteps={!crewmate && chatConfig.collapseAllSteps}
            onQuote={readOnly ? undefined : onQuote}
            onQuoteMessage={readOnly ? undefined : messageQuote.quoteMessage}
            onJumpToQuote={quoteJump.onJumpToQuote}
            onJumpToQuotedText={quoteJump.quoteJumpFor}
            onAsk={readOnly ? undefined : onAsk}
            threads={readOnly ? undefined : threads}
            onFileOpen={onFileOpen}
            onFolderOpen={onFolderOpen}
            onArtifactOpen={onArtifactOpen}
            transcript={{
              sessionId: topDown ? `pane:${slotKey}:topdown` : `pane:${slotKey}`,
              announcement,
              scrollerRef,
              onScroll: onScrollPin,
              onAtBottomChange: setIsAtBottom,
              // `topInset`: a host band floating over the pane's top (the
              // Members DM header) is paid for here, so the first rows clear it
              // at scroll top and pass under it once the reader scrolls. The
              // dock floats over the scroller's bottom edge, so the scroller
              // pays for that strip too, plus the same clearance ChatPage keeps
              // between its last line and the glass. The same two strips are the
              // scroller's scroll padding, so a control the keyboard or a
              // `scrollIntoView` brings into view (a card's buttons) lands clear
              // of both bands instead of under the glass.
              // Top-down: the dock floats over the scroller's TOP edge, at
              // `topInset` inside it, so the top padding pays `topInset` once
              // plus the covered strip and the clearance, and the bottom keeps
              // only the clearance. Its scroll padding is the same two strips.
              scrollerStyle: topDown
                ? { paddingTop: topInset + dockH + DOCK_CLEARANCE_PX, paddingBottom: DOCK_CLEARANCE_PX, minHeight: 0, scrollPaddingTop: topInset + dockH + DOCK_CLEARANCE_PX, scrollPaddingBottom: DOCK_CLEARANCE_PX }
                : { paddingTop: 12 + topInset, paddingBottom: dockH + DOCK_CLEARANCE_PX, minHeight: 0, scrollPaddingTop: 12 + topInset, scrollPaddingBottom: dockH + DOCK_CLEARANCE_PX },
              // handOff off, like the list's own notices (see `handOff` above).
              earlier: pagesActiveSlot
                ? { hasMore: activeHasMore, loading: loadingOlder, failed: olderFailed, onLoad: loadOlder, handOff: false }
                : pagesPane
                  ? { hasMore: true, loading: paneLoadingOlder, failed: paneOlderFailed, onLoad: loadOlderPane, handOff: false }
                  : undefined,
              aboveRows: (
                <>
                <ChatPaneAboveRows messages={messages} paneMessages={paneMessages} crewmate={crewmate} crewmateLive={crewmateLive} running={running} slotDetailFailed={slotDetailFailed} refetchSlotDetail={refetchSlotDetail} hideEmptyHint={hideEmptyHint} crewmateQuietUnproven={crewmateQuietUnproven} onOpenCrewWorkLog={onOpenCrewWorkLog} starters={startersShown && !readOnly ? crewmate?.starters : undefined} onStarter={doSend} />
                {!topDown && openFullLink}
                {/* Top-down layout: the working indicator sits between the
                    composer and the newest turn, where that turn's reply is. */}
                {topDown && paneFooter}
                </>
              ),
              // Same tree path as top-down's aboveRows under VirtualTranscript's wrap, so a flip keeps paneFooter mounted.
              belowRows: topDown ? openFullLink : <>{null}<>{null}{null}{paneFooter}</></>,
              ...(topDown ? { order: 'newest-first' as const } : null),
            }}
          />
          </ReadOnlyCodeCtx.Provider>
          </SearchHighlightContext.Provider>
          </JumpRevealContext.Provider>
          </RunInTerminalOriginSlot.Provider>
          </ChatRunsHereCtx.Provider>
        </ChatProjectDirCtx.Provider>
        {/* Between the host band and the dock, so the header and the composer
            stay usable while the first page loads. Top-down, the dock is the
            top band, so the skeleton starts under it and runs to the bottom. */}
        {firstPageSkeleton && (
          <div className="absolute inset-x-0 z-[2] pointer-events-none" style={topDown ? { top: scrollerTop + topInset + dockH, bottom: 0 } : { top: topInset, bottom: dockH }} data-testid="chat-pane-skeleton">
            <ChatTranscriptSkeleton />
          </div>
        )}
        </>
          )}
          dock={(
        <>
        {/* Composer dock. Floats over the bottom of the transcript scroller
            instead of sitting under it in the flex column (ChatPage's iOS
            toolbar layout, decided in
            docs/decisions/2026-10-02-chat-transcript-scrolls-under-the-composer-glass.md):
            the scroller runs the full height of the pane and the conversation
            scrolls UNDER the glass; the scroller pays for the covered strip
            with `paddingBottom: dockH + DOCK_CLEARANCE_PX`, measured from this
            box by `dockRef`. No opaque bottom fade any more: the material's
            blur and tint keep the dock legible. The root is plain
            `pointer-events-none`; `dock-inert` (index.css) goes on the TWO
            inner wrapper boxes below, as on ComposerDockView, so every bar, card and
            the composer still catches input while the empty width beside them
            lets wheel and touch reach the transcript. NOT on the root: the
            jump pill is a direct child of the root, and its wrapper is a
            full-width `pointer-events-none` strip (ChatScrollChrome) that
            `.dock-inert>*` would turn back on, swallowing clicks, selection
            and wheel over the rows behind it whenever the pill is showing.
            No z-index on purpose. In the bottom layout the dock paints over
            the scroller because it follows the scroller in DOM order.
            `right: dockGutter` keeps the
            scrollbar column clear. */}
        {/* Top-down layout: the same box precedes the scroller in DOM order,
            so Tab reaches the composer before transcript controls. A
            zero-height flex slot with `order-last` gives the absolute dock the
            same post-scroller paint order as the bottom dock without making a
            stacking context. It floats over
            the scroller's TOP edge at `top: scrollerTop + topInset` (see
            scrollerTop). The scroller pays the covered strip as top padding,
            and the jump pill
            hangs under the box and points up. There the box is also a marked
            top overlay (`TOP_OVERLAY_ATTR`, value `TOP_OVERLAY_GROWS`), so the
            browser card's header clearance and frame fit measure its bottom
            edge, as on ComposerDockView. The bottom dock carries no marker.
            The box grows downward, so it is
            a flex column capped at the pane height left under its top offset,
            less the strip `topDownDockMaxHeight` keeps for rows and the pill,
            and never under the composer (`TOP_DOWN_DOCK_MIN_H`). In a pane
            shorter than that top plus the composer, `topDownDockTop` lifts
            the box so Send stays inside the pane.
            An overflow comes out of the status stack first (`shrink-[1000]`,
            the same weight and reason as on ComposerDockView), then out of the
            cards above the composer (`composer-precards`, which scrolls), and
            never out of the composer row (`shrink-0`). The
            stack carries the `pb-[11px] mb-[-11px]` pair that cancels
            QueueStack's overlap, as on ComposerDockView, because a scroll
            container turns that overhang into permanent internal overflow. */}
        <div ref={dockRef} className={topDown ? 'absolute left-0 flex flex-col pointer-events-none' : 'absolute left-0 bottom-0 pointer-events-none'} style={topDown ? { right: dockGutter, top: topDownDockTop(scrollerTop + topInset), maxHeight: topDownDockMaxHeight(scrollerTop + topInset), minHeight: TOP_DOWN_DOCK_MIN_H } : { right: dockGutter }} data-testid="composer-dock-root" {...(topDown ? { [TOP_OVERLAY_ATTR]: TOP_OVERLAY_GROWS } : null)}>
        {topDown
          ? <JumpToBottomButton direction="up" visible={!isAtBottom && messages.length > 0} onClick={scrollToBottom} unreadCount={unreadCount} />
          : <JumpToBottomButton visible={!isAtBottom && messages.length > 0} onClick={scrollToBottom} unreadCount={unreadCount} />}

        <div ref={statusStackRef} className={topDown ? 'overflow-y-auto overscroll-contain pb-[11px] mb-[-11px] dock-inert shrink-[1000]' : 'dock-inert'} data-testid="composer-status-stack">
        {/* Never in a Bot's chat: that surface draws messages only
            (docs/decisions/2026-10-09-crewmate-chat-draws-messages-only.md),
            and the Bot says in its own words when a server it needs is not up. */}
        {!crewmate && <McpLoadingBar slot={slotKey} />}
        {/* A Bot's chat draws no sub-agent chip, but it draws the Background
            tasks bar: the person's own Stop for a job the Bot runs. The Members
            page's side panel does not follow the chat page's open request, so
            the bar leaves out its links into that panel. */}
        {readOnly ? null : crewmate
          // Keyed by the chat: a Stop's state stays with the Bot it was pressed for.
          // Capped and scrolled as the chat page's stack (ComposerDockView), so a
          // long list on a short screen keeps Stop all reachable.
          ? (
            // `dock-inert` too, marked while it overflows, as the chat page's band:
            // the empty strip beside a short bar passes the wheel to the transcript.
            <div ref={markOverflowing} className="max-h-[50svh] overflow-y-auto pt-1 dock-inert" data-testid="bot-activity-dock-scroll">
              <ActivityDock key={slotKey} slot={slotKey} showSubagents={false} showTasks panelLinks={false} />
            </div>
          )
          : <SubagentProgressBar slot={slotKey} />}

        {!crewmate && <SubagentDeliveryProgress count={systemDeliveryCount} />}
        {/* Rendered on server state only. A `steer-only` host never ASKS for a
            queue, so in normal operation this stays empty there; it is not
            hidden by mode, because a message the server did park (a backend
            without a steer channel, a mid-plan send) must stay visible and
            cancellable — hiding real state is worse than showing a card the
            surface did not intend. */}
        {/* A crewmate's chat draws a queued message as the person's own
            bubble in the thread instead (`withQueuedAsBubbles`), all but a
            held entry, which waits here for the person to act on it. */}
        {!readOnly && (crewmate ? crewmateHeldQueue : queuedMessages).length > 0 && (
          <QueueStack key={slotKey} messages={crewmate ? crewmateHeldQueue : queuedMessages} onCancel={onCancelQueued} onCancelAll={onCancelAllQueued} onInterrupt={onInterruptQueued} onEdit={onEditQueued} onEditOpen={onEditOpenQueued} onReorder={onReorderQueued} pendingIds={queuePendingIds} />
        )}

        {/* The pending ask_question card shares the message column's gutter and
            --mc-content-width clamp, so it lines up with the messages above it
            and the composer below at every content-width setting. QuestionCard
            carries no horizontal margin of its own, so this px-4 is its only
            gutter. Change cards and guide offers are NOT here: each is
            a row of the conversation, drawn where it was proposed
            (cards/ConversationCard). */}
        {/* In top-down the dock floats over the transcript's top edge, so a live
            card's sticky header (z-[1], with an opaque band above it) can sit
            under the dock. This column and the notices below paint over it,
            as the composer (z-10) does. */}
        <div className={topDown ? 'relative z-[2] px-4 mx-auto w-full' : 'px-4 mx-auto w-full'} style={{ maxWidth: 'var(--mc-content-width, 900px)' }} data-testid="chat-card-column">
          {/* The pending ask_question card renders per pane: in split mode the
              agent that asked may not be the pane the user is looking at, and
              without this its card never appears anywhere, so it waits out its
              full window. */}
          {/* `data-question-slot`: the Crew tab's "Answer in chat" scrolls here. */}
          <div data-question-slot={slotKey}>
          {/* Read only, the Answer jump looks for it here; any other pane keeps today's markup. */}
          <div data-answer-cards={readOnly ? 'question' : undefined}>
          <PendingQuestionCard
            slotKey={slotKey}
            onFallbackSend={(text, questions) => {
              // The wait is gone (404), so the answer cannot become a tool result
              // any more. Hand it back to the composer rather than sending it: the
              // text quotes the agent's own questions, and only the user may
              // decide to send that as their message. Same recovery as ChatPage.
              // Read only, the composer is not drawn: the footer shows its draft.
              restoreIntoComposer(text, [], [], slotKey)
              // The submit was rejected, so this is an error row (ErrorNotice), not a warn notice.
              dispatch(appendSlotMessage({ slot: slotKey, message: answerRejectedMessage(questions) }))
            }}
            // A blocked wait's answer resolves it with no chat message, read only
            // or not; a card with no wait is answered by the next message, by
            // its contract, so it keeps its direct send.
            onDirectSend={onDirectQuestionSend}
          />
          </div>
          </div>
        </div>

        {/* The composer's notices are kept clear like the composer itself. */}
        <div className={topDown ? 'relative z-[2]' : undefined} data-testid="chat-pane-composer-notices" {...GUIDE_KEEP_CLEAR}>
        {/* Opaque under the warn tint, as the main chat's jump notice is: it
            floats over the transcript rows passing under the dock. */}
        {quoteJump.notice && (
          <div className="mx-4 mt-2 mb-0 rounded-lg bg-bg-elevated animate-rise">
            <StatusNotice testId="chat-pane-quote-unavailable" message={quoteJump.notice} onDismiss={quoteJump.dismissNotice} />
          </div>
        )}
        {/* No hand-off: navigating away would discard this pane's unsent composer draft. */}
        <ErrorNotice
          className="mx-4 mt-2 mb-0 animate-rise"
          testId="chat-pane-history-load-error"
          message={historyLoadError?.slot === slotKey ? historyLoadError.message : ''}
          onDismiss={() => setHistoryLoadError(null)}
        />
        <StatusNotice
          className="mx-4 mt-2 mb-0 animate-rise"
          testId="chat-pane-upload-hint"
          message={uploadHint}
          onDismiss={() => setUploadHint('')}
        />
        {/* No hand-off: the composer draft (`input`) below is unsaved local state. */}
        <ErrorNotice
          className="mx-4 mt-2 mb-0 animate-rise"
          testId="chat-pane-upload-error"
          message={uploadError}
          onDismiss={() => setUploadError('')}
        />
        {/* No hand-off: same composer draft. The shared notice toast (App.tsx)
            is transient; a per-slot setting write that did not persist must
            also be reported in the pane whose control failed. */}
        <ErrorNotice
          variant="inline"
          className="mx-4 mt-2"
          testId="chat-pane-switch-error"
          message={switchError}
          announce={false}
          onDismiss={() => setSwitchError('')}
        />
        {/* No hand-off: this pane holds an unsent draft. A failed ACP capability
            read hides the stale control; the query retries in place. */}
        <ErrorNotice
          variant="inline"
          className="mx-4 mt-2"
          testId="chat-pane-effort-capabilities-error"
          message={provider.capabilities.reasoningEffort && selectionCapabilitiesFailed(selectionCapabilitiesQ)
            ? i18nT('pages.chatPage.effort_options_unavailable') : ''}
          read
        />
        {/* No hand-off: this pane holds an unsent draft; the reads retry in place. */}
        <ErrorNotice
          variant="inline"
          className="mx-4 mt-2"
          testId="chat-pane-model-default-error"
          message={chipDefault.failed ? i18nT('pages.settings.chatPanel.failed_to_load_config') : ''}
          read
        />
        {/* No hand-off: the composer draft is untouched by a failed stop; the
            turn is still running, so the Stop button stays for a retry. */}
        {/* No hand-off: a refused command leaves its text in the composer, and
            the pane parks that draft when the Chat page link unmounts it. */}
        <ErrorNotice
          className="mx-4 mt-2"
          testId="chat-pane-slash-error"
          message={slashError?.slot === slotKey ? slashError.message : ''}
          onDismiss={() => setSlashError(null)}
          footer={slashError?.slot === slotKey && slashError.elsewhere ? (
            <Btn type="button" onClick={() => { setSlashError(null); navigate('/chat') }}>{i18nT('pages.chatPage.open_chat_page')}</Btn>
          ) : null}
        />
        <ErrorNotice
          variant="inline"
          className="mx-4 mt-2"
          testId="chat-pane-stop-error"
          title={stopErrorDetail ? stopError : undefined}
          message={stopErrorDetail || stopError}
          messagePlacement="below"
          onDismiss={dismissStopError}
        />
        {/* No hand-off: the composer draft is untouched by a refused Resume.
            The reason is the gateway's own (a turn already running, a stop in
            progress, a pending approval); the turn starting retires it. */}
        <ErrorNotice
          variant="inline"
          className="mx-4 mt-2"
          testId="chat-pane-continue-error"
          title={resume.continueError ? i18nT('pages.chatPage.could_not_continue') : undefined}
          message={resume.continueError}
          onDismiss={() => resume.setContinueError('')}
        />
        {/* A crewmate's reply offers Read aloud, so its playback failures are
            reported here, for this pane's slot. While the browser blocks
            playback, the reply rows reveal their actions so the More menu the
            notice points to is reachable without hover. No hand-off: the
            composer draft below is unsaved. */}
        {crewmate && <VoicePlaybackNotice slot={slotKey} askAgent={false} onBlockedSlotChange={setVoiceRecoverySlot} />}
        {/* No hand-off: the composer draft is untouched by a failed rename; the
            title in the bar is the one the store still holds, so the user can
            simply try again. */}
        <ErrorNotice
          variant="inline"
          className="mx-4 mt-2"
          testId="chat-pane-title-error"
          title={titleError?.title}
          message={titleError?.message}
          onDismiss={() => setTitleError(null)}
        />
        {appControls.notice}
        </div>

        </div>
        {/* Quote transit: the selection flies from where it was taken into this
            pane's composer (the wrapper below is the landing target — same
            shape as ChatPage's inputAreaRef). */}
        {quoteFlight && <FlyingQuote text={quoteFlight.text} from={quoteFlight.from} targetRef={inputAreaRef} onComplete={endQuoteFlight} />}
        <div ref={inputAreaRef} className={topDown ? 'relative z-10 dock-inert flex flex-col min-h-0' : 'relative z-10 dock-inert'}>
        {readOnly ? (
          <div data-testid="chat-pane-read-only-footer">
            {/* What answers a waiting turn stays answerable. */}
            <div className="px-4 mx-auto w-full" style={{ maxWidth: 'var(--mc-input-width, 900px)' }} data-answer-cards="approval">
              <ReadOnlyApprovalCard slotKey={slotKey} approvalMode={displayMode} />
              {crewModeRoot(paneSlot) && <CrewApprovalCards root={slotKey} />}
              {paneSlot?.mode === 'member' && (
                <div className="mb-2 max-h-[45vh] overflow-y-auto empty:hidden">
                  <MateApprovalCards root={slotKey} />
                  <MateWorkerQuestions key={slotKey} root={slotKey} />
                </div>
              )}
            </div>
            {/* The chat's unsent draft, not a failure: shown plain, to copy, with
                each collapsed paste spelled out (there is no composer to open it in). */}
            <StatusNotice
              tone="info"
              className="mx-4 mb-2 select-text max-h-[30vh] overflow-y-auto"
              testId="chat-pane-read-only-kept-answer"
              message={readOnlyKept && hiddenDraft !== readOnlyKept ? `${i18nT('components.chatPane.read_only_kept_answer', { name: crewmate?.label || crewmate?.name || '' })}\n${readOnlyKept}` : null}
              onDismiss={() => setHiddenDraft(readOnlyKept)}
            />
            {readOnlyFooter}
          </div>
        ) : (<>
        {crewChip.row}
        {/* The cards above the composer, as on ComposerDockView: top-down, the
            box that shrinks and scrolls at the dock's cap (`dock-inert`, so
            the width beside the cards reaches the transcript); in the bottom
            layout `contents`, so it makes no box. One element in both
            layouts, so a layout change does not remount the cards. */}
        <div ref={precardsRef} className={topDown ? 'min-h-0 overflow-y-auto overscroll-contain dock-inert' : 'contents'} data-testid="composer-precards" {...(topDown ? { [DOCK_PRECARDS_ATTR]: '' } : null)}>
        {crewModeRoot(paneSlot) && <CrewApprovalCards root={slotKey} />}
        {/* A crewmate thread: the approvals and question cards of the sessions it
            dispatched (their `mate_root`), so none waits unseen. */}
        {/* One height budget for both stacks, so together they never push the
            composer or each other's top out of the pane. */}
        {paneSlot?.mode === 'member' && (
          <div className="mx-2 mb-2 max-h-[45vh] overflow-y-auto empty:hidden" data-testid="mate-worker-prompts">
            <MateApprovalCards root={slotKey} />
            <MateWorkerQuestions key={slotKey} root={slotKey} />
          </div>
        )}
        </div>
        {/* The composer row: the crew gate line and the composer. Top-down it
            keeps its full height at the dock's cap and is `dock-inert` like the
            input area; in the bottom layout `contents`, so it makes no box. */}
        <div className={topDown ? 'shrink-0 dock-inert' : 'contents'} data-testid="composer-row">
        <div className="px-4 mx-auto w-full" style={{ maxWidth: 'var(--mc-input-width, 900px)' }}>{paneCrewRoot ? (
          <CrewWorkerComposerGate root={paneCrewRoot} worker={slotKey} workerTitle={title}
            waitingForApproval={!!paneSlot?.pending_approval} />
        ) : (
          // Without the gate (a build without conductor mode, LTS) a send the server still
          // took as a steer can come back unrecorded: say so here.
          <CrewSteerUnrecordedNotice worker={slotKey} workerTitle={title} />
        )}</div>
        <Composer
          ref={composerRef}
          slotKey={slotKey}
          value={input}
          onChange={handleUserInput}
          voice={composerVoiceOptions}
          pastes={composerPastes}
          // The Mention atom: the `@` picker stages into this list, and a file
          // chip's remove takes the token its pick wrote out of the text.
          setPendingFiles={setPendingFiles}
        >
        <ComposerInput
          value={input}
          onChange={handleUserInput}
          onSend={paneCrewRootClosed ? noSend : doSend}
          aboveComposer={deliveryStrip.show ? (
            <DeliveryWarningStrip
              noteId={`pane-delivery-note-${slotKey}`}
              onDismiss={deliveryStrip.onDismiss}
            />
          ) : undefined}
          slotApprovalChrome={crewApprovalDecidableHere(paneSlot, 'worker_split_pane')}
          disabled={paneCrewRootClosed || crewChip.hold !== undefined}
          lockedPlaceholder={paneCrewRootClosed ? '' : crewChip.hold}
          sentMessages={sentMessages}
          // A chat bound to a Session Environment runs in its workspace, so a `!`
          // command would land on this machine instead: refused like a remote
          // crew's, and held while that placement is still unread.
          terminalCommands={!paneSlot ? 'pending' : paneSlot.executor === 'remote' || paneRunsHere === false ? 'remote'
            : paneRunsHere === undefined ? 'pending' : 'local'}
          hiddenCommands={paneHiddenCommands}
          isRunning={composerBusy}
          projectTurnKey={projectTurnKey}
          onStop={onStop}
          isQueued={stopUnderWay}
          stopState={paneStopState}
          // Resume for an interrupted turn, as ChatPage composes it: safe to
          // continue AND the transcript shows the turn ending badly, minus the
          // cases the newest error card handles with a remedy of its own.
          continuable={resume.composerResume}
          continueIsRecovery={resume.interrupted}
          resumeAfterSignIn={resume.resumeAfterSignIn}
          restoredQueueCount={crewmate ? crewmateHeldQueue.length : queuedMessages.filter(m => m.meta?.restored === true).length}
          onContinue={resume.onContinue}
          continuing={resume.continuing}
          // Steer path on the pane too (it was queue-only before): busy panes
          // get the same mid-turn choice as the main chat, and a
          // `steer-only` host gets a plain send that steers.
          canSteer={!crewmate && busy}
          // `doSteer` takes no `text`: the pane derives its chips from the same
          // `busy` that gates the steer path, so a chip is never on screen while
          // a send would steer, and the composer draft is the only steer payload.
          onSteer={crewmate ? undefined : doSteer}
          // AND a turn actually running: `busy` also covers a slot whose
          // sub-agents are still working, where the send starts a fresh turn and
          // there is no running turn for the point to decide about.
          jevAutoAvailable={jevAutoConsented && running}
          busyMode={composerBusyMode}
          autoFocusKey={slotKey}
          environmentSlot={slotKey}
          agentName={paneAgentName}
          // The chip shows the inherited-default marker; `agentName` stays the
          // raw resolved alias for the skills query and switch title. Uses the
          // SLOT's stored agent (not `paneAgentName`, which has already
          // collapsed empty->default) so an agent-less slot reads
          // `<default> · default` and a pinned one reads the bare alias (#8770).
          agentLabel={agentOrDefaultLabel(paneSlot?.agent, defaultAgent, paneSlot?.agent_kind)}
          agentIsInheritedDefault={!paneSlot?.agent && !!defaultAgent}
          // Same rows the pane's picker lists, so chip and picker agree on when
          // a same-name pair needs telling apart.
          agentMemory={sessionMemoryTag(paneSlot?.agent, paneSlot?.agent_kind, defaultAgent, agentChoices)}
          agentSource={installedAgents.find((a) => a.name === paneAgentName)?.source}
          modelName={shownModel}
          reasoningEffort={effectiveEffort}
          effortNotOffered={effortNotOffered}
          effortIsDefault={!paneSlot?.reasoning_effort && !legacyCodexEffort(paneSlot?.model || '', '', codexPairModels) && !!defaultEffort}
          // Effort is edited inside the model picker below; the chip only
          // names the level in force.
          hasEffort={effortSupported}
          modelIsInheritedDefault={modelMarker === 'default'}
          modelIsAutoChosen={modelMarker === 'auto'} modelIsAgentSet={modelMarker === 'agent'}
          // See ComposerDockView: the slot's RAW model, because `shownModel` substitutes
          // the served id and would hide every routed turn.
          modelIsJevRouted={jevRouteOn && isUnpinnedModel(paneSlot?.model)}
          harnessBackend={selectionCapabilitiesQ.data?.models_backend}
          contextPct={contextPct ?? 0}
          contextUnknown={contextPct === undefined && contextTokens?.used == null}
          contextUsedTokens={contextTokens?.used}
          contextWindowTokens={contextTokens?.window || provider.getContextWindow(shownModel)}
          derivePctFromUsed={contextTokens?.used != null && contextTokens.window == null}
          // The conductor mode bolt in the agent spot, as ComposerDockView draws it (none
          // while the pressed chip above stands for it); on a crew member it names the role.
          agentBadge={crewChip.pressed ? undefined : showsAsCrewMode(paneSlot) ? <CrewModeComposerChip /> : paneCrewRoot ? <CrewModeComposerChip worker /> : undefined}
          // A Crew Mode root with a message offers no switch, preview on or off: the raw
          // `crew_mode_root` stamp is the gateway's own lock (`crew_mode_locked`).
          onAgentClick={!agentLocked && (panePickerKept || !showsAsCrewMode(paneSlot)) && !crewChip.turningOn
            && !(paneHasUserMessage && !!paneSlot?.crew_mode_root) && provider.capabilities.agentTemplates ? (rect, trigger) => { anchorAgentBtn(rect, trigger); agentDD.setOpen(!agentDD.open) } : undefined}
          onModelClick={(rect, trigger) => { anchorModelBtn(rect, trigger); modelDD.setOpen(!modelDD.open) }}
          // The top-down dock sits at the top of the pane: the composer's own
          // popups open downward there, like the agent and model menus.
          openBelow={topDown}
          approvalMode={displayMode}
          onOptimizingChange={memorySwitch.onOptimizingChange}
          followUpOptions={shownFollowUpOptions}
          followUpPicked={followUpPicked}
          followUpLayout={chatConfig.followUpLayout}
          quickSend={dashCfg?.quick_send}
          followUpSourceKey={followUpSourceKey}
          followUpMulti={followUpMulti}
          followUpNotes={shownFollowUpNotes}
          onFollowUpNote={noteChips.postNote}
          onFollowUpSelect={(o: string, e: React.MouseEvent, _key: string | null | undefined, sendNow: (text: string) => void) => {
            // One-click Quick Send takes the same gate as ChatPage: enabled +
            // no shift + not busy + not already in multi-select.
            if (tryQuickSend(o, dashCfg?.quick_send, e.shiftKey, busy, followUpPickedRef.current.size, sendNow)) return
            // Regular options: toggle. Click unpicked → append + mark; click
            // picked → try to remove the text + unmark (if the user edited the
            // text so it no longer matches, leave the text alone — the chip
            // still un-highlights for consistency).
            if (followUpPickedRef.current.has(o)) {
              const next = new Set(followUpPickedRef.current); next.delete(o)
              followUpPickedRef.current = next
              // Compute the transform SYNCHRONOUSLY in the event handler from
              // the live draft + ownership refs, then advance both refs and set
              // the value. No functional state updater is involved, so React
              // StrictMode's double-invocation cannot rebase ownership on stale
              // state (the #7616 F2 defect); and because the refs advance before
              // the next click, two clicks landing in one uncommitted tick still
              // compose. The refs are the source of truth between renders;
              // render re-affirms inputRef.current from committed state.
              const r = removeFollowUpOption(inputRef.current, followUpInsertedRef.current, o)
              followUpInsertedRef.current = r.owned
              inputRef.current = r.value
              setInput(r.value)
              setFollowUpPicked(next)
            } else {
              // `[OPTION:]` is single-select: the new pick replaces the previous one.
              const next = followUpMulti ? new Set(followUpPickedRef.current) : new Set<string>(); next.add(o)
              followUpPickedRef.current = next
              const r = followUpMulti
                ? appendFollowUpOption(inputRef.current, followUpInsertedRef.current, o)
                : selectSingleFollowUpOption(inputRef.current, followUpInsertedRef.current, o)
              followUpInsertedRef.current = r.owned
              inputRef.current = r.value
              setInput(r.value)
              setFollowUpPicked(next)
            }
          }}
          onFollowUpSend={(text?: string) => { if (!paneCrewRootClosed) doSend(text) }}
          project={paneSlot?.project ?? ''}
          turnProject={paneSlot?.turn_project}
          turnProjectFallback={paneSlot?.turn_project_fallback}
          projectBranch={projectBranch}
          projectDetached={!projectGitError && !!projectGit?.detached}
          projectLocked={pickerModels.projectLocked}
          projectSwitching={pickerActions.projectSwitching}
          onProjectClick={(rect, trigger) => { pickerModels.anchorProjectBtn(rect, trigger); pickerModels.setProjectPickerOpen(o => !o) }}
          sessionControls={appControls.sessionControls}
          onSessionControlClick={appControls.onSessionControlClick}
          // A crewmate's chat is a DM with one named crewmate, so the composer
          // addresses it by name rather than the product ("Message Kiro Crew…")
          // and carries no sigil hint: next to a person's name the shortcut list
          // reads as noise. The sigils themselves still work here; only the
          // plain chat's placeholder teaches them.
          placeholder={crewmate ? i18nT('components.chatInput.message_placeholder_crewmate', { bot: crewmate.label || crewmate.name }) : undefined}
          onUploadFiles={uploadFiles}
          uploadSlot={slotKey}
          pendingFiles={pendingFiles}
          pendingDirs={pendingDirs}
          pendingQuote={messageQuote.pendingQuote}
          onRemoveQuote={messageQuote.clearQuote}
          onRemoveDir={rel => {
            const esc = `@${rel}`.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
            setInput(prev => prev.replace(new RegExp(`(^|\\s)${esc}(?: |(?=\\s)|$)`, 'g'), '$1'))
          }}
          /* `isPending` tracks only the latest mutation; the counted hold keeps the spinner up until the last concurrent upload settles. Cancel is gated separately above. */
          uploading={uploadMutation.isPending || sendHeld}
          holdSend={sendHeld}
          onDrop={dropTargetProps.onDrop}
          onDragOver={dropTargetProps.onDragOver}
          onDragLeave={dropTargetProps.onDragLeave}
        />
        </Composer>
        {appControls.host}
        </div>
        </>)}
        </div>
        </div>
        </>
          )}
        />

        {/* Top-down layout: the dock sits at the top of the pane, so the
            pickers open below their chips. */}
        <ChatPaneAgentMenu paneSlot={paneSlot} models={pickerModels} actions={pickerActions} navigate={navigate} openBelow={topDown} />

        <ChatPaneModelMenu slotKey={slotKey} paneSlot={paneSlot} models={pickerModels} actions={pickerActions} navigate={navigate} openBelow={topDown} />

        <ChatPaneProjectMenu paneSlot={paneSlot} models={pickerModels} actions={pickerActions} />

      </KeyboardChatViewport>
    </SlotProvider>
  )
}
