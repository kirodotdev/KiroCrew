import { memo, useState, useRef, useCallback, useEffect, useMemo } from 'react'
import { cancelReclickPanelToggle } from '../lib/reclickPanelToggle'
import { useDrawnPageStart } from '../hooks/useDrawnPageStart'
import { useAnchoredTriggerRect } from '../hooks/useAnchoredTriggerRect'
import { useSessionPalette } from '../hooks/useSessionPalette'
import { resolveSessionColor, headerBandStyle } from '../utils/sessionColors'
import { useAppSelector, store, type AppDispatch } from '../store'
import { announcementTail, pendingApprovalsOf, useTranscriptAnnouncement } from '../hooks/useTranscriptAnnouncement'
import { useUserRowSpeaker } from './chat/shared-crew/MessageByline'
import {
  switchSlot, openActivityPanel, openActivityToTab, selectSubagent, mcpAppKey, selectSlotToolLog, setPendingInput, selectPageLoaded, abortActiveOlderFetch,
  crewItemsRows, selectNewChatOpening,
} from '../store/chatSlice'
import { clearSendRaceNotice } from '../api/sendRace'
import { isDraftApplied, mergeReplyIntoDraft } from '../utils/chatDrafts'
import type { ComposeSendOutcome, ComposeSendResult } from '../components/chat/GrillCard'
import { DeliveryWarningStrip } from '../components/DeliveryWarningStrip'
import { useDeliveryWarningStrip } from '../components/useDeliveryWarningStrip'
import { mergeSentTurns, parseSentTurn, type SentTurnRestore } from './chat/page/composerSend'
import { selectSlotListComplete, slotIsRemoteBound } from '../store/dashboardSlice'
import { ViewHoldHost, useViewHold, useViewHoldGate } from './chat/ViewHold'
import { useScrollManager } from './chat/useScrollManager'
import { useStableCallbackProps } from './chat/useStableCallbackProps'
import { EngineSubagentLiveCard } from './chat/EngineSubagentRecord'
import { useChatPageTranscriptEarlyController } from './chat/useChatPageTranscriptController'
import { useChatPageSessionController } from './chat/useChatPageSessionController'
import { usePromoteSlot } from './chat/usePromoteSlot'
import { useChatPageResourcesController } from './chat/useChatPageResourcesController'
import { useComposerDraftLifecycle, useComposerDraftStores, useSplitPaneDrafts, useStagedDraftPersistence } from './chat/page/composerDrafts'
import { useComposerStaging, useStagedFolderRefs } from './chat/page/composerStaging'
import { useFileMentionActions } from './chat/page/composerFileMentions'
import { useChatEventBridges, useColdFileTabHydration } from './chat/page/eventBridges'
import { useChatPageEnvironment, usePageFlags } from './chat/page/pageEnvironment'
import { useChatPanelTrackpadSwipe } from './chat/page/chatTrackpadSwipe'
import { useActiveSlotState } from './chat/page/activeSlotState'
import { useComposerDraftState, ComposerDraftSync, useComposerIntakeRefs, useMainComposerHandoff, useComposerVoiceHost } from './chat/page/composerHost'
import { useModelPickerModels, useNewSessionPicks, useSessionChoices, useSlotSelectionCapabilitiesQuery } from './chat/page/sessionPicks'
import { useCrewModeSwitch } from './chat/page/crewModeSwitch'
import ConductorModeEffect from '../components/crew/ConductorModeEffect'
import { crewModeRoot, crewRootOf, mateRootOf, showsAsCrewMode } from '../lib/crewMode'
import { useCrewMode, usePreviewFlag } from '../hooks/usePreviewFlag'
import { PREVIEW_CREW_API_DATA } from '../utils/previewFlags'
import { useCrewRoot } from '../components/crew/useCrewRoot'
import { useSteerDelivery, useRefusedPress, useRegenerate } from './chat/page/turnActions'
import { useTranscriptScrollRefs, useTranscriptPaging } from './chat/page/transcriptPaging'
import { useRunInTerminalConfig, useAppPanelReveal } from './chat/page/panelTabs'
import { cardMaySend, useComposerSend } from './chat/page/composerSend'
import { useClearExternalPrefillWhenEmpty } from './chat/page/externalPrefillGate'
import { useFollowupCardActions, useFollowupStarts } from './chat/page/followupCardActions'
import { usePaneLayoutState, usePanelLayout } from './chat/page/paneLayout'
import { usePageSelectionActions, useMessageActions } from './chat/page/messageActions'
import { useTranscriptPins } from './chat/page/transcriptPins'
import { useTranscriptRendering } from './chat/page/transcriptRendering'
import { useReplyUnreadMark } from './chat/replyUnreadMark'
import { useSessionsDrawer } from './chat/page/sessionsDrawer'
import { useTranscriptAway, useWelcomeState } from './chat/page/welcomeState'
import { useSessionRosters } from './chat/page/sessionRosters'
import { useAppLaunchIntake, useAutoSendIntake, useErrorHandoffIntake, usePendingInputIntake } from './chat/page/launchIntake'
import { useFollowUpChips } from './chat/page/followUpChips'
import { useComposerSessionControls, useSessionControlChips } from '../hooks/composerSessionControls'
import { useComposerChips } from './chat/page/composerChips'
import { useTurnRecovery } from './chat/page/turnRecovery'
import { useComposerAboveBand } from './chat/page/composerDock'
import { useStableRowKeys, useTranscriptRows } from './chat/page/transcriptRows'
import { useDrivingRuns, useForgetGoneRuns } from './chat/turnLiveCards'
import { DrawnTranscriptReport } from '../app-sdk/chatPanelTranscriptContext'
import { useBusyTurnControls } from './chat/page/busyTurnControls'
import { useSignedLinkAnchor, useForkSession, useOpenFollowupSession, useOpenSideChatForPane } from './useChatPageSlotSwitches'
import ChatPageFrame from './chat/page/ChatPageFrame'
import SessionsSidebarChrome from './chat/page/SessionsSidebarChrome'
import ChatPaneChrome from './chat/page/ChatPaneChrome'
import ChatEmptyState from './chat/page/ChatEmptyState'
import ChatTitleOverlay from './chat/page/ChatTitleOverlay'
import { OpeningSessionCover, dockWhile, heldWhile, useNewChatOpening, useOpeningSession } from './chat/page/OpeningSession'
import ChatTranscriptView from './chat/page/ChatTranscriptView'
import { KasRunLinkScope } from '../components/workflows/kas/KasRunLinks'
import ComposerDockView from './chat/page/ComposerDockView'
import KeyboardChatViewport, { KeyboardSlide } from '../components/chat-input/KeyboardChatViewport'
import { useComposerTypingLock } from './chat/shared-crew/useComposerTypingLock'
import { SessionPresence, usePresentOthers } from './chat/shared-crew/PresenceChips'
import { useComposerEditWithTyping } from './chat/shared-crew/typingSignal'
import ChatSidePanels from './chat/page/ChatSidePanels'
import { busySteerFlag, slotBusySteer } from '../components/chat-input/busySend'
import { useSessionAutomation } from './chat/page/sessionAutomation'
import { useTranscriptJumps } from './chat/page/transcriptJumps'
import { drawnListId, transcriptList, useDrawnTranscript, useScrollToLiveEnd } from './chat/page/drawnTranscript'
import { useFarJump } from './chat/page/farJump'
import { useTranscriptWidth } from './chat/TranscriptScrollShell'
import OlderMessagesSpinner from './chat/OlderMessagesSpinner'
import { useEndJumpOnScroll, useReaderScrollBy } from './chat/page/useEndJumpOnScroll'


// A jump reads the rows around its message in one request. A gateway that cannot
// answer that is paged back, with no arbitrary cap on the page loads: the loop
// terminates when the target message is found OR history is exhausted
// (!slotHasMore / null result).  A ref tracks loads for diagnostics only.
// Canonical home is utils/navIntent (shared with the popout nav-intent
// applier); re-exported here for this page's historical importers.
export { PREFILL_STORAGE_KEY } from '../utils/navIntent'
export { shouldAutoFillOlder } from './chat/page/transcriptPaging'
import { claimAppAutoOpen } from '../hooks/usePanelTabs'
import { useListboxKeyboard } from '../hooks/useListboxKeyboard'
import { usePinnedScrollOrigin } from '../hooks/usePinnedScrollOrigin'
import { usePromptAbove } from '../api/promptAbove'
import { PROMPT_ABOVE_IDX } from '../utils/pinnedPrompt'

import ChatDropOverlay, { READ_ONLY_DROP } from '../components/ChatDropOverlay'
import { lazyRetry } from '../components/lazyRetry'
import { ContentSkeleton } from '../components/ui'
import { mcpAppTabTitle } from '../lib/mcpAppSrcdoc'
import { holdChatTranscriptMount } from '../lib/mountedChatTranscript'
import { slotApprovalMode } from '../utils/slotApprovalMode'
import { isComposerSendHeld, useComposerSendHeld } from '../utils/composerSendHolds'

import JumpRevealContext from '../hooks/JumpRevealContext'
import SearchHighlightContext from '../hooks/SearchHighlightContext'
import { CronForkProvider } from './chat/CronForkHint'
import type { ChatHistoryHostActions } from '../components/chatHistorySearch/ChatHistorySearch'
import type { ChatHistoryHit } from '../api/client'
import { useJumpMark } from './chat/page/jumpMark'
import { useChatProjectDir } from '../components/sessionEnvironmentHooks'
import { loadChatConfig, CONTENT_WIDTH, type ChatConfig } from './chat/ChatSettings'
import { chatColumnWidth } from './chat/contentWidth'
import { allToolCallsReturned, transcriptActivityKey, turnSentHere } from './chat/ChatFooter'
import { TOGGLE_RECT } from './chat/SessionFlyout'


import type { ParsedSubagentCompletion } from '../lib/subagentCompletion'
import { sessionTitleRoster } from '../utils/sessionRoster'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'


import { i18nT } from '../i18n/t'
import { isUntitledSession, sessionDisplayTitle } from '../utils/sessionDisplayTitle'
import { linkSlotKey } from '../utils/sessionKeys'
import { openPinnedMemory, PinnedMemoryRevealContext } from './chat/PinnedMemoryTab'
import { FilePopoutHost } from '../components/FilePopoutHost'
import { useBotChatLinkRedirect } from '../lib/botChatLink'

/**
 * The split view, loaded the first time a chat is split instead of with the
 * dashboard. Split View is off by default and a split never survives a reload,
 * so the first screen draws none of it; it brings its own pane, transcript and
 * composer code (`ChatPane`), which the single-chat surface does not use.
 * A chunk that fails to load shows its notice where the grid would be.
 * No hand-off: the panes' composers may hold unsent drafts.
 */
const SessionGridView = lazyRetry(() => import('../components/SessionGridView'), {
  layout: 'block',
  title: () => i18nT('components.sessionGridView.load_failed'),
  scope: 'session-grid',
  askAgent: false,
})

/**
 * Horizontal room the chat pane reclaims (negative margin) while the desktop
 * sessions sidebar is collapsed: the gap the open panel kept between itself and
 * the pane. Every pane-space offset that clears the stationary toggle adds it.
 */
const COLLAPSED_PANE_RECLAIM_PX = 8
/**
 * Leading clearance for the open-session strip while the desktop sessions
 * sidebar is collapsed. The pane's reclaimed margin moves the toggle's
 * container-space right edge (x + size) that much farther into the strip; the
 * final 4px keeps the first tab visibly separate from the control.
 */
const COLLAPSED_SESSION_TABS_INSET = TOGGLE_RECT.x + TOGGLE_RECT.size + COLLAPSED_PANE_RECLAIM_PX + 4
/**
 * Human-readable reason from a rejected thunk. `unwrap()` rejects with RTK's
 * SERIALIZED error — a plain object, never an `Error` instance — so an
 * `instanceof Error` test always fails and every user would read the developer
 * fallback. Read `message` structurally instead, with a plain-language fallback.
 */


const createFailReason = (e: unknown): string => {
  const msg = typeof e === 'object' && e !== null ? (e as { message?: unknown }).message : undefined
  return typeof msg === 'string' && msg.trim() ? msg : 'the server did not respond'
}

/** The error hand-off's activation of the slot it just created
 *  (useErrorHandoffIntake). `keepTargetOnMissing`: that slot was JUST created,
 *  so a 404 from its detail fetch is a create/fetch race on a slot that exists
 *  -- the reducer keeps it selected instead of unwinding to the previous chat
 *  (#6309). Defined here because this page owns the classified call site. */
const activateHandoffSlot = (dispatch: AppDispatch, key: string) => dispatch(switchSlot({ key, keepTargetOnMissing: true, leaveSplit: true })).unwrap()


// `mentionBoundary` / `strictMentionBoundary` / `leadingMentionBoundary`
// moved to utils/fileTokens.ts: the reconciliation staleness check, the
// remove-chip strip and send serialization share one definition there and
// can never disagree about what counts as a boundary.


interface ChatPageProps { mode?: string; embedded?: boolean; embedMode?: 'chat' | 'sessions'; popout?: boolean; noUrlSync?: boolean }

/** The page under its hold: a click on a session changes it once, when that session's rows are here. */
export default function ChatPage(props: ChatPageProps) {
  return <ViewHoldHost><ChatPageView {...props} /></ViewHoldHost>
}

/** Memoized: what the shell around the page redraws at a click is not this page's. */
const ChatPageView = memo(function ChatPageView({ mode, embedded, embedMode, popout, noUrlSync }: ChatPageProps) {
  const {
    dispatch, moveSlotToFolder, navigate, navigationType, location, queryClient, provider, deleteTerminalSessionRef, searchParams, address, isMobile, topbarSlot, topbarTrailSlot,
    mobileNavRail, titleInTopbar, langGen, slots, switchSlotGone, bound, filteredSlots, filteredSlotsRef, personSlots, catalogRefreshTrigger, connected, creatingSlot, foregroundCreateId,
    foregroundCreateIdRef, lastCreatedActivationRef, unresumableResume, undeletableHistory, activeSlot, boundStore, voiceRecoverySlot, setVoiceRecoverySlot, appToolCallIds, mcpAppPanel,
    autoOpenGitPanel, autoOpenGitPanelKnown, sidePanelAlwaysOpen, sidePanelAlwaysOpenKnown, sidePanelPinSummary, autoOpenConductorBoard,
  } = useChatPageEnvironment({
    embedded, embedMode, popout,
  })
  // A link to a Bot's chat opens it on the Bots page, at the message.
  useBotChatLinkRedirect(searchParams, !!(embedded || popout || noUrlSync), activeSlot)
  // Tool-call ids already routed to a tab, so re-renders of the same app don't
  // yank focus back to the panel on every streaming update.
  useEffect(() => {
    if (!mcpAppPanel || !activeSlot) return
    for (const id of appToolCallIds) {
      // The claim lives at module scope, NOT in a ref: a ref is recreated on every
      // ChatPage mount, so a trip to Settings and back re-opened (and re-focused)
      // a tab the user had deliberately closed.
      if (!claimAppAutoOpen(activeSlot, id)) continue
      dispatch(openActivityPanel())
      // Chip title comes from the render payload already in the store -- the
      // payload IS what created this id (appToolCallIds keys off chat.mcpApps).
      // Read at effect time from the Provider-bound store (never the module
      // singleton, which a test harness does not mount) so unrelated chat
      // updates do not re-run the effect.
      const payload = boundStore.getState().chat.mcpApps?.[mcpAppKey(activeSlot, id)]
      tabsCtlRef.current?.openApp(id, mcpAppTabTitle(payload, i18nT('pages.chatPage.mcp_app_tab_title')), activeSlot, { automatic: true })
    }
  }, [mcpAppPanel, activeSlot, appToolCallIds, dispatch, boundStore])
  const {
    messages, messagesRef, kiroCrewVersion, completedTurnCount, knowledgeFetch, knowledgeFetchRef, softStopAtMapRef, sentMessages, slotRunning, slotRunningRef, turnDisclosure, setTurnDisclosureFor,
    toolDisclosure, setToolDisclosureFor, turnRowMayBeLive, composerBusy, projectLocked, slotStopping, slotLoading, slotSwitchTarget, pendingQuestion, restoredQuestionNotice, pendingFollowup,
    folderSuggestion, followupTsBySlot, splitMode, setSplitMode, clearSplitOnSelect, crewWindow, openEmbeddedCrewWindow, navigateToEmbeddedSlot, splitAnchor, setSplitAnchor, activeTip, dismissTip, tipError, tipTurnId,
    slotState, contextPct, contextTokens, activityOpen, slotHasMore, slotOldestIndex, cursorIsForActiveSlot, loadingOlder, olderFailed, activeViewIsBoundedPage, history, historyHasMore, environmentStart,
  } = useActiveSlotState({
    embedded, embedMode, popout, navigate, searchParams, activeSlot,
  })

  const draftStores = useComposerDraftStores()
  const { drafts, fileDrafts, pasteDrafts, sessionRefDrafts, saveDrafts, saveDraftsDebounced } = draftStores
  const {
    prevSlot, activeSlotRef, composerSlotRef, composerMountedRef, composerDraft, setInput, insertDashboardReply, inputRef, sendingRef,
  } = useComposerDraftState({
    activeSlot, drafts,
  })
  // The empty-transcript welcome screen.
  const transcriptAway = useTranscriptAway(slots, activeSlot, messages.length)
  const { isWelcomeState } = useWelcomeState({
    messages, slotRunning, slotLoading: slotLoading || transcriptAway, sendingRef, knowledgeFetch, pendingQuestion,
  })
  const pendingInput = useAppSelector(s => s.chat.pendingInput)
  const pendingInputSend = useAppSelector(s => s.chat.pendingInputSend)
  const mainComposerAppend = useAppSelector(s => s.chat.mainComposerAppend)
  const footerToolsReturned = useAppSelector(s => allToolCallsReturned(selectSlotToolLog(s, activeSlot)))

  const [chatConfig, setChatConfig] = useState<ChatConfig>(loadChatConfig)
  useEffect(() => {
    const reload = () => { const next = loadChatConfig(); setChatConfig(prev => JSON.stringify(prev) === JSON.stringify(next) ? prev : next) }
    window.addEventListener('focus', reload)
    window.addEventListener('mc-config-changed', reload)
    return () => { window.removeEventListener('focus', reload); window.removeEventListener('mc-config-changed', reload) }
  }, [])

  // Project is part of the roster's identity: re-pointing this slot at another
  // project changes which project-scoped agents exist. Derived here rather than
  // from `currentSlot`, which is computed further down the render body.
  const activeSlotProject = slots.find(s => s.key === activeSlot)?.project || undefined
  // Relay archives (old remote-executor sessions) are read-only: the server
  // refuses every turn-starting action on them (`relay_archive_refusal`), so the
  // client must not OFFER regenerate, edit-resend, rewind or continue either —
  // same predicate and same `executor` keying `selectContinuable` uses for Resume.
  const activeSlotRow = slots.find(s => s.key === activeSlot)
  const activeSlotRemoteBound = slotIsRemoteBound(activeSlotRow)
  const selectionCapabilitiesQ = useSlotSelectionCapabilitiesQuery(activeSlot, activeSlotRow?.served_model, activeSlotRow?.incarnation)
  // The agent and model rosters the pickers offer.
  const {
    installedAgents, sidebarAgents, sidebarChoices, defaultAgent, effectiveAgents,
    defaultAgentFailed, toggleDefaultAgent,
    agentDropdown, setAgentDropdown, agentFilter, setAgentFilter, agentDropdownRef, agentInputRef, filteredAgents,
    effectiveModels, ownModelsQuery, ownModelsFailed,
  } = useSessionRosters({
    activeSlot, activeSlotProject, catalogRefreshTrigger, dispatch,
    modelsBackend: selectionCapabilitiesQ.data?.models_backend,
  })
  const {
    selectionCapabilities, hiddenModelsQ, modelPickerConfigured, availableModels, codexPairModels, jevRouteOn, modelDropdown, setModelDropdown, modelFilter, setModelFilter,
    modelDropdownRef, modelInputRef, filteredModels, modelPickerReturnsFocusRef,
  } = useModelPickerModels({
    slots, activeSlot, effectiveModels, selectionCapabilitiesQ,
  })
  // Roving-focus keyboard nav for the agent + model dropdowns (shared with StyledSelect/AgentSelector);
  // the agent one sits below `pickerAgents`, the list it counts.
  const { onListKeyDown: onModelListKeyDown } = useListboxKeyboard({
    open: modelDropdown,
    dropdownRef: modelDropdownRef,
    inputRef: modelInputRef,
    hasFilterInput: true,
    filteredCount: filteredModels.length,
    onEnterSingleMatch: () => { pickModel(filteredModels[0].name) },
    closeToTrigger: () => setModelDropdown(false),
  })
  const {
    pendingAgent, pendingAgentRef, pendingAgentKindRef, setPendingAgent, pendingModel, pendingModelRef, setPendingModel, pendingProjectRef, setPendingProject, modelBtnRect, anchorModelBtn,
  } = useNewSessionPicks({
    modelDropdown,
  })
  const {
    actionError, setActionError, showActionError, messageQuote, steerMutation,
  } = useSteerDelivery({
    dispatch, activeSlot, drafts, saveDrafts, composerSlotRef, composerMountedRef, setInput, inputRef,
  })
  const {
    automationOpen, setAutomationOpen, automation, automationId, automationCreationReady, automationSnapshotFailed, automationAbsenceUnproven,
    applyAutomationChange,
  } = useSessionAutomation({ activeSlot, queryClient, dispatch })
  const approvalMode = useAppSelector(s => s.dashboard.approvalMode)
  const slotsLoaded = useAppSelector(selectSlotListComplete)

  // Close the slot-scoped automation surface on navigation. Its record comes
  // from the same Redux collection the sidebar reads; the WebSocket hook owns
  // both the cold REST snapshot and live updates.
  useEffect(() => {
    setAutomationOpen(false)
  }, [activeSlot, setAutomationOpen])
  const {
    scrollerRef,
    scrollToDisplayIndex,
  } = useScrollManager()

  // Share the settled cache scope and live-layout measurement gate with every
  // transcript host. Layout itself still follows the pane without a debounce.
  const { widthBucket: scrollerWidthBucket, canMeasure, bindScroller, scroller: liveScroller } = useTranscriptWidth()
  const {
    vGetFollowRef, vScrollerElRef, lastRealInputAtRef, sentinelPagesSinceInputRef, walkPagesSinceInputRef, walkLastInputAtRef, vScrollToBottomRef, vFarmIsMeasuredRef, earlierBarInViewRef,
    mountIndexRef, estimateRowTopRef,
  } = useTranscriptScrollRefs({
    activeSlot,
  })
  const {
    prefillHint, setPrefillHint, prefillEdited, setPrefillEdited, raisePrefillHint, autoSendRef, appLaunchSendRef, autoSendTick, setAutoSendTick, newSessionRef, tokenConsumingRef, widgetPrefillRef,
    consumedPrefillRef, tokenReleaseTick, setTokenReleaseTick,
  } = useComposerIntakeRefs()

  // Error hand-offs ("Ask the agent"): claimed into a FIFO, one fresh session at a time.
  useErrorHandoffIntake({
    embedded,
    connected,
    mode,
    dispatch,
    drafts,
    inputRef,
    activeSlotRef,
    showActionError,
    activateCreatedSlot: activateHandoffSlot,
    createFailReason,
  })

  // Text that reaches the composer from outside a keystroke (see launchIntake).
  usePendingInputIntake({
    pendingInput,
    pendingInputSend,
    connected,
    activeSlot,
    embedded,
    searchParams,
    writeAddress: address.writeAddress,
    dispatch,
    autoSendRef,
    newSessionRef,
    setAutoSendTick,
    drafts,
    saveDraftsDebounced,
    setInput,
    raisePrefillHint,
  })
  useMainComposerHandoff({
    dispatch, activeSlot, splitMode, drafts, saveDraftsDebounced, composerSlotRef, setInput, inputRef, mainComposerAppend, raisePrefillHint,
  })
  useSignedLinkAnchor({
    embedded, mode, dispatch, composerSlotRef, setInput, autoSendRef, newSessionRef, raisePrefillHint, setAutoSendTick, tokenConsumingRef, setTokenReleaseTick,
    getNoCarryCreateIdsRef: () => noCarryCreateIdsRef,
  })

  // What the composer holds besides its text, then the per-commit / per-switch
  // draft bookkeeping over it. The draft commit runs from `ComposerDraftSync`'s
  // effect, a child of this page, so it lands before this page's own effects in
  // the same commit: ahead of the slot-change restore and the composer-key
  // advance, which is what keeps a keystroke batched with a switch on the slot
  // it was typed in.
  const staging = useComposerStaging({ activeSlot, splitMode, composerSlotRef, pickedFileTokens: draftStores.pickedFileTokens })
  const {
    uploading, setUploading,
    pendingFiles, setPendingFiles, pendingFilesRef,
    pickedFileTokens, mergeSlotTokens,
    snipFrame, setSnipFrame, snipSlotRef,
    setPasteBlocks, pasteBlocksRef, pasteSlice, readPasteBlocks, installPasteBlocks,
    pendingSessions, setPendingSessions, pendingSessionsRef,
    stageSessionRef, unstageSessionRef, canStageSessionRef,
    chatPaneEl, setChatPaneEl,
    uploadError, setUploadError, uploadHint, setUploadHint,
    resizedInfo, setResizedInfo,
  } = staging
  usePinnedScrollOrigin(chatPaneEl)
  // The sessions-only embed renders no transcript, so its active slot stays off
  // screen; a pane hidden by its container is off screen too.
  useEffect(() => (embedMode === 'sessions' ? undefined : holdChatTranscriptMount(chatPaneEl)), [embedMode, chatPaneEl])
  // Split View panes show this page's draft of their chat and keep the saved copy here current.
  const paneDraftHost = useSplitPaneDrafts({ prevSlot, composerSlotRef, inputRef, setInput, stores: draftStores, staging, quote: messageQuote.pendingQuote, knowledgeFetchRef, widgetPrefillRef })
  const { reconcileFileChipsRef, onComposerDraftCommit, noCarryCreateIdsRef } = useComposerDraftLifecycle({
    activeSlot,
    stores: draftStores,
    putFirst: paneDraftHost.putFirst,
    paneWrites: paneDraftHost.paneWrites,
    staging,
    prevSlot,
    composerSlotRef,
    inputRef,
    setInput,
    consumedPrefillRef,
    foregroundCreateId,
    foregroundCreateIdRef,
    lastCreatedActivationRef,
    knowledgeFetchRef,
    raisePrefillHint,
    setPrefillHint,
    setActionError,
  })
  const { rect: agentBtnRect, anchorTo: anchorAgentBtn } = useAnchoredTriggerRect(agentDropdown)
  const [projectPickerOpen, setProjectPickerOpen] = useState(false)
  const { rect: projectBtnRect, anchorTo: anchorProjectBtn } = useAnchoredTriggerRect(projectPickerOpen)

  const pendingDirs = useStagedFolderRefs(composerDraft)
  // Live persistence of every staged resource, then the composer-key advance,
  // in that order (see useStagedDraftPersistence).
  useStagedDraftPersistence({ activeSlot, composerSlotRef, stores: draftStores, staging })
  const {
    isMac, voiceSubmitRef, composerRef, voiceCaretRef, voicePendingCaretRef, composerVoiceOptions,
  } = useComposerVoiceHost({
    embedded, drafts, saveDrafts, activeSlotRef, composerSlotRef, inputRef,
  })
  const {
    currentProjectRef, terminalReuseRef, terminalCfgUnsettledRef, terminalCfgReadFailedRef,
  } = useRunInTerminalConfig({
    slots, activeSlot,
  })

  const memorySwitchingRef = useRef(false) // Held true while a memory-mode switch runs (see usePanelLayout).
  // A conductor mode chat (a crew root or one of its workers, the same test the
  // side panel uses to put the Board first): only a person moves its focus.
  const crewModeOffered = useCrewMode()
  const boardFirst = useAppSelector(st => {
    const row = activeSlot ? st.dashboard.slots.find(r => r.key === activeSlot) : undefined
    return crewModeRoot(row) || !!crewRootOf(row)
  }) && crewModeOffered
  const resources = useChatPageResourcesController({
    boardFirst,
    activeSlot,
    activeSlotRef,
    messages,
    slotLoading,
    dispatch,
    queryClient,
    showActionError,
    composer: {
      inputRef,
      setInput,
      drafts,
      currentProjectRef,
      voiceCaretRef,
      voicePendingCaretRef,
      saveDrafts, composerLockedRef: memorySwitchingRef,
    },
    capture: {
      setUploading,
      setUploadError,
      setUploadHint,
      setResizedInfo,
      snipSlotRef,
      setSnipFrame,
    },
  })
  const {
    tabsCtl,
    hasLiveAppTab,
    hasBrowserTab,
    search,
    sourceHostsRef,
    jiraSourceHosts,
    jiraSourceHostsRef,
    githubSourceHostsRef,
    bitbucketServerSourceHostsRef,
    gerritSourceHostsRef,
    panelSources,
    panelIssues,
    selectedSourceUrl,
    selectedIssueUrl,
    selectSource,
    selectSourceUrl,
    selectIssueUrl,
    reconcileSourceUrl,
    reconcileIssueUrl,
    setRevealedSources,
    dismissSource,
    setSourceDismissed,
    addSourceCommentToChat,
    colorThemeRef,
    handleFileOpen,
    handleOpenWorkingTreeDiff,
    handleFolderOpen,
    handleOpenCrewTab,
    handleArtifactOpen,
    handleOpenDiff,
    handleFileSave,
    handleCapture,
    handleSnipComplete,
    handleSnipCancel,
    composerUploadFiles,
    handleOptimizeResult,
    dragOver,
    dropTargetProps,
  } = resources
  const sendHeld = useComposerSendHeld(activeSlot)

  // Open the Subagents panel from a completion card. A per-agent event
  // deep-links to the agent it reports on, so the panel lands on that
  // transcript rather than whatever was last selected; a wave digest names no
  // single agent and just opens the tab.
  const handleSubagentPanelOpen = useCallback((parsed: ParsedSubagentCompletion) => {
    if (parsed.kind === 'single') dispatch(selectSubagent(parsed.agentId))
    dispatch(openActivityToTab('subagents'))
  }, [dispatch])

  // `filteredSlots`, not `slots`: a surface this page cannot render would chip to a
  // destination the switch clears. That narrowing IS the shared builder's rule
  // (`utils/sessionRoster`), which the Members page's crewmate DM also uses --
  // its chips navigate here, so the two must agree on which slots may chip.
  // Signature because heartbeats remint slot objects.
  const sessionTitleSig = JSON.stringify(filteredSlots.map(s => [s.key, s.title || s.key]))
  // The roster's "Untitled session" label is localized, so a language switch
  // must rebuild it even when no slot changed (#23059).
  const languageGeneration = useLanguageGeneration()
  const sessionTitles = useMemo(
    () => sessionTitleRoster(filteredSlots),
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on the value-equal pair signature, not the slot objects (see above)
    [sessionTitleSig, languageGeneration],
  )
  const {
    handleFork, forkDirectionChoice, forkWorktreeSupported,
  } = useForkSession({
    activeSlot, dispatch, showActionError,
  })

  const transcriptEarly = useChatPageTranscriptEarlyController({
    activeTip,
    mountIndexRef,
    estimateRowTopRef,
    scrollerRef,
    scrollToDisplayIndex,
    slotRunningRef,
    vGetFollowRef,
    vScrollToBottomRef,
  })
  const {
    scrollBottom: scrollListEnd,
    autoFollowAllowed,
    handleSurveyLayoutChange,
    composerBandRef,
    navToDisplayIndex,
    navToMessage,
    rowOfMessage,
    cancelNavScroll,
    displayItemsRef,
    pinFoldRef,
    pinCardRef,
    pinEnabledRef,
    promptAboveRef,
    pinned,
    setPinned,
    pinExpanded,
    setPinExpanded,
    onPinCollapsedHeight,
    scrollTranscriptBy,
    updatePinnedPrompt,
    onScrollPin,
    pinnedJumpChrome,
    scrollToPinnedPrompt,
  } = transcriptEarly
  // Set by the pins hook while the chat is on its way back to the place it was left at.
  const endReturnRef = useRef(() => {})
  const { scrollBottom, followAllowed } = useScrollToLiveEnd({ dispatch, scrollListEnd, autoFollowAllowed, endReturnRef })

  // Sticky-bottom scroll state is owned by the virtualizer (`virt.isAtBottom`,
  // wired by useTranscriptPaging in transcriptPaging.ts). No local mirror — a single source of truth avoids
  // dual-controller drift.

  // New content while following is handled inside the virtualizer (RO re-pin
  // for in-place growth + append layout-effect pin for new items), so ChatPage
  // does not run its own message-length scroll effect.
  const session = useChatPageSessionController({
    activeSlot,
    activeSlotRef,
    address,
    connected,
    dispatch,
    embedMode,
    embedded,
    filteredSlots,
    filteredSlotsRef,
    createdChatOpensTab: chatConfig.sidebarClickOpensTab,
    isMobile,
    locationKey: location.key,
    locationPathname: location.pathname,
    locationHash: location.hash,
    mode,
    navigationType,
    newSessionRef,
    noUrlSync,
    popout,
    searchParams,
    slotLoading,
    slots,
    splitMode,
    tokenConsumingRef,
    tokenReleaseTick,
  })
  const {
    appSlotLaunch,
    setAppSlotLaunch,
    closeSessionTab,
    drawerPopRef,
    ensureSlotTab,
    highlightTs,
    landedTs,
    launchedDraftInteracted,
    initialMidRef,
    initialMsgRef,
    initialSidRef,
    newSlotFailed,
    newSlotMutation,
    openSlotInNewTab,
    ownsSessionTabs,
    selectSessionTab,
    sessionTabs,
    setHighlightTs,
    setLandedTs,
    setNewSlotFailed,
    setSidError,
    sidError,
    sidMatches,
    setSidMatches,
    openShortNameMatch,
    resumeSidClosed,
    ownChatClosedElsewhere,
  } = session

  // Only the routed chat consumes app launch intents; see useAppLaunchIntake.
  useAppLaunchIntake({
    embedded,
    connected,
    activeSlot,
    slotLoading,
    locationKey: location.key,
    appSlotLaunch,
    setAppSlotLaunch,
    autoSendRef,
    appLaunchSendRef,
    newSessionRef,
    setAutoSendTick,
    drafts,
    saveDraftsDebounced,
    setInput,
    raisePrefillHint,
    setPendingAgent,
    setActionError,
  })

  // Auto-scroll during streaming — only when pinned to bottom
  const lastMsg = messages[messages.length - 1]
  const isStreaming = lastMsg?.role === 'streaming'
  // Text for the transcript's one live region (TranscriptScrollShell's
  // `announcement`), spoken when a turn lands and released shortly after. The
  // turn is read as running while the slot runs, not only while a row streams:
  // a turn of several model calls finalizes each segment into an `assistant`
  // row mid-turn, and reading that as the landing would speak partial text.
  const pendingApprovals = useMemo(() => pendingApprovalsOf(messages), [messages])
  const tailUserSpeaker = useUserRowSpeaker(
    lastMsg?.meta ?? undefined,
    activeSlot ?? undefined,
    lastMsg?.content,
    connected ? sessionTitles : undefined,
  )
  const pageLoaded = useAppSelector(s => selectPageLoaded(s, activeSlot ?? ''))
  const { announcement, announceSent: speakSent } = useTranscriptAnnouncement(announcementTail(messages), isStreaming || !!slotRunning, undefined, activeSlot, pendingApprovals, messages.length, tailUserSpeaker, pageLoaded)
  // Every message sent from this page passes here, whichever control sent it.
  const announceSent = useCallback((text: string) => { endReturnRef.current(); speakSent(text) }, [speakSent])
  // Follow-up option chips and the ownership of the text they append.
  const {
    followUpOptions, followUpSourceKey, followUpMulti, followUpNotes,
    followUpPicked, followUpPickedRef, toggleFollowUpOption,
    composerRootChange, composerUserEdit: followUpUserEdit,
  } = useFollowUpChips({
    messages, isStreaming, turnRunning: !!slotRunning, pendingQuestion, activeSlot, inputRef, setInput, prefillEdited, setPrefillEdited,
  })
  // Shared Crew typing presence: the user's own edit happened, never what it was.
  const composerUserEdit = useComposerEditWithTyping(followUpUserEdit)
  const {
    dashCfg, splitFeatureEnabled, linkPreviewsOn, socialShareOn, jevAutoConsented, connectionsUiOn, openActivePopout, focusActivePopout, returnSelfToMain, activePoppedOut, planTaskId,
  } = usePageFlags({
    activeSlot, messages, splitMode, fileDrafts, saveDrafts, prevSlot, activeSlotRef, composerSlotRef, pendingFilesRef, setPendingFiles,
  })
  const pageOwnsComposer = !(activeSlotRemoteBound || (splitMode && splitFeatureEnabled) || crewWindow)
  // False while Split View draws the chat's panes in this transcript's place.
  const transcriptShown = !(splitMode && splitFeatureEnabled)
  // The rows on screen: the live list, or the old rows a jump put in its place.
  // What is about the live chat reads `messages`; what is about the rows on screen reads `drawn`.
  const drawn = useDrawnTranscript({ dispatch, activeSlot, transcriptShown })
  const {
    refusedPress, setRefusedPress, showRefusedPress,
  } = useRefusedPress()
  // The same hosts whose transcript hides Fork: a fork would move the global
  // active session away from the session the host panel is bound to.
  const forkUnavailable = !!embedded && !popout
  // A cron tab's refused call offers this: the whole transcript, from the head.
  const forkWholeChat = useMemo(
    () => (forkUnavailable ? null : () => handleFork(undefined, undefined, 'head')),
    [forkUnavailable, handleFork],
  )
  useClearExternalPrefillWhenEmpty(activeSlot, composerDraft)
  const {
    send, restoreSentTurn, composerSend,
  } = useComposerSend({
    mode, dispatch, slots, connected, activeSlot, knowledgeFetchRef, slotRunning, drafts, fileDrafts, pasteDrafts, saveDrafts, sessionRefDrafts, activeSlotRef, composerSlotRef, composerMountedRef, forkUnavailable,
    setInput, inputRef, sendingRef, pendingAgentRef, pendingAgentKindRef, setPendingAgent, pendingModelRef, setPendingModel, pendingProjectRef, setPendingProject, setActionError, showActionError,
    messageQuote, setPrefillHint, autoSendRef, setAutoSendTick, newSessionRef, widgetPrefillRef, mergeSlotTokens, pasteBlocksRef, pendingFilesRef, pendingSessionsRef, pickedFileTokens, setPasteBlocks, readPasteBlocks, installPasteBlocks,
    setPendingFiles, setPendingSessions, composerRef, currentProjectRef, colorThemeRef, autoFollowAllowed: followAllowed, scrollBottom, setRefusedPress, createFailReason, announceSent,
  })

  // Submit inline document comments to the session the file was opened from,
  // not the currently-active one. If the user switched sessions while the
  // panel was open, switch back to the origin session so the prompt + reply
  // land where the document belongs. switchSlot.pending sets activeSlot
  // synchronously, but send()'s closure activeSlot is stale until re-render,
  // so the origin slot is passed to send() explicitly.
  //
  // The side panel can hold on to the callback it was last rendered with for a
  // render after this page has moved on (it sits under AnimatePresence), so it
  // is handed a stable forwarder to the latest handler: a Submit right after
  // Auto (decision model) consent arrives must carry the auto flag, not the steer the
  // previous render would have sent.
  const { submitComments } = useStableCallbackProps({ submitComments: (message: string): false | Promise<boolean> => {
    // Defense-in-depth: the panels' submit buttons are gated on `connected`,
    // but bail here too so an offline call can't switch the active session
    // and then have send() silently drop the message.
    if (!connected) return false
    const target = tabsCtl.activeTab?.slot ?? null
    // The batch is a Send press for the TARGET slot: it steers or queues per
    // that slot's busy-send mode, read before a switch can change what the
    // store says about it.
    const sendSlot = target ?? activeSlotRef.current
    const steerFlag = sendSlot ? slotBusySteer(store.getState(), sendSlot, jevAutoConsented) : undefined
    if (target && target !== activeSlot) dispatch(switchSlot(target))
    // The delivery verdict flows back to the panel: ArtifactPanel marks a
    // comment batch as sent only when this resolves true.
    return send(message, target ?? undefined, steerFlag)
  } })

  // The armed auto-send (?autoSend=1, a signed token, an app launch) and a
  // widget action's prefill.
  useAutoSendIntake({ connected, send, autoSendTick, autoSendRef, appLaunchSendRef, widgetPrefillRef, setInput, raisePrefillHint, composerShown: pageOwnsComposer, getInput: composerDraft.get })
  const {
    decideRow, switchAgent, pickModel, setProject, projectSwitching,
  } = useSessionChoices({
    dispatch, queryClient, activeSlot, codexPairModels, advertisedModels: availableModels, setModelDropdown, modelPickerReturnsFocusRef, setPendingAgent, setPendingModel, setPendingProject,
  })

  const currentSlot = slots.find(s => s.key === activeSlot)
  const transcriptProjectDir = useChatProjectDir(currentSlot)
  // The thread header carries the same session colour as the sidebar row, read
  // from the same display roster so a scope switch does not blank it.
  const headerPalette = useSessionPalette()
  const headerColor = resolveSessionColor(
    currentSlot,
    headerPalette.paletteColors,
    currentSlot?.agent ? sidebarAgents.find(a => a.name === currentSlot.agent)?.session_color : null,
  )
  const headerBand = headerPalette.headerBand !== false
  const headerColorStyle = headerColor ? headerBandStyle(headerColor, headerPalette.boost, headerPalette.boostFor, headerBand) : undefined
  // Unknown counts as sent: while the transcript is still loading the mark does not
  // offer to turn Crew Mode off, since the server refuses that once a message was
  // sent (`crew_mode_locked`) and the loaded rows are the only way to know.
  const hasUserMessage = slotLoading || messages.some(m => m.role === 'user')
  // The first-entry Board waits while a split is open, as for the config read: a pane's own switch
  // opens none, so the pane that holds this session gets its Board once the split closes.
  const { crewModeEligible, crewModeOn, crewModeChosen, crewModeLeaving, crewModeSwitching, turnOnCrewMode, crewModeMidChat, turnOffCrewMode, leaveCrewModeTo, openTaskBoard } = useCrewModeSwitch({ currentSlot, defaultAgent, hasUserMessage, switchAgent, openView: tabsCtl.openView, autoOpenBoard: splitMode && splitFeatureEnabled ? undefined : autoOpenConductorBoard })
  // A conductor mode root that may still leave its conductor lists the agent
  // templates only: the gateway refuses a Bot there (`crew_mode_locked`).
  const pickerAgents = leaveCrewModeTo ? filteredAgents.filter(a => a.selection_kind !== 'member') : filteredAgents
  const pickAgent = leaveCrewModeTo ?? switchAgent
  const { onListKeyDown: onAgentListKeyDown } = useListboxKeyboard({
    open: agentDropdown,
    dropdownRef: agentDropdownRef,
    inputRef: agentInputRef,
    hasFilterInput: true,
    filteredCount: pickerAgents.length,
    onEnterSingleMatch: () => {
      const a = pickerAgents[0]
      if (a) { pickAgent(a.name, a.selection_kind); setAgentDropdown(false) }
    },
    closeToTrigger: () => setAgentDropdown(false),
  })
  // A crew member's message box sends nothing while its conductor is closed
  // (ComposerDockView's gate); the voice auto-submit below honours it too.
  const currentCrewRoot = crewRootOf(currentSlot)
  // ChatTitleOverlay shows the worker breadcrumb for a Crew worker and for a
  // crewmate's session, which its Bot's Sessions tab lists.
  const workerBreadcrumb = !!currentCrewRoot || !!mateRootOf(currentSlot)
  const { rootClosed: crewRootClosedRaw } = useCrewRoot(currentCrewRoot)
  const crewRootClosed = !!currentCrewRoot && crewRootClosedRaw
  // From the chip press to the first message the transcript shows the Crew Mode
  // welcome without a break: a slot reload in that window (the switch's own reads,
  // or a re-fetch of the same empty chat, `slotLoading`) and a slot record that has
  // not caught up with the switch yet (`crewModeOn` still false) would otherwise
  // swap it for the loading skeleton or the plain welcome and back, and play its
  // entrance twice. Sending, a running reply or a question card still end it.
  const crewWelcomeHeld = crewModeChosen && messages.length === 0 && !slotRunning && !sendingRef.current && !pendingQuestion
  const transcriptWelcome = isWelcomeState || crewWelcomeHeld
  // on a brand-new chat the conductor mode chip is a toggle until the first
  // message: on, it stays in place pressed. A chat with messages never shows it.
  const crewChipPressed = crewModeEligible && crewModeChosen && !hasUserMessage && transcriptWelcome
  // App-contributed session controls and the folder context they are handed.
  const sessionControlState = useComposerSessionControls({ activeSlot, currentSlot, queryClient })
  const {
    sessionControls, openSessionControl, setOpenSessionControl, sessionControlRect, anchorSessionControl,
    refreshSessionControlStatuses, activeFolderName, sessionControlKey, sessionControlStatuses, chatFolders,
    chatFoldersError, chatFoldersLoaded, mobileNewSessionInFlightRef, mobileNewSessionBusy, setMobileNewSessionBusy,
  } = sessionControlState
  // One source for both same-meaning markers in the agent pop-up: the row's check and
  // the default-agent row's label. Reading the slot twice let them disagree.
  const activeAgentName = currentSlot?.agent || defaultAgent || 'default'
  // Refs so the "run in terminal" listener (registered once) always sees the
  // live panel controller + this chat's working directory.
  const tabsCtlRef = useRef(tabsCtl); tabsCtlRef.current = tabsCtl
  const {
    revealAppInPanel,
  } = useAppPanelReveal({
    dispatch, activeSlot, boundStore, tabsCtlRef,
  })
  // `@`-mentions of files and folders and the file chips they stage.
  // The composer's polite status line for an attachment the reconciliation
  // changed on its own (#14597). `nonce` advances on every announcement so the
  // same file removed, re-added and removed again re-announces each time: a
  // screen reader fires only when the live region's text CHANGES, and a repeated
  // message is the same text — the nonce lets ChatInput force the change.
  const [attachmentAnnouncement, setAttachmentAnnouncement] = useState<{ text: string; nonce: number }>({ text: '', nonce: 0 })
  const announceAttachmentChange = useCallback((text: string) => {
    setAttachmentAnnouncement(prev => ({ text, nonce: prev.nonce + 1 }))
  }, [])
  const { clampOutOfTokens, handleAddToContext, removeFileChip, removeDirChip, replacePendingFiles, selectPickedFile, mentionKeyEdit, optimizerMentionGuard, mentionEditRange } = useFileMentionActions({
    staging,
    inputRef,
    setInput,
    currentProjectRef,
    voiceCaretRef,
    voicePendingCaretRef,
    reconcileFileChipsRef,
    announceAttachmentChange,
  })
  const {
    followupTsRef, followupAddToSession, folderSuggestionAccept, folderSuggestionUndo, folderSuggestionDecline, followupBranchFor,
  } = useFollowupCardActions({
    dispatch, moveSlotToFolder, activeSlot, folderSuggestion, followupTsBySlot, inputRef,
  })
  const {
    openFollowupSession,
  } = useOpenFollowupSession({
    mode, dispatch, send, setActionError,
  })
  const {
    followupStartInWorktree, followupStartInNewChat,
  } = useFollowupStarts({
    activeSlot, currentSlot, followupTsRef, followupBranchFor, openFollowupSession, setActionError,
  })

  // A reply card's Start / No thanks (the `[GRILL:]` discussion card) is a
  // deliberate press, so it sends whatever Quick Send says. While a turn runs it
  // takes the composer's own busy decision: steer, or queue behind the turn.
  // Only for the chat this composer serves: a card from another pane is refused,
  // so it stays open instead of answering the wrong session. Where nothing can
  // go out (offline, a held crew composer, a force stop that clears the queue)
  // the text is put in the chat box and the card says so. Otherwise the send is
  // isolated (no error row, no text back in the box: the card is where the
  // result shows) and `onOutcome` hears what it came to. A `false` with no
  // undelivered call (a send that stopped before the POST) did not go out.
  // A `queue` send (the MCP sign-in notice's button) never steers: it queues
  // behind a running turn as its own message.
  const { composeSend } = useStableCallbackProps({ composeSend: (text: string, slot: string, onOutcome: (o: ComposeSendOutcome, reason?: string) => void, files: readonly string[] = [], queue = false): ComposeSendResult | null => {
    // A split view draws a composer per cell (ChatPane takes its own cards).
    if ((splitMode && splitFeatureEnabled) || !slot || slot !== activeSlotRef.current || composerSlotRef.current !== slot) return null
    const stopState = currentSlot?.stop_state
    if (!connected || crewModeSwitching || crewRootClosed || stopState === 'killing') {
      dispatch(setPendingInput(mergeReplyIntoDraft(inputRef.current, text)))
      // The card's own uploaded files join this composer's (it is the card's chat).
      if (files.length) setPendingFiles(prev => [...new Set([...prev, ...files])])
      return 'staged'
    }
    // The composer's own busy reading (a turn, or only sub-agents running), so
    // the card steers, queues or starts a turn exactly where its Send would.
    const flag = queue ? false : busySteerFlag({ slotKey: slot, busy: composerBusy, turnRunning: !!slotRunning, stopState, jevAutoConsented, busyMode: currentCrewRoot && currentSlot ? 'steer-only' : undefined })
    // The refusal's framed reason too: an isolated send shows it nowhere else.
    let undelivered: 'refused' | 'indeterminate' | undefined
    let why: string | undefined
    send(text, slot, flag, true, false, (kind, reason) => { undelivered = kind; why = reason }, undefined, files).then(
      ok => onOutcome(ok ? 'sent' : undelivered ?? 'refused', why),
      // send() is not meant to throw; if it does, the POST may already be out.
      () => onOutcome('indeterminate'),
    )
    return 'pending'
  } })
  // Outside events feeding the side panel, the dock terminal and the composer,
  // then the cold file tabs' reads.
  const { runInTerminalScope } = useChatEventBridges({
    activeSlot,
    messages,
    dispatch,
    queryClient,
    showActionError,
    tabsCtlRef,
    currentProjectRef,
    deleteTerminalSessionRef,
    terminalReuseRef,
    terminalCfgUnsettledRef,
    terminalCfgReadFailedRef,
    inputRef,
    composeSend,
  })
  useColdFileTabHydration({ tabsCtl, showActionError })
  // Session mode of the active slot. In the unified chat view the page-level
  // `mode` prop is always '' — the slot's own mode is the source of truth.
  const effectiveMode = currentSlot?.mode || mode
  const openingSession = useOpeningSession()
  // A send now would go to the chat being left; with none on screen it makes a chat of its own.
  const newChatOpening = useNewChatOpening() && !!activeSlot
  const viewHold = useViewHold()
  useViewHoldGate(!embedded && !popout && !embedMode && !(splitMode && splitFeatureEnabled) && !crewWindow && !openingSession && !newChatOpening)
  /** The chat the title row is about: the open one, or with none open the one opening. */
  const titleSlot = activeSlot ?? (openingSession && linkSlotKey(openingSession.key))
  const title = openingSession ? sessionDisplayTitle(openingSession) : currentSlot?.title && !isUntitledSession(currentSlot) ? currentSlot.title : activeSlot || ''
  const displayMode = slotApprovalMode(approvalMode, currentSlot, selectionCapabilitiesQ.data?.approve_for_me)
  // What the composer's model, effort and project chips show.
  const {
    shownModel, _pinShownModel, chipDefault, modelMarker, effortSupported, effortLevelsOverride, effortAutoNote,
    _modelPinAgent, _modelPinActive, _modelPinPinned, pinModelToAgentMut,
    defaultEffort, effectiveEffort, effortNotOffered,
    _slotProject, projectGit, projectGitError, projectBranch,
  } = useComposerChips({
    currentSlot,
    defaultAgent,
    pendingAgent,
    installedAgents,
    provider,
    availableModels,
    codexPairModels,
    selectionCapabilities,
    selectionCapabilitiesQ,
    dispatch,
    queryClient,
    showActionError,
  })
  const {
    sidebarPinned, setSidebarPinned, sidebarPinnedRef, sidebarAutoHidden, sidePanelDock, sidePanelDockAnim, sidebarWidth, setSidebarWidth, sidebarDragging, setSidebarDragging, setEditingTitleSlot,
    editingTitle, enterSplit, splitAnchorForActive, activeIsSplitAnchor, splitSeedDir,
  } = usePaneLayoutState({
    embedMode, dispatch, slots, activeSlot, autoOpenGitPanel, autoOpenGitPanelKnown, setSplitMode, splitMode, setSplitAnchor, tabsCtl, splitFeatureEnabled, _slotProject, projectGit, projectGitError, embedded, popout, isMobile, sidePanelAlwaysOpen, sidePanelAlwaysOpenKnown, activityOpen,
  })
  const {
    lastTextIdx, regenerateIdx, regenerating, setRegenerating, handleRegenerate, replacingMids,
  } = useRegenerate({
    activeSlot, messages, messagesRef, slotRunning, activeSlotRemoteBound, isStreaming, setRefusedPress, showRefusedPress,
  })

  // ---- Continue the thread ---------------------------------------------------
  const {
    continuable, interrupted, sendUnconfirmed, continuing, handleContinue,
    openModelPickerFromError, openProjectPickerFromError, openDefaultModelSetting, openKiroSignIn, openMemberCapabilities, openTurnLimitSetting,
    cardOwnsRecovery, resumeAfterSignIn,
    freshSession, handleFreshSession,
    repairImages, handleRepairImages,
  } = useTurnRecovery({
    activeSlot,
    slotRunning,
    messages,
    navigate,
    anchorModelBtn,
    setModelDropdown,
    modelPickerReturnsFocusRef,
    anchorProjectBtn,
    setProjectPickerOpen,
    showRefusedPress,
  })
  // Continue, Retry, Regenerate and an edited request run the newest turn again.
  useEffect(() => { if (continuing || regenerating) endReturnRef.current() }, [continuing, regenerating])
  const {
    inputAreaRef, dockH, dockGutter, dockRef, quoteWholeMessage, handleQuote, handleAsk, flyingQuote, endQuoteFlight,
  } = usePageSelectionActions({
    dispatch, activeSlot, setInput, messageQuote, scrollerRef,
  })
  const {
    openSideChatForPane,
  } = useOpenSideChatForPane({
    activeSlot, boundStore, connected, dispatch, showActionError,
  })
  const {
    handleEditResend, editLast, setEditLast, editSeqRef, farmPassRef, handleEditConsumed, renderUserContentCb, lastRole, streamTick, transcriptHot, railWidth, winW,
    effectiveSidebarWidth, toggleAct, handleSpeak, handleApplyPlan, sideTerminalAsk, dropSideTerminalAsk,
  } = useMessageActions({
    dispatch, navigate, filteredSlotsRef, connected, activeSlot, messages, messagesRef: drawn.messagesRef, slotRunning, activityOpen, activeSlotRef, activeSlotRemoteBound, showActionError, showRefusedPress, handleFileOpen, handleFolderOpen, handleArtifactOpen,
    tabsCtl, sessionTitles, selectSessionTab, linkPreviewsOn, planTaskId, setSidebarPinned, sidebarAutoHidden, sidebarWidth, setRegenerating, announceSent,
    // The same document test appShell's `isEmbed` makes, plus the pop-out session window: a companion chat renders on its host's route.
    embedChatFrame: embedMode === 'chat' && (popout || location.pathname.startsWith('/embed/')),
  })

  // The rows the virtualizer draws (see transcriptRows). The stored rows stay
  // on /api so cache restores, live merges and other consumers never reuse the overlay.
  const crewItemsPreview = usePreviewFlag(PREVIEW_CREW_API_DATA)
  const overlay = useAppSelector(s => crewItemsPreview ? s.chat.crewItemsOverlay : undefined)
  const visibleMessages = crewItemsRows(drawn.messages, overlay)
  const drivingRuns = useDrivingRuns(activeSlot)
  useForgetGoneRuns(activeSlot, drivingRuns, crewItemsRows(messages, overlay))
  const { renderedTranscript, renderedDisplayItems, turnLive } = useTranscriptRows({
    messages: visibleMessages, transcriptLoaded: !slotLoading && slotSwitchTarget !== activeSlot, slotRunning, activeSlot, crewItemsPreview, crewItemsOverlay: overlay, appToolCallIds, drivingRuns, displayItemsRef, scrollerRef,
    inHistory: drawn.inHistory, listEntry: drawn.entry,
  })
  // The rows draw the deferred snapshot, which trails the live list while a
  // landed page waits to render: in that window a loaded message can have no
  // row yet, and the jumps wait for the rows instead of giving the message up.
  const rowsTrailList = renderedTranscript.messages !== visibleMessages

  // Pinned prompt: keep the enablement ref in sync (updatePinnedPrompt is declared
  // above chatConfig and reads it through a ref), and recompute after the list
  // changes — a new turn shifts geometry with no scroll event of its own.
  useEffect(() => {
    pinEnabledRef.current = chatConfig.pinLastPrompt
    if (!chatConfig.pinLastPrompt) setPinned(null)
  }, [chatConfig.pinLastPrompt, pinEnabledRef, setPinned])
  useEffect(() => { updatePinnedPrompt() }, [renderedDisplayItems, updatePinnedPrompt])
  // The newest prompt above the loaded rows, which the page read carried
  // (api/promptAbove): the banner's answer while no loaded prompt is above the fold.
  // Looked up by the first index of the rows drawn, which trail the list while a landed page waits to render.
  const drawnPageStart = useDrawnPageStart(activeSlot, cursorIsForActiveSlot && slotHasMore ? slotOldestIndex : null, rowsTrailList)
  const promptAbove = usePromptAbove(activeSlot, drawnPageStart)
  useEffect(() => {
    promptAboveRef.current = promptAbove?.message ?? null
    updatePinnedPrompt()
  }, [promptAbove, promptAboveRef, updatePinnedPrompt])
  // Expanded state PERSISTS as the pinned prompt is replaced by the next one
  // while scrolling — the user asked for a sticky "keep it open" behaviour, so we
  // do NOT collapse on `pinned.idx` change. It still resets on slot switch (useTranscriptPaging)
  // (a different session should start collapsed).

  // Virtualized display — only mounts items in the viewport window. The
  // virtualizer shares `scrollerRef` with useScrollManager so the legacy
  // scroll APIs (scrollToDisplayIndex, scrollToBottom) operate on the
  // same DOM element. Its own follow-output handles streaming auto-pin
  // and append-pin, so the legacy useStreamingScroll/useFollowOutput
  // calls below are no-ops in this configuration but are kept invoked
  // for hook-call stability.
  const { stableMsgKey, stableAnchorId, anchorAltId, prefetchStartIndex, virtualKey } = useStableRowKeys({
    renderedDisplayItems, appToolCallIds, activeSlot, listId: drawnListId(activeSlot, drawn.entry), inHistory: renderedTranscript.inHistory,
  })
  // Set by the pins hook while a jump to a message is pending; read by the paging hook's scroll listener.
  const jumpWalkingRef = useRef(false)
  const {
    handleLoadEarlier, retryNewer, virt, isAtBottom, visibleDisplayItems, spinnerNearTop, reportSlashRefusal, noteReaderInput,
  } = useTranscriptPaging({
    dispatch, activeSlot, slotRunning, slotHasMore, scrollerRef, canMeasure, scrollerWidthBucket, vGetFollowRef, vScrollerElRef, lastRealInputAtRef, sentinelPagesSinceInputRef, walkPagesSinceInputRef,
    walkLastInputAtRef, vScrollToBottomRef, vFarmIsMeasuredRef, earlierBarInViewRef, mountIndexRef, estimateRowTopRef, displayItemsRef, setPinExpanded, setPinned, updatePinnedPrompt, isStreaming,
    setRefusedPress, renderedDisplayItems, anchorAltId, prefetchStartIndex, stableAnchorId, virtualKey, jumpWalkingRef,
    list: transcriptList({ activeSlot, drawn, rendered: renderedTranscript, displayItems: renderedDisplayItems, msgKey: stableMsgKey }),
  })
  // A busy turn: steer into it, answer its question card, stop it, and the queued-message cards.
  const {
    queuedMessages, systemDeliveryCount, steer, stopTurn, keepQuestionAnswer, answerQuestionCard,
    handleCancelQueued, handleCancelAllQueued, handleInterruptQueued, handleEditQueued, handleEditOpenQueued, handleReorderQueued, queuePendingIds,
    handleSteerAction, steerActionPending, steerActionRefusals, steerActionRequestFailures,
  } = useBusyTurnControls({
    activeSlot,
    messageQuote,
    currentSlot,
    connected,
    activeSlotRef,
    slotRunning,
    messages,
    transcriptAuthoritative: !slotLoading && slotSwitchTarget !== activeSlot,
    send,
    steerMutation,
    composerRef,
    composerSlotRef,
    composerMountedRef,
    forkUnavailable,
    inputRef,
    setInput,
    stores: draftStores,
    staging,
    pendingQuestion,
    softStopAtMapRef,
    dispatch,
    onSlashRefused: reportSlashRefusal,
    showActionError,
    announceSent,
  })
  // The endpointer's auto-submit is an Enter press: the composer's default busy
  // decision for the active slot (never the flipped chord), including a worker
  // composer's steer-only mode, so it steers where Send would steer. Assigned in
  // render so the voice callback (composerHost.ts) always reaches the latest send() and steer().
  voiceSubmitRef.current = () => {
    // The composer is held (the Crew Mode switch in flight, a crew member's closed
    // conductor, a closed session opening, or a picked session not on screen yet): an endpoint sends
    // nothing. Dictation stops, its text stays in the box, exactly as an upload hold does in send().
    if (crewModeSwitching || crewRootClosed || openingSession || viewHold.held()) { composerRef.current?.voice()?.disarmForSend(); return }
    const slot = activeSlotRef.current
    // send() owns the disconnected guard and upload hold, so route either state there before steer() can consume the composer.
    if (!connected || isComposerSendHeld(slot) || isComposerSendHeld(composerSlotRef.current)) { void send(); return }
    const flag = slot
      ? slotBusySteer(store.getState(), slot, jevAutoConsented, currentCrewRoot && currentSlot ? 'steer-only' : undefined)
      : undefined
    if (flag) steer(flag === 'auto' ? { auto: true } : undefined)
    else void send()
  }
  // One owner of every jump's mark and its expiry (pins, quotes, links, search).
  const { markJump, markStep, jumpSeq, jumpTarget } = useJumpMark(setHighlightTs, setLandedTs)
  // The marked message's own id; a turn-step flash is no jump and carries none.
  const jumpMid = jumpTarget?.mid ?? null
  const revealScrollerEl = useCallback(() => scrollerRef.current, [scrollerRef])
  // The row a jump highlighted, for a turn whose step fold holds it to open, and
  // the hand-off that lets that turn's own scroll end the jump's. Keyed on the
  // jump target alone: a turn-step flash must not rerun a jump's row scroll.
  const jumpReveal = useMemo(
    () => ({ ts: jumpTarget?.ts ?? null, mid: jumpMid, seq: jumpSeq, claimScroll: cancelNavScroll, scrollerEl: revealScrollerEl }),
    [jumpTarget, jumpMid, jumpSeq, cancelNavScroll, revealScrollerEl],
  )
  const farJump = useFarJump({ dispatch, activeSlot, inHistory: drawn.inHistory, entry: drawn.entry })
  const {
    messageToDisplayIdx, navigateToTurn, chatNav, turnStepAnnouncement, chatPins, chatPinsLoading, isPinned, setPendingPinnedJump, handleEditLastRequest, handleJumpToPinnedMessage, handleJumpToQuote,
    handleJumpToPin, handleJumpToSearchHit, handlePutPinInComposer, handleTogglePinForMessage, handleUnpinById, handleShowPins, pinError, pinStatus, dismissPinStatus, pageWalkShown, cancelPageWalk, quoteJumpFor, quoteMark,
  } = useTranscriptPins({
    embedded, dispatch, isMobile, activeSlot, messages: drawn.messages, messagesRef: drawn.messagesRef, liveMessagesRef: messagesRef, slotRunning, splitMode, crewWindow, slotHasMore, slotOldestIndex, cursorIsForActiveSlot, loadingOlder, activeViewIsBoundedPage,
    isWelcomeState, activeSlotRemoteBound, scrollerRef, search, navToDisplayIndex, navToMessage, pinnedJumpChrome, scrollToPinnedPrompt, rowOfMessage, markStep, markJump, splitFeatureEnabled, regenerating, setEditLast, editSeqRef,
    renderedDisplayItems, renderedTranscript, rowsTrailList, insertIntoComposer: insertDashboardReply, jumpWalkingRef, endReturnRef,
    farJump: transcriptShown ? farJump : undefined, initialMsgRef, initialSidRef,
  })
  // The transcript's one older-messages spinner: for a page landing while the
  // reader is near the top, and for the whole wait of any jump to a message.
  // It lives in chrome that owns a line, never over the transcript: in the
  // pinned card while one is shown; else, for a waiting jump, in the chat's
  // title row (on a phone, the shell's top bar beside the title); and for a
  // page landing near the top, in the earlier-messages bar at the top of the
  // list. It is a sign, not a control: the reader's deliberate scroll ends a
  // waiting jump, and ending it drops its in-flight page too, as the reader's
  // scroll does for any page that is not a jump's.
  const endPageWalk = useCallback(() => { cancelPageWalk(); abortActiveOlderFetch() }, [cancelPageWalk])
  const olderSpinner = pageWalkShown || (loadingOlder && spinnerNearTop)
    ? <OlderMessagesSpinner />
    : null
  useEndJumpOnScroll(pageWalkShown, liveScroller, endPageWalk)
  const scrollTranscriptByReader = useReaderScrollBy(pageWalkShown, scrollTranscriptBy, endPageWalk)
  // The banner's jump. A prompt older than the loaded rows (PROMPT_ABOVE_IDX)
  // has no row to glide to, so the pinned-message jump reads the rows around it,
  // and it lands under the card as a loaded prompt lands, with the "earlier
  // messages" copy if the history is gone.
  const jumpToBannerPrompt = useCallback((target: number) => {
    if (target !== PROMPT_ABOVE_IDX) { scrollToPinnedPrompt(target); return }
    const mid = pinned?.meta?.mid
    // The jump resolves by `mid` when there is one, else by `ts`.
    if (typeof mid === 'string' || pinned?.ts) handleJumpToPinnedMessage(pinned?.ts ?? '', typeof mid === 'string' ? mid : undefined, { origin: 'earlier', landUnderCard: true })
  }, [scrollToPinnedPrompt, handleJumpToPinnedMessage, pinned?.ts, pinned?.meta])
  // The approval bar's "Show in chat", ?msg= deep links and Search all chats.
  useTranscriptJumps({
    messages: drawn.messages,
    liveMessages: messages,
    farJump,
    messageToDisplayIdx,
    navToMessage,
    rowOfMessage,
    activeSlot,
    cursorIsForActiveSlot,
    slotHasMore,
    slotOldestIndex,
    initialMsgRef,
    initialMidRef,
    initialSidRef,
    markJump,
    handleJumpToPinnedMessage,
  })
  // The history search's text, marked in this transcript while the search is
  // open (`ChatHistorySearch` reports '' as it clears or closes).
  const [historyTerm, setHistoryTerm] = useState('')
  const transcriptHighlight = useMemo(() => ({
    term: search.isOpen ? historyTerm : '', caseSensitive: false, currentMessageIdx: -1, currentOccurrenceIdx: -1,
  }), [search.isOpen, historyTerm])
  // Quote and fork on the messages the history search previews,
  // offered where the transcript's own rows offer them.
  const closeHistorySearch = search.close
  const historyActions = useMemo<ChatHistoryHostActions>(() => ({
    onQueryChange: setHistoryTerm,
    // It scrolls this transcript, which Split View does not draw.
    onShowInChat: transcriptShown ? (hit: ChatHistoryHit) => handleJumpToSearchHit(hit.ts ?? '', hit.mid) : undefined,
    onQuoteMessage: activeSlot && pageOwnsComposer ? messageQuote.quoteMessage : undefined,
    onForkMessage: embedded && !popout ? undefined : async (mid: string) => {
      const opened = await handleFork(0, mid)
      if (!opened) closeHistorySearch()
      return opened
    },
  }), [activeSlot, pageOwnsComposer, messageQuote.quoteMessage, embedded, popout, handleFork, closeHistorySearch, transcriptShown, handleJumpToSearchHit])
  const replyUnread = useReplyUnreadMark(activeSlot)
  // The regenerate controls address a live row by its index, which means another row in a list of old ones.
  const liveRowsOnly = drawn.inHistory || renderedTranscript.inHistory ? { lastTextIdx: -1, regenerateIdx: -1 } : { lastTextIdx, regenerateIdx }
  const {
    activeSlotTitle, renderMessage, renderTurnItem, renderFarmItem,
  } = useTranscriptRendering({
    ...replyUnread,
    embedded, mode, popout, filteredSlots, connected, activeSlot, voiceRecoverySlot, appToolCallIds, mcpAppPanel, messages: drawn.messages, messagesRef: drawn.messagesRef, liveMessages: messages, inHistory: renderedTranscript.inHistory, slotRunning, toolDisclosure, setToolDisclosureFor,
    activityOpen, slotHasMore, slotOldestIndex, cursorIsForActiveSlot, loadingOlder, chatConfig, activeSlotRemoteBound, automationId, setAutomationOpen, handleArtifactOpen, handleFileOpen,
    handleFolderOpen, handleOpenDiff, handleSubagentPanelOpen, sessionTitles, handleFork, forkDirectionChoice, forkWorktreeSupported, highlightTs, landedTs, jumpMid, selectSessionTab, linkPreviewsOn, socialShareOn, connectionsUiOn, planTaskId, showRefusedPress, handleOpenCrewTab,
    decideRow, revealAppInPanel, ...liveRowsOnly, regenerating, handleRegenerate, replacingMids, continuable, continuing, freshSession, handleContinue, handleFreshSession, repairImages, handleRepairImages, interrupted,
    openDefaultModelSetting, openKiroSignIn, openMemberCapabilities, openModelPickerFromError, openTurnLimitSetting, quoteWholeMessage, handleAsk, handleQuote, handleEditResend, editLast, farmPassRef,
    setProject, openProjectPickerFromError, projectLocked,
    handleEditConsumed, renderUserContentCb, transcriptHot, crewItemsOverlay: renderedTranscript.crewItemsOverlay, toggleAct, handleSpeak, handleApplyPlan, renderedDisplayItems, turnLive, rowsShown: renderedTranscript.loaded && !rowsTrailList && renderedTranscript.messages.length > 0, stableMsgKey, handleLoadEarlier, isPinned, handleJumpToQuote, quoteJumpFor, quoteMark,
    handleTogglePinForMessage, handleShowPins, handleSteerAction, steerActionPending, steerActionRefusals, steerActionRequestFailures,
    editSkillAgent: activeAgentName, editSkillProject: currentSlot?.project || '',
  })
  const {
    mobileSessions, drawerMounted, drawerX, drawerPanelRef, drawerScrimRef, sideOverlayX, sideOverlayPanelRef, sideOverlayPhase, drawerScrim, openSidebar, closedSessionActions, sidebarFolderActions,
    closeSidebar, chatContainerRef, containerH, activitySlot, refreshActivitySlot, hasTaskDashboard, sidePanelWantsMount, inlineSidePanelShowing, drawerDragging, revealSourceLink, previewExpanded, sidebarOpen,
    sidebarOnScreen, flyoutTriggerRef, flyoutSurfaceRef, flyoutEligible, flyout, expandFrom, expandSidebar,
  } = useSessionsDrawer({
    embedded, embedMode, dispatch, navigate, navigationType, location, isMobile, filteredSlots, personSlots, slotsLoaded, activeSlot, address, splitMode, crewWindow, activityOpen, showActionError, githubSourceHostsRef, hasBrowserTab,
    hasLiveAppTab, jiraSourceHostsRef, bitbucketServerSourceHostsRef, gerritSourceHostsRef, selectSource, setRevealedSources, setSourceDismissed, sourceHostsRef, tabsCtl, drawerPopRef, chatFolders, setSidebarPinned, sidebarPinned, sidebarPinnedRef,
    sidebarAutoHidden, toggleAct, openingSince: openingSession?.startedAt,
  })
  // Desktop: a two-finger trackpad swipe drags the right side panel.
  const panelTrackpad = useChatPanelTrackpadSwipe({
    isMobile, embedded, activitySlot, activityOpen, sidePanelDock, toggleAct, dispatch, activeSlot: activeSlot ?? null,
  })
  // "Open Sessions in Their Own Tab" (Settings > Chat > Sessions). A
  // sidebar row's click, Enter/Space and source chip all call `onSelectSlot`
  // after their `switchSlot`, so one handler covers each; the flyout below is
  // the same list while the sidebar is collapsed.
  const sidebarClickOpensTab = chatConfig.sidebarClickOpensTab
  // On a phone a row pick is the user asking for that conversation, so it
  // dismisses the drawer here as well as through the drawer's `activeSlot`
  // effect. That effect cannot see a pick of the session already active,
  // which is what a close leaves behind the list: its neighbour, or the
  // blank session made for an empty list.
  const selectFromSidebar = useCallback((key: string) => {
    clearSplitOnSelect()
    if (sidebarClickOpensTab) ensureSlotTab(key)
    if (isMobile) closeSidebar()
  }, [clearSplitOnSelect, sidebarClickOpensTab, ensureSlotTab, isMobile, closeSidebar])
  // A toggle still waiting belongs to the chat it was clicked on: any switch away
  // (keyboard, tab, palette) drops it.
  useEffect(() => () => cancelReclickPanelToggle(), [activeSlot])
  const flyoutSwitch = useCallback((key: string) => {
    // User gesture on a listed session row (collapsed-sidebar flyout): the
    // announced class, same as the expanded sidebar's own rows.
    dispatch(switchSlot({ key, announceOnMissing: true, gesture: true }))
    setSplitMode(false)
    if (sidebarClickOpensTab) ensureSlotTab(key)
    flyout.close()
  }, [dispatch, flyout, setSplitMode, sidebarClickOpensTab, ensureSlotTab])
  // The failed-open notice's Retry: the user opening that chat again.
  const retryOpen = useCallback((key: string) => {
    void dispatch(switchSlot({ key, announceOnMissing: true, gesture: true }))
  }, [dispatch])
  const {
    flyoutNew, panelMaximized, panelFillWidth, mobileSessionsToggle, topbarSessionsToggle, mobileNewSessionItem, switchMemoryMode, showComposerMemoryChip, memorySwitching, composerOptimizing, handleOptimizingChange, carryHostDraft,
  } = usePanelLayout({
    mode, dispatch, isMobile, filteredSlots, slotsLoaded, activeSlot, isWelcomeState, showActionError, currentSlot, chatFolders, chatFoldersError, chatFoldersLoaded, mobileNewSessionBusy,
    mobileNewSessionInFlightRef, setMobileNewSessionBusy, setSidebarPinned, sidebarPinned, railWidth, winW, effectiveSidebarWidth, mobileSessions, openSidebar, closeSidebar, previewExpanded,
    sidebarOpen, flyout, memorySwitch: { store: boundStore, composerSlotRef, inputRef, pendingFilesRef, pasteBlocksRef, pendingSessionsRef, drafts, fileDrafts, pasteDrafts, sessionRefDrafts, pickedFileTokens, saveDrafts, setActionError, composerMountedRef, lockRef: memorySwitchingRef },
  })

  // "Keep this chat" on an incognito/temporary session (human-initiated only).
  const { promote, promoting, promoteConfirmDialog } = usePromoteSlot({
    activeSlot, memoryMode: currentSlot?.memory_mode, dispatch, showActionError,
  })
  // The band ChatInput renders above the composer, and the session-control chips.
  // Send now after a lost send race: a new, deliberate send of the draft the
  // race handed back, at the session's current revision. It never steers.
  // It sends what the box holds, so while a new chat is being made it waits as Send does, and its notice stays.
  const sendNowAfterRace = useCallback((slot: string) => {
    if (selectNewChatOpening(store.getState())) return
    clearSendRaceNotice(slot)
    void send(undefined, slot, false, false, true)
  }, [send])
  // Someone else typing in this shared session locks the composer read-only.
  const typingLock = useComposerTypingLock(activeSlot)
  // Memoized so the composer's memo holds; `langGen` re-keys the chips' i18nT labels.
  const othersHere = usePresentOthers(activeSlot).entries.length > 0
  const composerPresence = useMemo(() => { void langGen; return othersHere ? <SessionPresence sessionKey={activeSlot} /> : undefined }, [othersHere, activeSlot, langGen])
  const composerAbove = useComposerAboveBand({
    langGen,
    controls: sessionControlState,
    folderSuggestion,
    activeSlot,
    sidebarOnScreen,
    folderSuggestionAccept,
    folderSuggestionUndo,
    folderSuggestionDecline,
    slotFolderId: currentSlot?.folder_id,
    slotProject: currentSlot?.project,
    setProject,
    projectLocked,
    activeTip,
    dismissTip,
    tipError,
    onSendNow: sendNowAfterRace,
  })
  const composerSessionControls = useSessionControlChips({ sessionControls, openSessionControl, activeSlot, sessionControlStatuses })

  const currentChatSlot = useCallback(() => activeSlotRef.current, [activeSlotRef])
  const deliveryStrip = useDeliveryWarningStrip<SentTurnRestore>({
    slot: activeSlot, surface: 'page', currentSlot: currentChatSlot, restore: restoreSentTurn, applied: (s, id) => isDraftApplied(s, id, drafts.current[s] ?? ''), merge: mergeSentTurns,
    ready: !slotLoading && slotSwitchTarget !== activeSlot, parse: parseSentTurn,
  })
  const composerBand = useMemo(() => (
    <>
      {composerAbove}
      {deliveryStrip.show ? (
        <DeliveryWarningStrip noteId="chat-delivery-note" onDismiss={deliveryStrip.onDismiss} />
      ) : null}
    </>
  ), [composerAbove, deliveryStrip.show, deliveryStrip.onDismiss])

  // A pin line opens this page's side panel at its pin, switching to the line's chat first.
  const revealPinnedMemory = useCallback((slot: string, pin: { kind: string; id: string }) => {
    openPinnedMemory(dispatch, slot, activeSlot ?? null, pin)
  }, [dispatch, activeSlot])
  // Split View's "show this session in that pane", for the sidebar's drop on a pane.
  const paneDropRef = useRef<((leafId: string, slot: string) => void) | null>(null)
  const showSessionInPane = useCallback((leafId: string, slot: string) => paneDropRef.current?.(leafId, slot), [])
  // One title row whether the chat under it is open or, with none open, still opening: the
  // title stands where it stays.
  const titleRow = titleSlot && (
    <ChatTitleOverlay
      embedMode={embedMode} popout={popout} activeSlot={titleSlot} held={!!openingSession} dispatch={dispatch} filteredSlots={filteredSlots} isMobile={isMobile} titleInTopbar={titleInTopbar}
      activityOpen={activityOpen} setActionError={setActionError} showActionError={showActionError} onPinCollapsedHeight={onPinCollapsedHeight} pinCardRef={pinCardRef}
      pinExpanded={pinExpanded} pinFoldRef={pinFoldRef} pinned={openingSession ? null : pinned} pinnedSpinner={pinned ? olderSpinner : null} headerSpinner={!pinned && pageWalkShown && !titleInTopbar ? olderSpinner : null} scrollToPinnedPrompt={jumpToBannerPrompt} scrollTranscriptBy={scrollTranscriptByReader} noteReaderInput={noteReaderInput} setPinExpanded={setPinExpanded}
      activePoppedOut={activePoppedOut} focusActivePopout={focusActivePopout} openActivePopout={openActivePopout} returnSelfToMain={returnSelfToMain} splitFeatureEnabled={splitFeatureEnabled}
      currentSlot={openingSession ? undefined : currentSlot} headerColorStyle={openingSession ? undefined : headerColorStyle} headerBand={headerBand} effectiveMode={effectiveMode} title={title} activeIsSplitAnchor={activeIsSplitAnchor} editingTitle={editingTitle} enterSplit={enterSplit}
      setEditingTitleSlot={setEditingTitleSlot} setSidebarPinned={setSidebarPinned} sidebarAutoHidden={sidebarAutoHidden} sidebarPinned={sidebarPinned} sidePanelDock={sidePanelDock}
      splitAnchorForActive={splitAnchorForActive} toggleAct={toggleAct} openSidebar={openSidebar} sidebarOnScreen={sidebarOnScreen} sidebarOpen={sidebarOpen}
      sidePanelWantsMount={sidePanelWantsMount} mobileNewSessionItem={mobileNewSessionItem} mobileSessionsToggle={mobileSessionsToggle}
      onPromote={promote} promoting={promoting} onOpenSearch={search.open}
    />
  )
  return (
    <PinnedMemoryRevealContext.Provider value={revealPinnedMemory}>
    {/* A file link's menu pops the file out for the chat this page's side panel opens it for. */}
    <FilePopoutHost slot={activeSlot ?? null}>
    <ChatPageFrame
      embedded={embedded} activeSlot={activeSlot} chatConfig={chatConfig} jiraSourceHosts={jiraSourceHosts} runInTerminalScope={runInTerminalScope} activitySlot={activitySlot}
      chatContainerRef={chatContainerRef} closedSessionActions={closedSessionActions} sidebarFolderActions={sidebarFolderActions}
    >
      <SessionsSidebarChrome
        embedMode={embedMode} mode={mode} titleSlot={titleSlot} transcriptShown={renderedTranscript.loaded} connected={connected} creatingSlot={creatingSlot} dispatch={dispatch} filteredSlots={filteredSlots} personSlots={personSlots} boundSlot={bound} isMobile={isMobile}
        mobileNavRail={mobileNavRail} titleInTopbar={titleInTopbar} topbarSlot={topbarSlot} topbarTrailSlot={topbarTrailSlot} topbarSpinner={!pinned && pageWalkShown && titleInTopbar ? olderSpinner : null}
        activityOpen={activityOpen} selectFromSidebar={selectFromSidebar} history={history} historyHasMore={historyHasMore} navigateToEmbeddedSlot={navigateToEmbeddedSlot}
        openEmbeddedCrewWindow={openEmbeddedCrewWindow} splitMode={splitMode} defaultAgent={defaultAgent} installedAgents={installedAgents} sidebarAgents={sidebarAgents} sidebarChoices={sidebarChoices}
        setActionError={setActionError} showActionError={showActionError} canStageSessionRef={canStageSessionRef && !openingSession} chatPaneEl={chatPaneEl} stageSessionRef={stageSessionRef}
        openSlotInNewTab={openSlotInNewTab} ownsSessionTabs={ownsSessionTabs} activePoppedOut={activePoppedOut} focusActivePopout={focusActivePopout} openActivePopout={openActivePopout}
        splitFeatureEnabled={splitFeatureEnabled} currentSlot={currentSlot} sessionOpening={!!openingSession} effectiveMode={effectiveMode} title={title} activeIsSplitAnchor={activeIsSplitAnchor} editingTitle={editingTitle}
        enterSplit={enterSplit} setEditingTitleSlot={setEditingTitleSlot} setSidebarDragging={setSidebarDragging} setSidebarWidth={setSidebarWidth} sidebarAutoHidden={sidebarAutoHidden}
        sidebarDragging={sidebarDragging} splitAnchorForActive={splitAnchorForActive} effectiveSidebarWidth={effectiveSidebarWidth} toggleAct={toggleAct} winW={winW} closeSidebar={closeSidebar}
        containerH={containerH} drawerDragging={drawerDragging} drawerMounted={drawerMounted} drawerPanelRef={drawerPanelRef} drawerScrim={drawerScrim} drawerScrimRef={drawerScrimRef}
        drawerX={drawerX} expandFrom={expandFrom} expandSidebar={expandSidebar} flyout={flyout} flyoutEligible={flyoutEligible} flyoutSurfaceRef={flyoutSurfaceRef} flyoutTriggerRef={flyoutTriggerRef}
        openSidebar={openSidebar} revealSourceLink={revealSourceLink} sidebarOnScreen={sidebarOnScreen} sidebarOpen={sidebarOpen} flyoutSwitch={flyoutSwitch} flyoutNew={flyoutNew}
        mobileNewSessionItem={mobileNewSessionItem} topbarSessionsToggle={topbarSessionsToggle}
        onPromote={promote} promoting={promoting} onOpenSearch={search.open}
        // A crew window covers the panes, so they take no drop under it.
        showSessionInPane={splitMode && splitFeatureEnabled && !crewWindow && !isMobile ? showSessionInPane : undefined}
      />
      {promoteConfirmDialog}
      <ComposerDraftSync store={composerDraft} inputRef={inputRef} onCommit={onComposerDraftCommit} />

      {/* Chat pane */}
      {embedMode !== 'sessions' && (
      <div ref={setChatPaneEl} data-chat-scope="" onPointerDownCapture={launchedDraftInteracted} onKeyDownCapture={launchedDraftInteracted} onInputCapture={launchedDraftInteracted} onChangeCapture={launchedDraftInteracted} className={`relative flex flex-col ${embedded || popout ? 'bg-bg ' : ''}min-w-0 min-h-0 h-full overflow-hidden ${(activityOpen && !activitySlot) || search.isOpen ? 'flex-[1_1_60%]' : 'flex-1'}`} style={{ transition: 'flex 0.2s', ...(!sidebarOpen && !isMobile && !(splitMode && splitFeatureEnabled) ? { marginLeft: -COLLAPSED_PANE_RECLAIM_PX } : {}), '--mc-content-width': chatColumnWidth(CONTENT_WIDTH[chatConfig.contentWidth], chatConfig.contentWidth, chatConfig.messageFontSize, isMobile).messages, '--mc-input-width': chatColumnWidth(CONTENT_WIDTH[chatConfig.contentWidth], chatConfig.contentWidth, chatConfig.messageFontSize, isMobile).input } as React.CSSProperties}>
        <ChatPaneChrome
          embedded={embedded} activeSlot={activeSlot} connected={connected} dispatch={dispatch} isMobile={isMobile} navigate={navigate} provider={provider} setVoiceRecoverySlot={setVoiceRecoverySlot}
          switchSlotGone={switchSlotGone} retryOpen={retryOpen} titleInTopbar={titleInTopbar} undeletableHistory={undeletableHistory} unresumableResume={unresumableResume} crewWindow={crewWindow} messages={messages}
          slotRunning={slotRunning} splitMode={splitMode} selectionCapabilitiesQ={selectionCapabilitiesQ} actionError={actionError} setActionError={setActionError} setUploadError={setUploadError}
          setUploadHint={setUploadHint} snipFrame={snipFrame} uploadError={uploadError} uploadHint={uploadHint} handleSnipCancel={handleSnipCancel} handleSnipComplete={handleSnipComplete}
          closeSessionTab={closeSessionTab} openShortNameMatch={openShortNameMatch} resumeSidClosed={resumeSidClosed} ownsSessionTabs={ownsSessionTabs} selectSessionTab={selectSessionTab} sessionTabs={sessionTabs} sessionOpening={!!openingSession}
          setSidError={setSidError} setSidMatches={setSidMatches} sidError={sidError} sidMatches={sidMatches} splitFeatureEnabled={splitFeatureEnabled} chipDefault={chipDefault}
          dismissPinStatus={dismissPinStatus} pinError={pinError} pinStatus={pinStatus} inlineSidePanelShowing={inlineSidePanelShowing} openSidebar={openSidebar} sidebarOpen={sidebarOpen}
          COLLAPSED_SESSION_TABS_INSET={COLLAPSED_SESSION_TABS_INSET}
        />
        {splitMode && splitFeatureEnabled ? (
          <SessionGridView
            loading={<div aria-busy="true" className="flex-1 min-h-0 p-4"><ContentSkeleton rows={8} /></div>}
            paneDropRef={paneDropRef}
            seedSlot={splitAnchor ?? activeSlot}
            seedDir={splitSeedDir}
            openSideChat={connected ? openSideChatForPane : undefined}
            // The single-chat title row is not rendered in split view, so the
            // grid's top-left pane stands in for it: on desktop it clears the
            // shell's stationary toggle while the sidebar is collapsed (the
            // same columns the title row's 'pl-[60px]' rule reserves, measured
            // from the pane's own edge); on mobile it carries the sessions
            // toggle inline.
            leading={
              isMobile
                ? (embedMode !== 'chat' && !titleInTopbar ? { control: mobileSessionsToggle } : undefined)
                : (embedMode !== 'chat' && embedMode !== 'sessions' && filteredSlots.length > 0 && !sidebarOpen ? { inset: true } : undefined)
            }
            onFileOpen={handleFileOpen}
            // Withheld offline like `openSideChat`: its switch to a pane's chat
            // would be rejected and blank that pane until reconnect.
            onFolderOpen={connected ? handleFolderOpen : undefined}
            onOpenCrewTab={handleOpenCrewTab}
            // The single-chat surface's own opener and rule (transcriptRendering).
            onOpenCapabilities={embedded || popout ? undefined : openMemberCapabilities}
            carryHostDraft={carryHostDraft}
            draftHost={paneDraftHost}
            // The single-chat surface's own sign-in rule (transcriptRendering).
            noSignIn={embedded || popout}
            onClose={() => setSplitMode(false)}
            onCollapse={(slot, anchorTs, anchorMid, gesture) => {
              // A session reference the user may be told about (split-pane
              // collapse): the announced class. Only a pane's open-full click is
              // the user opening that chat; the grid collapsing itself after a
              // close or a prune is not, so it records no gesture.
              dispatch(switchSlot(gesture ? { key: slot, announceOnMissing: true, gesture: true } : { key: slot, announceOnMissing: true }))
              setSplitMode(false)
              // switchSlot.pending sets activeSlot synchronously, so the pending-jump
              // effect pages back to the anchor instead of landing on the newest turn.
              if (anchorTs) setPendingPinnedJump({ slotKey: slot, messageTs: anchorTs, mid: anchorMid, origin: 'earlier' })
            }}
          />
        ) : !activeSlot && openingSession ? (
          <div className="relative flex-1 min-h-0" {...READ_ONLY_DROP}>
            <div className="contents" {...heldWhile(true)}>{titleRow}</div>
            <OpeningSessionCover session={openingSession} />
          </div>
        ) : !activeSlot ? (
          <ChatEmptyState
            mode={mode} dispatch={dispatch} pendingAgent={pendingAgent} pendingAgentKindRef={pendingAgentKindRef} pendingModel={pendingModel} newSessionRef={newSessionRef}
            newSlotFailed={newSlotFailed} newSlotMutation={newSlotMutation} setNewSlotFailed={setNewSlotFailed} setSidError={setSidError}
            closedElsewhere={!!ownChatClosedElsewhere} inPopout={!!popout}
          />
        ) : (
          <JumpRevealContext.Provider value={jumpReveal}>
          <KeyboardChatViewport className="relative flex flex-col flex-1 min-h-0" {...(openingSession ? READ_ONLY_DROP : dropTargetProps)}>
            {/* No box of its own: what it holds is laid out as the pane's own children. */}
            <div className="contents" {...heldWhile(!!openingSession)}>
            {titleRow}
            <ChatDropOverlay active={dragOver} />
            <KeyboardSlide>
            {/* A run id in the chat's text opens that run (`RunChip`). The
                header band is the transcript's `headerSpacer` rule; while the
                scope's notice clears the title row, the transcript drops its spacer. */}
            <KasRunLinkScope slotKey={activeSlot} messages={drawn.messages} headerBand={!titleInTopbar || workerBreadcrumb}>
            {(noticeClearsHeader: boolean) => (
            /* The open history search's text, marked in the rows as the
               preview marks it; no current match, so nothing here scrolls. */
            <SearchHighlightContext.Provider value={transcriptHighlight}>
            <CronForkProvider fork={forkWholeChat}>
            <ChatTranscriptView
              embedded={embedded} popout={popout} steerOnly={!!(currentCrewRoot && currentSlot)} activeSlot={activeSlot} appToolCallIds={appToolCallIds} titleInTopbar={titleInTopbar} workerBreadcrumb={workerBreadcrumb} headerClearedAbove={noticeClearsHeader} activityOpen={activityOpen}
              completedTurnCount={completedTurnCount} cursorIsForActiveSlot={cursorIsForActiveSlot} kiroCrewVersion={kiroCrewVersion} loadingOlder={loadingOlder} olderFailed={olderFailed}
              setTurnDisclosureFor={setTurnDisclosureFor} slotHasMore={slotHasMore} slotLoading={slotLoading || transcriptAway} slotRunning={slotRunning} slotState={slotState} environmentStart={environmentStart} slotStopping={slotStopping}
              slotSwitchTarget={slotSwitchTarget} turnDisclosure={turnDisclosure} turnRowMayBeLive={turnRowMayBeLive} setInput={setInput} sendCard={cardMaySend(connected, { memorySwitching, crewModeSwitching, crewRootClosed, typingLock, composerOptimizing, sendHeld, noChat: !activeSlot }) ? send : undefined} isWelcomeState={transcriptWelcome} crewModeOn={crewModeOn || crewWelcomeHeld} openTaskBoard={openTaskBoard} chatConfig={chatConfig}
              scrollerRef={scrollerRef} bindScroller={bindScroller} handleSurveyLayoutChange={handleSurveyLayoutChange} onScrollPin={onScrollPin} pinned={pinned} decideRow={decideRow}
              currentSlot={currentSlot} projectDir={transcriptProjectDir} regenerating={regenerating} sendUnconfirmed={sendUnconfirmed} dockH={dockH} lastRole={lastRole} streamTick={streamTick}
              footerActivityKey={!slotLoading && slotSwitchTarget !== activeSlot && (slotRunning || !currentSlot?.preparing) ? transcriptActivityKey(messages) : undefined}
              footerSentHere={turnSentHere(messages)}
              footerToolsReturned={footerToolsReturned}
              tipTurnId={tipTurnId}
              liveFoot={<EngineSubagentLiveCard slot={activeSlot} running={slotRunning} turnMark={`${currentSlot?.turn_gen ?? ''}:${currentSlot?.turn ?? ''}`} />}
              toggleAct={toggleAct} renderedDisplayItems={renderedDisplayItems} turnLive={turnLive} stableMsgKey={stableMsgKey} virtualKey={virtualKey} handleLoadEarlier={handleLoadEarlier} retryNewer={retryNewer}
              barSpinner={pinned || pageWalkShown ? null : olderSpinner} virt={virt} visibleDisplayItems={visibleDisplayItems} chatNav={chatNav} navigateToTurn={navigateToTurn} turnStepAnnouncement={turnStepAnnouncement} announcement={announcement}
              renderFarmItem={renderFarmItem} renderMessage={renderMessage} renderTurnItem={renderTurnItem} inHistory={renderedTranscript.inHistory}
            />
            </CronForkProvider>
            </SearchHighlightContext.Provider>
            )}
            </KasRunLinkScope>
            {/* An app's ChatPanel reports the rows this transcript drew, from the committed snapshot. */}
            {/* Not while a reading-position restore hides the rows behind the skeleton (ChatTranscriptView). */}
            <DrawnTranscriptReport messages={renderedTranscript.messages} loaded={renderedTranscript.loaded && !virt.restoreGate} />
            <ConductorModeEffect />
            <div className={dockWhile(!!openingSession)}>
            <ComposerDockView
              embedded={embedded} forkUnavailable={forkUnavailable} mode={mode} activeSlot={activeSlot} connected={connected} dispatch={dispatch} navigate={navigate} provider={provider}
              activityOpen={activityOpen} composerBusy={composerBusy} contextPct={contextPct} contextTokens={contextTokens} knowledgeFetch={knowledgeFetch} messages={messages}
              pendingFollowup={pendingFollowup} pendingQuestion={pendingQuestion} projectLocked={projectLocked} restoredQuestionNotice={restoredQuestionNotice} sentMessages={sentMessages}
              slotRunning={slotRunning} slotStopping={slotStopping} composerDraft={composerDraft}
              closeSidePanel={toggleAct}
              chatConfig={chatConfig} agentDropdown={agentDropdown} agentDropdownRef={agentDropdownRef} agentFilter={agentFilter} agentInputRef={agentInputRef} defaultAgent={defaultAgent}
              defaultAgentFailed={defaultAgentFailed} effectiveAgents={effectiveAgents} filteredAgents={pickerAgents} installedAgents={installedAgents} setAgentDropdown={setAgentDropdown}
              setAgentFilter={setAgentFilter} toggleDefaultAgent={toggleDefaultAgent} codexPairModels={codexPairModels} filteredModels={filteredModels} hiddenModelsQ={hiddenModelsQ}
              ownModelsFailed={ownModelsFailed} ownModelsFetching={ownModelsQuery.isFetching} retryOwnModels={() => { void ownModelsQuery.refetch() }}
              modelsBackend={selectionCapabilitiesQ.data?.models_backend} ultracode={selectionCapabilitiesQ.data?.ultracode} fastMode={selectionCapabilitiesQ.data?.fast} fastUnavailable={selectionCapabilitiesQ.data?.fast_unavailable} autoMode={selectionCapabilitiesQ.data?.auto_mode} approveForMe={selectionCapabilitiesQ.data?.approve_for_me}
              jevRouteOn={jevRouteOn} modelDropdown={modelDropdown} modelDropdownRef={modelDropdownRef} modelFilter={modelFilter} modelInputRef={modelInputRef}
              modelPickerConfigured={modelPickerConfigured} modelPickerReturnsFocusRef={modelPickerReturnsFocusRef} setModelDropdown={setModelDropdown} setModelFilter={setModelFilter}
              onAgentListKeyDown={onAgentListKeyDown} onModelListKeyDown={onModelListKeyDown} anchorModelBtn={anchorModelBtn} modelBtnRect={modelBtnRect} messageQuote={messageQuote} onJumpToQuote={handleJumpToQuote}
              applyAutomationChange={applyAutomationChange} automation={automation} automationCreationReady={automationCreationReady} automationOpen={automationOpen}
              automationSnapshotFailed={automationSnapshotFailed} automationAbsenceUnproven={automationAbsenceUnproven} setAutomationOpen={setAutomationOpen} prefillHint={prefillHint} setPrefillHint={setPrefillHint} pasteSlice={pasteSlice}
              pendingFiles={pendingFiles} pendingSessions={pendingSessions} resizedInfo={resizedInfo} unstageSessionRef={unstageSessionRef} uploading={uploading} agentBtnRect={agentBtnRect}
              anchorAgentBtn={anchorAgentBtn} projectPickerOpen={projectPickerOpen} setProjectPickerOpen={setProjectPickerOpen} anchorProjectBtn={anchorProjectBtn} projectBtnRect={projectBtnRect}
              pendingDirs={pendingDirs} composerRef={composerRef} composerVoiceOptions={composerVoiceOptions} isMac={isMac} composerUploadFiles={composerUploadFiles}
              dropTargetProps={dropTargetProps} handleCapture={handleCapture} handleFileOpen={handleFileOpen} handleOptimizeResult={handleOptimizeResult} tabsCtl={tabsCtl}
              sendHeld={sendHeld} newChatOpening={newChatOpening} composerBandRef={composerBandRef} scrollBottom={scrollBottom}
              composerRootChange={composerRootChange} composerUserEdit={composerUserEdit} followUpMulti={followUpMulti} followUpOptions={followUpOptions} followUpPicked={followUpPicked}
              followUpPickedRef={followUpPickedRef} followUpSourceKey={followUpSourceKey} followUpNotes={followUpNotes} toggleFollowUpOption={toggleFollowUpOption} dashCfg={dashCfg} jevAutoConsented={jevAutoConsented}
              refusedPress={refusedPress} setRefusedPress={setRefusedPress} send={send} composerSend={composerSend} pickModel={pickModel} setProject={setProject} projectSwitching={projectSwitching} switchAgent={pickAgent} currentSlot={currentSlot}
              activeFolderName={activeFolderName} anchorSessionControl={anchorSessionControl} openSessionControl={openSessionControl} refreshSessionControlStatuses={refreshSessionControlStatuses}
              sessionControlKey={sessionControlKey} sessionControlRect={sessionControlRect} sessionControls={sessionControls} setOpenSessionControl={setOpenSessionControl}
              activeAgentName={activeAgentName} attachmentAnnouncement={attachmentAnnouncement} clampOutOfTokens={clampOutOfTokens} handleAddToContext={handleAddToContext}
              mentionKeyEdit={mentionKeyEdit} optimizerMentionGuard={optimizerMentionGuard} mentionEditRange={mentionEditRange} removeDirChip={removeDirChip} removeFileChip={removeFileChip} replacePendingFiles={replacePendingFiles} selectPickedFile={selectPickedFile}
              followupAddToSession={followupAddToSession} followupStartInNewChat={followupStartInNewChat} followupStartInWorktree={followupStartInWorktree} displayMode={displayMode}
              _modelPinActive={_modelPinActive} _modelPinAgent={_modelPinAgent} _modelPinPinned={_modelPinPinned} _pinShownModel={_pinShownModel} _slotProject={_slotProject}
              defaultEffort={defaultEffort} effectiveEffort={effectiveEffort} effortNotOffered={effortNotOffered} effortLevelsOverride={effortLevelsOverride} effortSupported={effortSupported} effortAutoNote={effortAutoNote} modelMarker={modelMarker}
              pinModelToAgentMut={pinModelToAgentMut} projectBranch={projectBranch} projectGit={projectGit} projectGitError={projectGitError} shownModel={shownModel}
              cardOwnsRecovery={cardOwnsRecovery} resumeAfterSignIn={resumeAfterSignIn} continuable={continuable} continuing={continuing} handleContinue={handleContinue} interrupted={interrupted} dockGutter={dockGutter} dockRef={dockRef}
              endQuoteFlight={endQuoteFlight} flyingQuote={flyingQuote} inputAreaRef={inputAreaRef} isAtBottom={isAtBottom} answerQuestionCard={answerQuestionCard}
              handleCancelQueued={handleCancelQueued} handleCancelAllQueued={handleCancelAllQueued} handleEditQueued={handleEditQueued} handleEditOpenQueued={handleEditOpenQueued} handleInterruptQueued={handleInterruptQueued} handleReorderQueued={handleReorderQueued}
              keepQuestionAnswer={keepQuestionAnswer} queuedMessages={queuedMessages} queuePendingIds={queuePendingIds} steer={steer} stopTurn={stopTurn} systemDeliveryCount={systemDeliveryCount}
              handleEditLastRequest={handleEditLastRequest} composerOptimizing={composerOptimizing} handleOptimizingChange={handleOptimizingChange} memorySwitching={memorySwitching}
              // Crew Mode is chosen on the welcome state: while it is on neither the
              // memory-mode chip nor the Crew Mode chip is offered. Until the first
              // message the composer mark turns it off and both come back; after
              // that the chat stays on the conductor.
              showComposerMemoryChip={showComposerMemoryChip && !crewModeChosen} switchMemoryMode={switchMemoryMode} composerAbove={composerBand} typingLock={typingLock} composerPresence={composerPresence} composerSessionControls={composerSessionControls}
              // Beside the memory chip on the welcome state only, and not while the chat
              // is still loading: drawn alone first, the Crew Mode chip would slide
              // across the memory chip arriving beside it.
              crewModeOffered={crewModeEligible && !crewModeChosen && !slotLoading && showComposerMemoryChip} turnOnCrewMode={turnOnCrewMode}
              crewModeMidChatOffered={crewModeMidChat && !slotLoading && !showComposerMemoryChip}
              crewChipPressed={crewChipPressed}
              // Hidden while turning on, and on a chat the gateway conducts with (a
              // root or a crew member). A chat another session opened onto a
              // conductor outside any crew keeps its picker: nothing locks it (#39260),
              // and so does a new root that may still leave a conductor that is the default agent.
              agentPickerHidden={!leaveCrewModeTo && !crewModeLeaving && (crewModeSwitching === 'on' || showsAsCrewMode(currentSlot))}
              agentPickerKept={!!leaveCrewModeTo}
              // In an LTS build too: the raw `crew_mode_root` stamp is the gateway's
              // own lock (`crew_mode_locked` once the chat has a message), so no switch.
              agentSwitchLocked={hasUserMessage && !!currentSlot?.crew_mode_root}
              turnOffCrewMode={turnOffCrewMode} crewModeSwitching={crewModeSwitching}
              steerWorker={currentCrewRoot && currentSlot ? (currentSlot.title || i18nT('commandCenter.worker_untitled')) : undefined}
              steerWorkerRoot={currentCrewRoot}
            />
            </div>
            </KeyboardSlide>
            </div>
            {openingSession && <OpeningSessionCover session={openingSession} gutter={dockGutter} />}
          </KeyboardChatViewport>
          </JumpRevealContext.Provider>
        )}
      </div>
      )}
      <ChatSidePanels
        mode={mode} activeSlot={activeSlot} connected={connected} isMobile={isMobile} activityOpen={activityOpen}
        insertDashboardReply={insertDashboardReply} addSourceCommentToChat={addSourceCommentToChat} handleArtifactOpen={handleArtifactOpen} handleFileOpen={handleFileOpen}
        handleFileSave={handleFileSave} handleOpenWorkingTreeDiff={handleOpenWorkingTreeDiff} hasBrowserTab={hasBrowserTab} hasLiveAppTab={hasLiveAppTab} panelIssues={panelIssues}
        panelSources={panelSources} dismissSource={dismissSource} reconcileIssueUrl={reconcileIssueUrl} reconcileSourceUrl={reconcileSourceUrl} search={search} selectedIssueUrl={selectedIssueUrl}
        selectedSourceUrl={selectedSourceUrl} selectIssueUrl={selectIssueUrl} selectSourceUrl={selectSourceUrl} tabsCtl={tabsCtl} submitComments={submitComments} currentSlot={currentSlot}
        handleAddToContext={handleAddToContext} sidePanelDock={sidePanelDock} sidePanelDockAnim={sidePanelDockAnim} effectiveSidebarWidth={effectiveSidebarWidth} toggleAct={toggleAct}
        chatNav={chatNav} chatPins={chatPins} chatPinsLoading={chatPinsLoading} handleJumpToPin={handleJumpToPin} handlePutPinInComposer={pageOwnsComposer ? handlePutPinInComposer : undefined} handleUnpinById={handleUnpinById} historyActions={historyActions}
        activeSlotTitle={activeSlotTitle} activitySlot={activitySlot} refreshActivitySlot={refreshActivitySlot} embedded={!!embedded || !!popout} chatPaneEl={chatPaneEl} hasTaskDashboard={hasTaskDashboard} sidebarOpen={sidebarOpen} sideOverlayPanelRef={sideOverlayPanelRef}
        sideOverlayPhase={sideOverlayPhase} sideOverlayX={sideOverlayX} panelFillWidth={panelFillWidth} panelMaximized={panelMaximized}
        pinSummary={sidePanelPinSummary} trackpad={panelTrackpad} sideTerminalAsk={sideTerminalAsk} dropSideTerminalAsk={dropSideTerminalAsk}
      />
    </ChatPageFrame>
    </FilePopoutHost>
    </PinnedMemoryRevealContext.Provider>
  )
})
