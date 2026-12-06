import { useRef, useEffect, useLayoutEffect, useMemo, useCallback, useId, useState, memo, Suspense } from 'react'
import { GUIDE_KEEP_CLEAR } from '../guide/trustRoot'
import { useGuidePredicate } from '../guide/guidePredicates'
import { markComposerResize } from '../utils/composerResize'
import { ArrowUp, Loader2, RotateCw, Sparkles, Target, CheckCircle, Lock, FolderOpen, GitBranch, GitCommitHorizontal, ClipboardList, Terminal, Clock, X } from 'lucide-react'
import SketchDialog from './SketchDialog'
import QuoteCard from '../pages/chat/QuoteCard'
import CopyBranchButton from './CopyBranchButton'
import ProjectAwsProfileStatus from './ProjectAwsProfile'
import { useSlotRemoteEnvironment } from './sessionEnvironmentHooks'
import { OverrideMirrorBox } from './chat-input/OverrideScrollBox'
import { ApprovalActions } from './chat-input/ApprovalActions'
import { DOCK_CARD_ATTR, DOCK_CARD_MAX_H } from '../pages/chat/composerDockMetrics'
import { DenyOverrideWarning } from './DenyOverrideDropdown'
import { OverlayPortal } from './overlayRoot'
import { useQueryClient } from '@tanstack/react-query'
import { useBranding } from '../hooks/useBranding'
import { useAppStore, useAppDispatch } from '../store'
import { switchSlot } from '../store/chatSlice'
import { useSlotId } from '../providers/SlotContext'
import { emitComposeIntent } from '../lib/composeIntent'
import { ToolDetails } from '../pages/chat/ToolDetails'
import { safeGetItem, safeSetItem } from '../utils/safeStorage'
import { savePrefExplicitly } from '../lib/uiPrefs'
import { offlineProps } from '../utils/offline'
import { pathBasename, stripTrailingSeparators } from '../utils/pathBasename'
import { ProjectPendingBadge, useStagedProject } from './chat-input/stagedProject'
import { motion, AnimatePresence } from 'framer-motion'
import { COMPOSER_ROW_SPRING, ComposerSizer, ONE_ROW_TEXT_PULL_PX, SHAPE_FLIP_WINDOW_MS } from './chat-input/ComposerSizer'
import { useReducedMotion } from '../hooks/useReducedMotion'
import { useComposerSpellcheck } from '../hooks/useComposerSpellcheck'
import { useComposerInlineMarkdown } from '../hooks/useComposerInlineMarkdown'
import { useComposerArrowKeyHistory } from '../hooks/useComposerArrowKeyHistory'
import { useComposerSendMode } from '../hooks/useComposerSendMode'
import { useComposerSettings } from './chat-input/composerSettings'
import { useChatSetting } from '../hooks/useChatSetting'
import { useIsMobile } from '../hooks/useIsMobile'
import { usePressActivation } from '../hooks/usePressActivation'
import { isTouchDevice } from '../utils/isTouchDevice'
import { focusComposerAfterPick as pickerFocusAfterPick } from './chat-input/pickerFocus'
import ErrorNotice from './ErrorNotice'
import PromptLengthNotice from './PromptLengthNotice'
import RunInTerminalConfirm from './RunInTerminalConfirm'
import { useTerminalCommand } from '../hooks/useTerminalCommand'
import { expandAll as expandPasteTokens } from '../utils/pasteTokens'
import { Btn } from './ui'
import { useImeGuard } from '../hooks/useImeGuard'
import PasteHighlightLayer, { INPUT_TYPO } from './PasteHighlightLayer'
import PasteHoverLayer from './PasteHoverLayer'
import FollowUpBar from './FollowUpBar'
import { platformShortcut } from '../utils/platform'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'
import { useComposerDraftText, useComposerMentionSlice, useComposerPasteSlice, useComposerVoiceSlice } from '../chat-core/composer/Composer'
import { useComposerTreeDrop } from './composerTreeDrop'
import { hasListLine } from './composerListIndent'
import { useStopEscapeHatch } from '../hooks/useStopEscapeHatch'
import { useStopDeclinedHint } from '../hooks/useStopDeclinedHint'
import { useScrollEdges } from '../hooks/useScrollEdges'
import { useMenuOpensDialog } from '../hooks/useMenuOpensDialog'
import { i18nT } from '../i18n/t'
import { uiLocation } from '../uiLocations/uiLocation'
import { fmtDateFields } from '../i18n/format'
import SessionRefStrip from './SessionRefStrip'
import { Glass } from './Glass'
import { COMPOSER_RADIUS } from './composerRadius'
import type { ChatInputProps } from './chat-input/props'
import { LexicalComposerInput, ComposerLoadBoundary, useComposerEngine } from './chat-input/engine'
import { SessionAutomationPopover, SessionEnvironmentChip } from './chat-input/lazyChips'
import { LIST_HINT_DISMISSED_KEY, useTextareaListContinuation } from './chat-input/listContinuation'
import { useFollowUpGhost } from './chat-input/followUpGhost'
import { useSpawnApprovals, useToolApproval } from './chat-input/approval'
import { KasComposerApprovals } from './chat-input/KasComposerApprovals'
import { SpawnApprovalCard } from './chat-input/SpawnApprovalCard'
import { useComposerPickers } from '../chat-core/composer/pickers'
import { ComposerPickerMenus } from '../chat-core/composer/PickerMenus'
import { usePickerSource } from './dashboardPickerSource'
import { NO_VOICE, useDictationControls, useHoldToTalk } from './chat-input/voice'
import { HoldToTalkBar, MicButton, VoiceCaptureStatus } from './chat-input/VoiceControls'
import { AgentChip, ContextUsageControl, ModelChip, SessionControlChips, useContextPopover, useShelfMeasure } from './chat-input/ContextShelf'
import { useAutoCompactThreshold } from './chat-input/autoCompact'
import { useOfflinePlaceholder } from './chat-input/offlinePlaceholder'
import { AttachMenu, isUploadFileChord, usePlusMenu } from './chat-input/attach'
import { ComposerActionMenuItems, useComposerActionMenu } from './chat-input/composerActions'
import { PromptStashStatusRegion } from './PromptStashStatusLine'
import { PromptStashMenuItems } from './PromptStashBadge'
import { ComposerMoreMenu } from './chat-input/ComposerMoreMenu'
import { useComposerPromptStash, usePromptStashTrackedSends } from './chat-input/composerPromptStash'
import { BusySendControls, CompactingIndicator, useComposerSend } from './chat-input/busySend'
import { CollapsedComposerBar, collapseMenuRowElement, useComposerCollapse } from './chat-input/collapse'
import { useGuideRevealScope } from '../guide/GuideRevealScope'
import { useComposerFocus, useComposerKeyDown, useEditorInput } from './chat-input/keyboard'
import { useComposerOptimizeEscape } from './chat-input/optimizeEscape'
import { useComposerEditableLog } from './chat-input/editableLog'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { INPUT_DEFAULT_MAX_H, INPUT_DRAG_MIN_H, INPUT_PREFILL_MAX_H, useInputAreaKeyboardLift, useManualHeight, useStripHeights, useTextareaAutosize } from './chat-input/sizing'
import { usePromptHistory } from './chat-input/draftHistory'
import { useUndoHistory } from '../chat-core/composer/undoHistory'
import { useOptimizeBeforeSend, usePromptOptimizer, usePromptOptimizerEnabled } from './chat-input/optimizer'
import { usePasteTokens } from '../chat-core/composer/pasteEditor'
import { FilePreviewStrip } from './chat-input/FilePreviewStrip'
import { UploadingStrip } from './chat-input/UploadingStrip'
import { useComposerUploadsRunning } from '../utils/composerSendHolds'
import { RaisedBy, TypingLockBanner } from './chat-input/TypingLockBanner'
import { AskedBySubagent, ApprovalSubagentTask } from './chat-input/ApprovalSubagent'
import { useTypingLockKeys } from './chat-input/typingLockKeys'
import { COMPOSER_ONE_ROW_RADIUS, COMPOSER_RIM_FROM_PX, ONE_ROW_CLUSTER_PAD_PX, ONE_ROW_TEXT_PAD } from './chat-input/oneRowLayout'
import { ComposerAttach } from '../chat-core/composer/Attach'
import { afterSlide, forgetAfterSlide, slideHeld } from '../utils/panelSlide'

/* The chat composer. This module is its only import path: the default export
   is the memoized component every host renders, and the named exports below
   are the surface other modules and specs import from here. The responsibilities
   live in `./chat-input/` -- each owner exports the hooks this component calls
   (in the order their effects must run) and the controls it renders -- and none
   of them imports this module. What stays here is the wiring, the layout
   skeleton, and the constructs other gates read in this file by path. */

// Upload picker accept hints. Client-side ONLY (UX) — the server validates type
// (magic bytes), size, and runs malware scanning per input-validation guidance.
// HEIC/HEIF is listed by type AND extension: macOS file dialogs often report
// an iPhone photo with no type, so the extension is what offers it. The upload
// converts it to JPEG in the browser (utils/heicImage.ts).
const IMAGE_ACCEPT = 'image/png,image/jpeg,image/gif,image/webp,image/bmp,image/svg+xml,image/heic,image/heif,.heic,.heif'
// Video containers the server accepts (see `_ALLOWED_VIDEO_EXT`). MIME form, not
// extensions, because this string is also what the MOBILE photo picker filters
// the library by: iOS shows videos only when a video MIME type is listed, so an
// extension-only hint is what made a phone able to attach photos and nothing else.
// One MIME per accepted extension — `video/x-m4v` is NOT covered by `video/mp4`
// in a picker's filter, so omitting it hides a file the server would accept.
// test_accept_list_covers_every_accepted_extension pins this set against the
// server's, from the Python side, since a vitest cannot read the Python constant.
const VIDEO_ACCEPT = 'video/mp4,video/x-m4v,video/quicktime,video/webm'
// Audio keeps the normal 50 MB cap while streaming through the server's media
// gate. Extensions align the picker exactly with the verified server allowlist
// instead of broadening the dialog to neighboring unsupported formats.
const AUDIO_ACCEPT = '.mp3,.m4a,.wav,.ogg,.oga,.opus,.flac'
const NO_FOLLOW_UP_OPTIONS: readonly string[] = Object.freeze([])
const FILE_ACCEPT = IMAGE_ACCEPT + ',' + VIDEO_ACCEPT + ',' + AUDIO_ACCEPT + ',.txt,.text,.xwiki,.md,.json,.jsonl,.excalidraw,.har,.yaml,.yml,.xml,.drawio,.csv,.tsv,.log,.rem,.ret,.eml,.msg,.py,.js,.ts,.tsx,.jsx,.html,.htm,.css,.sh,.bash,.rb,.go,.rs,.java,.c,.cpp,.h,.hpp,.php,.sql,.kt,.swift,.cs,.vue,.toml,.pdf,.doc,.docx,.dotx,.xls,.xlsx,.xltx,.ppt,.pptx,.potx,.odt,.ods,.odp,.rtf,.zip,.tar,.gz,.tgz'

import ApprovalModePicker, { APPROVAL_MODE_ADJUSTED_LS_KEY } from './ApprovalModePicker'
// Effort vocabulary lives in lib/effort.ts (mirrors backend effort.py).
// Re-exported here for back-compat with existing `from './ChatInput'` imports.
export {
  EFFORT_LABEL_KEY,
  EFFORT_LEVELS,
  REASONING_EFFORT_PROVIDERS,
  modelSupportsEffort,
  effortLabel,
} from '../lib/effort'
export { UNATTENDED_APPROVAL_SOURCES } from './chat-input/approval'
export type { ComposerBusyMode } from './chat-input/props'

function ChatInput({
  aboveComposer,
  value: valueProp,
  onChange,
  onSend,
  terminalCommands,
  canSteer,
  onSteer,
  jevAutoAvailable = false,
  busyMode = 'split',
  disabled: disabledProp = false,
  typingLock = null, presence,
  placeholder = '',
  lockedPlaceholder,
  prefillHint,
  onScreenshot,
  onUploadFiles,
  uploading = false,
  holdSend = false,
  uploadSlot,
  pendingFiles = [],
  pendingDirs = [],
  resizedInfo,
  onRemoveFile: onRemoveFileProp, onPendingFilesChange: onPendingFilesChangeProp,
  onRemoveDir,
  attachmentAnnouncement,
  pendingSessions = [],
  pendingQuote = null,
  onRemoveQuote,
  onJumpToQuote,
  onRemoveSessionRef,
  isMac = false,
  onDrop,
  onDragOver,
  onDragLeave,
  agentName,
  agentLabel,
  agentIsInheritedDefault,
  agentMemory,
  modelIsInheritedDefault,
  modelIsAutoChosen, modelIsAgentSet,
  modelIsJevRouted,
  harnessBackend,
  agentSource,
  modelName,
  onAgentClick,
  agentBadge,
  modelBadge,
  onModelClick,
  onProjectClick,
  environmentSlot,
  sessionControls,
  composerActions,
  onSessionControlClick,
  contextPct,
  contextUnknown,
  contextUsedTokens,
  contextWindowTokens,
  derivePctFromUsed,
  showContextPct: showContextPctProp,
  showContextTokens: showContextTokensProp,
  isRunning = false,
  projectTurnKey,
  projectLocked = false,
  projectSwitching = false,
  compacting = false,
  stopDeclined = false,
  onStop,
  continuable = false,
  continueIsRecovery = false,
  resumeAfterSignIn = false,
  restoredQueueCount = 0,
  onContinue,
  continuing = false,
  isQueued = false,
  stopState,
  approvalMode,
  approvalModeRemote,
  approveForMe,
  afterApprovalMode, moreMenuRows,
  reasoningEffort,
  effortIsDefault = false,
  effortNotOffered = '',
  hasEffort,
  providerId: _providerId,
  onFileSelect: onFileSelectProp,
  onTreeEntryDrop,
  clampDropOffset,
  onMentionKey,
  optimizerMentionGuard,
  mentionEditRange,
  onFileOpen,
  project: projectProp,
  turnProject,
  turnProjectFallback,
  sessionOnPeer = false,
  projectBranch,
  projectDetached,
  memoryMode,
  sentMessages: sentMessagesProp,
  onEditLastRequest,
  onAutomationClick,
  automation,
  automationOpen,
  onAutomationChange,
  automationCreationReady,
  automationSnapshotFailed,
  sessionMode,
  sendOnEnter: sendOnEnterProp,
  followUpOptions,
  followUpPicked,
  onFollowUpSelect,
  onFollowUpSend,
  quickSend,
  followUpLayout,
  followUpSourceKey,
  followUpMulti = true,
  followUpPendingOptions,
  followUpRefusedOptions,
  followUpError,
  followUpNotes, onFollowUpNote,
  pasteBlocks: pasteBlocksProp = [],
  onPasteBlocksChange: onPasteBlocksChangeProp,
  showFullPastes: showFullPastesProp,
  lexicalComposer: lexicalComposerProp = false,
  knowledgeChip,
  autoFocusKey,
  inputAriaLabel,
  typedCommandMenus = true,
  hiddenCommands,
  slotApprovalChrome = true,
  promptOptimizer: promptOptimizerProp = true,
  inlineToolbarWhileFits = false,
  promptStash: promptStashEnabled = true,
  collapsible = false,
  connected = true,
  onOptimizeResult,
  onOptimizingChange,
  onCloseSidePanel,
}: ChatInputProps) {
  // Under a `<Composer draft>` root the text arrives through the root's store,
  // subscribed HERE, so a keystroke re-renders this composer and not its host.
  const draftText = useComposerDraftText()
  const value = draftText ?? valueProp ?? ''
  // Under a `<Composer pastes>` root the collapsed paste blocks arrive the same
  // way (the Paste atom, `composerPastes.ts`), and the root wins over the two
  // paste props as `draft` wins over `value`. Without one, the props.
  const pasteSlice = useComposerPasteSlice()
  const pasteBlocks = pasteSlice ? pasteSlice.blocks : pasteBlocksProp
  const onPasteBlocksChange = pasteSlice ? pasteSlice.set : onPasteBlocksChangeProp
  const holdSendReason = i18nT('components.chatInput.send_waits_for_upload')
  // Dictation state comes from the Composer root's Voice atom (mounted by the
  // root beside this input), not from host-wired props: one hook, the same
  // values the atom computes for every surface, and a host cannot forget to
  // wire it. Null outside a `<Composer>` root — then there is simply no mic.
  const composerVoice = useComposerVoiceSlice()
  const {
    voiceRecording = false,
    onSelectVoiceDevice,
    voiceDeviceSwitchIsLive = false,
    voiceTranscribing = false,
    voiceTranscribeActive,
    voiceDrainCancellable = false,
    voiceBusyElsewhere = false,
    voiceBusyElsewhereSession = null,
    voiceHeldLanded = false, voiceTranscriptStarted = false,
    onVoiceToggle,
    onVoiceCancel,
    onVoicePrewarm,
    onVoiceStart,
    onVoiceStop,
    voiceCaptureActive,
    voiceError = null,
    voiceKeptRecording = null,
    voiceLevel = 0,
    voiceDeviceLabel = '',
    voiceDeviceId = '',
    voiceDictationPanel = false,
    voiceSubmitOnRelease = false, voiceEditedDuringCapture = false, voiceSlideToSend = false, voicePttBinding = null, voiceMuted = false, onVoiceToggleMute, onVoiceComposing, onVoiceCompositionCheck, onVoiceUserInput, onVoiceValue,
    voiceTransport = null,
    voiceSampleRef,
    voiceDownload = null,
    voiceCaretRef,
    voicePendingCaretRef,
    onClearVoiceError,
  } = composerVoice?.inputProps ?? NO_VOICE
  // The root's Mention atom stands in for a host that wires neither (a split
  // pane): a pick stages the file and its chip's remove strips its token. Its
  // menu cuts each row's folder from the start, so sibling rows stay apart at
  // pane width.
  const rootMention = useComposerMentionSlice()
  const mention = onFileSelectProp || onRemoveFileProp ? null : rootMention
  const onFileSelect = onFileSelectProp ?? mention?.onFileSelect
  const onRemoveFile = onRemoveFileProp ?? mention?.onRemoveFile
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const disabled = disabledProp
  // Someone else holds this session's typing lease: read-only, not disabled, so
  // the draft stays legible, the caret keeps its focus, and the box unlocks in
  // place the moment the lease ends.
  const typingLocked = !!typingLock
  // A peer session's folder is another machine's: only the chip shows it.
  const project = sessionOnPeer ? undefined : projectProp
  const dispatch = useAppDispatch()
  const slotId = useSlotId()
  // The store handle, read at click time (not subscribed) so "Optimize prompt"
  // can pull THIS pane's slot messages without re-rendering every composer on
  // each streamed frame. useAppStore returns the Provider-injected store, the
  // same pattern ChatPane uses for its at-send reads.
  const chatStore = useAppStore()
  const offlinePlaceholder = useOfflinePlaceholder()
  const terminal = useTerminalCommand({
    value, slotId, project, target: terminalCommands,
    hasAttachments: pendingFiles.length > 0 || pendingDirs.length > 0 || pendingSessions.length > 0 || !!knowledgeChip,
    expand: text => expandPasteTokens(text, pasteBlocks),
  })
  const { run: runTerminalCommand } = terminal
  const terminalRefusal = terminal.blocked || terminal.failure
  const terminalValidation = terminalRefusal === 'unavailable' ? i18nT('components.chatInput.terminal_unavailable')
    : terminalRefusal === 'host' ? i18nT('components.chatInput.terminal_main_window')
      : terminalRefusal === 'remote' ? i18nT('components.chatInput.terminal_remote')
        : terminalRefusal === 'attachments' ? (pendingDirs.length > 0
          ? i18nT('components.chatInput.terminal_folder_attachments', { folderRef: '@path' })
          : i18nT('components.chatInput.terminal_attachments'))
          : terminalRefusal === 'pending' ? i18nT('components.chatInput.terminal_pending')
            : terminalRefusal === 'empty' ? i18nT('components.chatInput.terminal_empty') : null
  const approval = useToolApproval({ slotId, slotApprovalChrome, approvalMode, dispatch })
  const {
    pendingApproval, hasApproval, approvalId, approvalPickerSignal, setApprovalPickerSignal,
    approvalModeAdjusted, approvalNudgeActive, dismissApprovalNudge, hideApprovalNudge,
    approvalNotice, setApprovalNotice, approvalNoticeKind, showApprovalError, showApprovalStatus,
    approvalToolInput, approvalIsUnattended,
    approvalDenyRule, approvalDenyDetail, approvalDenyFamily, approvalDenyCommand,
    approvalLabelRaw, approvalToolCallId, approvalPurpose, approvalTs, approvalLabel, approvalRaisedBy, approvalSubagentTask, approvalAskedBySubagent, showGhost, showInChat,
  } = approval
  const GhostScrollBox = approvalDenyRule ? OverrideMirrorBox : 'div'
  const activeSlot = slotId
  // Read the composer-spellcheck preference here rather than as a prop, so every
  // render site of this component honours it and none can forget to pass it.
  const spellCheck = useComposerSpellcheck()
  const inlineMarkdown = useComposerInlineMarkdown()
  const promptOptimizer = usePromptOptimizerEnabled(promptOptimizerProp)
  // ↑/↓ recall off: no composer engine gets the sent prompts, so the keys only move the caret.
  const sentMessages = useComposerArrowKeyHistory() ? sentMessagesProp : undefined
  // Live markdown styling needs rich text, which a textarea cannot draw, so the
  // Style Markdown While Typing setting also opts this user into the Lexical
  // composer. With the setting off (the default) the textarea path is unchanged.
  const lexicalComposer = lexicalComposerProp || inlineMarkdown
  // Same for the send-key mode: the stored preference, with Return as a new
  // line on a phone, is the fallback, not a hardcoded 'enter'. A host omitting
  // the prop (session-grid pane, side panel, a mate's chat) would otherwise
  // send on plain Enter for a user who chose Ctrl/Cmd+Enter, or on any phone.
  const defaultSendMode = useComposerSendMode()
  const sendOnEnter = sendOnEnterProp ?? defaultSendMode
  // And for Show Pasted Text in Full and the context readout.
  const { showFullPastes, showContextPct, showContextTokens } = useComposerSettings({
    showFullPastes: showFullPastesProp, showContextPct: showContextPctProp, showContextTokens: showContextTokensProp,
  })
  const fencePastedCode = useChatSetting('fencePastedCode')

  // Stop button: killing-state escape hatch (re-enable after 15s)
  const { escaped: killingEscaped } = useStopEscapeHatch(stopState)
  // Timed client-side from the frame that carried the decline; see the hook.
  const stopDeclinedArmed = useStopDeclinedHint(stopDeclined)

  const spawnApprovals = useSpawnApprovals({ slotId, slotApprovalChrome, dispatch, showApprovalError, showApprovalStatus })

  const {
    inputRef, composerAnchorRef, lexicalControlRef, lexicalLoadFailed, setLexicalLoadFailed,
    lexicalFailedNoticeDismissed, setLexicalFailedNoticeDismissed, lexicalControlRevision, markLexicalReady,
    composerControl, placeCaret, setTextareaRef,
  } = useComposerEngine({ lexicalComposer, scopeKey: slotId })
  // Whether the editor held focus when the model chip was pressed. Taken on
  // `mousedown`, which runs BEFORE the browser's default action moves focus
  // onto the chip — by `click` the editor has already lost it. Consumed and
  // cleared by the chip's `click`, so a keyboard activation (no mousedown; the
  // chip itself is focused) reads false rather than a stale press.
  const modelChipPressedFromComposerRef = useRef(false)
  // Focus hand-back for the control-row pickers after a PICK -- see
  // `chat-input/pickerFocus.ts` for the contract (why it reports where focus
  // LANDED, and why touch and a disabled box return false).
  const focusComposerAfterPick = useCallback(() => pickerFocusAfterPick(composerControl()), [composerControl])
  // A remote session works in its guest directory, so the gateway project and
  // branch this chip names are not its working tree; the environment chip says
  // where it runs instead.
  const remoteEnvironment = useSlotRemoteEnvironment(environmentSlot)
  // Attribute the Lexical editor's own growth to the composer (see
  // composerResize.ts). The textarea path attributes inside `applyHeight`, which
  // the contenteditable never runs — its box grows through CSS min/max-height as
  // content changes — so without this observer the transcript would chase every
  // line the editor gains, recreating the composer bounce on the opt-in path.
  // Height only: a width change is window- or panel-driven, not composer-driven,
  // and must stay attributable to whatever caused it.
  useEffect(() => {
    if (!lexicalComposer || lexicalLoadFailed) return
    if (typeof ResizeObserver === 'undefined') return
    const root = lexicalControlRef.current?.getRootElement()
    if (!root) return
    let lastHeight = root.offsetHeight
    const ro = new ResizeObserver(() => {
      const height = root.offsetHeight
      if (height !== lastHeight) {
        lastHeight = height
        markComposerResize()
      }
    })
    ro.observe(root)
    return () => ro.disconnect()
  }, [lexicalComposer, lexicalLoadFailed, lexicalControlRevision, lexicalControlRef])
  const queryClient = useQueryClient()
  const pickerSource = usePickerSource()
  const pickers = useComposerPickers({ source: pickerSource, project, onFileSelect, typedCommandMenus, hiddenCommands, terminalCommands, value, onChange, composerControl, placeCaret, queryClient, slotId, agentName })
  const { anyPickerOpenRef, closePickers, openPickersForText, prefetchSkills } = pickers
  const { publishLexicalSelection, recordCaret, holdCaret, showDictation, cancelVoiceDrain, compositionRootRef } = useDictationControls({
    composerControl, placeCaret, value, autoFocusKey, anyPickerOpenRef, voiceCaretRef, voicePendingCaretRef, voiceDictationPanel,
    voiceRecording, voiceDrainCancellable, voiceError, voiceSampleRef, voiceTranscribing,
    onVoiceCancel, onVoiceToggle, onVoiceCompositionCheck, onVoiceUserInput, onVoiceValue, onVoiceComposing,
  })
  const wrapperRef = useRef<HTMLDivElement | null>(null)
  // The wrapper unmounts with the collapsed or ghosted composer, so the
  // composition tracker follows the element rather than reading the ref once.
  const setWrapperRef = useCallback((el: HTMLDivElement | null) => {
    wrapperRef.current = el
    compositionRootRef(el)
  }, [compositionRootRef])
  const { inputAreaRef, keyboardLift } = useInputAreaKeyboardLift()
  const fileInputRef = useRef<HTMLInputElement>(null)
  const fileInputId = useId()
  const listIndentHintId = useId()
  const draftHasListLine = useMemo(() => hasListLine(value), [value])
  // True while the textarea or the hint's own Dismiss button has focus, so a
  // Tab from the textarea lands on Dismiss instead of hiding it mid-move.
  const [textareaFocused, setTextareaFocused] = useState(false)
  const listHintDismissRef = useRef<HTMLButtonElement>(null)
  // Dismiss hides the visible line only; screen readers still get the hint
  // through aria-describedby. Nothing is written until the user clicks, and the
  // click goes through savePrefExplicitly so lib/uiPrefs.ts treats it as the
  // user's choice: a host backup never overwrites it with another origin's value.
  // Re-read the durable choice on focus so sibling composers pick it up.
  const [listHintDismissed, setListHintDismissed] = useState(() => safeGetItem(LIST_HINT_DISMISSED_KEY) === '1')
  const [listHintSaveError, setListHintSaveError] = useState<string | null>(null)
  const { shelfRef, shelfHeight, shelfCompact, shelfTiny } = useShelfMeasure()
  // Tooltip for the project chip. The chip itself shows the basename (plus the
  // branch when known); the tooltip carries the full path so nothing that was
  // previously discoverable is lost, and names the branch even when the label
  // is truncated or the shelf has collapsed to icon-only.
  const projectChipTitle = useMemo(() => {
    if (!projectProp) return i18nT('components.chatInput.select_project')
    const base = i18nT('components.chatInput.project_2', { path: projectProp })
    if (!projectBranch) return base
    return projectDetached
      ? `${base}\n${i18nT('components.chatInput.detached_head_at', { branch: projectBranch })}`
      : `${base}\n${i18nT('components.chatInput.branch', { branch: projectBranch })}`
  }, [projectProp, projectBranch, projectDetached])
  // A pick made while the composer is busy is staged: the chip names it at
  // once, marks it pending, and the tooltip names the running reply's project
  // (the server's own reading once the turn has claimed its session).
  const stagedProject = useStagedProject(projectProp, isRunning, slotId, projectTurnKey, projectLocked, turnProject, turnProjectFallback)
  const midTurnProjectNote = stagedProject.midTurnNote
  const lockedProjectNote = [stagedProject.pendingNote, i18nT('components.chatInput.project_locked_while_subagents_run')].filter(Boolean).join('\n')
  const { ctxPopoverOpen, setCtxPopoverOpen } = useContextPopover()
  // The project chip opens its picker on the mouse press (usePressActivation);
  // keyboard and touch stay on click. ProjectPicker's outside-press dismiss
  // skips the anchor rect, so a press on the chip while open is a toggle.
  // keepFocusOffTrigger: ProjectPicker stays mounted, so a reopen to Recent or
  // Favorites renders its cached rows and mounts the autoFocus search box in
  // the pointerdown commit, before mousedown. Without the guard the mousedown
  // default would move focus back to the chip and typing would go nowhere. A
  // first open or Browse focuses later, so the guard cancels nothing there.
  const bindProjectPress = usePressActivation()
  const plus = usePlusMenu({ pickers, value, onChange, composerControl, placeCaret, fileInputRef, isTouchInput: () => touchInput })
  const { setPlusOpen, sketchOpen, setSketchOpen } = plus
  const appActions = useComposerActionMenu({ items: terminal.active ? undefined : composerActions, value, onChange, pasteBlocks, composerControl, placeCaret, scopeKey: slotId, locked: typingLocked, plusBtnRef: plus.plusBtnRef, composerBoxRef: composerAnchorRef, closeMenu: () => setPlusOpen(false) })
  // The More menu's Sketch item opens a dialog. The dialog hands focus to the
  // composer itself on close (`returnFocusRef`), so only the menu half of the
  // hand-off is used here: defer the open, and skip the trigger restore.
  const moreMenuLayer = useMenuOpensDialog()
  // Client-side `accept` is a UX hint only (input-validation guidance: server enforces type via
  // magic bytes, size, and malware scanning — never trust the extension/MIME here).
  const openPicker = (imageOnly: boolean) => {
    const el = fileInputRef.current
    if (!el) return
    el.accept = imageOnly ? IMAGE_ACCEPT : FILE_ACCEPT
    el.click()
    setPlusOpen(false)
  }
  // The composer send and steer go through the prompt stash's `trackSend`;
  // the hook is created further down (it needs the undo history).
  const { trackSendRef: promptStashTrackSendRef, onSendTracked, onSteerTracked } = usePromptStashTrackedSends(onSend, onSteer)
  const { effectiveBusyMode, setBusySendMode, steerOnly, steerActive, steerAuto, overLimitPending, fireComposer: fireAgentComposer, stopWithTap, sendFollowUp } = useComposerSend({
    slotId, busyMode, isRunning, stopState, canSteer, onSteer: onSteerTracked, jevAutoAvailable, disabled, holdSend, voiceTranscribing, value, pasteBlocks, contextWindowTokens,
    pendingFilesCount: pendingFiles.length, pendingSessionsCount: pendingSessions.length, hasQuote: !!pendingQuote, onSend: onSendTracked, onStop, onFollowUpSend,
  })
  // All terminal draft sends enter here before agent routing or prompt-length
  // confirmation. A terminal draft never queues or steers.
  const fireComposer = useCallback((alternate?: unknown) => {
    // A locked composer sends nothing, except into a running turn (the busy
    // controls' steer), which the lease never holds.
    if (typingLocked && !isRunning) return
    if (terminal.active) {
      if (!disabled && !voiceTranscribing && connected && !optimizingRef.current) {
        composerVoice?.controls?.disarmForSend()
        runTerminalCommand()
      }
      return
    }
    fireAgentComposer(alternate)
  }, [typingLocked, isRunning, terminal.active, disabled, voiceTranscribing, connected, composerVoice, runTerminalCommand, fireAgentComposer])
  const fireFollowUp = useCallback((text?: string, sourceKeyAtClick?: string | null) => {
    // Both chat parents consume the current draft for missing or empty text.
    if (!text && terminal.active) {
      fireComposer()
      return
    }
    sendFollowUp(text, sourceKeyAtClick)
  }, [terminal.active, fireComposer, sendFollowUp])
  // A quick-send click sends from the host's own handler; it gets the same send
  // the ↑ segment uses, so an instant click takes the composer's busy decision.
  const selectFollowUp = useCallback((option: string, event: React.MouseEvent, sourceKeyAtClick?: string | null) => {
    onFollowUpSelect?.(option, event, sourceKeyAtClick, (text: string) => fireFollowUp(text, sourceKeyAtClick))
  }, [onFollowUpSelect, fireFollowUp])
  const { botName } = useBranding()
  const isMobile = useIsMobile()
  // Touch opens the file picker straight from "+" only where the row already
  // carries an overflow for Sketch and the collapse (`collapsible`). Anywhere
  // else (the Crewmates DM, a split pane, the side chat) "+" opens its menu on
  // touch too, so Sketch is a row in it instead of a second pencil button.
  const touchInput = isMobile || isTouchDevice()
  const directFilePicker = touchInput && collapsible
  // Where the stash rows live: the ⋯ overflow only where "+" cannot hold
  // them (a bare file picker on the collapsible touch host, or no "+" at
  // all); everywhere else the "+" menu, touch included, so the row never
  // gains a control (max-two-buttons-per-row). The touch copy names that menu.
  const stashRowsInOverflow = directFilePicker || !onUploadFiles
  const stashMenuGlyph = stashRowsInOverflow ? '⋯' : '+'
  // The "+" menu is drawn for a mouse, and on touch for every host except the
  // collapsible one, where the file picker opens directly. The guide's
  // predicate stays keyed on the device: its locations sit on the main chat,
  // which is that collapsible host.
  useGuidePredicate('mouse_input', !isTouchDevice())
  const [attachControlRow, controlRowEdges, remeasureControlRow] = useScrollEdges<HTMLDivElement>()
  // The control row's chips are prop-driven (the auto-nudge loop chip, the
  // approval-mode picker) and appear or change label while the row keeps its
  // own box, so neither the ResizeObserver nor a scroll event reports the new
  // content width — only this remeasure can refresh the cue. Boolean presence,
  // not the callback itself: the handler's identity may change every render
  // and would re-run the effect for nothing.
  const hasAutomation = !!onAutomationClick
  // Not on mount: the row's observer measures it on its first delivery, and a
  // read here would force a layout inside the commit that opens a session.
  const controlRowMountedRef = useRef(false)
  useEffect(() => {
    if (!controlRowMountedRef.current) { controlRowMountedRef.current = true; return }
    remeasureControlRow()
  }, [hasAutomation, automation, approvalMode, isMobile, remeasureControlRow])
  const ime = useImeGuard()
  const resolvedPlaceholder = placeholder || i18nT(terminal.canAdvertise
    ? 'components.chatInput.message_placeholder_terminal'
    : 'components.chatInput.message_placeholder', { bot: botName })
  // An icon swap alone announces nothing, so the empty-state placeholder carries
  // the explanation — and it names typing as the other way out, so the morph
  // never feels like a trap.
  //
  // But ONLY when the transcript actually shows a broken turn. The default
  // placeholder is not dead space: it is the only surface that teaches the three
  // sigils (`/command · @file · $skill`), so overriding it unconditionally would
  // delete that hint for every returning chat and leave it visible only in a
  // brand-new one. On the dashboard the two conditions now coincide — ChatPage
  // gates the control on the interruption itself — but this component is still
  // callable with `continuable` alone, and in that case the hint survives and
  // the labeled Resume button carries the affordance on its own.
  // The one expression both surfaces key off: the composer offers Resume
  // exactly when the loop chip must stop pulsing. Hoisted so the two cannot
  // drift — recomputing it at each site is how the chip silently regresses to
  // claiming active work over a dead session.
  const resumeOffered = !!(continuable && onContinue && continueIsRecovery)
  const continuePlaceholder = !resumeOffered ? '' : restoredQueueCount > 1
    ? i18nT('components.chatInput.turn_interrupted_restored_queue', { count: restoredQueueCount })
    : i18nT(restoredQueueCount === 1 ? 'components.chatInput.turn_interrupted_restored_card'
      : resumeAfterSignIn ? 'components.chatInput.turn_interrupted_sign_in_first'
      : 'components.chatInput.turn_interrupted_press_resume')
  const continueLabel = i18nT(continueIsRecovery
    ? 'components.chatInput.resume_interrupted_turn'
    : 'components.chatInput.continue_thread')
  // A peer session's threshold is the peer's; this machine has none to show.
  const autoCompactThreshold = useAutoCompactThreshold({ activeSlot: sessionOnPeer ? null : activeSlot, ctxPopoverOpen, queryClient, dispatch })
  const { composerCollapsed, collapsedBarRef, collapseComposer, expandComposer, collapsedDraftLine } = useComposerCollapse({ collapsible, composerControl, value })
  // The message box's guide scope (`composer.box`): a step through the
  // collapsed bar completes the moment the box reads open again.
  useGuideRevealScope('composer.box', !composerCollapsed)
  const collapseMenuRow = collapsible ? collapseMenuRowElement(() => { setPlusOpen(false); collapseComposer() }) : null
  // Refs mirror frequently-changing props/state read from inside the keydown handler
  // so it doesn't re-create on every keystroke.
  const valueRef = useRef(value)
  valueRef.current = value
  // Mirror the paste blocks so the undo-recording effect (keyed on
  // [value, autoFocusKey], not pasteBlocks) always snapshots the freshest set.
  const pasteBlocksRef = useRef(pasteBlocks)
  pasteBlocksRef.current = pasteBlocks
  // True when the latest `value` change came from a real DOM edit (user typing,
  // IME, execCommand) rather than a parent-driven prop change (slot draft
  // restore). Lets the slot-settling logic tell a keystroke apart from the
  // draft restore regardless of whether ChatPage restores sync or async.
  const valueFromUserRef = useRef(false)
  // Written by the optimizer during render; the undo recorder (called before
  // it) and the keydown handler read it at effect and event time.
  const optimizingRef = useRef(false)

  useComposerFocus({ autoFocusKey, disabled, isMobile, composerControl, lexicalControlRevision, typedCommandMenus, composerCollapsed, expandComposer })
  const { manualHeight, setManualHeight, isTouch, dragging, dragMinHRef, inputResize, resizeHandleLifecycleRef, resetHeight } = useManualHeight({
    wrapperRef, pendingFilesCount: pendingFiles.length, pendingSessionsCount: pendingSessions.length,
  })
  const promptHistory = usePromptHistory()

  // Reset manual height when input is cleared (new message sent)
  const prevValueRef = useRef(value)
  useEffect(() => {
    if (prevValueRef.current && !value) {
      resetHeight()
      // Picker open state is derived only in the editor's own change handler, so
      // the parent-driven send-clear would otherwise leave a stale menu open.
      closePickers()
    }
    // Exit history mode when value diverges from the recalled message
    // (user edited it, or the send pipeline cleared it).
    promptHistory.exitIfDiverged(value)
    prevValueRef.current = value
  }, [value, resetHeight, closePickers, promptHistory])

  // ChatInput is one instance shared by every slot, so a switch would carry the
  // previous tab's menu over; an unsent draft never hits the clear above.
  useEffect(() => {
    closePickers()
    // Prompt-history browsing belongs to the slot it started in.
    promptHistory.endBrowsing()
  }, [slotId, closePickers, promptHistory])

  const { handleUndoKey, stepUndoHistory, appendBoundary, endUndoBurst, removeFileEndingUndoBurst, removeDirEndingUndoBurst, reseed: reseedUndoHistory } = useUndoHistory({
    value, pasteBlocks, autoFocusKey, composerControl, pasteBlocksRef, valueFromUserRef, optimizingRef, onChange, onPasteBlocksChange, onRemoveFile, onRemoveDir, inputRef, ime,
  })
  const listContinuation = useTextareaListContinuation(pasteBlocksRef, ime, endUndoBurst)
  const attachListContinuation = listContinuation.ref
  const setComposerTextareaRef = useCallback((textarea: HTMLTextAreaElement | null) => {
    setTextareaRef(textarea)
    attachListContinuation(textarea)
  }, [setTextareaRef, attachListContinuation])
  const { optimizeError, setOptimizeError, optimizePending, optimizing, optimizePrompt, cancelOptimize, optimizeBusy, sayBusy } = usePromptOptimizer({
    slotId, chatStore, valueRef, pasteBlocks, onChange, onOptimizeResult, lexicalComposer, lexicalLoadFailed, composerControl, placeCaret, inputRef,
    valueFromUserRef, optimizingRef, appendUndoBoundary: appendBoundary, terminalCommands, optimizerMentionGuard,
    composerDisabled: disabled || typingLocked,
  })
  useEffect(() => { onOptimizingChange?.(optimizing) }, [optimizing, onOptimizingChange])
  useComposerEditableLog({ disabled, optimizing, typingLocked, voiceRecording, voiceTranscribing })
  // A locked composer (a memory-mode switch is moving its draft) must not
  // start an optimize: the rewrite would land in the slot being deleted.
  // Every optimize entry, Send included, goes through here.
  const optimizeUnlessLocked = useCallback(() => !disabled && optimizePrompt(), [disabled, optimizePrompt])
  // Enter, Send and the Lexical send; every other send keeps today's path.
  const sendOrOptimize = useOptimizeBeforeSend({
    enabled: promptOptimizer && connected && !disabled && !terminal.active && !isRunning && !typingLocked && !voiceTranscribing && !holdSend,
    slotId, value, optimize: optimizeUnlessLocked, onBusy: sayBusy, send: fireComposer,
  })
  const { promptStash, promptStashChord, stashTouchHost, stashInOverflow } = useComposerPromptStash({
    enabled: promptStashEnabled, slotId, value, blocks: pasteBlocks, onChange, onBlocksChange: onPasteBlocksChange, reseedUndoHistory,
    // A typing lock keeps another collaborator's draft read-only until the
    // lease ends, so the stash must neither clear nor replace it.
    inert: disabled || optimizing || voiceRecording || voiceTranscribing || typingLocked,
    attachmentCount: pendingSessions.length + (pendingQuote ? 1 : 0) + (uploading || holdSend ? 1 : 0) + (knowledgeChip ? 1 : 0),
    pendingFiles, onPendingFilesChange: onPendingFilesChangeProp ?? mention?.onPendingFilesChange,
    rowsInOverflow: stashRowsInOverflow, menuGlyph: stashMenuGlyph, trackSendRef: promptStashTrackSendRef,
  })
  // A file-tree row dropped here goes to the host's "Add to chat" handler;
  // OS file and text drags fall through to the host's handlers.
  // A typing-locked composer takes no drop at all: a tree row, a folder path
  // or a file would each change the kept draft, and `readOnly` stops none of
  // those programmatic edits.
  const treeDrop = useComposerTreeDrop({
    enabled: !disabled && !optimizing && !typingLocked,
    project: project ?? '',
    onTreeEntryDrop,
    clampDropOffset,
    getControl: composerControl,
    containerRef: wrapperRef,
    onDragOver,
    onDragLeave,
    onDrop: typingLocked ? undefined : onDrop,
  })
  const {
    mirrorRef, hoverRef, pastePreviewPanelId, setPastePreviewPanelId, rawPasteRef, noteKeyDown,
    handleTokenKey, handlePaste, handleTextareaClick, handleSelectSnap, handleCopy, handleCut,
  } = usePasteTokens({ value, onChange, pasteBlocks, onPasteBlocksChange, showFullPastes, fencePastedCode, onUploadFiles, inputRef, valueRef, valueFromUserRef, recordCaret, ime, mentionEditRange })
  // The textarea's Cmd/Ctrl+Shift+Enter optimize chord, for the Lexical
  // composer. Unset when the host opted out of the optimizer, so the chord
  // falls through to the send rules there too.
  const lexicalOptimizeChord = useMemo(
    () => (promptOptimizer ? () => { if (connected) optimizeUnlessLocked() } : undefined),
    [promptOptimizer, connected, optimizeUnlessLocked],
  )
  // A bare Escape in the prompt box cancels an in-flight optimize, yielding to
  // a picker, dictation, an approval, a dialog, IME composition or an Escape
  // that stopped voice read-back. Wired into BOTH editors: the textarea's
  // keydown and the rich-text editor's Escape command. Escape never stops a
  // running turn; the Stop button does.
  const composerEscape = useComposerOptimizeEscape({
    anyPickerOpenRef, voiceRecording, voiceDrainCancellable, hasApproval, approvalNudgeActive,
    optimizingRef, onCancelOptimize: cancelOptimize, onCloseSidePanel,
  })
  // While an optimize runs or a typing lock holds it, the rich-text editor is
  // not editable, so Lexical drops key events and its Escape command never
  // fires (issue #22470). This composer then answers Escape through the shared
  // Escape stack, on the same gate; a typing lock arms it only while there is a
  // side panel to close. It owns a press aimed inside it (under the lock alone,
  // inside its editor, not Take over or Stop), or at the page body (where focus
  // lands once the locked editor drops it) while it last held focus. The
  // textarea keeps its own keydown path, so a press aimed at it is passed on.
  const ownsFocusRef = useRef(false)
  useEffect(() => {
    ownsFocusRef.current = !!wrapperRef.current?.contains(document.activeElement)
    const onFocusIn = (e: FocusEvent) => { ownsFocusRef.current = !!wrapperRef.current?.contains(e.target as Node) }
    document.addEventListener('focusin', onFocusIn)
    return () => document.removeEventListener('focusin', onFocusIn)
  }, [])
  const lockedRich = lexicalComposer && !lexicalLoadFailed && typingLocked
  const lockedRichClosesPanel = lockedRich && !!onCloseSidePanel
  useEscapeLayer(optimizing || lockedRichClosesPanel, e => {
    if (e.altKey || e.ctrlKey || e.metaKey || e.shiftKey || !(optimizingRef.current || lockedRichClosesPanel)) return 'pass'
    const target = e.target as Element | null
    const own = optimizingRef.current ? target : target?.closest?.('[data-lexical-composer]') ?? null
    const inside = !!own && !!wrapperRef.current?.contains(own)
    if (!inside && !(target === document.body && ownsFocusRef.current)) return 'pass'
    if (target?.tagName === 'TEXTAREA') return 'pass'
    return composerEscape(e, { native: e, composing: e.isComposing || e.keyCode === 229 }) ? 'take' : 'yield'
  }, ESCAPE_PRIORITY.composer)
  const lockedKeyDown = useTypingLockKeys({
    lockedRich, isRunning,
    sendOnEnter, connected, fireComposer: sendOrOptimize, wrapperRef, ownsFocusRef, optimizingRef, escapeKey: composerEscape, ime,
  })
  const handleKeyDown = useComposerKeyDown({
    rawPasteRef, handleUndoKey, endUndoBurst, handleTokenKey, onMentionKey, promptOptimizer: promptOptimizer && !terminal.active, connected, optimizePrompt: optimizeUnlessLocked, sendOnEnter, onChange, onPasteBlocksChange, valueFromUserRef, optimizingRef,
    fireComposer: sendOrOptimize, ime, sentMessages, onEditLastRequest, anyPickerOpenRef, promptHistory, valueRef, inputRef, pasteBlocksRef, escapeKey: composerEscape,
  })
  const { handleTextareaChange, handleLexicalChange, beforeInputRef } = useEditorInput({ onChange, valueFromUserRef, openPickersForText, recordCaret, lexicalControlRef, voiceCaretRef, mentionEditRange, inputRef })
  // Compose the textarea ref: the existing wiring (autosize + list continuation)
  // and the value-change seam's native `beforeinput` listener. Stable identity
  // so the textarea's listeners are not detached/re-attached every render.
  const composedTextareaRef = useCallback((textarea: HTMLTextAreaElement | null) => {
    setComposerTextareaRef(textarea)
    beforeInputRef(textarea)
  }, [setComposerTextareaRef, beforeInputRef])

  const hasSessionRefs = pendingSessions.length > 0
  // A staged quote is a draft for the send gates below, but NOT a strip: it
  // lives inside the text area, so it must not join `stripsMounted`, whose
  // measurement waits for a strip box that would never appear.
  const hasQuote = !!pendingQuote
  const uploadsRunning = useComposerUploadsRunning(uploadSlot)
  const { terminalHeaderRef, fileStripRef, sessionStripRef, stripH } = useStripHeights({
    terminalActive: terminal.active, pendingFilesCount: pendingFiles.length, pendingDirsCount: pendingDirs.length, hasSessionRefs, uploadsRunning, setManualHeight, dragMinHRef,
  })
  /** True when the composer holds something a send would carry.
   *
   *  Hoisted because the hold-to-talk gate has to agree with the send button, and
   *  an inline fifth copy is how that agreement rots. It replaces exactly ONE
   *  inline spelling (the mid-turn split-send branch); the resume and idle-send
   *  branches keep theirs, because they ask a DIFFERENT question — they include
   *  `hasSessionRefs` and this deliberately does not.
   *
   *  That exclusion is the point, not an oversight: a session ref is an
   *  attachment, not text to read back and edit, so dictating while one is
   *  pending is a normal thing to want and hold mode stays available for it. A
   *  refs-only composer therefore keeps the hold bar while the send button is
   *  live, which is correct for both. */
  const composerHasDraft = !!value.trim() || pendingFiles.length > 0 || hasQuote
  const {
    transcribeInFlight, transcribingIsHonest, micHeldElsewhere, micBlocked, micOwnerTitle, micHeldElsewhereLabel,
    setHoldTarget, touchPtt, voiceHoldMode, micIsModeSwitch, voiceSettling, textareaParked, toggleVoiceMode, micLabel, micKeyShortcuts, holdBarLabel,
    voiceModePlaceholder, sendZone, setPointerHoldTarget,
  } = useHoldToTalk({
    onVoiceStart, onVoiceStop, onVoiceCancel, voiceCaptureActive, voiceRecording, voiceTranscribeActive, voiceTranscribing, voiceDownload, voiceSubmitOnRelease, voiceEditedDuringCapture, voiceSlideToSend, voicePttBinding,
    voiceBusyElsewhere, voiceBusyElsewhereSession, composerHasDraft, disabled, typingLocked, optimizing, placeholder, holdCaret, voiceSendSteers: steerActive && !steerAuto && !terminal.active,
  })
  // The name in the status row is the way there: one click switches to the
  // chat that holds the mic, where the user can end the capture.
  const micHeldElsewhereAction = micOwnerTitle && voiceBusyElsewhereSession
    ? { label: micOwnerTitle, onClick: () => { void dispatch(switchSlot({ key: voiceBusyElsewhereSession, announceOnMissing: true, gesture: true })) } }
    : undefined
  // One-row shape (`inlineToolbarWhileFits`): the text still fits on the single
  // line, nothing but text is staged, and no mode owns the box's shape itself.
  // Files, folders, a quote and session refs are strips ABOVE the text, and a
  // strip has no place on a single line. A pinned manual height is the user asking for
  // a tall box, so it wins over the one-row default.
  const oneRowProbeRef = useRef<HTMLDivElement>(null)
  const leftClusterRef = useRef<HTMLDivElement>(null)
  const rightClusterRef = useRef<HTMLDivElement>(null)
  const [textFitsOneRow, setTextFitsOneRow] = useState(true)
  /** The shape the box is in, for the measure that runs at event time. */
  const inlineRef = useRef(false)
  // Whether the draft fits the ONE-ROW text column, measured on a hidden probe
  // at that column's width whatever shape the box is in. Measuring the live
  // textarea would not do: in the two-row shape it is the full box wide, so a
  // draft that wrapped on the single row fits again there, and the box would
  // flip back and forth on every keystroke near the boundary. The probe's
  // column is the box minus the two button clusters (the same buttons in both
  // shapes) and their edge padding, so the answer is the same from either side.
  useLayoutEffect(() => {
    if (!inlineToolbarWhileFits) return
    const probe = oneRowProbeRef.current
    const wrap = wrapperRef.current
    if (!probe || !wrap) return
    const measure = () => {
      const left = leftClusterRef.current?.offsetWidth ?? 0
      const right = rightClusterRef.current?.offsetWidth ?? 0
      // The clusters wear their edge padding (`pl-1.5` / `pr-1.5`) only in the
      // one-row shape, where `offsetWidth` already includes it; in the two-row
      // shape they sit in the padded bottom row and the column has to give the
      // padding up itself. Measured the same from either side, or a draft in
      // that band would fit on two rows and not on one and the box would spring
      // between the shapes with no keystroke. `clientWidth` excludes the border.
      // The one-row column also reaches ONE_ROW_TEXT_PULL_PX under the left
      // cluster, so it is that much wider than the space between the clusters.
      const pad = inlineRef.current ? 0 : ONE_ROW_CLUSTER_PAD_PX
      probe.style.width = `${Math.max(0, wrap.clientWidth - left - right - pad + ONE_ROW_TEXT_PULL_PX)}px`
      probe.textContent = value
      const lineHeight = parseFloat(getComputedStyle(probe).lineHeight) || 0
      // A newline is a second line whatever the width; otherwise the probe
      // wraps where the textarea would and its height says so.
      setTextFitsOneRow(!value.includes('\n') && (value === '' || probe.scrollHeight <= lineHeight + 1))
    }
    measure()
    // The column changes with the window and the panes beside it.
    if (typeof ResizeObserver === 'undefined') return
    // A side panel sliding resizes the column on every frame: measure once when
    // it rests (utils/panelSlide), not on every frame.
    const ro = new ResizeObserver(() => { if (slideHeld()) afterSlide(measure); else measure() })
    ro.observe(wrap)
    return () => { ro.disconnect(); forgetAfterSlide(measure) }
  }, [inlineToolbarWhileFits, value, showGhost, composerCollapsed])
  // Every status line the box draws above or below the text is a strip too:
  // the send-held notice while an upload is in flight, the voice bar's
  // Recording strip (drawn while recording whenever the dictation panel is
  // not), its idle states (an error, a model download, a cancellable drain,
  // the mic-held-elsewhere and dictation-landed notices), and the prompt
  // stash's status line (a notice, an error or a stashed count), and the
  // running uploads' chips (UploadingStrip), drawn even with an empty draft.
  // On the single row each would be one more flex item beside the text and squeeze it.
  const inBoxStatusStrip = (holdSend && (composerHasDraft || hasSessionRefs)) || uploadsRunning || voiceRecording ||
    !!voiceError || !!voiceDownload || voiceDrainCancellable || micHeldElsewhere || voiceHeldLanded ||
    (promptStashEnabled && (!!promptStash.error || !!promptStash.notice || promptStash.count > 0))
  const inlineToolbar = inlineToolbarWhileFits && textFitsOneRow && !pendingFiles.length && !pendingDirs.length && !hasQuote && !hasSessionRefs && !inBoxStatusStrip && manualHeight === null &&
    !terminal.active && !voiceHoldMode && !showDictation && !lexicalLoadFailed
  // The list-indent hint's row sits under the text and shows while the textarea has
  // focus; blurred, it stays laid out but hidden, so focus never resizes the box. On
  // the one-row shape it stays screen-reader only, as a row there would squeeze the text.
  const listHintRow = draftHasListLine && !listHintDismissed && !(lexicalComposer && !lexicalLoadFailed) && !inlineToolbar && !(showDictation || voiceHoldMode)
  const listHintShown = listHintRow && textareaFocused
  useEffect(() => {
    if (!listHintShown) setListHintSaveError(null)
  }, [listHintShown])
  inlineRef.current = inlineToolbar
  const reduceMotion = useReducedMotion()
  // The box's height (`inlineToolbarWhileFits` only), measured off the inner
  // box, which keeps its natural height; the sizer around it takes that number
  // and clips meanwhile. ONLY the change of shape animates: the toolbar going
  // under the text and coming back up. A line wrapping or going away inside
  // the two-row shape lands at once, as it does in every other composer -- a
  // box that eases on every wrapped line trails the caret. The flip is noted
  // in a layout effect (which runs before the observer delivers the new
  // height) and consumed by the one measure that follows it. `null` until the
  // first measure and under a pinned manual height (the drag sets the inner
  // box's height itself), when the sizer is simply `auto`.
  const [box, setBox] = useState<{ height: number; animate: boolean } | null>(null)
  const lastBoxRef = useRef<{ height: number; animate: boolean } | null>(null)
  const shapeFlipRef = useRef(false)
  const prevInlineRef = useRef(inlineToolbar)
  const [shapeAnimating, setShapeAnimating] = useState(false)
  useLayoutEffect(() => {
    if (prevInlineRef.current === inlineToolbar) return
    prevInlineRef.current = inlineToolbar
    shapeFlipRef.current = true
    // The text column's slide (below) runs on the same window.
    setShapeAnimating(true)
    const t = setTimeout(() => setShapeAnimating(false), SHAPE_FLIP_WINDOW_MS)
    return () => clearTimeout(t)
  }, [inlineToolbar])
  useLayoutEffect(() => {
    if (!inlineToolbarWhileFits) return
    const wrap = wrapperRef.current
    if (!wrap) return
    const measure = () => {
      const height = Math.round(wrap.getBoundingClientRect().height)
      const animate = shapeFlipRef.current
      // A width-only resize (a side panel sliding fires one every frame) keeps
      // the same box: no new object, so the composer does not re-render.
      const last = lastBoxRef.current
      shapeFlipRef.current = false
      if (last && last.height === height && last.animate === animate) return
      lastBoxRef.current = { height, animate }
      setBox(lastBoxRef.current)
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(wrap)
    return () => ro.disconnect()
  }, [inlineToolbarWhileFits, showGhost, composerCollapsed])
  const sizerPinned = inlineToolbarWhileFits && manualHeight === null && box !== null
  // Shown only where nothing above it in the chain below would win, so Tab never fills a box whose placeholder says something else.
  const fillFromSuggestion = useCallback((v: string) => { valueFromUserRef.current = true; onChange(v) }, [onChange])
  const followUpGhost = useFollowUpGhost({ options: followUpOptions, value, onUserEdit: fillFromSuggestion, composerControl, claimKey: ime.claimKey,
    enabled: !touchInput && !!onFollowUpSelect && !showGhost && connected && !typingLock && !disabledProp && !voiceRecording && !transcribingIsHonest && !continuePlaceholder && !voiceModePlaceholder && !optimizing })
  const activePlaceholder = !connected ? offlinePlaceholder : typingLock ? '' : disabledProp ? (lockedPlaceholder ?? i18nT('components.chatInput.stopping')) : voiceRecording ? i18nT(voiceMuted ? 'components.chatInput.muted_click_mic_to_stop' : 'components.chatInput.recording_click_mic_to_stop') : transcribingIsHonest ? i18nT('components.chatInput.transcribing_please_wait') : continuePlaceholder || voiceModePlaceholder || followUpGhost.placeholder || resolvedPlaceholder
  // The sigil hint is a label and may be cut to one line. Every other
  // placeholder here is a sentence the user needs whole, so it still wraps —
  // including a caller's own `placeholder`, which `resolvedPlaceholder` carries.
  const placeholderIsHint = !placeholder && activePlaceholder === resolvedPlaceholder
  const { handleInput } = useTextareaAutosize({ inputRef, mirrorRef, value, prefillHint, manualHeight, dragging, textareaParked, activePlaceholder, boxMounted: !showGhost && !composerCollapsed })
  // The send slot's busy branch: a turn runs (or a stop is under way) and there
  // is a stop or steer path. Read by the cluster below.
  const busySendSlot = busyMode !== 'responsive' && (isRunning || stopState === 'soft_pending' || stopState === 'killing') && !!(onStop || (!terminal.active && canSteer && onSteer))
  // Not under a typing lock: the draft is another person's until it ends.
  const optimizeOffered = promptOptimizer && !terminal.active && !typingLocked
  const optimizeBlocked = !value.trim() || optimizePending || !connected || disabled
  // "Optimize prompt" is a menu row, idle or mid-turn, in ONE place (#41795):
  // the "+" menu where "+" is a menu, else the ⋯ overflow -- the same rule
  // the stash rows follow, so a touch host keeps it one tap from the row. It
  // rewrites the draft and never sends, so it is offered while a turn runs
  // too (#23572). Progress shows on the composer's own optimize overlay.
  const optimizeInOverflow = optimizeOffered && stashRowsInOverflow
  // A single mutation backs this instance, so only one optimize runs at a
  // time: `optimizeBlocked` reads the RAW pending flag, and the label says a
  // different chat holds it.
  const optimizeRowLabel = optimizePending && !optimizing
    ? i18nT('components.chatInput.optimize_prompt_busy_optimizing_another_chat')
    : i18nT('components.chatInput.optimize_prompt')
  const optimizeRowTitle = !connected
    ? offlineProps(connected, i18nT('utils.offline.optimize')).title
    : optimizePending && !optimizing
      ? i18nT('components.chatInput.optimizing_another_chat_please_wait')
      : touchInput ? undefined : i18nT('components.chatInput.optimize_prompt_2', { shortcut: platformShortcut('Cmd+Shift+Enter') })
  const plusOptimizeRow = optimizeOffered && !optimizeInOverflow ? (
    <button
      type="button"
      // Focus goes back to "+" first: the menu is portalled outside the
      // composer, and Escape cancels an optimize only while the composer
      // owns focus.
      onClick={() => { plus.plusBtnRef.current?.focus(); plus.setPlusOpen(false); optimizeUnlessLocked() }}
      disabled={optimizeBlocked}
      title={optimizeRowTitle}
      data-testid="composer-menu-optimize"
      className="w-full flex items-center gap-2.5 px-2 py-1.5 rounded-lg bg-transparent hover:bg-bg-hover transition-colors cursor-pointer text-left disabled:opacity-40 disabled:cursor-not-allowed disabled:hover:bg-transparent"
    >
      <Sparkles size={14} className="w-4 shrink-0 text-muted lucide-inline" />
      <div className="min-w-0 text-[12px] font-medium text-text">{optimizeRowLabel}</div>
    </button>
  ) : null

  return (
    // 'input-area' is a stable theming hook — see website/docs/theming-contract.md
    <div ref={inputAreaRef} className={`input-area px-4 pb-1 ${hasApproval ? 'pt-0' : 'pt-1'} mx-auto w-full flex flex-col`}
      style={{ maxWidth: 'var(--mc-input-width, 900px)', ...(manualHeight !== null ? { minHeight: (INPUT_DRAG_MIN_H + stripH + keyboardLift) + 'px' } : {}), ...(keyboardLift > 0 ? { paddingBottom: `calc(0.25rem + ${keyboardLift}px)`, ['--glass-shelf-lift' as string]: `${keyboardLift}px` } : {}) }}>

      {/* Knowledge context chip */}
      {!showGhost && knowledgeChip}
      <RunInTerminalConfirm
        open={!!terminal.confirmation}
        command={terminal.confirmation?.code ?? ''}
        workspaceLabel={terminal.confirmation?.project}
        usesDefaultDirectory={!!terminal.confirmation && !terminal.confirmation.project}
        warnReason={terminal.confirmation?.warnReason}
        onConfirm={terminal.confirm}
        onCancel={terminal.cancelConfirmation}
      />
      {/* No hand-off: the command draft must survive a failed terminal startup.
          On the dock's glass at the `thick` step, as the Read aloud bar is: the
          notice alone lets the transcript under the dock show through it. The
          block one is `nested` on a danger pane; the inline one keeps a plain
          pane, where its red text holds AA contrast. */}
      {terminal.failure === 'limit' && (
        <Glass variant="chip" thickness="thick" radius={8} className="glass-danger mb-1.5 px-3 pb-2.5">
          <ErrorNotice nested message={i18nT('components.chatInput.terminal_limit')} onDismiss={terminal.dismissFailure} />
        </Glass>
      )}
      {terminal.failure === 'failed' && (
        <Glass variant="chip" thickness="thick" radius={8} className="mb-1.5 flex px-3 py-1.5">
          <ErrorNotice message={i18nT('components.chatInput.terminal_failed')} variant="inline" onDismiss={terminal.dismissFailure} />
        </Glass>
      )}

      {/* Ghost follow-up bubbles floating above input */}
      {!showGhost && ((followUpOptions && followUpOptions.length > 0) || (!!followUpNotes?.length && onFollowUpNote)) && onFollowUpSelect && (
          <FollowUpBar options={followUpOptions ?? NO_FOLLOW_UP_OPTIONS} picked={followUpPicked ?? new Set()} onSelect={selectFollowUp} onSend={fireFollowUp} quickSend={quickSend} multi={followUpMulti} layout={followUpLayout} sourceKey={followUpSourceKey} pendingOptions={followUpPendingOptions} refusedOptions={followUpRefusedOptions} error={followUpError}
            actionScope={slotId} notes={followUpNotes} onNote={onFollowUpNote} />
      )}

      {/* Tip / folder-suggestion band — LAST above the composer so it always
          hugs the input box. Options (FollowUpBar) answer the assistant's
          question and belong with the transcript above; the tip is an ambient
          note attached to the composer, so a taller options row must never
          push it away from the box. */}
      {aboveComposer}

      {/* Drag handle — sits above approval bar or input, on pointer devices only */}
      {/* Pointer-drag resize handle for the message input (double-click resets).
          Resize is a pure visual enhancement — the textarea already auto-sizes to
          its content and there is no per-pixel keyboard resize gesture — so the
          handle is aria-hidden and carries no interactive semantics.

          Absent under a finger, and its absence is the feature: the reset is a
          double-click, so on touch the gesture could only ever pin the height, never
          undo it. See `useManualHeight` (chat-input/sizing.ts) for why the
          persisted value is disregarded there too.

          Its 6px box is ALSO the only thing separating the strip above (the
          options row, the tip band) from the composer box — so dropping the
          handle on touch dropped that separation with it, and the options row sat
          flush against the input. Touch therefore keeps the box and drops only
          the affordance, which puts the composer at the same offset under both
          pointer types instead of leaving the gap a side effect of a
          pointer-only control.

          A COLLAPSED composer takes the same branch, for the same reason stated
          the other way round: there is no box left to resize, so the affordance
          would pin a height nobody can see being pinned — while the 6px box is
          still the only thing separating the strip above from the bar that
          replaces the composer. Keep the box, drop the affordance. */}
      {!showGhost && (isTouch || composerCollapsed
        ? <div aria-hidden="true" data-testid="composer-top-gap" className="h-[6px] shrink-0" />
        : <div
        ref={resizeHandleLifecycleRef}
        aria-hidden="true"
        data-testid="composer-resize-handle"
        className="flex items-center justify-center h-[6px] cursor-row-resize group/drag"
        style={{ touchAction: 'none' }}
        {...inputResize}
        onDoubleClick={resetHeight}
        title={i18nT('components.chatInput.drag_to_resize_double_click_to_reset')}
      >
        <div className="w-12 h-[3px] rounded-full bg-border group-hover/drag:bg-accent group-active/drag:bg-accent-hover transition-all duration-200 opacity-0 group-hover/drag:opacity-100" />
      </div>)}

      <SpawnApprovalCard {...spawnApprovals} hasApproval={hasApproval} />

      {/* Approval bar — always-visible button row, with a "ghost pill"
       *  detail mirror that grows in when the inline pill scrolls out of
       *  viewport. Buttons stay anchored on the same row across both states
       *  for stable muscle memory.
       *
       *  Two stacked <AnimatePresence>s:
       *    outer  → mounts/unmounts the whole bar with the approval lifecycle
       *    inner  → toggles the ghost pill based on inline-pill viewport state
       */}
      {/* The dock pane. ONE Liquid Glass surface (components/Glass.tsx) holds the
          approval bar, the notices, the composer and the collapsed bar, so a bar
          fused to the composer's top shares its pane instead of meeting it at a
          seam; it is always mounted so an approval landing never remounts the
          editor. It wears the same neutral `glass-shadow` as every other glass
          pane (and, like every glass pane, does not change on focus -- no theme
          color, no step; the caret is the indicator), and adds the approval glow
          while a decision is pending: the glow takes the shadow slot. */}
      <Glass
        // A capsule in the one-row shape: the radius is half the row's height
        // (44px of text line inside a 1px border), and 16px otherwise. The rim
        // is sized from the TWO-row height in both shapes, or the lit edge
        // would thin to half its width every time the draft is cleared.
        radius={inlineToolbar ? COMPOSER_ONE_ROW_RADIUS : COMPOSER_RADIUS}
        rimSize={inlineToolbarWhileFits ? COMPOSER_RIM_FROM_PX : undefined}
        data-testid="composer-dock"
        {...GUIDE_KEEP_CLEAR}
        className={`${hasApproval ? 'glass-shadow approval-glow' : 'glass-shadow'}${inlineToolbarWhileFits ? ' transition-[border-radius] duration-200' : ''}`}
      >
      <AnimatePresence>
        {pendingApproval && approvalId && (
          <motion.div
            initial={{ opacity: 0, y: 8 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: 8 }}
            transition={{ type: 'spring', damping: 25, stiffness: 300, mass: 0.8 }}
          >
          {/* The mirror and warning scroll so the buttons fit in a short pane.
              shortcut: a sub-agent's task line gives way with them and is cut, not
              scrolled; make it scroll if a cut line is ever reported. */}
          <div data-testid="approval-card" {...{ [DOCK_CARD_ATTR]: '' }} className={`group/card bg-[color-mix(in_srgb,var(--warn)_12%,transparent)] ${showGhost ? 'rounded-2xl' : 'rounded-t-2xl border-b border-[color:var(--glass-edge)]'} ${approvalDenyRule ? `flex flex-col ${DOCK_CARD_MAX_H}` : ''} transition-[border-radius,border-color,border-width] duration-300 ease-[cubic-bezier(0.4,0,0.2,1)]`}>
              <AnimatePresence initial={false}>
                  {showGhost && (
                      <motion.div
                          key="ghost"
                          initial={{ height: 0, opacity: 0, y: -6 }}
                          animate={{ height: 'auto', opacity: 1, y: 0 }}
                          exit={{ height: 0, opacity: 0, y: -6 }}
                          transition={{ type: 'spring', damping: 24, stiffness: 280, mass: 0.7 }}
                          style={{ overflow: 'hidden' }}
                          className="relative flex flex-col min-h-0 shrink-[999]"
                      >
                          <GhostScrollBox className="peer px-3.5 pt-2.5 pb-1" data-testid="approval-ghost-scroll">
                              <div className="inline-flex items-start gap-1 text-[13px] font-mono px-2 py-0.5">
                                  <Lock size={12} className="text-warn shrink-0" style={{ marginTop: '3px' }} />
                                  <span className="text-muted break-words min-w-0 line-clamp-2">{approvalLabel}</span><RaisedBy name={approvalRaisedBy} />
                              </div>
                              <AskedBySubagent name={approvalAskedBySubagent} />
                              <ToolDetails
                                  purpose={approvalPurpose}
                                  pillLabel={approvalLabel}
                                  toolName={approvalLabelRaw}
                                  input={approvalToolInput}
                                  output=""
                                  auto={false}
                                  pending={true}
                                  ts={approvalTs}
                                  hasEntry={!!approvalToolInput}
                                  fmtTime={t => t ? fmtDateFields(t, { hour: '2-digit', minute: '2-digit' }) : ''}
                                  barColor="color-mix(in srgb, var(--warn) 70%, transparent)"
                                  layoutId={`ghost-tool-detail-${approvalToolCallId || approvalId}`}
                                  compact
                                  payloadTabStop={!!approvalDenyRule}
                              />
                          </GhostScrollBox>
                          <div className="mx-3.5 h-px shrink-0 bg-[color-mix(in_srgb,var(--warn)_25%,transparent)] peer-[.hidden]:hidden" />
                      </motion.div>
                  )}
              </AnimatePresence>
              <ApprovalSubagentTask task={approvalSubagentTask} />
              <div className="flex items-center gap-1.5 px-3.5 py-2.5 select-none flex-wrap shrink-0" data-testid="approval-actions-row">
                  {(!showGhost || approvalDenyRule) && <div className={showGhost ? 'hidden group-has-[[data-cut]]/card:contents' : 'contents'}>
                      <Lock size={12} className="text-warn shrink-0" />
                      <span className="text-[13px] font-mono text-muted truncate flex-1 min-w-[10rem]">{approvalLabel}</span><RaisedBy name={approvalRaisedBy} /><AskedBySubagent name={approvalAskedBySubagent} />
                  </div>}
                  {showGhost && <div className="flex-1 min-w-0 group-has-[[data-cut]]/card:hidden" />}
                  {showGhost && approvalToolCallId && (
                      <button
                          type="button"
                          onClick={showInChat}
                          title={i18nT('components.chatInput.show_pending_tool_call_in_chat')}
                          aria-label={i18nT('components.chatInput.show_pending_tool_call_in_chat')}
                          className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-transparent border border-border text-muted text-[11px] cursor-pointer hover:text-text hover:border-border-strong hover:bg-bg-hover transition-colors"
                      >
                          <Target size={11} className="shrink-0" />
                          {i18nT('components.chatInput.show_in_chat')}
                      </button>
                  )}
                  <ApprovalActions approval={approval} slotId={slotId} />
              </div>
              {approvalDenyRule && <DenyOverrideWarning rule={approvalDenyRule} family={approvalDenyFamily} detail={approvalDenyDetail} command={approvalDenyCommand} />}
              {/* A1 hint: points at the footer mode picker. Withheld for unattended
                  sources (the picker governs THIS slot), the ghost state (picker
                  unmounted), an override card, the B2 nudge, and once the user has
                  found the picker (this link or a mode change). */}
              {!showGhost && !approvalIsUnattended && !approvalDenyRule && !approvalModeAdjusted && !approvalNudgeActive && approvalMode && (
                <div className="flex items-center gap-1.5 flex-wrap px-3.5 pb-2 -mt-1 text-[12px] text-muted select-none">
                  <span>{i18nT('components.chatInput.approval_hint_question')}</span>
                  <button
                    type="button"
                    className="inline-flex items-center gap-0.5 p-0 bg-transparent border-none text-accent text-[12px] cursor-pointer hover:underline"
                    onClick={() => {
                      // Discovery achieved: the picker is about to open under a
                      // spotlight, so the hint has done its job for good.
                      safeSetItem(APPROVAL_MODE_ADJUSTED_LS_KEY, '1')
                      setApprovalPickerSignal(n => n + 1)
                    }}
                  >
                    {i18nT('components.chatInput.approval_hint_adjust')}
                  </button>
                </div>
              )}
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Each notice row is a thick pane of its own: the composer's pane they
          sit in is the thin step, so a bare or tinted row let the transcript
          show through. The 6px margin keeps each pane's 8px corner inside the
          composer's rounded one, in both its shapes (16px and 23px). */}
      {optimizeError && (
        <Glass variant="chip" thickness="thick" radius={8} className="m-1.5 flex px-3 py-1.5">
          {/* No hand-off: the composer draft below (the prompt that was restored) is unsaved. */}
          <ErrorNotice
            variant="inline"
            testId="optimize-error"
            message={optimizeError}
            onDismiss={() => setOptimizeError('')}
          />
        </Glass>
      )}
      {optimizeBusy && (
        <Glass variant="chip" thickness="thick" radius={8} role="status" data-testid="optimize-busy" className="m-1.5 px-4 py-2 text-muted text-[13px]">{optimizeBusy}</Glass>
      )}
      {typeof approvalNotice === 'string' && approvalNotice && approvalNoticeKind === 'error' && (
        <Glass variant="chip" thickness="thick" radius={8} className="glass-danger m-1.5 px-3 pb-2.5">
          {/* No hand-off: the composer draft below is unsaved. */}
          <ErrorNotice
            nested
            testId="approval-decision-error"
            message={approvalNotice}
            onDismiss={() => setApprovalNotice(null)}
          />
        </Glass>
      )}
      {approvalNotice && (approvalNoticeKind === 'status' || approvalNoticeKind === 'settled') && (
        <Glass variant="chip" thickness="thick" radius={8}
          role="status"
          className="glass-warn flex items-center gap-2 px-4 py-2 m-1.5"
        >
          {approvalNoticeKind === 'settled' ? <CheckCircle size={12} className="text-ok shrink-0" /> : <Lock size={12} className="text-warn shrink-0" />}
          <span className="text-muted text-[13px]">{approvalNotice}</span>
        </Glass>
      )}
      {spawnApprovals.spawnLivenessError && (
        <Glass variant="chip" thickness="thick" radius={8} className="glass-danger m-1.5 px-3 pb-2.5">
          {/* No hand-off: the composer draft below is unsaved. Under the
              refusal, never over it: a failed liveness read after a gone
              verdict is a second fact, not a replacement for the first. */}
          <ErrorNotice
            nested
            testId="spawn-liveness-error"
            message={spawnApprovals.spawnLivenessError}
            onDismiss={spawnApprovals.dismissSpawnLivenessError}
          />
        </Glass>
      )}
      {approvalNotice && approvalNoticeKind === 'granted' && (
        // A grant that landed, not a block: its own clock icon, so the
        // confirmation never wears the warning lock or tint above.
        <Glass variant="chip" thickness="thick" radius={8} role="status" className="flex items-center gap-2 px-4 py-2 m-1.5">
          <Clock size={12} className="text-ok shrink-0" />
          <span className="text-muted text-[13px]">{approvalNotice}</span>
        </Glass>
      )}

      {!showGhost && prefillHint && (
        <Glass variant="chip" thickness="thick" radius={8} className="glass-accent flex items-center gap-2 px-4 py-2 m-1.5">
          <span className="text-accent text-[13px]"><ClipboardList className="lucide-inline" /> {i18nT('components.chatInput.plan_pre_filled_add_context_then_send')}</span>
        </Glass>
      )}

      {/* Only for a host that takes files: with no handler a picked file would go
          nowhere, and the hidden input would still be a keyboard tab stop. */}
      {onUploadFiles && <ComposerAttach id={fileInputId} ref={fileInputRef} aria-label={i18nT('components.chatInput.attach_files')} multiple accept={FILE_ACCEPT} className="sr-only" onFiles={onUploadFiles} />}
      {onUploadFiles && <SketchDialog open={sketchOpen} onOpenChange={setSketchOpen} onInsert={onUploadFiles} returnFocusRef={composerAnchorRef} />}
      {appActions.popover}

      {!terminal.active && <><KasComposerApprovals slotId={slotApprovalChrome ? slotId : null} /><ComposerPickerMenus pickers={pickers} value={value} onChange={onChange} composerAnchorRef={composerAnchorRef} sendOnEnter={sendOnEnter} hiddenCommands={hiddenCommands} project={project} agentName={agentName} onFileSelect={onFileSelect} onFileOpen={onFileOpen} filePathTail={!!mention} /></>}

      {/* Unified input container — drag-to-resize targets the inner div. */}
      {/* The composer's SHOWN state is initial === animate ({opacity:1,height:auto}),
          so entering it requires NO animation and it can never be stranded
          invisible. Only the transient collapse toward the approval "ghost" bar
          animates (exit -> {opacity:0,height:0}); any re-entry cancels that exit
          and snaps straight back to the shown state. An enter that animated from
          {opacity:0,height:0} to height:auto could be interrupted (e.g. an approval
          resolving while the chat tab is backgrounded, so requestAnimationFrame is
          throttled and the completion that restores height:auto never runs),
          stranding the motion.div at height:0/opacity:0 and hiding the input until
          a remount. Keeping the unmount-while-ghost behavior also means the
          collapsed composer is never a persistently focusable invisible element.

          `composerCollapsed` joins this gate rather than bringing its own
          mechanism, so a user-initiated collapse inherits both properties
          verbatim. The difference is only who asked and how long it lasts: the
          ghost is transient and the app decides it, so it needs no way back,
          while a deliberate collapse persists and therefore does — the bar
          rendered after this block is that way back. */}
      <AnimatePresence initial={false}>
      {!showGhost && !composerCollapsed && (<motion.div
        key="input-container"
        initial={{ opacity: 1, height: 'auto' }}
        animate={{ opacity: 1, height: 'auto' }}
        exit={{ opacity: 0, height: 0 }}
        transition={{ type: 'spring', damping: 26, stiffness: 280, mass: 0.7 }}
        // This element clips its content for the height:0 exit, and it paints
        // no shadow of its own: it belongs to the Glass dock pane that wraps it
        // (`.glass-shadow`, index.css) and sits outside this clip. The pane does
        // not change on focus (maintainer decision; the caret is the indicator).
        // With an approval box attached above, that pane wears `approval-glow`,
        // whose warn glow takes the shadow slot.
        style={{ overflow: 'hidden' }}
      >{/* File drag-and-drop target. Drag-drop is inherently pointer-only; the
           keyboard-accessible path is the "Attach files" button that opens the
           hidden file input above. Hence the scoped disable for the drop zone. */}
      <ComposerSizer
        enabled={inlineToolbarWhileFits}
        height={sizerPinned ? box.height : null}
        animate={!!(sizerPinned && box.animate && !reduceMotion)}
        className={`${hasApproval ? 'rounded-b-2xl rounded-t-none' : inlineToolbar ? 'rounded-[23px]' : 'rounded-2xl'} overflow-clip flex flex-col justify-end transition-[border-radius] duration-200`}
      >
      {/* eslint-disable-next-line jsx-a11y/no-static-element-interactions */}
      <div
        data-testid="input-wrapper"
        ref={setWrapperRef}
        className={/* With the textarea, a manual height never goes below what its rows need (min-h-min). The text column carries the 44px of the textarea itself, because its 0% flex basis adds nothing to min-content. So a row shown in the box, like the list-indent hint, grows it instead of being painted over by the text. The rich-text editor keeps min-h-0: its draft would count toward min-content and grow the box. */ `@container/composer ${hasApproval ? 'rounded-b-2xl rounded-t-none' : inlineToolbar ? 'rounded-[23px]' : 'rounded-2xl'} relative transition-[color,background-color,border-color,border-radius] overflow-hidden ${inlineToolbarWhileFits ? 'shrink-0 ' : ''}${manualHeight !== null ? `flex flex-col ${lexicalComposer && !lexicalLoadFailed ? 'min-h-0' : 'min-h-min'}` : inlineToolbar ? 'flex items-center' : ''} ${(memoryMode === 'incognito' || memoryMode === 'temporary') ? 'border-2' : 'border'} bg-transparent ${memoryMode === 'temporary' ? 'border-aim' : memoryMode === 'incognito' ? 'border-warn' : 'border-transparent'}`}

        data-inline-toolbar={inlineToolbar ? 'true' : undefined}
        data-tree-drop-active={treeDrop.state === 'accept' ? 'true' : undefined}
        data-tree-drop-refused={treeDrop.state === 'refuse' ? 'true' : undefined}
        onDragOver={treeDrop.onDragOver}
        onDragLeave={treeDrop.onDragLeave}
        onDrop={treeDrop.onDrop}
      >
        {treeDrop.state === 'accept' && (
          <div aria-hidden="true" data-testid="composer-tree-drop-indicator" className="pointer-events-none absolute inset-0 z-10 rounded-[inherit] border-2 border-dashed border-accent bg-accent/5" />
        )}
        {/* Where a release would land: portalled so a transformed ancestor
            cannot offset its viewport coordinates. */}
        {treeDrop.state === 'accept' && treeDrop.caret && <OverlayPortal>
          <div
            aria-hidden="true"
            data-testid="composer-tree-drop-caret"
            className="pointer-events-none fixed z-50 w-0.5 rounded-full bg-accent"
            style={{ left: treeDrop.caret.left - 1, top: treeDrop.caret.top, height: treeDrop.caret.height }}
          />
        </OverlayPortal>}
        {/* A folder whose path cannot be written as a folder reference: say why
            instead of leaving only the no-drop cursor. */}
        {treeDrop.state === 'refuse' && (
          <div role="status" data-testid="composer-tree-drop-refused" className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center rounded-[inherit] border-2 border-dashed border-warn bg-bg-elevated px-4 text-center text-[13px] text-text">
            {i18nT('components.chatInput.tree_drop_folder_refused')}
          </div>
        )}
        {/* Grows the composer open when a leading ! turns terminal mode on, and
            folds it shut when the ! is removed. Padding sits on the inner row so
            the height animation can reach 0. */}
        <AnimatePresence initial={false}>
        {terminal.active && (
          <motion.div
            key="terminal-header"
            // Measured like the strips below it, so a manually sized composer
            // grows by the header instead of squeezing the editor under it.
            ref={terminalHeaderRef}
            // Height only: the row's text stays readable while it opens.
            initial={reduceMotion ? false : { height: 0 }}
            animate={{ height: 'auto' }}
            exit={reduceMotion ? { height: 0, transition: { duration: 0 } } : { height: 0 }}
            transition={{ type: 'spring', damping: 26, stiffness: 280, mass: 0.7 }}
            style={{ overflow: 'hidden' }}
          >
          <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1 px-3 pt-2 pb-1" role="group" aria-label={i18nT('components.chatInput.terminal_review')} data-testid="composer-terminal-header">
            <div className="text-sm text-muted flex min-w-0 items-center gap-1.5" role="status">
              <Terminal className="lucide-inline shrink-0" />
              {/* The folder name, as on the project chip; the review dialog shows the full path. */}
              <span className="min-w-0 [overflow-wrap:anywhere]" title={terminalValidation ? undefined : project || undefined}>
                {terminalValidation || (project && onProjectClick && !shelfCompact
                  ? i18nT('components.chatInput.terminal_panel')
                  : i18nT('components.chatInput.terminal_hint', { workspace: project ? (pathBasename(stripTrailingSeparators(project)) || project) : i18nT('components.chatInput.terminal_default_directory') }))}
              </span>
            </div>
            <Btn
              primary
              className="ml-auto max-w-full"
              onClick={fireComposer}
              disabled={!!terminal.blocked || terminal.pending || disabled || optimizing || voiceTranscribing || !connected}
              title={i18nT(terminal.failure === 'limit'
                ? 'components.chatInput.terminal_review_at_capacity'
                : 'components.chatInput.terminal_review')}
            >
              {terminal.pending ? <Loader2 className="lucide-inline shrink-0 animate-spin" /> : <Terminal className="lucide-inline shrink-0" />}
              <span className="min-w-0 whitespace-normal text-left [overflow-wrap:anywhere]">{i18nT('components.chatInput.terminal_run_review')}</span>
            </Btn>
          </div>
          </motion.div>
        )}
        </AnimatePresence>
        <SessionRefStrip refs={pendingSessions} onRemove={onRemoveSessionRef} rootRef={sessionStripRef} />
        <FilePreviewStrip
          files={pendingFiles} dirs={pendingDirs} resizedInfo={resizedInfo} onRemove={removeFileEndingUndoBurst} onRemoveDir={removeDirEndingUndoBurst} rootRef={fileStripRef}
          trailing={uploadsRunning && <UploadingStrip slot={uploadSlot} focusAfterLast={() => { const trigger = plus.plusBtnRef.current; if (trigger) trigger.focus(); else composerControl()?.focus() }} />}
        />

        {/* Why Send is dimmed, in words, while a draft waits on an attachment.
            The Send tooltip alone reaches no touch, keyboard or screen-reader
            user, and a held Enter or voice auto-submit otherwise does nothing
            visible. Shown only with a draft: an upload with nothing to send
            already has its spinner. Refs count here because the idle Send
            they explain counts them (`hasSessionRefs`), unlike composerHasDraft. */}
        {holdSend && (composerHasDraft || hasSessionRefs) && (
          <div
            role="status"
            aria-live="polite"
            data-testid="composer-send-held"
            className="flex items-center gap-1.5 px-3 py-1.5 text-[11.5px] text-muted"
          >
            <Loader2 size={12} className="animate-spin shrink-0" aria-hidden="true" />
            {holdSendReason}
          </div>
        )}
        {/* Visually-hidden status line for a file chip the composer reconciled on
            its own — a hand-edited or pasted @mention un/restaging a chip moves no
            focus, so a screen-reader user would otherwise hear nothing (#14597).
            The ✕ button and a picker pick move focus already and never route here.
            `nonce % 2` zero-width spaces force the text to differ when the SAME
            message repeats, so the live region re-announces (it fires only on a
            text change). The composer had no shared announcer before this. */}
        <div data-testid="attachment-announcer" aria-live="polite" className="sr-only">
          {attachmentAnnouncement?.text
            ? `${attachmentAnnouncement.text}${'\u200B'.repeat(attachmentAnnouncement.nonce % 2)}`
            : ''}
        </div>

        <VoiceCaptureStatus
          voiceHoldMode={voiceHoldMode} touchPtt={touchPtt} draftZone={voiceSubmitOnRelease} editedDuringCapture={voiceEditedDuringCapture} sendZone={sendZone} sendSteers={steerActive && !steerAuto && !terminal.active} showDictation={showDictation} value={value}
          voiceDeviceLabel={voiceDeviceLabel} voiceDeviceId={voiceDeviceId} onSelectVoiceDevice={onSelectVoiceDevice} voiceDeviceSwitchIsLive={voiceDeviceSwitchIsLive}
          voiceIsStreaming={voiceTransport === 'stream'} voiceDownload={voiceDownload} voiceRecording={voiceRecording} voiceLevel={voiceLevel} voiceError={voiceError} voiceKeptRecording={voiceKeptRecording}
          onClearVoiceError={onClearVoiceError} voiceDrainCancellable={voiceDrainCancellable} cancelVoiceDrain={cancelVoiceDrain} voiceTranscriptStarted={voiceTranscriptStarted} onVoiceToggle={onVoiceToggle}
          micHeldElsewhere={micHeldElsewhere} micHeldElsewhereLabel={micHeldElsewhereLabel} micHeldElsewhereAction={micHeldElsewhereAction} voiceHeldLanded={voiceHeldLanded} voiceMuted={voiceMuted} onVoiceToggleMute={onVoiceToggleMute}
        />

        {/* The overlay itself lets taps through; only the pill's Cancel takes
            them. Without Cancel a mis-tap on Optimize (it sits beside Send on
            a phone) leaves the draft read-only until the request settles. */}
        {optimizing && <span className="optimize-overlay absolute inset-0 flex items-center justify-center backdrop-blur-md pointer-events-none z-10 rounded-2xl"><span className="optimize-overlay-pill inline-flex items-center gap-2 pl-4 pr-1.5 py-1.5 rounded-full text-sm font-medium text-text"><Loader2 size={15} className="text-accent animate-spin shrink-0" aria-hidden="true" /> {i18nT('components.chatInput.optimizing_prompt')}<button
          type="button"
          className="optimize-overlay-cancel pointer-events-auto w-7 h-7 shrink-0 rounded-full border-none flex items-center justify-center cursor-pointer bg-transparent text-muted hover:text-text hover:bg-text/10 focus-visible:outline-2 focus-visible:outline-accent"
          onClick={(e) => { e.stopPropagation(); e.preventDefault(); cancelOptimize() }}
          aria-label={i18nT('components.chatInput.cancel_optimizing')}
          title={i18nT('components.chatInput.cancel_optimizing')}
        ><X size={15} className="shrink-0" /><span className="optimize-overlay-cancel-label">{i18nT('components.chatInput.cancel_optimizing_short')}</span></button></span></span>}
        {/* The textarea fallback is seamless for typing (draft intact), but the
            failure itself must be user-visible, not only a console line: the
            person who opted into the editor should know they are no longer in
            it. `askAgent` stays off — the hand-off unmounts the composer and
            the draft is exactly what is not yet saved. */}
        {lexicalLoadFailed && !lexicalFailedNoticeDismissed && (
          <ErrorNotice
            variant="inline"
            message={i18nT('components.chatInput.editor_unavailable_standard_input')}
            onDismiss={() => setLexicalFailedNoticeDismissed(true)}
            testId="composer-fallback-notice"
            className="mb-1 px-1"
          />
        )}
        {/* `layout="position"` (`inlineToolbarWhileFits` only): the text column
            slides between its place on the single row and its place above the
            toolbar at the same spring the sizer's height takes, so the text
            flows up with the opening top edge rather than waiting behind it.
            Position only: the column's width changes with the shape and the
            text re-wraps to it at once, which a size tween would smear. Only
            the shape flip slides (`shapeAnimating`); a wrapped line inside the
            two-row shape moves the column at once, like the box around it. */}
        <motion.div
          // The pointer hold-to-talk gesture binds here, the text column, so one
          // binding covers both editors (see `useHoldToTalk`).
          ref={setPointerHoldTarget}
          onKeyDown={promptStashEnabled ? promptStash.onKeyDown : undefined}
          layout={inlineToolbarWhileFits && !reduceMotion && manualHeight === null ? 'position' : false}
          transition={shapeAnimating ? COMPOSER_ROW_SPRING : { duration: 0 }}
          className={/* Typing-locked, the column wears the disabled look of the app's other inert inputs (hover fill, editor at 40%, not-allowed cursor) so it cannot pass for a box that takes typing. Only the editor dims: a staged quote here and the row below keep working, and keep their look. */ `relative ${typingLocked ? 'bg-bg-hover cursor-not-allowed [&_[data-composer-input]]:opacity-40 [&_[data-composer-input]]:cursor-not-allowed' : ''} ${voiceHoldMode ? 'sr-only' : ''} ${manualHeight !== null ? `flex-1 ${lexicalComposer && !lexicalLoadFailed ? 'min-h-0' : 'min-h-[44px]'} flex flex-col` : inlineToolbar ? `flex-1 min-w-0 -ml-2.5 ${ONE_ROW_TEXT_PAD}` : ''}`}
          // Composing in either editor (textarea or rich text) re-arms a reclaimed session's
          // resume prefetch (the sender throttles); ⌘⇧U / Ctrl+Shift+U in either opens Upload file.
          onFocusCapture={() => emitComposeIntent(slotId)}
          onKeyDownCapture={e => { emitComposeIntent(slotId); followUpGhost.onKeyDownCapture(e); if (onUploadFiles && !typingLocked && isUploadFileChord(e, ime)) { e.preventDefault(); openPicker(false) } }}
        >
        {/* The one-row fit probe: the textarea's type and horizontal padding,
            no vertical padding, wrapping as the textarea wraps, measured at the
            single row's column width (see `textFitsOneRow`). Never painted.
            `data-composer-typo` gives it every rule the textarea's hook gets, so
            the probe wraps exactly where the textarea does; otherwise the
            textarea could wrap first and the pill grow tall before the box
            changed shape. `h-0` keeps a long draft from growing the box's
            scroll area (a caret reveal would scroll it); `scrollHeight` still
            reads the wrapped height. */}
        {inlineToolbarWhileFits && (
          <div ref={oneRowProbeRef} aria-hidden="true" data-composer-typo="" data-testid="composer-one-row-probe" className="absolute left-0 top-0 h-0 invisible pointer-events-none whitespace-pre-wrap break-words px-4 mc-message-font-text font-body leading-normal [scrollbar-gutter:stable] overflow-y-auto" />
        )}
        {/* The staged quote sits inside the text area, above the caret: the
            quoted message is the first thing the reply says, so it is drawn
            where the reply is written rather than in the strips above (those
            are attachments -- things sent ALONG with the text). */}
        {pendingQuote && <QuoteCard quote={pendingQuote} variant="composer" onRemove={onRemoveQuote} onJump={pendingQuote.ts ? onJumpToQuote : undefined} />}
        {lexicalComposer && !lexicalLoadFailed ? (
          <ComposerLoadBoundary onError={() => setLexicalLoadFailed(true)}>
            <Suspense fallback={
              <div
                role="status"
                aria-label={inputAriaLabel ?? i18nT('components.chatInput.message_input')}
                aria-busy="true"
                className={`relative flex w-full min-h-[44px] items-center px-4 text-muted ${INPUT_TYPO}`}
              >
                <Loader2 className="lucide-inline animate-spin" aria-hidden="true" />
              </div>
            }>
              <LexicalComposerInput
                value={value}
                blocks={pasteBlocks}
                onChange={handleLexicalChange}
                onBlocksChange={onPasteBlocksChange}
                showFullPastes={showFullPastes}
                fencePastedCode={fencePastedCode}
                onSend={sendOrOptimize}
                onOptimizeChord={lexicalOptimizeChord}
                onUploadFiles={onUploadFiles}
                controlRef={lexicalControlRef}
                onReady={markLexicalReady}
                onSelectionChange={publishLexicalSelection}
                onHistoryStep={stepUndoHistory}
                onEndUndoBurst={endUndoBurst}
                sentMessages={sentMessages}
                historyScope={slotId}
                onEditLastRequest={onEditLastRequest}
                ariaLabel={inputAriaLabel ?? i18nT('components.chatInput.message_input')}
                placeholder={activePlaceholder}
                disabled={disabled}
                readOnly={optimizing || typingLocked}
                sendOnEnter={sendOnEnter}
                spellCheck={spellCheck}
                inlineMarkdown={inlineMarkdown}
                onMentionKey={onMentionKey}
                onEscapeKey={composerEscape}
                className={manualHeight !== null ? 'flex-1 min-h-0' : ''}
                maxHeight={manualHeight !== null ? null : prefillHint ? INPUT_PREFILL_MAX_H : INPUT_DEFAULT_MAX_H}
              />
            </Suspense>
          </ComposerLoadBoundary>
        ) : (<>
        <PasteHighlightLayer ref={mirrorRef} value={value} blocks={pasteBlocks} />
        {/* `block` on the textarea is load-bearing for the mirror above. A
            textarea is inline-block by default, so it sits on a line box and
            leaves a descender gap (~7px) under itself. The wrapper grows by that
            gap, the `inset-0` mirror grows with it, and once the draft scrolls
            the taller mirror clamps to a smaller scrollTop than the textarea:
            the paste chip's background drifts off the token text.
            `[scrollbar-gutter:stable]` is load-bearing the same way: the mirror
            never shows a scrollbar, so the textarea's classic scrollbar (6px,
            index.css) would make its text box narrower than the mirror's, wrap
            a line the mirror keeps whole, and move every later chip a line.
            Both boxes reserve the gutter, so both wrap at the same width.
            playwright/composer-paste-highlight.spec.ts pins the first and
            playwright/composer-paste-highlight-scrollbar.spec.ts the second. */}
        <textarea
          ref={composedTextareaRef}
          aria-label={inputAriaLabel ?? i18nT('components.chatInput.message_input')}
          data-composer-input=""
          spellCheck={spellCheck}
          // On a draft with a list line Tab may indent, so screen readers also
          // hear how to leave the composer (Esc then Tab, chat-input/keyboard.ts).
          aria-describedby={[pastePreviewPanelId, draftHasListLine ? listIndentHintId : null].filter(Boolean).join(' ') || undefined}
          data-composer-typo
          // Chromium paints no `text-overflow` on a `::placeholder`, so the cut tail
          // fades out instead, the way the app's other cut edges do.
          className={/* focus-cue-ok: maintainer decision -- the glass dock holding this textarea does not change on focus (no ring, no colour, no shadow step; index.css `.glass-shadow`), and a ring on the textarea itself is not wanted either; the caret is the composer's focus indicator. */ `relative block w-full [scrollbar-gutter:stable] bg-transparent border-none ${INPUT_TYPO} text-text outline-hidden min-h-[44px] max-h-[50vh] placeholder:text-muted resize-none ${placeholderIsHint ? 'placeholder:whitespace-nowrap placeholder:overflow-hidden placeholder:[mask-image:linear-gradient(to_right,black_calc(100%-1.5rem),transparent)] placeholder:[-webkit-mask-image:linear-gradient(to_right,black_calc(100%-1.5rem),transparent)]' : ''} ${manualHeight !== null ? 'flex-1' : ''} ${disabled ? 'opacity-40 pointer-events-none' : ''} ${optimizing ? 'opacity-30' : ''}`}
          style={manualHeight !== null ? { height: '100%' } : undefined}
          placeholder={activePlaceholder}
          // A disabled composer takes no keystrokes either: `pointer-events-none`
          // alone still lets a focused textarea be typed into.
          readOnly={optimizing || disabled || typingLocked}
          aria-disabled={disabled || undefined}
          aria-readonly={typingLocked || undefined}
          data-typing-locked={typingLocked ? '' : undefined}
          rows={1}
          value={value}
          onDragOver={e => { e.preventDefault(); treeDrop.onDragOver(e); e.stopPropagation() }}
          onDragLeave={e => { treeDrop.onDragLeave(e); e.stopPropagation() }}
          onDrop={e => { e.preventDefault(); treeDrop.onDrop(e); e.stopPropagation() }}
          onChange={handleTextareaChange}
          // Locked, no key reaches the composer's own handlers (send, history
          // recall, list continuation): the box only reads, selects and copies.
          // A bare Escape still reaches the composer's Escape gate (it never
          // stops a turn), and a running turn keeps the send key to steer.
          onKeyDown={e => { if (typingLocked) { lockedKeyDown(e); return } noteKeyDown(e); listContinuation.onKeyDown(e); handleKeyDown(e) }}
          {...ime.bindComposition<HTMLTextAreaElement>({
            // The paste-hover preview dismisses on blur; the guard's latch reset rides
            // in the binding itself, so these handlers only carry what is local here.
            onFocus: () => {
              setTextareaFocused(true)
              if (!listHintDismissed && safeGetItem(LIST_HINT_DISMISSED_KEY) === '1') setListHintDismissed(true)
              prefetchSkills()
            },
            onBlur: e => { if (!listHintDismissRef.current || e.relatedTarget !== listHintDismissRef.current) setTextareaFocused(false); if (hoverRef.current) hoverRef.current.handleMouseLeave() },
          })}
          onPaste={disabled || typingLocked ? e => e.preventDefault() : handlePaste}
          onCopy={handleCopy}
          onCut={typingLocked ? handleCopy : handleCut}
          onClick={handleTextareaClick}
          onMouseUp={handleSelectSnap}
          onSelect={handleSelectSnap}
          onInput={handleInput}
          onScroll={e => { if (mirrorRef.current) mirrorRef.current.scrollTop = e.currentTarget.scrollTop }}
          onMouseMove={e => { if (pasteBlocks.length && hoverRef.current) hoverRef.current.handleMouseMove(e) }}
          onMouseLeave={() => { if (hoverRef.current) hoverRef.current.handleMouseLeave() }}
        />
        {pasteBlocks.length > 0 && <PasteHoverLayer ref={hoverRef} value={value} blocks={pasteBlocks} mirrorRef={mirrorRef} onActivePanelChange={setPastePreviewPanelId} />}
        </>)}
        </motion.div>
        {/* The Tab rule and its way out. Screen readers get both sentences
            through the textarea's aria-describedby; sighted keyboard users see
            the way out while the textarea has focus, except on the one-row shape. */}
        {draftHasListLine && !(lexicalComposer && !lexicalLoadFailed) && (
          <div className={listHintRow ? `flex flex-wrap items-baseline gap-x-2 px-4 pt-1 text-[12px] text-muted${listHintShown ? '' : ' invisible'}` : 'sr-only'}>
            <p id={listIndentHintId} data-testid="list-indent-hint" className={listHintRow ? 'min-w-0' : 'sr-only'}>
              <span className="sr-only">{i18nT('components.chatInput.list_indent_keys')} </span>
              {i18nT('components.chatInput.list_indent_hint')}
            </p>
            {listHintRow && (
              <button
                ref={listHintDismissRef}
                type="button"
                data-testid="list-indent-hint-dismiss"
                className="shrink-0 underline underline-offset-2 hover:text-text focus-visible:text-text"
                // Keep the textarea focused on a pointer press; its blur would
                // hide this button before the click lands.
                onMouseDown={e => e.preventDefault()}
                onFocus={() => setTextareaFocused(true)}
                onBlur={e => { if (e.relatedTarget !== inputRef.current) setTextareaFocused(false) }}
                onClick={() => {
                  if (!savePrefExplicitly(LIST_HINT_DISMISSED_KEY, '1')) {
                    setListHintSaveError(i18nT('components.shortcutsModal.save_refused'))
                    return
                  }
                  setListHintSaveError(null)
                  setListHintDismissed(true)
                  inputRef.current?.focus()
                }}
              >
                {i18nT('app.dismiss')}
              </button>
            )}
            {/* No agent hand-off: navigation could discard the unsent composer draft. */}
            <ErrorNotice variant="inline" message={listHintSaveError} testId="list-indent-hint-save-error" className="basis-full" />
          </div>
        )}

        {voiceHoldMode && (
          <HoldToTalkBar manualHeight={manualHeight} setHoldTarget={setHoldTarget} touchPtt={touchPtt} disabled={disabled} micBlocked={micBlocked} optimizing={optimizing} voiceSettling={voiceSettling} holdBarLabel={holdBarLabel} />
        )}

        <PromptLengthNotice value={value} blocks={pasteBlocks} contextWindowTokens={contextWindowTokens} confirmPending={overLimitPending} />

        {promptStashEnabled && <PromptStashStatusRegion stash={promptStash} chordLabel={promptStashChord} touch={isTouchDevice()} menuGlyph={stashMenuGlyph} onFocusInput={() => composerControl()?.focus()} />}

        {/* Bottom icon row. Inline (`inlineToolbar`), the row itself is
            `contents`: its two clusters become flex items of the box, ordered
            around the text block, so the SAME buttons sit on the text's line
            without a second copy of them. The clusters do not animate between
            the shapes: they sit at the box's bottom edge in both (7px up on
            the single row, 8px on the toolbar), and the sizer around the box
            is bottom-aligned, so while its height animates the buttons hold
            still and the text column opens above them. */}
        <div data-testid="composer-bottom-row" className={inlineToolbar ? 'contents' : `flex items-center justify-between px-2.5 pb-2 pt-0.5${terminal.active ? ' flex-wrap gap-y-1' : ''}`}>
          {typingLock && <TypingLockBanner lock={typingLock} />}
          <div ref={leftClusterRef} className={`flex items-center gap-0.5 min-w-0${inlineToolbar ? ' order-first pl-1.5 shrink-0 relative z-[1]' : ''}${typingLocked ? ' hidden' : ''}`}>
            <AttachMenu plus={plus} onUploadFiles={onUploadFiles} directFilePicker={directFilePicker} fileInputId={fileInputId} openPicker={openPicker} isMac={isMac} touchInput={touchInput} onScreenshot={onScreenshot} collapseMenuRow={collapseMenuRow} typedCommandMenus={typedCommandMenus && !terminal.active} onFileSelect={terminal.active ? undefined : onFileSelect} optimizeRow={plusOptimizeRow} appActionRows={appActions.rows} workflowLaunchSlot={sessionOnPeer ? null : activeSlot}
              stashMenuRows={stashTouchHost && !stashInOverflow ? (
                /* Prompt stash actions live in this menu, not the bottom action row:
                   that row already holds its buttons (max-two-buttons-per-row). */
                <PromptStashMenuItems stash={promptStash} chordLabel={promptStashChord} touch={isTouchDevice()} onPicked={() => plus.setPlusOpen(false)} />
              ) : null}
            />
            {/* The ⋯ overflow hosts the collapse and Sketch on the collapsible
                touch host (`directFilePicker`, where "+" is a bare file picker)
                and, with a session, the stash rows wherever "+" cannot hold
                them, including a host with no `onUploadFiles`: without it the
                discard row, the only way out of a full stash, would be
                unreachable. A touch host with a "+" menu keeps them there and
                gains no control. Optimize joins it on the same hosts; there it
                takes the place of the send-cluster button it replaced. A host's `moreMenuRows` mount it too. */}
            {((directFilePicker && collapsible) || stashInOverflow || optimizeInOverflow || !!moreMenuRows) && (
              <ComposerMoreMenu
                directFilePicker={directFilePicker && collapsible} stashInOverflow={stashInOverflow} hasUpload={!!onUploadFiles} uploading={uploading}
                moreMenuLayer={moreMenuLayer} setSketchOpen={setSketchOpen} collapseMenuRow={collapseMenuRow}
                optimizeOffered={optimizeInOverflow} optimizeBlocked={optimizeBlocked} optimizeUnlessLocked={optimizeUnlessLocked}
                optimizeRowLabel={optimizeRowLabel} optimizeRowTitle={optimizeRowTitle} promptStash={promptStash} promptStashChord={promptStashChord} touch={isTouchDevice()}
                appActionItems={<ComposerActionMenuItems items={appActions.items} onPick={(item) => moreMenuLayer.openLayer(() => appActions.start(item))} />} moreMenuRows={moreMenuRows}
              />
            )}
            {/* The wrapper exists for the edge cues: absolutely-positioned
                children of the scroller itself would travel with the scrolled
                content, so the fades anchor to this non-scrolling parent. It
                also owns the flex sizing so the scroller keeps filling the
                row. */}
            <div className="relative min-w-0 flex-1">
              <div ref={attachControlRow} data-testid="composer-control-row" data-fade-left={controlRowEdges.left ? 'true' : undefined} data-fade-right={controlRowEdges.right ? 'true' : undefined} className="edge-fade-x flex items-center gap-0.5 overflow-x-auto py-1 -my-1 [&_:focus-visible]:outline-offset-[-2px]">

              {onAutomationClick && (
                <SessionAutomationPopover
                  slotKey={slotId || ''}
                  automation={automation || null}
                  open={automationOpen || false}
                  onOpenChange={v => onAutomationClick(v)}
                  onChange={onAutomationChange || (() => {})}
                  creationReady={automationCreationReady}
                  snapshotFailed={automationSnapshotFailed}
                  sessionMode={sessionMode}
                  // Same condition as the Resume placeholder (`resumeOffered`):
                  // whenever the composer says "press Resume", the loop chip
                  // must not pulse as if a cycle were executing.
                  interrupted={resumeOffered}
                />
              )}
              {!isMobile && approvalMode && (
                <ApprovalModePicker mode={approvalMode} slotKey={activeSlot || ''} remote={approvalModeRemote} approveForMe={approveForMe} onPicked={focusComposerAfterPick} openSignal={approvalPickerSignal} nudge={approvalNudgeActive} onNudgeDismiss={dismissApprovalNudge} onNudgeHide={hideApprovalNudge} />
              )}
              {!isMobile && afterApprovalMode}
              </div>
              {/* Edge cues: the row itself fades out at a clipped edge (`edge-fade-x`,
                  driven by data-fade-left/right). A mask fades the buttons on any
                  surface; a painted from-bg-elevated gradient drew an opaque block
                  over the translucent composer. */}
            </div>
            {isMobile && approvalMode && (
              <ApprovalModePicker mode={approvalMode} slotKey={activeSlot || ''} remote={approvalModeRemote} approveForMe={approveForMe} compact onPicked={focusComposerAfterPick} openSignal={approvalPickerSignal} nudge={approvalNudgeActive} onNudgeDismiss={dismissApprovalNudge} onNudgeHide={hideApprovalNudge} />
            )}
            {isMobile && afterApprovalMode}
          </div>
          <div ref={rightClusterRef} className={`flex items-center gap-1 shrink-0${terminal.active ? ' ml-auto max-w-full justify-end [&>button]:shrink-0' : ''}${inlineToolbar ? ' order-last pr-1.5' : ''}`}>
            {onVoiceToggle && !typingLocked && (
              <MicButton voiceHoldMode={voiceHoldMode} voiceRecording={voiceRecording} micIsModeSwitch={micIsModeSwitch} transcribeInFlight={transcribeInFlight} micHeldElsewhere={micHeldElsewhere} micBlocked={micBlocked} toggleVoiceMode={toggleVoiceMode} onVoiceToggle={onVoiceToggle} onVoicePrewarm={onVoicePrewarm} disabled={disabled} optimizing={optimizing} micLabel={micLabel} micKeyShortcuts={micKeyShortcuts} />
            )}
            {/* The busy branch is reachable with EITHER a stop affordance or a
                steer path: a host without onStop still needs the split
                steer/queue button while a turn runs. */}
            {busyMode !== 'responsive' && compacting && !isRunning && !composerHasDraft && (!stopState || stopState === 'idle') ? (
              // An automatic compaction holds the session. It is NOT a turn
              // (`isRunning` is false), so without this branch the composer
              // read idle and the only affordance was Send. Yields to a LIVE
              // turn: a turn sharing the session with a compaction keeps its
              // armed Stop and steer controls, and the backend declines the
              // first press with a card while arming the second as the force
              // escape. Also yields to an in-flight stop and to a TYPED DRAFT:
              // the idle Send queues the message behind the compaction, so a
              // user with something to say is never left without a send.
              <CompactingIndicator />
            ) : busySendSlot ? (<>
              {/* Optimize is a menu row (`plusOptimizeRow`), never a button here.
                  Steer and queue wait out an in-flight optimize, like the idle
                  Send: the draft is being rewritten under them. Enter already
                  waits (the keydown checks `optimizingRef`). Stop is not gated. */}
              <BusySendControls stopState={stopState} killingEscaped={killingEscaped} stopWithTap={stopWithTap} isQueued={isQueued && !terminal.active} composerHasDraft={(composerHasDraft || uploadsRunning) && !terminal.active} canSteer={canSteer} onSteer={onSteer} steerOnly={steerOnly} fireComposer={fireComposer} disabled={disabled || optimizing} holdSend={holdSend} holdSendReason={holdSendReason} connected={connected} effectiveBusyMode={effectiveBusyMode} setBusySendMode={setBusySendMode} onBusyModePicked={focusComposerAfterPick} sendOnEnter={sendOnEnter} jevAutoAvailable={jevAutoAvailable} onStop={onStop} terminalActive={terminal.active} stopDeclinedArmed={stopDeclinedArmed} />
            </>) : busyMode === 'responsive' && onStop && ((isRunning && !composerHasDraft && !uploadsRunning) || stopState === 'soft_pending' || stopState === 'killing') ? (
              // Responsive (crewmate) mode keeps the Stop control: an empty
              // composer mid-turn is Stop, and a stop in progress keeps its
              // escalation states. Once the person types, the plain Send below
              // returns -- never the steer/queue split -- and the gateway
              // decides how that send reaches the running turn.
              <BusySendControls stopState={stopState} killingEscaped={killingEscaped} stopWithTap={stopWithTap} isQueued={false} composerHasDraft={false} canSteer={false} steerOnly={false} fireComposer={fireComposer} disabled={disabled} holdSend={holdSend} holdSendReason={holdSendReason} connected={connected} effectiveBusyMode={effectiveBusyMode} setBusySendMode={setBusySendMode} sendOnEnter={sendOnEnter} jevAutoAvailable={false} onStop={onStop} terminalActive={terminal.active} stopDeclinedArmed={stopDeclinedArmed} />
            ) : !terminal.active && !typingLocked && (<>
              {/* 'primary' is a stable theming hook (button.primary) — see website/docs/theming-contract.md */}
              {/*
                Sixth state of this button. The first five are send / stop /
                queue / steer / disabled; this one claims the ONE state that was
                previously dead weight — an empty composer on a slot whose last
                turn was cut off. Pressing it hands the thread back to the agent
                instead of sending nothing. The moment the user types a character
                the arrow and the send action come back, so the control never
                carries two meanings at once.

                Labeled, not an icon: this is the only control in the row whose
                action a first-time user cannot infer from its glyph. A bare ▶
                reads as "resume paused media", which is the wrong model — the
                agent is not paused, it is being asked for another turn — and an
                icon-only button puts that correction in a tooltip, which does
                not exist on touch. The word carries it instead, and RotateCw
                replaces Play so the glyph stops promising playback. Widening to
                a pill is deliberate: at 32px round it was pixel-identical to
                Send, so the two most consequential buttons in the composer
                differed only by the symbol inside them.

                The visible text is also the accessible name — no aria-label,
                which would override the label a sighted user reads and break
                WCAG 2.5.3 (Label in Name). `title` carries the longer
                explanation for hover.
              */}
              {continuable && onContinue && !value.trim() && !pendingFiles.length && !hasSessionRefs && !hasQuote ? (
                <button
                  className="primary h-8 px-3 rounded-full bg-accent text-accent-fg border-none inline-flex items-center gap-1.5 text-[12px] font-medium leading-none cursor-pointer hover:bg-accent-hover disabled:opacity-30 disabled:cursor-not-allowed transition-all"
                  onClick={onContinue}
                  disabled={continuing || disabled || optimizing || !connected}
                  title={continueLabel}
                  data-testid="composer-continue"
                  {...offlineProps(connected, i18nT('utils.offline.continue'), continueLabel)}
                >
                  {continuing ? <Loader2 size={14} className="animate-spin" /> : <RotateCw size={14} />}
                  {i18nT('components.chatInput.resume')}
                </button>
              ) : (
              <button
                className="primary w-8 h-8 rounded-full bg-accent text-accent-fg border-none flex items-center justify-center cursor-pointer hover:bg-accent-hover disabled:opacity-30 disabled:cursor-not-allowed transition-all"
                onClick={sendOrOptimize}
                disabled={(!value.trim() && !pendingFiles.length && !hasSessionRefs && !hasQuote) || disabled || holdSend || optimizing || !connected}
                title={holdSend ? holdSendReason : undefined}
                aria-label={i18nT('components.chatInput.send')}
                {...offlineProps(connected, i18nT('utils.offline.send'), i18nT('components.chatInput.send'))}
                {...uiLocation('composer.send')}
              >
                <ArrowUp size={18} />
              </button>
              )}
            </>)}
          </div>
        </div>

        {/* Mobile bottom sheet */}

      </div>
      </ComposerSizer></motion.div>)}
      </AnimatePresence>

      {!showGhost && composerCollapsed && (
        <CollapsedComposerBar collapsedBarRef={collapsedBarRef} expandComposer={expandComposer} collapsedDraftLine={collapsedDraftLine} />
      )}
      </Glass>

      {/* Context shelf — plain full-width row below input, standing on the
          `glass-shelf` fade (index.css): the dock floats over the transcript,
          so without it the agent / project / model chips read against whatever
          scrolls under them. The fade is positioned against ComposerDockView's
          `relative z-10 dock-inert` wrapper (the shelf is deliberately not
          positioned), so it spans the dock root — which stops short of the
          scrollbar gutter — and sits behind the pane's shadow;
          `--glass-shelf-h` tells it where the shelf starts.
          Stands down with the composer for the same reason it stands down for the
          ghost bar: agent, project, branch and model are context for WRITING, and
          the assembly is not being written in. Leaving it up was measured to cost
          most of the collapse — the assembly gave back 57px with the shelf still
          mounted against 89px without it, at a 1500x950 viewport — so keeping it
          would have shipped a "reclaim the space" control that reclaimed little. */}
      {!showGhost &&
        !composerCollapsed &&
        (onProjectClick ||
          (sessionOnPeer && !!projectProp) ||
          (onModelClick && modelName) ||
          // An app-contributed chip is reason enough to draw the shelf. Without
          // this the chip is silently invisible whenever no other pill happens
          // to be present — the control is declared, mounted and unreachable.
          !!sessionControls?.length || !!presence || !!agentBadge || !!modelBadge ||
          !!environmentSlot) && (
        <div ref={shelfRef} data-testid="composer-context-shelf" className="glass-shelf pt-1 flex items-center gap-2 min-w-0" style={{ ['--glass-shelf-h' as string]: `${shelfHeight}px` }}>
          {/* Where the session's files and commands live. Its own separated
              group, like the app session controls below, so neither crowds the
              agent/project chip group past `max-two-buttons-per-row`. */}
          {environmentSlot && (
            <SessionEnvironmentChip slot={environmentSlot} disabled={isRunning} compact={shelfCompact} />
          )}
          {/* App-contributed session controls live in their OWN group, not
              beside the agent/project chips. `max-two-buttons-per-row`
              (AUTOSDE.yaml, blocking) caps a horizontal group at 2 action
              controls; a separated region is the rule's stated exemption
              ("the cap is per visual group, not per component"), the same
              way the project pill below stands apart from the agent chip,
              and keeps the per-app status tint that one collapsed kebab
              would hide. Bounded at 2 by MAX_INLINE_SESSION_CONTROLS so this
              group sits AT the cap. */}
          {!!sessionControls?.length && (
            <SessionControlChips sessionControls={sessionControls} shelfCompact={shelfCompact} onSessionControlClick={onSessionControlClick} />
          )}
          {/* Floor: the chips' content once every label has truncated to nothing.
              Compact: 2 x (px-2.5 + 13px icon) + gap-2 = 74, + the pill's divider
              (border-l + pl-2) = 83, + its gap-1.5 before the AWS segment = 89
              -> min-w-23. Wide, each chip also keeps its gap-1.5 beside the empty
              label: 95, + the branch separator (gap-1.5 + '·' + gap-1.5) = 111,
              + the AWS segment's gap-1.5 = 117 -> min-w-30. The AWS segment clips
              itself past that. Past the floor the right group gives way, its
              model name truncating, so it never covers the chips. */}
          <div className={`flex items-center gap-2 flex-1 ${shelfCompact ? 'min-w-23' : 'min-w-30'}`}>
          {agentBadge}
          {onAgentClick && agentName && (
            <AgentChip agentName={agentName} agentLabel={agentLabel} agentIsInheritedDefault={agentIsInheritedDefault} agentMemory={agentMemory} agentSource={agentSource} isRunning={isRunning} shelfCompact={shelfCompact} onAgentClick={onAgentClick} />
          )}
          {!onProjectClick && sessionOnPeer && !!projectProp && (
            /* The same pill as a plain label: the folder is another machine's,
               so there is nothing here to pick. The tooltip holds the full path. */
            <span className="inline-flex items-center gap-1.5 h-7 min-w-0 text-[12px] text-muted px-2.5" title={projectChipTitle} data-testid="composer-project-readonly">
              <FolderOpen size={13} className="shrink-0 opacity-70" aria-hidden="true" />
              {/* Compact, the name stays for screen readers: the icon alone names nothing. */}
              <span className={shelfCompact ? 'sr-only' : 'truncate max-w-[160px]'}>{pathBasename(stripTrailingSeparators(projectProp)) || projectProp}</span>
            </span>
          )}
          {onProjectClick && !remoteEnvironment && (
          /* Two sibling buttons in one visual pill, NOT a nested button (invalid
             HTML, which browsers collapse): the folder opens the project picker
             and the branch copies, each with its own click target and hover
             state. The divider makes the pill its own group, as SessionControlChips
             is, so it and the agent chip each stay within `max-two-buttons-per-row`. */
          <div className="inline-flex items-center gap-1.5 h-7 min-w-0 text-[12px] text-muted pl-2 border-l border-border first:pl-0 first:border-l-0">
          <button
            className="inline-flex items-center gap-1.5 h-7 min-w-0 text-[12px] text-muted hover:text-text px-2.5 rounded-md bg-transparent hover:bg-[color-mix(in_srgb,var(--bg-elevated)_84%,var(--text))] transition-colors border-none cursor-pointer disabled:cursor-not-allowed disabled:hover:bg-transparent disabled:hover:text-muted"
            {...bindProjectPress<HTMLButtonElement>(el => onProjectClick(el.getBoundingClientRect(), el), { keepFocusOffTrigger: true })}
            /* Stays enabled mid-turn: the project route never touches the
               running turn's process. It waits on the session lock a turn
               holds while it prepares, then writes slot.project and arms the
               deferred session reset, which is consumed at the NEXT turn's
               start (and the eager pre-spawn stands down while a turn runs),
               so the reply in flight keeps working in its old directory and
               the next one starts in the new one. The dashboard reads
               slot.project live, so the running reply's file links follow the
               new project at once; the tooltip names the reply's start project
               and says so. The model chip follows the same contract (its
               route commits the pick and answers deferred: true, see
               ModelChip); the agent chip stays locked: its route answers 409
               turn_in_flight instead of staging. A composer busy only with attached
               sub-agents keeps the chip locked too: the deferred reset stays
               armed while children share the runtime, so a pick there would
               not land at the next turn. */
            disabled={projectLocked}
            title={projectLocked ? `${projectChipTitle}\n${lockedProjectNote}` : isRunning ? `${projectChipTitle}\n${midTurnProjectNote}` : projectChipTitle}
            aria-label={projectLocked ? `${projectChipTitle}\n${lockedProjectNote}` : isRunning ? `${projectChipTitle}\n${midTurnProjectNote}` : projectChipTitle}
            /* A pick waits on the turn-preparation lock, which a cold spawn
               holds for seconds: the spinner says the pick was taken, the
               same signal as the memory-mode chip (#20351). */
            aria-busy={projectSwitching || undefined}
            data-testid="composer-project-chip"
          >
            {projectSwitching
              ? <Loader2 size={13} className="shrink-0 animate-spin" aria-hidden="true" data-testid="composer-project-switching" />
              : <FolderOpen size={13} className="shrink-0 opacity-70" />}
            {/* Budget favours the branch: the folder name is also in the tooltip
                and the picker, whereas a clipped branch ("feat/pro…") is exactly
                the ambiguity this label exists to remove. The enclosing shelf
                group is flex-1 with a floor sized for the chips' icons and gaps
                alone, so both segments still shrink below these caps on a
                narrow window. */}
            {!shelfCompact && <span className="truncate max-w-[160px]">{projectSwitching ? i18nT('components.chatInput.switching_project') : project ? (pathBasename(stripTrailingSeparators(project)) || project) : i18nT('components.chatInput.project')}</span>}
            {stagedProject.pending && !projectSwitching && <ProjectPendingBadge compact={shelfCompact} project={project || ''} />}
          </button>
          {!shelfCompact && !!projectBranch && (
            <>
              <span className="opacity-40 shrink-0" aria-hidden="true">·</span>
              {/* Copying stays enabled while a response is running — unlike
                  switching project, reading the branch name is harmless. A git
                  ref IS code, so it sets `font-mono` itself (the pill container
                  does not supply it). */}
              <CopyBranchButton
                branch={projectBranch}
                label={projectDetached ? i18nT('components.chatInput.git_commit') : i18nT('components.chatInput.git_branch')}
                icon={projectDetached
                  ? <GitCommitHorizontal size={13} className="shrink-0" aria-hidden="true" data-testid="composer-branch-icon" />
                  : <GitBranch size={13} className="shrink-0" aria-hidden="true" data-testid="composer-branch-icon" />}
                className="max-w-[220px] font-mono opacity-70 hover:opacity-100 hover:text-text"
              />
            </>
          )}
          {!!project && <ProjectAwsProfileStatus project={project} shelfCompact={shelfCompact} />}
          <span role="status" className="sr-only" data-testid="composer-project-switch-status">{projectSwitching ? i18nT('components.chatInput.switching_project') : stagedProject.pendingNote}</span>
          </div>
          )}
          </div>
          <div className="flex items-center gap-2 min-w-0">
          {presence}
          {contextPct != null && (
            <ContextUsageControl contextPct={contextPct} contextUnknown={contextUnknown} contextUsedTokens={contextUsedTokens} contextWindowTokens={contextWindowTokens} derivePctFromUsed={derivePctFromUsed} showContextPct={showContextPct} showContextTokens={showContextTokens} shelfCompact={shelfCompact} modelName={modelName} cacheSlot={sessionOnPeer ? null : activeSlot} ctxPopoverOpen={ctxPopoverOpen} setCtxPopoverOpen={setCtxPopoverOpen} autoCompactThreshold={autoCompactThreshold} />
          )}
          {!onModelClick && modelBadge}
          {onModelClick && modelName && (
            <ModelChip modelName={modelName} harnessBackend={harnessBackend} modelIsJevRouted={modelIsJevRouted} modelIsInheritedDefault={modelIsInheritedDefault} modelIsAutoChosen={modelIsAutoChosen} modelIsAgentSet={modelIsAgentSet} reasoningEffort={reasoningEffort} effortIsDefault={effortIsDefault} effortNotOffered={effortNotOffered} hasEffort={hasEffort} isRunning={isRunning} shelfTiny={shelfTiny} composerControl={composerControl} modelChipPressedFromComposerRef={modelChipPressedFromComposerRef} onModelClick={onModelClick} />
          )}
          </div>
        </div>
      )}
    </div>
  )
}

export default memo(ChatInput)
