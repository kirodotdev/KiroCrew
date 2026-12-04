import type { NavigateFunction } from 'react-router-dom'
import { useId, useMemo, useState, type RefObject, type Dispatch, type SetStateAction, type MutableRefObject } from 'react'
import { OverlayPortal } from '../../../components/overlayRoot'
import { Undo2 } from 'lucide-react'
import { CrewModeComposerChip } from '../../../components/crew/CrewModeMarks'
import { CREW_STEER_MAX_CHARS, crewApprovalDecidableHere, crewModeRoot } from '../../../lib/crewMode'
import CrewApprovalCards from '../../../components/crew/CrewApprovalCards'
import { CrewSteerUnrecordedNotice, CrewWorkerComposerGate } from '../../../components/crew/CrewWorkerComposerGate'
import { useCrewRoot } from '../../../components/crew/useCrewRoot'
import { Composer, useComposerDraftText, type ComposerHandle, type ComposerVoiceOptions } from '../../../chat-core/composer/Composer'
import type { ComposerPasteSlice } from '../../../chat-core/composer/composerPastes'
import type { ComposerDraftStore } from '../../../chat-core/composer/draftStore'
import type { QuoteFlight } from '../../../chat-core/composer/selectionActions'
import type { UseMessageQuote } from '../../../chat-core/composer/useMessageQuote'
import type { MessageQuote } from '../../../chat-core/composer/messageQuote'
import AgentDropdownList, { isCrewmateChat, DefaultAgentRow, defaultWriteKind, ManageAgentsFooter, type DefaultWriteFailure } from '../../../components/AgentDropdownList'
import type { KiroCrewAgent } from '../../../components/AgentSelector'
import { MemoryModeChip, type MemoryMode } from '../../../components/MemoryModeChip'
import { CrewModeChip } from '../../../components/CrewModeChip'
import type { PromptHistoryItem } from '../../../components/composerPromptHistory'
import type { ResolvedSessionControl } from '../../../hooks/useSessionControls'
import { useComposerActionItems } from '../../../composerActions/useComposerActionItems'
import type { ProviderAdapter, ModelInfo } from '../../../providers/types'
import type { AppDispatch } from '../../../store'
import type { ChatMessage, SessionInfo, ChatSlot } from '../../../types'
import type { ResizeInfo } from '../../../utils/resizeImage'
import type { SessionRef } from '../../../utils/sessionRefs'
import type { SlotApprovalMode } from '../../../utils/slotApprovalMode'
import { SETTINGS_DEFAULT_MODEL_ID } from '../../../hooks/useSettingHighlight'
import { settingsPath } from '../../../components/settingsPath'
import { useKiroCliCanRunHere, useKiroCliSignInInTerminal } from '../../../components/KiroCliSignInInTerminal'
import { useModelsAuthRequired } from '../../../providers/modelListHealth'
import { agentOrDefaultLabel } from '../../../utils/agentLabel'
import { isUntitledSession, sessionDisplayTitle } from '../../../utils/sessionDisplayTitle'
import { sessionMemoryTag } from '../../../lib/agentMemorySource'
import { anchoredPopupBox } from '../../../lib/pickerMenu'
import { dismissFollowupItem, type FollowupItem } from '../../../store/chatSlice'
import { usePersistedBool } from '../../../hooks/usePersistedBool'
import { FOLLOWUP_START_SENDS_KEY } from '../followupStartSends'
import type { OfferedAction } from '../../../app-sdk/protocol/optionActionTag'
import { closeAskFor, closeSessionAsking } from '../../../hooks/useSessionActions'
import { useNoteChips } from '../../../components/chat/noteChips'
import { useShownFollowUps } from '../../../app-sdk/chatPanelHideContext'
import { Input } from '../../../components/ui'
import { KnowledgeBubbleChip } from '../ChatPageMessageContent'
import type { useChatPageResourcesController } from '../useChatPageResourcesController'
import type { useFileMentionActions } from './composerFileMentions'
import type { usePageFlags } from './pageEnvironment'
import type { useActiveSlotState } from './activeSlotState'
import type { useModelPickerModels } from './sessionPicks'
import { REFUSED_PRESS_TITLE_KEYS, type useRefusedPress } from './turnActions'
import type { useComposerSend } from './composerSend'
import { sessionControlContext, type useSessionControlChips } from './sessionControls'
import { enclosingRepoRootOf, type useComposerChips } from './composerChips'
import type { useSessionAutomation } from './sessionAutomation'
import { SELECTION_INERT_ATTR } from '../useSelectionInertOverlays'
import { TOP_OVERLAY_ATTR, TOP_OVERLAY_GROWS } from '../browserLiveClearance'
import { legacyCodexEffort } from '../../../hooks/useInteractiveModels'
import { isUnpinnedModel, jevRouteShownModel } from '../../../lib/jevRoute'
import ProjectPicker from '../../../components/ProjectPicker'
import { ProjectAwsProfileSection } from '../../../components/ProjectAwsProfile'
import ModelEffortDropdown from '../../../components/ModelEffortDropdown'
import ChatInput from '../../../components/ChatInput'
import { useStableCallbackProps } from '../useStableCallbackProps'
import type { ComposerTypingLock } from '../shared-crew/useComposerTypingLock'
import SessionControlHost from '../../../components/SessionControlHost'
import ErrorNotice from '../../../components/ErrorNotice'
import { Glass } from '../../../components/Glass'
import { GUIDE_KEEP_CLEAR } from '../../../guide/trustRoot'
import KiroSignInPrompt from '../../../components/KiroSignInPrompt'
import { pinIsWithheld } from '../../../lib/model'
import FollowUpCard, { type FollowupStartMode } from '../../../components/FollowUpCard'
import PendingQuestionCard from '../../../components/PendingQuestionCard'
import FlyingQuote from '../../../components/FlyingQuote'
import QueueStack, { SubagentDeliveryProgress } from '../../../components/QueueStack'
import McpLoadingBar from '../McpLoadingBar'
import SubagentProgressBar from '../SubagentProgressBar'
import TaskProgressBar from '../TaskProgressBar'
import type { ChatConfig } from '../ChatSettings'
import { KnowledgePicker } from '../KnowledgePicker'
import { JumpToBottomButton } from '../../../app-sdk/ChatScrollChrome'
import WorkflowProgressBar from '../WorkflowProgressBar'
import { tryQuickSend } from '../../../lib/quickSend'
import { THEME_MUTE_SLOT_Z, registerThemeMuteSlot } from '../../../lib/themeDecorLayer'
import { i18nT } from '../../../i18n/t'
import { acpBackendName } from '../../../api/acpBackend'
import { fmtDateFields, fmtNumber } from '../../../i18n/format'
import { topDownDockMaxHeight, useDockOverflowMark } from '../composerDockMetrics'
import { useSlotRunsHere } from '../../../components/sessionEnvironmentHooks'
import { stagedProjectTurnKey } from '../../../components/chat-input/stagedProject'
import type { QueuedMessageActions } from '../../../hooks/useQueuedMessageActions'
import { lazyRetry } from '../../../components/lazyRetry'

// The running-turn clock and its toast offer, loaded after the first paint so
// they stay out of the dashboard's first load; it renders nothing while no turn
// runs, so nothing stands in. No hand-off: this sits above the chat composer,
// whose draft is unsaved local state the hand-off's navigation would discard.
const TurnClock = lazyRetry(() => import('../TurnClock'), {
  layout: 'inline',
  title: () => i18nT('pages.chat.turnClock.load_failed'),
  scope: 'turn-clock',
  askAgent: false,
})

/**
 * The main composer, with its callback props held at stable identities. This
 * page builds most of them inline on every render; the forwarders let
 * `memo(ChatInput)` skip a page render (a pin, a streamed frame) that changes
 * nothing the composer shows.
 */
function StableChatInput(props: React.ComponentProps<typeof ChatInput>) {
  // Recovery changes the draft store without a user edit. Carry its text across
  // the memo boundary as a prop, so the editor cannot retain the cleared value.
  const value = useComposerDraftText() ?? props.value
  return <ChatInput {...useStableCallbackProps(props)} value={value} />
}

/** The `/` menu of a composer that refuses `/fork` leaves it out. */
const FORK_HIDDEN: readonly string[] = ['/fork']
/** What a spent offer shows: nothing, with one identity across renders. */
const NO_OPTIONS: readonly string[] = Object.freeze([])

interface ComposerDockViewProps {
  embedded?: boolean
  /** An embedded page (not a popout): `/fork` is refused, so its menu row goes. */
  forkUnavailable?: boolean
  mode?: string
  activeSlot: string
  connected: boolean
  dispatch: AppDispatch
  navigate: NavigateFunction
  provider: ProviderAdapter
  activityOpen: boolean
  composerBusy: boolean
  /** Undefined while the slot has no reading. */
  contextPct: number | undefined
  contextTokens: { used?: number; window?: number; }
  knowledgeFetch: ReturnType<typeof useActiveSlotState>['knowledgeFetch']
  messages: ChatMessage[]
  pendingFollowup: { items: FollowupItem[]; ts: number; } | undefined
  pendingQuestion: ReturnType<typeof useActiveSlotState>['pendingQuestion']
  projectLocked: boolean
  restoredQuestionNotice: ReturnType<typeof useActiveSlotState>['restoredQuestionNotice']
  sentMessages: PromptHistoryItem[]
  slotRunning: boolean
  slotStopping: boolean
  composerDraft: ComposerDraftStore
  historySuggestions: SessionInfo[]
  showHistorySuggestions: boolean
  /** Closes the chat side panel: the message box's unclaimed Escape does,
   *  while the panel is open on the main chat page. */
  closeSidePanel?: () => void
  chatConfig: ChatConfig
  agentDropdown: boolean
  agentDropdownRef: RefObject<HTMLDivElement>
  agentFilter: string
  agentInputRef: RefObject<HTMLInputElement>
  defaultAgent: string
  defaultAgentFailed: false | DefaultWriteFailure
  effectiveAgents: KiroCrewAgent[]
  filteredAgents: KiroCrewAgent[]
  installedAgents: KiroCrewAgent[]
  setAgentDropdown: Dispatch<SetStateAction<boolean>>
  setAgentFilter: Dispatch<SetStateAction<string>>
  toggleDefaultAgent: (name: string, kind?: 'member' | 'template') => void
  codexPairModels: boolean
  filteredModels: ModelInfo[]
  hiddenModelsQ: ReturnType<typeof useModelPickerModels>['hiddenModelsQ']
  /** The session's own harness list (`?backend=`) failed to load. */
  ownModelsFailed: boolean
  ownModelsFetching: boolean
  retryOwnModels: () => void
  /** The harness whose list the picker shows, when it is not the configured one. */
  modelsBackend?: string
  jevRouteOn: boolean
  modelDropdown: boolean
  modelDropdownRef: RefObject<HTMLDivElement>
  modelFilter: string
  modelInputRef: RefObject<HTMLInputElement>
  modelPickerConfigured: boolean
  modelPickerReturnsFocusRef: MutableRefObject<boolean>
  setModelDropdown: Dispatch<SetStateAction<boolean>>
  setModelFilter: Dispatch<SetStateAction<string>>
  onAgentListKeyDown: (e: React.KeyboardEvent) => void
  onModelListKeyDown: (e: React.KeyboardEvent) => void
  anchorModelBtn: (rect: DOMRect, trigger?: HTMLElement | null) => void
  modelBtnRect: DOMRect | null
  messageQuote: UseMessageQuote
  /** The sent quote card's jump, so the staged card in the composer jumps the same way. */
  onJumpToQuote: (quote: MessageQuote) => void
  applyAutomationChange: ReturnType<typeof useSessionAutomation>['applyAutomationChange']
  automation: ReturnType<typeof useSessionAutomation>['automation']
  automationCreationReady: boolean
  automationOpen: boolean
  automationSnapshotFailed: boolean
  setAutomationOpen: Dispatch<SetStateAction<boolean>>
  prefillHint: boolean
  setPrefillHint: Dispatch<SetStateAction<boolean>>
  pasteSlice: ComposerPasteSlice
  pendingFiles: string[]
  pendingSessions: SessionRef[]
  resizedInfo: Record<string, ResizeInfo>
  unstageSessionRef: (key: string) => void
  uploading: boolean
  agentBtnRect: DOMRect | null
  anchorAgentBtn: (rect: DOMRect, trigger?: HTMLElement | null) => void
  projectPickerOpen: boolean
  setProjectPickerOpen: Dispatch<SetStateAction<boolean>>
  anchorProjectBtn: (rect: DOMRect, trigger?: HTMLElement | null) => void
  projectBtnRect: DOMRect | null
  pendingDirs: string[]
  composerRef: RefObject<ComposerHandle>
  composerVoiceOptions: ComposerVoiceOptions
  isMac: boolean
  composerUploadFiles: (files: File[]) => Promise<void> | undefined
  dropTargetProps: ReturnType<typeof useChatPageResourcesController>['dropTargetProps']
  handleCapture: () => Promise<void>
  handleFileOpen: ReturnType<typeof useChatPageResourcesController>['handleFileOpen']
  handleOptimizeResult: (slot: string | null, optimized: string) => void
  tabsCtl: ReturnType<typeof useChatPageResourcesController>['tabsCtl']
  sendHeld: boolean
  composerBandRef: (el: HTMLDivElement | null) => void
  scrollBottom: (instant?: boolean) => void
  handleResumeSession: (key: string, title: string) => Promise<void>
  composerRootChange: (v: string) => void
  composerUserEdit: (v: string) => void
  followUpMulti: boolean
  followUpOptions: readonly string[]
  followUpPicked: Set<string>
  followUpPickedRef: MutableRefObject<Set<string>>
  followUpSourceKey: string | null
  /** The zero-turn action the newest reply offers, or `null`. */
  followUpAction: OfferedAction | null
  /** The labels the newest reply's note tags offer. */
  followUpNotes: readonly string[]
  toggleFollowUpOption: (o: string) => void
  dashCfg: ReturnType<typeof usePageFlags>['dashCfg']
  jevAutoConsented: boolean
  refusedPress: ReturnType<typeof useRefusedPress>['refusedPress']
  setRefusedPress: ReturnType<typeof useRefusedPress>['setRefusedPress']
  send: ReturnType<typeof useComposerSend>['send']
  composerSend: ReturnType<typeof useComposerSend>['composerSend']
  pickModel: (modelName: string) => void
  setProject: (path: string) => Promise<void>
  /** A project pick on this chat is still waiting on its route. */
  projectSwitching: boolean
  switchAgent: (agentName: string, kind?: 'member' | 'template') => Promise<boolean>
  currentSlot: ChatSlot | undefined
  activeFolderName: string
  anchorSessionControl: (rect: DOMRect, trigger?: HTMLElement | null) => void
  openSessionControl: { key: string; slot: string; } | null
  refreshSessionControlStatuses: () => void
  sessionControlKey: string
  sessionControlRect: DOMRect | null
  sessionControls: ResolvedSessionControl[]
  setOpenSessionControl: Dispatch<SetStateAction<{ key: string; slot: string; } | null>>
  activeAgentName: string
  attachmentAnnouncement: { text: string; nonce: number; }
  clampOutOfTokens: (text: string, at: number) => number
  handleAddToContext: (absPath: string, kind: 'file' | 'dir', dropAt?: number | null) => void
  mentionKeyEdit: ReturnType<typeof useFileMentionActions>['mentionKeyEdit']
  optimizerMentionGuard: (draft: string) => (rewrite: string) => boolean
  mentionEditRange: ReturnType<typeof useFileMentionActions>['mentionEditRange']
  removeDirChip: (rel: string) => void
  removeFileChip: (p: string) => void
  replacePendingFiles: (files: string[]) => void
  selectPickedFile: ReturnType<typeof useFileMentionActions>['selectPickedFile']
  followupAddToSession: (item: FollowupItem, index: number) => void
  followupStartInNewChat: (item: FollowupItem, index: number, mode: FollowupStartMode) => Promise<void>
  followupStartInWorktree: (item: FollowupItem, index: number, mode: FollowupStartMode) => Promise<void>
  displayMode: SlotApprovalMode
  _modelPinActive: string
  _modelPinAgent: string
  _modelPinPinned: boolean
  _pinShownModel: string
  _slotProject: string
  defaultEffort: string
  effectiveEffort: string
  /** The slot's level when this model does not offer it (`''` otherwise). */
  effortNotOffered: string
  effortLevelsOverride: string[] | undefined
  effortSupported: boolean
  /** The picker says effort does not apply on `auto` (#11546). */
  effortAutoNote?: boolean
  /** The active slot's ultracode switch, from its selection-capabilities read. */
  ultracode?: boolean
  /** The active slot's Fast mode switch (the read's `fast` field). */
  fastMode?: boolean
  /** Why that switch cannot be turned on (the read's `fast_unavailable` field). */
  fastUnavailable?: string
  /** The active slot's Auto mode switch (the read's `auto_mode` field). */
  autoMode?: boolean
  /** The active slot's KAS approve-for-me (the read's `approve_for_me` field). */
  approveForMe?: boolean
  modelMarker: 'auto' | 'default' | 'agent' | null
  pinModelToAgentMut: ReturnType<typeof useComposerChips>['pinModelToAgentMut']
  projectBranch: string
  projectGit: ReturnType<typeof useComposerChips>['projectGit']
  projectGitError: boolean
  shownModel: string
  cardOwnsRecovery: boolean
  resumeAfterSignIn: boolean
  continuable: boolean
  continuing: boolean
  handleContinue: () => void
  interrupted: boolean
  dockGutter: number
  dockRef: (el: HTMLDivElement | null) => void
  endQuoteFlight: () => void
  flyingQuote: QuoteFlight | null
  inputAreaRef: RefObject<HTMLDivElement>
  isAtBottom: boolean
  answerQuestionCard: (text: string) => void
  handleCancelQueued: (queueId: string) => void
  handleCancelAllQueued: QueuedMessageActions['onCancelAll']
  handleEditQueued: (queueId: string, content: string) => void
  handleEditOpenQueued: (queueId: string, open: boolean) => void
  handleInterruptQueued: (queueId: string) => void
  handleReorderQueued: (queueId: string, direction: 'next' | 'later') => void
  keepQuestionAnswer: (text: string, questions?: { question: string; }[]) => void
  queuedMessages: ChatMessage[]
  queuePendingIds: ReadonlySet<string>
  steer: (opts?: { auto?: boolean; text?: string; }) => void
  stopTurn: () => void
  systemDeliveryCount: number
  handleEditLastRequest: () => void
  composerOptimizing: boolean
  handleOptimizingChange: (optimizing: boolean) => void
  memorySwitching: boolean
  showComposerMemoryChip: boolean
  switchMemoryMode: (newMode: MemoryMode) => Promise<void>
  composerAbove: JSX.Element
  /** Someone else typing in this shared session: the composer is read-only. */
  typingLock?: ComposerTypingLock | null
  composerPresence?: JSX.Element
  composerSessionControls: ReturnType<typeof useSessionControlChips>
  /** The Crew Mode chip (crewModeSwitch): offered on this chat, and its switch on. */
  crewModeOffered: boolean
  /** A plain chat that already has messages: the same chip sits right of the
   *  permission button and turns this chat into a conductor mode chat, one way. */
  crewModeMidChatOffered?: boolean
  turnOnCrewMode: () => void | Promise<boolean>
  /** Set only while Crew Mode is on and no message is sent yet: the composer's
   *  Crew Mode mark is then a toggle that turns it off. */
  turnOffCrewMode?: () => void
  /** The Crew Mode switch is in flight for this chat (crewModeSwitch): the
   *  composer is held, its reason as placeholder, like a memory-mode switch. */
  crewModeSwitching?: 'on' | 'off' | null
  /** A conductor session (Crew Mode): the composer offers no agent picker, since
   *  the conductor is chosen by Crew Mode itself. Workspace and model stay. Not
   *  set on a chat that keeps its picker while its conductor is also the default
   *  agent (`conductorDefaultPicker`). */
  agentPickerHidden?: boolean
  /** A conductor mode chat that keeps its agent picker (ChatPage's
   *  `leaveCrewModeTo`): the bolt stays, before the picker. */
  agentPickerKept?: boolean
  /** Conductor mode is on and no message is sent yet: the chip row stays
   *  with the chip pressed (a toggle), the memory chip is held, and the agent
   *  slot shows nothing. */
  crewChipPressed?: boolean
  /** The gateway refuses any agent switch of this chat (a conductor mode chat with
   *  a message, `crew_mode_locked`) in a build without conductor mode (LTS): no
   *  agent picker, and no conductor mode mark either. */
  agentSwitchLocked?: boolean
  /** The main pane holds a Crew Mode worker: the composer is that worker's steer
   *  composer. It looks like the conductor's normal composer; a running turn
   *  takes the text as a steer rather than queueing it. The worker's title. */
  steerWorker?: string
  /** The steered worker's Crew Mode root (its `crew_root`). Its approvals are
   *  decided on that root's card, and with the root closed the composer is off. */
  steerWorkerRoot?: string
  /** The top-down chat layout: this dock floats over the TOP edge of the
   *  transcript scroller instead of the bottom, so the jump pill hangs under
   *  it pointing up and the agent and model pickers open downward. */
  topDown?: boolean
  /** Top-down layout only: the dock root's `top`, in px (the page's overlay
   *  title band, which the scroller's top padding also pays). */
  dockTop?: number
}

/**
 * The floating composer dock and its contents. In the bottom layout it follows
 * the scroller. In the top-down layout its zero-height keyed slot precedes the
 * scroller for focus and paints last through flex order. The dock contains the
 * jump pill, status stack, queued messages, flying quote, input area, composer,
 * and the composer toolbar popovers.
 *
 * Its body is not re-indented: `ChatPage.statusStackLayering.test.tsx` finds the status stack's end by its closing tag's depth (14 spaces).
 */
export default function ComposerDockView({
  embedded, forkUnavailable = false, mode, activeSlot, connected, dispatch, navigate, provider, activityOpen, composerBusy, contextPct, contextTokens, knowledgeFetch, messages, pendingFollowup,
  pendingQuestion, projectLocked, restoredQuestionNotice, sentMessages, slotRunning, slotStopping, composerDraft, historySuggestions, showHistorySuggestions, closeSidePanel, chatConfig, agentDropdown,
  agentDropdownRef, agentFilter, agentInputRef, defaultAgent, defaultAgentFailed, effectiveAgents, filteredAgents, installedAgents, setAgentDropdown, setAgentFilter, toggleDefaultAgent,
  codexPairModels, filteredModels, hiddenModelsQ, ownModelsFailed, ownModelsFetching, retryOwnModels, modelsBackend, jevRouteOn, modelDropdown, modelDropdownRef, modelFilter, modelInputRef, modelPickerConfigured, modelPickerReturnsFocusRef, setModelDropdown,
  setModelFilter, onAgentListKeyDown, onModelListKeyDown, anchorModelBtn, modelBtnRect, messageQuote, onJumpToQuote, applyAutomationChange, automation, automationCreationReady, automationOpen,
  automationSnapshotFailed, setAutomationOpen, prefillHint, setPrefillHint, pasteSlice, pendingFiles, pendingSessions, resizedInfo, unstageSessionRef, uploading, agentBtnRect, anchorAgentBtn,
  projectPickerOpen, setProjectPickerOpen, anchorProjectBtn, projectBtnRect, pendingDirs, composerRef, composerVoiceOptions, isMac, composerUploadFiles, dropTargetProps, handleCapture,
  handleFileOpen, handleOptimizeResult, tabsCtl, sendHeld, composerBandRef, scrollBottom, handleResumeSession, composerRootChange, composerUserEdit, followUpMulti,
  followUpOptions, followUpPicked, followUpPickedRef, followUpSourceKey, followUpAction, followUpNotes, toggleFollowUpOption, dashCfg, jevAutoConsented, refusedPress, setRefusedPress, send, composerSend, pickModel, setProject, projectSwitching, switchAgent,
  currentSlot, activeFolderName, anchorSessionControl, openSessionControl, refreshSessionControlStatuses, sessionControlKey, sessionControlRect, sessionControls, setOpenSessionControl,
  activeAgentName, attachmentAnnouncement, clampOutOfTokens, handleAddToContext, mentionKeyEdit, optimizerMentionGuard, mentionEditRange, removeDirChip, removeFileChip, replacePendingFiles, selectPickedFile, followupAddToSession,
  followupStartInNewChat, followupStartInWorktree, displayMode, _modelPinActive, _modelPinAgent, _modelPinPinned, _pinShownModel, _slotProject, defaultEffort, effectiveEffort, effortNotOffered, effortLevelsOverride,
  effortSupported, effortAutoNote = false, ultracode, fastMode, fastUnavailable, autoMode, approveForMe, modelMarker, pinModelToAgentMut, projectBranch, projectGit, projectGitError, shownModel, cardOwnsRecovery, resumeAfterSignIn, continuable, continuing, handleContinue, interrupted, dockGutter, dockRef,
  endQuoteFlight, flyingQuote, inputAreaRef, isAtBottom, answerQuestionCard, handleCancelQueued, handleCancelAllQueued, handleEditQueued, handleEditOpenQueued, handleInterruptQueued, handleReorderQueued, keepQuestionAnswer, queuedMessages,
  queuePendingIds, steer, stopTurn, systemDeliveryCount, handleEditLastRequest, composerOptimizing, handleOptimizingChange, memorySwitching, showComposerMemoryChip, switchMemoryMode, composerAbove, typingLock, composerPresence,
  composerSessionControls, crewModeOffered, crewModeMidChatOffered = false, turnOnCrewMode, turnOffCrewMode, crewModeSwitching = null, agentPickerHidden = false, agentPickerKept = false, crewChipPressed = false, agentSwitchLocked = false, steerWorker, steerWorkerRoot = '', topDown = false, dockTop = 0,
}: ComposerDockViewProps) {
  // A chat on a Session Environment runs in its workspace; see ChatPane.
  const runsHere = useSlotRunsHere(currentSlot && currentSlot.executor !== 'remote' ? currentSlot.key : null)
  const crewModeNoteId = useId()
  // A note chip's pick spends the whole offer, as a sent reply does.
  const noteChips = useNoteChips(activeSlot, followUpSourceKey)
  const shownFollowUpOptions = useShownFollowUps(noteChips.spent ? NO_OPTIONS : followUpOptions)
  const shownFollowUpNotes = useShownFollowUps(noteChips.spent ? NO_OPTIONS : followUpNotes)
  // "Send follow-ups with one click": browser-local, off unless stored as '1'
  // (followupStartSends.ts). The card renders its footer and its Start mode
  // from this one value.
  const [followupStartSends] = usePersistedBool(FOLLOWUP_START_SENDS_KEY, false)
  // App composer actions: rows in "+" whose apps insert plain text.
  const composerActions = useComposerActionItems()
  // A queued turn opens without the composer going idle; the staged-pick badge
  // re-takes its start project from this (#20350).
  const projectTurnKey = useMemo(() => stagedProjectTurnKey(messages), [messages])
  // Someone else holds the typing lock: no dictation may start into the draft.
  const voiceOptions = useMemo(
    () => (typingLock ? { ...composerVoiceOptions, startBlocked: true } : composerVoiceOptions),
    [typingLock, composerVoiceOptions],
  )
  // Disabled while a reply runs (the agent switch refuses mid-turn): the
  // composer's own turn state, which a send sets at once, as well as the listed
  // slot's, which follows the server.
  const crewModeBusy = slotRunning || !!currentSlot?.running
  // A Crew Mode worker's composer (edge review R2, owner decisions): its tool
  // approvals are decided only on the conductor's card, so it shows none of its
  // own; with the conductor closed it does not send until the person reopens it.
  const crewWorkerView = steerWorker !== undefined && !!steerWorkerRoot
  const { rootClosed: steerRootClosedRaw } = useCrewRoot(crewWorkerView ? steerWorkerRoot : '')
  const steerRootClosed = crewWorkerView && steerRootClosedRaw
  // A worker's steer is refused past the steer route's limit BEFORE the draft is
  // cleared, so an over-long paste stays in the box with the reason beside it.
  const [steerTooLong, setSteerTooLong] = useState(false)
  // The configured list is short because kiro-cli's own login is missing: the
  // picker says so and signs kiro-cli in through the Terminal panel. The flag
  // speaks only for the configured list, never a harness's own (`modelsBackend`).
  const kiroCliSignedOut = useModelsAuthRequired(provider.id) && modelsBackend === undefined
  const kiroCliSignIn = useKiroCliSignInInTerminal()
  // An embedded chat has no dock to run it in, and a chat that is not known to
  // run here refuses a local run: those copy the command instead.
  const kiroCliCanRun = useKiroCliCanRunHere(!embedded && currentSlot?.executor !== 'remote' ? runsHere : false)
  const steerFits = (text?: string): boolean => {
    if (steerWorker === undefined) return true
    const fits = (text ?? composerDraft.get()).length <= CREW_STEER_MAX_CHARS
    setSteerTooLong(!fits)
    return fits
  }
  // The chip's hint as a visible line, named by its `aria-describedby`, so a
  // keyboard, a screen reader and a touch reader all reach it, not only a mouse
  // hovering the title. It says, while a reply runs, when the chip works again.
  const crewModeNote = crewModeOffered && crewModeBusy ? i18nT('components.crewMode.chip_hint_busy') : null
  // Top-down, the card box above the composer scrolls at the dock's cap: the
  // mark makes its scrollbar a hit target while it overflows.
  const precardsRef = useDockOverflowMark(topDown)
  return (
    <>
            {/* Composer dock. Floats over the bottom of the transcript scroller
                instead of sitting under it in the flex column, so the scroller
                runs the full height of the pane and the conversation scrolls
                UNDER the glass (iOS toolbar layout). The scroller pays for the
                covered strip with `paddingBottom: dockH + DOCK_CLEARANCE_PX`,
                measured from this box by `dockRef`. No z-index here on purpose:
                a positioned box with `z-index: auto` forms no stacking context,
                so SubagentProgressBar's wave chip keeps its `z-[46]` against
                the theme-experience overlays it was lifted to clear. In the
                bottom layout the dock paints over the scroller because it
                follows the scroller in DOM order. `pointer-events-none` on the
                root, restored on the
                CHILDREN of the two wrapper boxes (`dock-inert`, index.css) —
                each child is its own 900px column, so the two wrappers, which
                span the pane, never catch a wheel of their own — then the empty
                width either side of the column lets wheel and touch reach the
                transcript underneath, as the strip beside an iOS toolbar does.
                `right: dockGutter` keeps the scrollbar column clear (above).
                Top-down layout: the same box precedes the transcript in DOM
                order, so Tab reaches the composer before transcript controls.
                A zero-height flex slot with `order-last` gives the absolute
                dock the same post-scroller paint order as the bottom dock
                without making a stacking context. The box floats over the scroller's TOP edge at
                `top: dockTop` (the title band), the scroller pays the
                covered strip as top padding, and the jump pill hangs under
                the box pointing up. There the box is also a marked top
                overlay (`TOP_OVERLAY_ATTR`), so the browser card's header
                clearance and frame fit measure its bottom edge. The bottom
                dock carries no marker. Top-down, the box grows downward past
                the pane's bottom edge unless capped, so it is a flex column
                limited to the height left under `dockTop`. An overflow comes
                out of the status stack first, then out of the cards above the
                composer (`composer-precards`, which scrolls), and never out of
                the composer row (`shrink-0`). Flex shrinks items in proportion
                to flex-shrink times base size, and the input area's flex
                minimum is 0 there, so the stack's `shrink-[1000]` weight is
                what makes it reach 0 before the input area gives up height. */}
            <div ref={dockRef} className={topDown ? 'absolute left-0 flex flex-col pointer-events-none' : 'absolute left-0 bottom-0 pointer-events-none'} style={topDown ? { right: dockGutter, top: dockTop, maxHeight: topDownDockMaxHeight(dockTop) } : { right: dockGutter }} data-testid="composer-dock-root" {...{ [SELECTION_INERT_ATTR]: '' }} data-scroll-peek-stop="" {...(topDown ? { [TOP_OVERLAY_ATTR]: TOP_OVERLAY_GROWS } : null)}>
              {!topDown && <JumpToBottomButton visible={!isAtBottom && messages.length > 0} onClick={() => scrollBottom(true)} />}
              {topDown && <JumpToBottomButton direction="up" visible={!isAtBottom && messages.length > 0} onClick={() => scrollBottom(true)} />}
              {/* On a phone ThemeExperienceLayer portals its sound mute toggle
                  here: right of the centred jump button, above the dock's top
                  edge, so it rises with the dock and never lands on send/stop.
                  Like the wave chip above, its z-index (THEME_MUTE_SLOT_Z)
                  competes in the shell's stacking context, above a pointer-
                  interactive theme overlay, so the toggle stays tappable. */}
              <div ref={registerThemeMuteSlot} className="absolute -top-12 right-4 pointer-events-none" style={{ zIndex: THEME_MUTE_SLOT_Z }} data-testid="theme-mute-slot" />
              {/* Status chrome never claims more than half the pane. The dock
                  is anchored to the pane's bottom edge and grows upward, so an
                  opening keyboard — which shrinks the layout viewport — would
                  let an uncapped stack rise into the title band at the top of
                  the pane and cover the rename editor. Capping makes the stack
                  yield first.
                  `svh` not `%` (a percentage resolves against this wrapper's own
                  content-derived height, so it computes to none) and not `vh`
                  (which over-measures a phone showing its URL bar). Scoped to
                  the bars: FlyingQuote, the composer and the `absolute -top-10`
                  scroll-to-bottom button must all stay outside the scroll box.
                  `pb-[11px] mb-[-11px]` cancels QueueStack's OVERLAP: its -11px
                  fuse margin is what pulls the queue card into the composer, and
                  a scroll container turns that overhang into permanent internal
                  overflow (measured: scrollHeight-clientHeight == 11 with a
                  collapsed queue at any height, so a thumb showed and the card's
                  bottom 11px clipped). The padding lands the child's margin edge
                  exactly on the padding box, and the equal negative margin keeps
                  the wrapper's contribution to the column unchanged, so the seam
                  still fuses. Layout-neutral when the queue is empty: the pair
                  cancels. */}
              <div ref={composerBandRef} className={topDown ? 'max-h-[50svh] overflow-y-auto overscroll-contain pb-[11px] mb-[-11px] dock-inert shrink-[1000]' : 'max-h-[50svh] overflow-y-auto overscroll-contain pb-[11px] mb-[-11px] dock-inert'} data-testid="composer-status-stack">
              {/* The Kiro sign-in, before a send fails for the lack of one: the
                  gateway decides when a new chat needs it, and the flow inside
                  is the same one Settings renders. In this capped stack so the
                  Company SSO form stays scrollable on a short phone pane. */}
              <KiroSignInPrompt />
              {/* Topmost, furthest from the composer: it is about the session's
                  setup, not about the work in hand, and is gone once every MCP
                  server has connected. */}
              <McpLoadingBar slot={activeSlot} />
              {/* Not gated on activityOpen (unlike the two bars below): the
                  activity sidebar has no TODO view, so hiding it there would
                  lose the information rather than de-duplicate it. */}
              {/* How long the running turn has taken, beside the step pill below it. */}
              <TurnClock slot={activeSlot} />
              <TaskProgressBar slot={activeSlot} />
              {/* De-duplicate ONLY against the matching sidebar tab (#728): each
                  bar is redundant when the activity sidebar is actually SHOWING
                  its own view (Subagents / Workflows), but on any OTHER tab
                  (Files, Changes, Logs, Artifacts) hiding it would lose the live
                  roster entirely. The condition reads the panel's open state
                  and the live panel tab (`tabsCtl`), NOT the Redux
                  `activityTab`, which only tracks programmatic openActivityToTab
                  calls and goes stale when the user clicks a tab in the panel. */}
              {!(activityOpen && tabsCtl.tabs.find(t => t.id === tabsCtl.activeId)?.kind === 'subagents') && <SubagentProgressBar slot={activeSlot} />}
              {!(activityOpen && tabsCtl.tabs.find(t => t.id === tabsCtl.activeId)?.kind === 'workflows') && <WorkflowProgressBar slot={activeSlot} />}
              <SubagentDeliveryProgress count={systemDeliveryCount} />
              <QueueStack key={activeSlot} messages={queuedMessages} onCancel={handleCancelQueued} onCancelAll={handleCancelAllQueued} onInterrupt={handleInterruptQueued} onEdit={handleEditQueued} onEditOpen={handleEditOpenQueued} onReorder={handleReorderQueued} pendingIds={queuePendingIds} fuseBelow={shownFollowUpOptions.length === 0 && !knowledgeFetch.pendingKnowledge} />
              </div>
              {flyingQuote && <FlyingQuote text={flyingQuote.text} from={flyingQuote.from} targetRef={inputAreaRef} onComplete={endQuoteFlight} />}
              <div ref={inputAreaRef} className={topDown ? 'relative z-10 dock-inert flex flex-col min-h-0' : 'relative z-10 dock-inert'}>
              {/* The cards above the composer. Top-down, this box is the part
                  of the input area that shrinks and scrolls when the dock is
                  at its cap, and it is `dock-inert` like its parent, so the
                  empty width beside the card column still reaches the
                  transcript. In the bottom layout it is `contents`: it makes
                  no box, and the cards lay out as direct children of the input
                  area. One element in both layouts, so a layout change does
                  not remount the cards. The history popup below is `absolute`
                  against the input area, so this box's overflow does not clip
                  it. */}
              <div ref={precardsRef} className={topDown ? 'min-h-0 overflow-y-auto overscroll-contain dock-inert' : 'contents'} data-testid="composer-precards">
              {/* The refused-press answer sits directly above the composer,
                  adjacent to the message-footer controls that raised it, so the
                  press cannot fail silently. Shares the chat column's own
                  container recipe (the page gutter + the theme content width)
                  rather than capping itself: a narrower centred box reads as
                  belonging to neither the transcript above nor the input below.

                  The title names the refused action. Without it the notice
                  reads as a generic error rather than "this is the answer to
                  the button you just pressed" — a first-time reader then
                  concludes the click did nothing and presses again.

                  On the dock's glass at the `thick` step, like the Read aloud
                  bar: the notice's own translucent tint lets the transcript
                  scrolling under the dock show through it. `nested`: the glass
                  frames it, so it draws no box of its own; its top rule and
                  padding are the pane's top edge. */}
              {refusedPress && (
                <div
                  className="px-4 mb-1.5 mx-auto w-full"
                  style={{ maxWidth: 'var(--mc-content-width, 900px)' }}
                  data-testid="refused-press-error"
                  {...GUIDE_KEEP_CLEAR}
                >
                  <Glass variant="chip" thickness="thick" radius={8} className="glass-danger px-3 pb-2.5">
                    <ErrorNotice
                      nested
                      title={i18nT(REFUSED_PRESS_TITLE_KEYS[refusedPress.action])}
                      message={refusedPress.message}
                      onDismiss={() => setRefusedPress(null)}
                      // Hand-off on. The composer beneath holds a live draft, but it
                      // is persisted per slot on every keystroke and on slot switch
                      // (the setDraft effects above), and an in-chat hand-off opens
                      // a FRESH slot without navigating away — so the draft survives.
                      askAgent
                    />
                  </Glass>
                </div>
              )}
              {showHistorySuggestions && (
                <div className={`absolute left-0 right-0 ${topDown ? 'top-full mt-1' : 'bottom-full mb-1'} mx-auto w-full max-w-[760px] border border-border rounded-lg bg-card overflow-hidden animate-scale-in z-50 shadow-lg flex flex-col max-h-[min(300px,40vh)]`}>
                  <div className="px-3.5 py-2.5 border-b border-border shrink-0">
                    <span className="text-[12px] font-semibold text-muted tracking-[.02em]">{i18nT('pages.chatPage.continue_a_previous_chat')}</span>
                  </div>
                  <div className="overflow-y-auto flex-1 min-h-0" role="listbox" aria-label={i18nT('pages.chatPage.previous_chats')}>
                    {historySuggestions.map((s) => (
                      <div
                        key={s.key}
                        role="option"
                        tabIndex={0}
                        aria-selected={false}
                        className="w-full text-left px-3.5 py-2.5 flex items-center gap-3 cursor-pointer transition-all border-b border-border last:border-0 hover:bg-bg-hover"
                        onMouseDown={(e) => { e.preventDefault(); handleResumeSession(s.key, s.title || s.key) }}
                        onKeyDown={(e) => { if (e.key === 'Enter') handleResumeSession(s.key, s.title || s.key) }}
                      >
                        <div className="flex-1 min-w-0">
                          <div className="font-mono text-[13px] text-text truncate">{sessionDisplayTitle(s)}</div>
                          {/* An untitled row's name does not say which session it is, so its
                              key leads the second line: two untitled rows stay distinct, and a
                              query typed as part of a key shows why the row matched. */}
                          {(isUntitledSession(s) || s.created) && (
                            <div className="text-[11px] text-muted font-mono mt-0.5 truncate">
                              {[isUntitledSession(s) ? s.key : '', s.created ? fmtDateFields(s.created, { year: 'numeric', month: 'short', day: 'numeric' }) : ''].filter(Boolean).join(' · ')}
                            </div>
                          )}
                        </div>
                        <Undo2 size={14} className="text-accent shrink-0" />
                      </div>
                    ))}
                  </div>
                  <div className="px-3.5 py-2 border-t border-border flex justify-end shrink-0">
                    <span className="text-[11px] text-muted-strong">{i18nT('pages.chatPage.esc_to_dismiss')}</span>
                  </div>
                </div>
              )}
              {knowledgeFetch.results.length > 0 || knowledgeFetch.loading || knowledgeFetch.error ? (
                <KnowledgePicker
                  results={knowledgeFetch.results}
                  query={knowledgeFetch.query}
                  loading={knowledgeFetch.loading}
                  error={knowledgeFetch.error}
                  onRetry={knowledgeFetch.retrySearch}
                  onInject={(selected) => {
                    knowledgeFetch.inject(selected)
                  }}
                  onSkip={() => knowledgeFetch.clearResults()}
                />
              ) : null}
              {(pendingQuestion || restoredQuestionNotice) && (
                <div className="px-4 pb-2 mx-auto w-full" style={{ maxWidth: 'var(--mc-content-width, 900px)' }} data-testid="composer-question-card" data-question-slot={activeSlot ?? undefined}>
                  <PendingQuestionCard
                    slotKey={activeSlot}
                    onFallbackSend={keepQuestionAnswer}
                    onDirectSend={answerQuestionCard}
                  />
                </div>
              )}
              {pendingFollowup && activeSlot && (
                <div className="px-4 pb-2 mx-auto w-full" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
                  <FollowUpCard
                    items={pendingFollowup.items}
                    projectDir={currentSlot?.project || undefined}
                    projectIsRepo={projectGitError ? undefined : projectGit?.repo}
                    enclosingRepoRoot={enclosingRepoRootOf(projectGit, projectGitError)}
                    onAddToSession={followupAddToSession}
                    onStartInWorktree={followupStartInWorktree}
                    onStartInNewChat={followupStartInNewChat}
                    startSends={followupStartSends}
                    onSkip={(index) => dispatch(dismissFollowupItem({ slot: activeSlot, index, ts: pendingFollowup.ts }))}
                  />
                </div>
              )}
              {(showComposerMemoryChip || crewChipPressed) && (
                // No backdrop: the chip is glass and whatever scrolls under it is meant to show.
                // `w-fit`, not a full-width flex row: the box is a `dock-inert` child, so
                // it catches input, and it should be no wider than the chips it holds.
                // The Crew Mode chip sits right of the memory chip, on the welcome state
                // only. Once Crew Mode is chosen the parent stops offering both chips,
                // so this row leaves with them; turned off before the first message,
                // they come back.
                // The row wraps, so on a phone the chip's note drops under the chip
                // instead of overlapping it.
                <div className="relative z-10 mx-auto w-fit max-w-full px-4 pt-2 pb-2 flex flex-wrap items-center justify-center gap-x-2 gap-y-1" data-testid="composer-memory-chip">
                  <MemoryModeChip memoryMode={currentSlot?.memory_mode ?? 'persistent'} onSwitchMode={switchMemoryMode} switching={memorySwitching} disabled={composerOptimizing} openBelow={topDown} />
                  {(crewModeOffered || crewChipPressed) && (
                    // Busy while a reply runs; disabled while a memory-mode switch is
                    // replacing this session.
                    // Rendered in place: no shared layout id, so it never slides in on
                    // mount or on a session switch; pressed, it stays where it is.
                    <CrewModeChip onTurnOn={turnOnCrewMode} pressed={crewChipPressed} onTurnOff={turnOffCrewMode} busy={crewModeBusy} disabled={memorySwitching || !!crewModeSwitching} describedBy={crewModeNote ? crewModeNoteId : undefined} />
                  )}
                  {crewModeNote && (
                    <span id={crewModeNoteId} data-testid="crew-mode-note" className="text-[12px] text-muted text-center">
                      {crewModeNote}
                    </span>
                  )}
                </div>
              )}
              {/* Announces why the composer is locked; in every session, as the user may move on mid-switch. */}
              <span role="status" className="sr-only" data-testid="memory-switch-status">{memorySwitching ? i18nT('components.welcomeView.switching_memory_mode') : ''}</span>
              {/* A Crew Mode conductor's workers' tool approvals, the one thing it
                  cannot answer, stacked above its composer. */}
              {/* The Crew tab's Needs your input shows the same cards, compact. */}
              {crewModeRoot(currentSlot) && activeSlot && <CrewApprovalCards root={activeSlot} />}
              </div>
              {/* A crew member's composer is the conductor's normal composer: no
                  frame, header or hint. What it does differs only in delivery: a
                  send is a person steer, and a running turn takes it as a steer.
                  Top-down, this row keeps its full height at the dock's cap. */}
              <div className={topDown ? 'shrink-0' : undefined} data-testid={steerWorker !== undefined ? 'crew-steer-composer' : undefined}>
              {/* The gate lines sit on the composer's own column (its px-4 and
                  content width), now that no ring frames them. */}
              {activeSlot && (
                <div className="px-4 mx-auto w-full" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
                  {crewWorkerView ? (
                    <CrewWorkerComposerGate root={steerWorkerRoot} worker={activeSlot} workerTitle={steerWorker ?? ''}
                      waitingForApproval={!!currentSlot?.pending_approval} />
                  ) : (
                    // Without the gate (a build without conductor mode, LTS) a send the server
                    // still took as a steer can come back unrecorded: say so here.
                    <CrewSteerUnrecordedNotice worker={activeSlot}
                      workerTitle={currentSlot ? sessionDisplayTitle(currentSlot) : ''} />
                  )}
                </div>
              )}
              <Composer
                ref={composerRef}
                slotKey={activeSlot}
                draft={composerDraft}
                onChange={composerRootChange}
                voice={voiceOptions}
                pastes={pasteSlice}
              >
              <StableChatInput
              aboveComposer={composerAbove}
              hiddenCommands={forkUnavailable ? FORK_HIDDEN : undefined}
              // StableChatInput carries the root's draft snapshot to the memoized editor.
              // `composerUserEdit` is what ChatInput calls for the user's own edits
              // (typing, paste, undo, picker inserts), never for a parent-driven
              // seed -- so it is the signal that arms the prefill hint's expiry.
              onChange={composerUserEdit}
              // A refused send leaves the draft in the box, so it reports "not
              // confirmed" and a restored stash entry is kept.
              onSend={() => (!steerRootClosed && steerFits() ? composerSend() : Promise.resolve(false))}
              terminalCommands={activeSlot && !currentSlot ? 'pending'
                : currentSlot?.executor === 'remote' || runsHere === false ? 'remote'
                  : currentSlot && runsHere === undefined ? 'pending' : 'local'}
              canSteer={composerBusy}
              onSteer={opts => (!steerRootClosed && steerFits(opts?.text) ? steer(opts) : Promise.resolve(false))}
              // AND a turn actually running. `composerBusy` is also true when only
              // background sub-agents are working, and there is no turn to decide
              // ABOUT in that state: the send starts a fresh turn and the point
              // never runs, so offering the mode there would promise a decision
              // nothing makes.
              jevAutoAvailable={jevAutoConsented && !!slotRunning}
              onFollowUpSend={(text?: string) => { if (!steerRootClosed) send(text) }}
              // Streaming, compaction and stopping keep the input interactive (api_chat queues on slot.running and stop preserves the
              typingLock={typingLock}
              presence={composerPresence}
              // queue, so Enter queues a follow-up during the stop window). A memory-mode switch locks it, the reason as placeholder; a
              // worker of a closed conductor too, its reason said once by the gate's line above the composer. The Crew Mode
              // switch locks it the same way for its one round-trip: a send that reached the server first would start the
              // turn on the agent the chat is leaving and the switch would be refused, so the draft waits in the box.
              disabled={memorySwitching || !!crewModeSwitching || steerRootClosed}
              // A crew member's box names its target and what a send does, so it
              // never reads as a plain chat with the conductor's own agent.
              placeholder={steerWorker !== undefined ? i18nT('components.crewMode.steer_placeholder', { name: steerWorker }) : undefined}
              lockedPlaceholder={memorySwitching ? i18nT('components.welcomeView.switching_memory_mode')
                : crewModeSwitching ? i18nT(crewModeSwitching === 'on' ? 'components.crewMode.switching_on' : 'components.crewMode.switching_off')
                  : steerRootClosed ? '' : undefined}
              // A worker's approval band (Allow once / Trust / Reject) is not drawn:
              // the conductor's approval card is the one place it is decided.
              slotApprovalChrome={crewApprovalDecidableHere({ crew_root: crewWorkerView ? steerWorkerRoot : '' }, 'worker_main_pane')}
              // A worker's composer: a running turn takes the text as a steer
              // (no queue choice to make). The placeholder stays the normal one.
              {...(steerWorker !== undefined ? { busyMode: 'steer-only' as const } : {})}
              autoFocusKey={activeSlot}
              prefillHint={prefillHint}
              onDismissHint={() => setPrefillHint(false)}
              onScreenshot={handleCapture}
              onUploadFiles={composerUploadFiles}
              /* The active slot's uploads in flight, whichever host started
                 them, each a chip with its own cancel. */
              uploadSlot={activeSlot}
              /* The one collapsible composer. Opt-in rather than default so the
                 shared preference key and the window-level expand event stay
                 correct by construction -- see ChatInput's `collapsible` prop. */
              collapsible
              /* `uploading` clears when the FIRST of several producers settles; the counted hold keeps the spinner and cancel control up until the last one does. */
              uploading={uploading || sendHeld}
              holdSend={sendHeld}
              pendingFiles={pendingFiles}
              pendingDirs={pendingDirs}
              resizedInfo={resizedInfo}
              onRemoveFile={removeFileChip}
              onPendingFilesChange={replacePendingFiles}
              onRemoveDir={removeDirChip}
              attachmentAnnouncement={attachmentAnnouncement}
              pendingSessions={pendingSessions}
              pendingQuote={messageQuote.pendingQuote}
              onRemoveQuote={messageQuote.clearQuote}
              onJumpToQuote={onJumpToQuote}
              onRemoveSessionRef={unstageSessionRef}
              onFileSelect={selectPickedFile}
              onFileOpen={handleFileOpen}
              // A tree row dropped on the composer is "Add to chat" by drag.
              onTreeEntryDrop={handleAddToContext}
              clampDropOffset={clampOutOfTokens}
              onMentionKey={mentionKeyEdit}
              optimizerMentionGuard={optimizerMentionGuard}
              mentionEditRange={mentionEditRange}
              project={currentSlot?.project || ''}
              turnProject={currentSlot?.turn_project}
              turnProjectFallback={currentSlot?.turn_project_fallback}
              projectBranch={projectBranch}
              projectDetached={!projectGitError && !!projectGit?.detached}
              isMac={isMac}
              onDrop={dropTargetProps.onDrop}
              onDragOver={dropTargetProps.onDragOver}
              onDragLeave={dropTargetProps.onDragLeave}
              agentName={activeAgentName}
              // The chip shows the inherited-default marker; `agentName` stays
              // the raw resolved alias for the skills query and switch title.
              // Uses the SLOT's stored agent (not `activeAgentName`, which has
              // already collapsed empty->default) so an agent-less slot reads
              // `<default> · default` and a pinned one reads the bare alias (#8770).
              agentLabel={agentOrDefaultLabel(currentSlot?.agent, defaultAgent, currentSlot?.agent_kind)}
              agentIsInheritedDefault={!currentSlot?.agent && !!defaultAgent}
              // Read from the same rows the picker lists, so the chip marks a
              // session exactly when the picker shows a same-name pair.
              agentMemory={sessionMemoryTag(currentSlot?.agent, currentSlot?.agent_kind, defaultAgent, effectiveAgents)}
              agentSource={effectiveAgents.find(a => a.name === activeAgentName)?.source}
              modelName={shownModel}
              modelIsInheritedDefault={modelMarker === 'default'}
              modelIsAutoChosen={modelMarker === 'auto'}
              modelIsAgentSet={modelMarker === 'agent'}
              // The turn's model is Jev's to pick exactly when the routing gate
              // says so: the slot names no model, and the preview is on. Reads the
              // slot's RAW model, not `shownModel` -- that one substitutes the
              // served id for an inheriting slot, so it is almost never `auto` and
              // would hide every routed turn. Same `jevRouteOn` the picker's row is
              // drawn from, so chip, menu and gate cannot disagree.
              modelIsJevRouted={jevRouteOn && isUnpinnedModel(currentSlot?.model)}
              harnessBackend={modelsBackend}
              // The conductor mode bolt, in place of the agent picker or before a
              // kept one. On a crew member that is not itself a conductor its tip
              // names the role, Worker, so it does not read as a conductor.
              agentBadge={crewChipPressed ? undefined
                : agentPickerHidden || agentPickerKept ? <CrewModeComposerChip />
                : steerWorker !== undefined ? <CrewModeComposerChip worker /> : undefined}
              onAgentClick={provider.capabilities.agentTemplates && !agentPickerHidden && !agentSwitchLocked && steerWorker === undefined ? (rect, trigger) => { anchorAgentBtn(rect, trigger); setAgentDropdown(!agentDropdown) } : undefined}
              onModelClick={(rect, trigger, composerHadFocus) => {
                modelPickerReturnsFocusRef.current = !!composerHadFocus
                anchorModelBtn(rect, trigger); setModelDropdown(!modelDropdown)
              }}
              onProjectClick={(rect, trigger) => {
                anchorProjectBtn(rect, trigger)
                setProjectPickerOpen(o => !o)
              }}
              // The top-down dock sits at the top of the window: the composer's
              // own popups open downward there, like the pickers below.
              openBelow={topDown}
              sessionControls={composerSessionControls}
              composerActions={composerActions}
              onSessionControlClick={(key, rect, trigger) => {
                anchorSessionControl(rect, trigger)
                // Two independent setState calls, not one updater with a side
                // effect: React may run an updater twice (StrictMode does in
                // dev), which would bump the refresh token twice per toggle and
                // fire a redundant status poll.
                if (openSessionControl?.key === key) {
                  setOpenSessionControl(null)
                  refreshSessionControlStatuses()
                } else {
                  // Capture the slot the control is opened in: the host render
                  // is gated on it still matching activeSlot, so a chat switch
                  // can never mount the control against the next session.
                  setOpenSessionControl({ key, slot: activeSlot })
                }
              }}
              contextPct={contextPct ?? 0}
              contextUnknown={contextPct === undefined && contextTokens?.used == null}
              contextUsedTokens={contextTokens?.used}
              contextWindowTokens={contextTokens?.window || provider.getContextWindow(shownModel)}
              derivePctFromUsed={contextTokens?.used != null && contextTokens.window == null}
              environmentSlot={activeSlot}
              isRunning={composerBusy}
              projectTurnKey={projectTurnKey}
              projectLocked={projectLocked}
              projectSwitching={projectSwitching}
              /* Composed with `interrupted`, matching the ErrorCard gate above.
                 Availability alone would put a filled primary button on the
                 composer of every idle chat that holds a conversation — an
                 accent-filled control reads as "this is your next move", so on
                 a slot that finished cleanly it advertises pending work that
                 does not exist and the only thing distinguishing it from Send
                 is a hover tooltip. `interrupted` is not merely the wording
                 now: it is the reason the control exists at all. When nothing
                 proves an interruption the composer falls back to the ordinary
                 Send button, disabled while empty, like every other chat.

                 The cost is a turn that died leaving no evidence — a hard kill
                 after a mid-turn assistant segment already flushed, which is
                 the one shape `_is_interrupted` cannot see. That slot loses its
                 one-click nudge; typing anything still resumes it. Closing that
                 hole needs a persisted turn-in-flight marker (backend), not a
                 louder button here.

                 `cardOwnsRecovery` is the case where the card and the composer
                 would otherwise disagree (#13342): the newest row is one whose
                 card has withheld Resume because a retry replays the
                 rejection, and offers a remedy of its own instead -- the issue
                 form for a refused feature request, the restart hint for a
                 session start that failed twice, a fresh session for a
                 conversation too big for the model, or a refused app-owned
                 agent turn. A composer beneath it saying "press Resume" would
                 argue with the card, so it falls back to the ordinary Send
                 button; typing still works. */
              continuable={continuable && interrupted && !cardOwnsRecovery}
              continueIsRecovery={interrupted}
              resumeAfterSignIn={resumeAfterSignIn}
              restoredQueueCount={queuedMessages.filter(m => m.meta?.restored === true).length}
              onContinue={handleContinue}
              continuing={continuing}
              onStop={stopTurn}
              isQueued={slotStopping}
              stopState={currentSlot?.stop_state}
              compacting={!!currentSlot?.compacting}
              stopDeclined={!!currentSlot?.stop_declined}
              approvalMode={displayMode}
              approveForMe={approveForMe}
              afterApprovalMode={crewModeMidChatOffered
                ? <CrewModeChip testId="crew-mode-switch" onTurnOn={turnOnCrewMode} busy={crewModeBusy} disabled={memorySwitching || !!crewModeSwitching} />
                : undefined}
              providerId={provider.id}
              reasoningEffort={effectiveEffort}
              effortNotOffered={effortNotOffered}
              effortIsDefault={!currentSlot?.reasoning_effort && !legacyCodexEffort(currentSlot?.model || '', '', codexPairModels) && !!defaultEffort}
              // Effort is edited INSIDE the model picker (one control, see
              // docs/decisions/2026-06-14-chat-composer-model-and-effort-are-one-control.md);
              // the chip only names the level in force.
              hasEffort={effortSupported}
              onAutomationClick={setAutomationOpen}
              automation={automation}
              automationOpen={automationOpen}
              automationCreationReady={automationCreationReady}
              automationSnapshotFailed={automationSnapshotFailed}
              sessionMode={currentSlot?.mode || mode}
              onAutomationChange={applyAutomationChange}
              onOptimizeResult={handleOptimizeResult}
              onOptimizingChange={handleOptimizingChange}
              onCloseSidePanel={activityOpen && !embedded ? closeSidePanel : undefined}
              memoryMode={currentSlot?.memory_mode ?? 'persistent'}
              sentMessages={sentMessages}
              onEditLastRequest={handleEditLastRequest}
              followUpOptions={shownFollowUpOptions}
              followUpPicked={followUpPicked}
              quickSend={dashCfg?.quick_send}
              followUpLayout={chatConfig.followUpLayout}
              followUpSourceKey={followUpSourceKey}
              followUpMulti={followUpMulti}
              // Only the main chat page offers the close; an embedded panel's host owns its lifetime.
              followUpAction={embedded || noteChips.spent ? null : followUpAction}
              // An embedded panel offers notes too: a note leaves the panel's host in charge.
              followUpNotes={shownFollowUpNotes}
              onFollowUpNote={noteChips.postNote}
              // The close's own final check decides: where it would ask nothing, the chip arms.
              onFollowUpAction={(_action, armInstead) => closeSessionAsking(dispatch, activeSlot, armInstead)}
              // Click twice only where the shared close would not ask on its own.
              followUpActionNeedsSecondClick={() => closeAskFor(activeSlot) === null}
              onFollowUpSelect={(o: string, e: React.MouseEvent, _key: string | null | undefined, sendNow: (text: string) => void) => {
                // One-click: enabled + no shift + not busy + not already in multi-select.
                // `sendNow` is the composer's chip send: it steers or queues per the slot's busy-send mode.
                if (tryQuickSend(o, dashCfg?.quick_send, e.shiftKey, slotRunning, followUpPickedRef.current.size, sendNow)) return
                toggleFollowUpOption(o)
              }}
              knowledgeChip={knowledgeFetch.pendingKnowledge ? <div className="flex items-start gap-1"><KnowledgeBubbleChip knowledge={{ items: knowledgeFetch.pendingKnowledge.items.length, tokens: knowledgeFetch.pendingKnowledge.totalTokens, titles: knowledgeFetch.pendingKnowledge.items.map(i => i.title), content: knowledgeFetch.pendingKnowledge.items.map(i => ({ title: i.title, text: i.content.slice(0, 2000) })) }} /><button type="button" onClick={() => knowledgeFetch.clearPending()} className="shrink-0 mt-0.5 p-0.5 text-muted hover:text-danger-text bg-transparent border-none cursor-pointer rounded hover:bg-danger/10 transition-colors" aria-label={i18nT('pages.chatPage.remove_knowledge_context')} title={i18nT('pages.chatPage.remove_knowledge_context')}>&times;</button></div> : undefined}
              connected={connected}
            />
              </Composer>
              {steerWorker !== undefined && steerTooLong && <p role="alert" className="mt-1 px-4 mx-auto w-full text-[12px] text-danger-text" style={{ maxWidth: 'var(--mc-content-width, 900px)' }} data-testid="crew-steer-too-long" {...GUIDE_KEEP_CLEAR}>{i18nT('components.crewMode.steer_too_long', { name: steerWorker, max: fmtNumber(CREW_STEER_MAX_CHARS) })}</p>}
              </div>
            </div>
            {/* Agent dropdown portal — triggered from input bar */}
            {agentDropdown && agentBtnRect && <OverlayPortal>{
              // The keydown handler routes arrow/Enter navigation to the inner
              // role="listbox"; the dialog is a focus container (tabIndex={-1}),
              // not an interactive widget itself, so this delegation is intentional.
              // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
              <div ref={agentDropdownRef} role="dialog" aria-label={i18nT('pages.chatPage.agent_selector')} tabIndex={-1} onKeyDown={onAgentListKeyDown} className={`fixed z-[9999] bg-bg-elevated border border-border rounded-xl shadow-xl min-w-[260px] max-w-[340px] flex flex-col p-1 gap-0.5 animate-slide-up${topDown ? ' overflow-y-auto' : ''}`} style={{ ...anchoredPopupBox(agentBtnRect, topDown, 4), left: Math.max(8, Math.min(agentBtnRect.left, window.innerWidth - 348)) }}>
                <div className="px-1.5 pt-1.5 pb-1">
                  <Input ref={agentInputRef} type="text" aria-label={i18nT('pages.chatPage.filter_agents')} placeholder={i18nT('pages.chatPage.type_to_filter')} value={agentFilter} onChange={e => setAgentFilter(e.target.value)} className="w-full px-2 py-1 text-[13px]" />
                </div>
                <div role="listbox" aria-label={i18nT('pages.chatPage.agent_list')} className="overflow-y-auto max-h-[280px]" style={topDown ? { minHeight: 96 } : undefined}>
                <AgentDropdownList agents={filteredAgents} activeAgent={activeAgentName} activeKind={currentSlot?.agent_kind} defaultAgent={defaultAgent} onSelect={(name, kind) => { switchAgent(name, kind); setAgentDropdown(false) }} filter={agentFilter} />
                </div>
                {/* Embedded chat gets neither half of the default-agent affordance: it has
                    no /capabilities route for the footer, and the footer is what carries the
                    failed-write alert — offering the write without its error path would make
                    a rejected request indistinguishable from a successful one. */}
                {/* The default for new sessions is a template; a crewmate's chat offers no such write. */}
                {!embedded && !isCrewmateChat(currentSlot?.agent_kind, activeAgentName, installedAgents) && <DefaultAgentRow agentName={activeAgentName} isDefault={activeAgentName === defaultAgent} memoryTag={sessionMemoryTag(currentSlot?.agent, currentSlot?.agent_kind, defaultAgent, effectiveAgents)} onSetDefault={() => toggleDefaultAgent(activeAgentName, defaultWriteKind(currentSlot?.agent_kind))} />}
                {!embedded && <ManageAgentsFooter error={defaultAgentFailed} onManage={() => { setAgentDropdown(false); navigate('/capabilities?tab=crews') }} />}
              </div>
            }</OverlayPortal>}
            {/* Model dropdown portal — triggered from input bar */}
            {modelDropdown && modelBtnRect && <OverlayPortal>
              <ModelEffortDropdown
                anchorRect={modelBtnRect}
                openBelow={topDown}
                dropdownRef={modelDropdownRef}
                inputRef={modelInputRef}
                onListKeyDown={onModelListKeyDown}
                models={filteredModels}
                activeModel={jevRouteShownModel(shownModel, currentSlot)}
                onSelectModel={pickModel}
                modelsFailed={ownModelsFailed}
                modelsFailedMessage={i18nT('components.modelEffortDropdown.harness_models_failed', { harness: acpBackendName({ id: modelsBackend ?? '' }) })}
                retryingModels={ownModelsFetching}
                onRetryModels={retryOwnModels}
                kiroCliSignIn={kiroCliSignedOut ? { run: () => { setModelDropdown(false); kiroCliSignIn.askToSignIn() }, command: kiroCliSignIn.command, canRun: kiroCliCanRun } : undefined}
                filter={modelFilter}
                setFilter={setModelFilter}
                onClose={() => setModelDropdown(false)}
                modelVisibilityError={hiddenModelsQ.isError}
                onRetryModelVisibility={() => hiddenModelsQ.refetch()}
                // The embedded effort slider is fed by the slot's ACP
                // capability read (#13637): the agent's own answer wins over
                // the static model-name heuristic, and its level list replaces
                // this machine's when it reports one.
                hasEffort={!!(activeSlot && effortSupported)}
                effortOffOnAuto={effortAutoNote}
                slot={activeSlot}
                currentEffort={currentSlot?.reasoning_effort || legacyCodexEffort(currentSlot?.model || '', '', codexPairModels)}
                defaultEffort={defaultEffort}
                effortLevelsOverride={effortLevelsOverride}
                ultracode={ultracode}
                fastMode={fastMode}
                fastUnavailable={fastUnavailable}
                autoMode={autoMode}
                onManageModels={modelPickerConfigured ? undefined : () => {
                  setModelDropdown(false)
                  navigate(settingsPath({ tab: 'chat', sub: 'models', highlight: 'key:dashboard.model_picker_hidden_models' }))
                }}
                onSetDefault={() => {
                  setModelDropdown(false)
                  navigate(settingsPath({ tab: 'chat', sub: 'models', highlight: SETTINGS_DEFAULT_MODEL_ID }))
                }}
                agentName={_modelPinAgent}
                pinModelName={_modelPinActive || 'auto'}
                pinModelUnavailable={pinIsWithheld(_modelPinActive, _pinShownModel)}
                pinnedToAgent={_modelPinPinned}
                onPinToAgent={() => {
                  setModelDropdown(false)
                  pinModelToAgentMut.mutate({
                    agent: _modelPinAgent,
                    // The slot's REAL model, never the display fallback: a
                    // stale/degraded list must not be able to persist 'auto'
                    // over a pin the account actually has.
                    model: _modelPinActive === 'auto' ? '' : _modelPinActive,
                  })
                }}
              />
            </OverlayPortal>}
            {/* Outside the model picker's portal: the picker closes before it opens. */}
            {kiroCliSignIn.dialog}
            {/* Project picker — triggered from input bar */}
            <ProjectPicker
              open={projectPickerOpen}
              onOpenChange={setProjectPickerOpen}
              anchorRect={projectBtnRect}
              onSelect={path => { setProject(path); setProjectPickerOpen(false) }}
              startPath={_slotProject}
              errorHandoff
              footer={_slotProject
                ? <ProjectAwsProfileSection project={_slotProject} errorHandoff onHandoff={() => setProjectPickerOpen(false)} />
                : undefined}
            />
            {/* App-contributed session control popover — triggered from input bar.
                Only the open one is mounted, so an app's control costs nothing
                while closed. Render is gated on the slot the control was opened
                in: on a chat switch the committed render where activeSlot has
                already moved would otherwise mount a fresh control (the host
                keys on session) bound to the NEW chat, and a control that
                writes per-session state on mount would write to the wrong
                chat. The clearing effect above runs too late to prevent that
                render — this gate is the correctness guard. */}
            {(() => {
              const sc =
                openSessionControl && openSessionControl.slot === activeSlot
                  ? sessionControls.find(c => c.key === openSessionControl.key)
                  : null
              if (!sc) return null
              return (
                <SessionControlHost
                  /* Keyed on the control, and load-bearing: the host's error
                     boundary holds `state.error`, and nothing clears it on a
                     prop change. Unkeyed, React reuses the one instance across
                     controls, so opening B after A crashed would show B the
                     stale error and never mount it. The key makes switching
                     controls a remount, which is the only thing that resets the
                     boundary. Do not remove it. */
                  key={sc.key}
                  control={sc}
                  anchorRect={sessionControlRect}
                  openBelow={topDown}
                  onClose={() => {
                    setOpenSessionControl(null)
                    refreshSessionControlStatuses()
                  }}
                  session={sessionControlContext({
                    sessionKey: sessionControlKey,
                    currentSlot,
                    folderName: activeFolderName,
                    agents: installedAgents,
                  })}
                />
              )
            })()}
            </div>
    </>
  )
}
