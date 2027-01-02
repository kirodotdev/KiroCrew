import { useMemo, useRef, useCallback, Fragment, type MutableRefObject, type Dispatch, type SetStateAction } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Clock, AppWindow, Webhook } from 'lucide-react'
import type { MessageQuoteRole, MessageQuote } from '../../../chat-core/composer/messageQuote'
import type { ChatMessage, ChatSlot } from '../../../types'
import { isAuthRequired, type CapabilityFix, type FreshSessionState, type RepairImagesState } from '../errorCardKinds'
import { isKasSignedOut } from '../gatewayNotice'
import { signedInNow } from '../../developer/kiroSignInState'
import { KIRO_SIGN_IN_NOTICE_POLL_MS } from '../../../components/KiroSignInNotice'
import { useOutageFailure } from '../../../hooks/useOutageFailure'
import { appPathname } from '../../../lib/basePath'
import { isFramedOrEmbeddedPath } from '../../../lib/framedWindow'
import { isHiddenInvisibleAssistantRow } from '../../../utils/invisibleText'
import { type MessageRenderer, mergeRenderers, type MessageRenderContext, resolveRenderer, threadMidOf } from '../../../app-sdk/messageRenderers'
import { createTranscriptRenderers } from '../transcriptRenderers'
import { authRequiredIsNewest, type TranscriptRendererOptions } from '../transcriptRenderers'
import { useStableCallbackProps } from '../useStableCallbackProps'
import { api, type PlanStepInput } from '../../../api/client'
import { isPermissionRefusal } from '../../../api/apiError'
import type { FileChangeEntry } from '../../../components/FileChangeChips'
import CollapsibleToolGroup from '../CollapsibleToolGroup'
import { isSystemNoticeRow } from '../../../lib/systemNotice'
import { replyShowsFooter, replyTurnStats } from '../replyFooter'
import { CrewReplyStatus } from '../../../components/crew/CrewReplyStatus'
import { decisionStripFieldOf } from '../decisionRecord'
import type { TurnItem, DisplayItem } from '../types'
import { canForkAtWindow } from '../pagination'
import { messageRowKey, turnLeadKey, msgIdentityKey } from '../ChatPageMessageContent'
import type { useChatPageResourcesController } from '../useChatPageResourcesController'
import { MessageSearchScope } from '../../../hooks/SearchHighlightContext'
import { isJumpTarget } from '../../../hooks/JumpRevealContext'
import ForkPointMarker from '../ForkPointMarker'
import { isSectionMarkerRow } from '../SectionMarkerRow'
import { useChatSetting } from '../../../hooks/useChatSetting'
import { useSlotRunsHere } from '../../../components/sessionEnvironmentHooks'
import { useProjectGit } from '../../../hooks/useProjectGit'
import { enclosingRepoRootOf } from './composerChips'
import { pathBasename, stripTrailingSeparators } from '../../../utils/pathBasename'
import { parentDir } from '../../../utils/parentDir'
import { forkChildrenAt, forkPointsKey, forkPointsOf, type ForkPointIndex } from '../forkPoints'
import { UserMessage, AssistantMessage } from '..'
import { warmBriefBodyOf } from '../../../components/chat/WarmBriefCard'
import { grillRowId } from '../../../components/chat/GrillCard'
import { grillKeysSentAfter } from '../../../app-sdk/protocol/grillMarker'
import { prevUserTextFor } from '../share/shareSupport'
import { isHiddenReplyAt, turnHadPolicyBlock } from '../../../app-sdk/turnPolicyBlock'
import MarkdownRenderer from '../../../components/MarkdownRenderer'
import MessageErrorBoundary from '../../../components/MessageErrorBoundary'
import { stripAppEnvelope, stripWebhookFrame, REASONING_ROLES } from '../groupDisplayItems'
import { parseOptions } from '../../../app-sdk/protocol'
import { isNoteRow } from '../../../lib/noteContract'
import type { ChatConfig } from '../ChatSettings'
import type { ParsedSubagentCompletion } from '../../../lib/subagentCompletion'
import type { PrivateForkMemoryMode } from '../../../utils/forkMemoryModes'
import TurnBlock from '../TurnBlock'
import { RowLiveCards } from '../lazyLiveCards'
import type { TurnLive } from '../turnLiveCards'
import { i18nT } from '../../../i18n/t'
import { fmtMessageTime, fmtMessageTimeFull } from '../messageTime'
import { quoteMarkRef } from '../quotedReply'
import { useTranscriptPainted } from './transcriptPainted'
import type { RefusedPressAction } from '../refusedPressTitles'
import { usePersistedBool } from '../../../hooks/usePersistedBool'
import { continuesAuthorRun } from '../../../api/sharedCrewUi'
import { admissionFields, useQueuedLabel } from '../shared-crew/useQueuedLabel'
import { mayEdit } from '../../../api/editRule'
import { answersDecisionCard } from '../../../utils/decisionCardAnswer'
import { useEditRuleViewer } from '../../../hooks/sharedCrew/useSharedCrew'
import type { SteerRetractAction, SteerRetractRefusalNotice } from '../../../hooks/useSteerRetract'
import { isToolCallRow } from '../../../lib/toolRowContract'
import { kasRewindGuard, type KasRewindRun } from '../../../components/workflows/kas/kasRewindGuard'
import { mergeRuns, useKasChatRuns, useKasLiveRuns, useKasState } from '../../../components/workflows/kas/useKasWorkflows'
import { isMarkedReply, type ReplyUnreadMark } from '../replyUnreadMark'

/** ChatPage's tool rows derive their auto-denied state inside ToolCallLine;
 *  the registry default that reads this set is never reached here. Frozen and
 *  shared so the per-row context does not allocate. */
const NO_AUTO_DENIED = new Set<string>()

/** For a host that offers no Mark as unread: the stable forwarder needs a function. */
const noUnreadToggle = () => {}

/** A message row's own pin, unread and whole-message quote handlers. */
interface MessageRowHandlers {
  role: 'user' | 'assistant'
  togglePin: () => void
  toggleUnread: () => void
  quote: (shown: string) => void
}

interface TranscriptRenderingOptions {
  embedded?: boolean
  mode?: string
  popout?: boolean
  filteredSlots: ChatSlot[]
  connected: boolean
  activeSlot: string | null
  voiceRecoverySlot: string | null
  appToolCallIds: ReadonlySet<string>
  mcpAppPanel: boolean
  /** The rows the transcript draws, and their latest-value ref. */
  messages: ChatMessage[]
  messagesRef: MutableRefObject<ChatMessage[]>
  /** The chat's live rows, where the newest error and the waiting send are looked
   *  for. Default: `messages`. */
  liveMessages?: ChatMessage[]
  /** `messages` is a window of old rows: nothing in it runs, and nothing in it is
   *  the chat's newest. */
  inHistory?: boolean
  slotRunning: boolean
  toolDisclosure: Record<string, boolean>
  setToolDisclosureFor: (key: string, expanded: boolean) => void
  activityOpen: boolean
  slotHasMore: boolean
  slotOldestIndex: number
  cursorIsForActiveSlot: boolean
  loadingOlder: boolean
  chatConfig: ChatConfig
  activeSlotRemoteBound: boolean
  automationId: string | undefined
  setAutomationOpen: Dispatch<SetStateAction<boolean>>
  handleArtifactOpen: (slug: string) => Promise<void>
  handleFileOpen: ReturnType<typeof useChatPageResourcesController>['handleFileOpen']
  handleFolderOpen: (dirPath: string) => void
  handleOpenCrewTab: (slot: string) => void
  handleOpenDiff: (filePath: string, modified: string, original: string) => void
  handleSubagentPanelOpen: (parsed: ParsedSubagentCompletion) => void
  sessionTitles: Map<string, string>
  handleFork: (visibleIndex: number, messageId?: string, explicitDirection?: 'head', memoryMode?: PrivateForkMemoryMode, worktree?: boolean) => Promise<boolean>
  forkDirectionChoice?: boolean
  /** This gateway's fork route takes `worktree` (the dashboard config's `fork_worktree`). */
  forkWorktreeSupported?: boolean
  highlightTs: string | null
  /** The row a `link` jump landed on; it wears the landing highlight. */
  landedTs: string | null
  /** The marked message's own id; only it, among rows sharing the marked `ts`, is marked. */
  jumpMid: string | null
  selectSessionTab: (key: string) => void
  linkPreviewsOn: boolean
  socialShareOn: boolean
  connectionsUiOn: boolean
  planTaskId: string
  showRefusedPress: (action: RefusedPressAction, e: unknown) => void
  /** Decides a collapsed tool group's pending row, bound to the request it names. */
  decideRow: (meta: Record<string, unknown> | undefined, action: string) => Promise<void>
  revealAppInPanel: (toolCallId: string) => void
  lastTextIdx: number
  /** The row that offers Regenerate: `lastTextIdx` while it is in the newest turn, else -1. */
  regenerateIdx: number
  regenerating: boolean
  handleRegenerate: () => void
  /** Ids of the previous reply's rows while a Regenerate turn may replace them; drawn as "previous reply". */
  replacingMids: ReadonlySet<string>
  continuable: boolean
  continuing: boolean
  freshSession: FreshSessionState
  handleContinue: () => void
  handleFreshSession: () => void
  repairImages: RepairImagesState
  handleRepairImages: () => void
  interrupted: boolean
  openDefaultModelSetting: () => void
  openKiroSignIn: () => void
  openMemberCapabilities: (member: string, fix?: CapabilityFix) => void
  /** A `project_identity_changed` row's fixes: switch the chat's project, or
   *  open its project picker. Withheld while `projectLocked`. */
  setProject: (path: string) => Promise<void>
  openProjectPickerFromError: () => void
  projectLocked: boolean
  openModelPickerFromError: () => void
  openTurnLimitSetting: () => void
  quoteWholeMessage: (role: MessageQuoteRole, content: string, ts?: string, mid?: string) => void
  handleAsk: ((text: string) => void) | undefined
  handleQuote: (text: string, rect: DOMRect) => void
  handleEditResend: (index: number, ts: string, newContent: string) => void
  editLast: { seq: number; ts: string; index: number; } | null
  farmPassRef: MutableRefObject<boolean>
  handleEditConsumed: () => void
  renderUserContentCb: (c: string, mt: Record<string, unknown> | undefined, ts?: string) => JSX.Element
  transcriptHot: boolean
  /** The Crew API items overlay the rows are drawn with (`crewItemsRows`). */
  crewItemsOverlay: TranscriptRendererOptions['crewItemsOverlay']
  toggleAct: () => void
  handleSpeak: (content: string) => void
  handleApplyPlan: (steps: PlanStepInput[]) => Promise<boolean>
  renderedDisplayItems: DisplayItem[]
  /** The open chat's own rows are the ones drawn now, and there are some. */
  rowsShown: boolean
  turnLive?: (item: DisplayItem) => TurnLive | undefined
  stableMsgKey: (m: ChatMessage) => string
  handleLoadEarlier: () => void
  isPinned: (mid: string) => boolean
  handleJumpToQuote: (q: MessageQuote) => void
  /** The jump from a sent `>` quote back to its reply, and the words it marks there. */
  quoteJumpFor: (quoted: string, fromTs: string) => (() => void) | null
  quoteMark: { ts: string; mid: string | null; quoted: string } | null
  handleTogglePinForMessage: (mid: string, messageTs: string, role: 'user' | 'assistant', content: string) => void
  /** The open chat's reply marked unread and its toggle (`useReplyUnreadMark`).
   *  Without the toggle a reply offers no Mark as unread. */
  markedReply?: ReplyUnreadMark['markedReply']
  toggleUnreadReply?: ReplyUnreadMark['toggleUnreadReply']
  /** Open this session's Pins tab, from a pinned row's mark. */
  handleShowPins: () => void
  /** Unsend, Edit and Queue instead on a steer the running turn has not read yet. */
  handleSteerAction: (mid: string, action: SteerRetractAction) => void
  steerActionPending: Readonly<Record<string, SteerRetractAction>>
  steerActionRefusals: Readonly<Record<string, SteerRetractRefusalNotice>>
  steerActionRequestFailures: Readonly<Record<string, true>>
  /** The agent and project the composer scopes its `$` skill menu by, so the
   *  Edit & Resend field opens the same menu (see UserMessage `editSkillPicker`). */
  editSkillAgent?: string
  editSkillProject?: string
}

/**
 * How a transcript row renders on this page: the renderer registry (the bubble and
 * the page-only entries over the shared row set), renderMessage, turn items, and the
 * off-screen measurement farm's rows.
 *
 * Called from ChatPage at the position its statements held, so React registers its effects in the same order.
 */
/** The repeat-session-start card's restart (#13791). Module scope so the
 *  transcript renderers' memo never sees a new identity. */
// A declined "work is running" confirmation rejects with `WorkConfirmDeclined`,
// which the card treats as a quiet cancel (no failure shown).
const restartGatewayFromError = (): Promise<unknown> => api.restartGateway()

export function useTranscriptRendering({
  embedded, mode, popout, filteredSlots, connected, activeSlot, voiceRecoverySlot, appToolCallIds, mcpAppPanel, messages, messagesRef, liveMessages = messages, inHistory = false, slotRunning, toolDisclosure, setToolDisclosureFor,
  activityOpen, slotHasMore, slotOldestIndex, cursorIsForActiveSlot, loadingOlder, chatConfig, activeSlotRemoteBound, automationId, setAutomationOpen, handleArtifactOpen, handleFileOpen,
  handleFolderOpen, handleOpenDiff, handleSubagentPanelOpen, sessionTitles, handleFork, forkDirectionChoice, forkWorktreeSupported, highlightTs, landedTs, jumpMid, selectSessionTab, linkPreviewsOn, socialShareOn, connectionsUiOn, planTaskId, showRefusedPress, handleOpenCrewTab,
  decideRow, revealAppInPanel, lastTextIdx, regenerateIdx, regenerating, handleRegenerate, replacingMids, continuable, continuing, freshSession, handleContinue, handleFreshSession, repairImages, handleRepairImages, interrupted,
  openDefaultModelSetting, openKiroSignIn, openMemberCapabilities, openModelPickerFromError, openTurnLimitSetting, quoteWholeMessage, handleAsk, handleQuote, handleEditResend, editLast, farmPassRef,
  setProject, openProjectPickerFromError, projectLocked,
  handleEditConsumed, renderUserContentCb, transcriptHot, crewItemsOverlay, toggleAct, handleSpeak, handleApplyPlan, renderedDisplayItems, turnLive, rowsShown, stableMsgKey, handleLoadEarlier, isPinned, handleJumpToQuote, quoteJumpFor, quoteMark,
  handleTogglePinForMessage, markedReply, toggleUnreadReply, handleShowPins, handleSteerAction, steerActionPending, steerActionRefusals, steerActionRequestFailures,
  editSkillAgent, editSkillProject,
}: TranscriptRenderingOptions) {
  // Only a row's author may edit it or rewind to it (`api/editRule`).
  const editViewer = useEditRuleViewer()
  const offersUnread = !!toggleUnreadReply
  // What the rows show as running. What a row offers while the chat works keeps
  // reading `slotRunning`.
  const rowsRun = slotRunning && !inHistory
  // The last turn of the rows may go on below them: its last reply then shows no footer.
  const lastTurnOpen = slotRunning || inHistory
  // The card's project switch is offered only once the chat is confirmed to run
  // on this machine: a remote chat's project names a folder elsewhere, and an
  // unread or failed placement read is not yet known to be local.
  const runsHere = useSlotRunsHere(activeSlotRemoteBound ? null : activeSlot)
  const projectSwitchOff = embedded || popout || projectLocked || activeSlotRemoteBound || runsHere !== true
  // Precomputed O(n) map from message index → visible (user/assistant) index,
  // used by the fork button. Avoids a per-row O(i) filter that would make the
  // renderer O(n²) overall.
  const visibleIndexMap = useMemo(() => {
    const map = new Map<number, number>()
    let count = 0
    for (let idx = 0; idx < messages.length; idx++) {
      const r = messages[idx].role
      if (r === 'user' || r === 'assistant') {
        map.set(idx, count)
        count++
      }
    }
    return map
  }, [messages])

  const activeSlotRow = filteredSlots.find(s => s.key === activeSlot)
  const activeSlotTitle = activeSlotRow?.title
  // Decides which more private forks the message menu offers (only stricter modes).
  const activeSlotMemoryMode = activeSlotRow?.memory_mode
  const admission = admissionFields(activeSlotRow)
  const admissionQueued = admission.queued
  const queuedLabel = useQueuedLabel(liveMessages, activeSlot || '', admission)

  // Forks of this session, by the row each was cut after. Rebuilt every render but
  // kept by its content key, so an ordinary slot-list frame keeps the same index and
  // does not re-render every settled turn through the renderer deps below.
  const builtForkPoints = forkPointsOf(filteredSlots, activeSlot)
  const forkPointsSig = `${activeSlot ?? ''}\n${forkPointsKey(builtForkPoints)}`
  const forkPointsCache = useRef<{ sig: string; index: ForkPointIndex } | null>(null)
  if (forkPointsCache.current?.sig !== forkPointsSig) {
    forkPointsCache.current = { sig: forkPointsSig, index: builtForkPoints }
  }
  const forkPoints = forkPointsCache.current.index

  // Session documents (in-session artifacts) for the active slot. Used only to
  // badge file-change rows that are tracked docs/artifacts (e.g. a generated
  // PR body) rather than source-file edits. Shares the ['session-artifacts',
  // slot] query key with the Artifacts tab so it's a single deduped fetch; the
  // memoized Set keeps AssistantMessage's memo stable across renders.
  // Read once the text it decorates is on screen.
  const transcriptPainted = useTranscriptPainted(activeSlot, rowsShown)
  const { data: sessionDocs } = useQuery({
    queryKey: ['session-artifacts', activeSlot],
    queryFn: () => api.artifactSessionDocs(activeSlot || undefined),
    enabled: transcriptPainted,
    staleTime: 15_000,
  })
  // Whether Kiro's own sign-in works now, read only while the chat's latest
  // turn ended on a row whose fix is that sign-in: the row offers Resume once
  // it does. Keyed by the row, so a read from before it (which can predate the
  // sign-out) never counts; under the sign-in card's key, so a sign-in there
  // re-reads it; re-read every minute, for a frame signed in from another
  // window; and a failed later read withdraws Resume instead of trusting the
  // kept data. Popout and embed frames (by path) show a failed read on the row
  // unless it came from a gateway outage; the dashboard window, a chat
  // embedded in one of its pages included, leaves it to the app-level notice.
  // A caller who is not the owner is refused the same way every time: that is
  // no failure to show, and it is not polled again.
  const newestError = liveMessages.findLast(m => m.role === 'error')
  const signedOutRow = interrupted && newestError !== undefined && isAuthRequired(newestError) && isKasSignedOut(newestError) && authRequiredIsNewest(liveMessages) ? newestError : undefined
  const { data: kasStatus, error: kasStatusError, isError: kasStatusFailed, errorUpdatedAt: kasStatusErrorAt, refetch: refetchKasStatus } = useQuery({
    queryKey: ['kas-login', signedOutRow?.meta?.mid ?? signedOutRow?.ts],
    queryFn: api.kasLoginStatus,
    enabled: signedOutRow !== undefined,
    staleTime: 0,
    refetchInterval: query => (isPermissionRefusal(query.state.error) ? false : KIRO_SIGN_IN_NOTICE_POLL_MS),
  })
  const kasStatusOutage = useOutageFailure(kasStatusFailed, kasStatusErrorAt, () => refetchKasStatus({ cancelRefetch: false }))
  const path = appPathname()
  const framed = isFramedOrEmbeddedPath(path)
  const kiroSignedIn = kasStatus !== undefined && kasStatusError === null && signedInNow(kasStatus)
  // Copy on select is device-only, so it is not in chatConfig (which syncs to
  // other browsers); Settings → Chat writes the same key.
  const [copyOnSelect] = usePersistedBool('mc-chat-copy-on-select', false)
  const artifactPaths = useMemo(
    () => new Set((sessionDocs?.docs || []).map(d => d.path)),
    [sessionDocs],
  )

  // Flush-volatile positional state is read through refs so a streaming flush
  // (which replaces `messages` and rebuilds the derived index/tail values)
  // does not mint a new renderMessage -> renderTurnItem identity and defeat
  // memo(TurnBlock) for every settled turn. The refs are synced per render, so
  // a callback invoked during THIS render's children sees current values.
  // UI-state deps (chatConfig, linkPreviewsOn, disclosure, pin state, ...)
  // deliberately STAY in the dep array: when they change, settled turns must
  // re-render with the new behavior, and the changed identity is what breaks
  // through the memo.
  const visibleIndexMapRef = useRef(visibleIndexMap); visibleIndexMapRef.current = visibleIndexMap
  const forkHasLaterMessages = useCallback((forkIndex: number) => inHistory || forkIndex < visibleIndexMapRef.current.size - 1, [inHistory])
  // "Fork with another model": a fork with the earlier messages, then the new chat's own model
  // picker, so the model and effort are picked in the one combined control. Not opened when the
  // person moved to another chat while the fork ran: the picker acts on the open chat.
  const handleForkWithModel = useCallback(async (visibleIndex: number, messageId?: string) => {
    if (await handleFork(visibleIndex, messageId, 'head')) openModelPickerFromError()
  }, [handleFork, openModelPickerFromError])
  // "Fork as incognito" / "Fork as temporary": a fork with the earlier messages whose new chat
  // is more private than this one, so a side thread's work never reaches memory or lessons.
  const handleForkWithMemoryMode = useCallback((visibleIndex: number, messageId: string | undefined, memoryMode: PrivateForkMemoryMode) => (
    handleFork(visibleIndex, messageId, 'head', memoryMode)
  ), [handleFork])
  // "Fork into a new folder": a fork with the earlier messages whose new chat opens in its
  // own git worktree of this chat's project. Offered only for a project this machine runs
  // that is a repository's own root, as the follow-up card offers its separate copy, and
  // only by a gateway whose fork route takes `worktree`: an older one forks in this folder.
  const forkWorktreeProject = activeSlotRemoteBound || runsHere !== true || !forkWorktreeSupported ? '' : activeSlotRow?.project || ''
  const { projectGit: forkWorktreeGit, projectGitError: forkWorktreeGitError } = useProjectGit(forkWorktreeProject)
  const forkWorktreeOffered = !!forkWorktreeProject && forkWorktreeGit?.repo === true
    && !forkWorktreeGitError && !enclosingRepoRootOf(forkWorktreeGit, forkWorktreeGitError)
  const forkWorktreeName = pathBasename(stripTrailingSeparators(forkWorktreeProject)) || forkWorktreeProject
  // The copy goes beside the project, so the entry's line names the folder that holds it.
  const forkWorktreeParent = parentDir(forkWorktreeProject) ?? ''
  const handleForkInWorktree = useCallback((visibleIndex: number, messageId?: string) => (
    handleFork(visibleIndex, messageId, 'head', undefined, true)
  ), [handleFork])
  const lastTextIdxRef = useRef(lastTextIdx); lastTextIdxRef.current = lastTextIdx
  const regenerateIdxRef = useRef(regenerateIdx); regenerateIdxRef.current = regenerateIdx
  // The first reply in this session with a removed credential: the one-time
  // redaction coach renders after it and nowhere else.
  const redactionCoachTs = useMemo(() => {
    for (const m of messages) {
      const r = (m.meta as Record<string, unknown> | undefined)?.redactions
      if (m.role === 'assistant' && Array.isArray(r) && r.length > 0) return m.ts ?? null
    }
    return null
  }, [messages])
  // The first answer produced by Regenerate below the previous reply. Reasoning,
  // tools and system notices may arrive first, but Stop cannot preserve a new
  // version until an actual assistant/streaming answer row exists.
  const firstNewReplyIdx = useMemo(() => {
    if (replacingMids.size === 0) return -1
    let lastReplaced = -1
    messages.forEach((m, idx) => {
      const mid = m.meta?.mid
      if (typeof mid === 'string' && replacingMids.has(mid)) lastReplaced = idx
    })
    if (lastReplaced < 0) return -1
    return messages.findIndex((m, idx) => idx > lastReplaced
      && (m.role === 'assistant' || m.role === 'streaming')
      && !isSystemNoticeRow(m)
      && !isHiddenReplyAt(m, messages, idx))
  }, [messages, replacingMids])
  const newReplyStarted = firstNewReplyIdx >= 0
  // One object per chat, agent and project, so memo(UserMessage) keeps
  // short-circuiting on unrelated renders.
  const editSkillPicker = useMemo(
    () => (activeSlot ? { slotId: activeSlot, agentName: editSkillAgent, project: editSkillProject } : undefined),
    [activeSlot, editSkillAgent, editSkillProject],
  )
  // Kiro Workflows runs this chat started, for the Edit & resend guard (gap 3):
  // an edit is refused while a run started from that message or after it is
  // live, and carries a note once they have all ended. With the switch off it
  // holds while a run goes on (`useKasLiveRuns`), as the gateway refuses the
  // edit then too; only the live state is read there. Narrowed to a string key
  // of (start, ended) pairs so a state re-read that changes nothing else does
  // not re-render every message row.
  const { shown: kasRunsShown, stopOnly: kasStopOnly } = useKasLiveRuns()
  const kasState = useKasState(kasRunsShown)
  const kasListed = useKasChatRuns(activeSlot, kasRunsShown && !kasStopOnly)
  const kasRewindKey = useMemo(() => {
    if (!kasRunsShown || !activeSlot) return '[]'
    const rows = mergeRuns(kasState.data?.runs ?? [], kasListed.data?.runs)
      .filter(r => r.slotKey === activeSlot)
      .map(r => ({ slotKey: r.slotKey, createdAt: r.createdAt, status: r.status }))
    return JSON.stringify(rows)
  }, [kasRunsShown, activeSlot, kasState.data, kasListed.data])
  const kasRewindRuns = useMemo(() => JSON.parse(kasRewindKey) as KasRewindRun[], [kasRewindKey])

  // Row action handlers that never change identity. Their sources are rebuilt on
  // every chunk flush (handleEditResend and handleRegenerate close over
  // `messages`), and an inline arrow per row is new on every render, so passing
  // either straight through re-rendered every memo(UserMessage) and
  // memo(AssistantMessage) on each streamed chunk. The forwarders call the
  // latest source, so a click still runs today's guards.
  // The returned object is new each render; the functions in it are not.
  const {
    handleEditResend: stableEditResend, handleJumpToQuote: stableJumpToQuote, handleRegenerate: stableRegenerate,
    handleTogglePinForMessage: stableTogglePin, quoteWholeMessage: stableQuoteMessage, quoteJumpFor: stableQuoteJumpFor,
    toggleUnreadReply: stableToggleUnread,
  } = useStableCallbackProps({ handleEditResend, handleJumpToQuote, handleRegenerate, handleTogglePinForMessage, quoteWholeMessage, quoteJumpFor, toggleUnreadReply: toggleUnreadReply ?? noUnreadToggle })
  // One pin and one quote handler per message row. Keyed by the row object,
  // which the store keeps by reference while it is unchanged, so a settled row
  // gets the same pair on every render and a replaced row gets a fresh pair
  // over its new content. Weak, so rows that leave the store take theirs along.
  const rowHandlersRef = useRef(new WeakMap<ChatMessage, MessageRowHandlers>())
  const rowHandlersFor = useCallback((m: ChatMessage, role: 'user' | 'assistant'): MessageRowHandlers => {
    let h = rowHandlersRef.current.get(m)
    if (!h || h.role !== role) {
      const mid = typeof m.meta?.mid === 'string' && m.meta.mid ? m.meta.mid : undefined
      h = {
        role,
        togglePin: () => { if (mid && m.ts) stableTogglePin(mid, m.ts, role, m.content) },
        toggleUnread: () => { if (m.ts) stableToggleUnread(m.ts, mid) },
        quote: (shown: string) => stableQuoteMessage(role, shown, m.ts, mid),
      }
      rowHandlersRef.current.set(m, h)
    }
    return h
  }, [stableTogglePin, stableToggleUnread, stableQuoteMessage])

  // ── Registry-driven row dispatch (chat-core P5-a) ──
  // Every transcript row on this page resolves through the SAME renderer
  // registry the other surfaces consume (app-sdk/messageRenderers), so a role
  // registered once renders everywhere -- the double-wiring defect class
  // (`mcp_oauth` shipped wired in app-sdk and raw in the main chat) is closed
  // structurally rather than by the parity test alone. ChatPage's chrome (tool
  // disclosure state, fork/pin/footer, the error card's Continue, the nudge
  // card's Loop button, ...) rides as HOST ENTRIES that reuse the default ids
  // they replace, plus a few page-only shape entries. Order inside this array
  // is the page's precedence order, unchanged from the if-chain it replaces:
  // the shared dashboard set (sub-agent completion, launch cards, tool,
  // thinking, file, nudge, workflow completion, error), then permission,
  // undrawn, hidden invisible assistant, and the conversational bubble. Roles none of these claim fall to the registry defaults (`undrawn`
  // for queued/system/done and the reasoning roles; `tool_lifecycle` for raw
  // wire shapes the store normalizes away; the stop-event card, the notice
  // card and the MCP OAuth banner -- P5-c deleted the page's copies of those
  // three, which drew the same component from the same inputs), and a role
  // NOBODY claims renders as the bubble, which is what the if-chain's
  // fall-through did.
  //
  // Memoized with the deps the old renderMessage carried: UI-state deps
  // (chatConfig, linkPreviewsOn, disclosure, pin state, ...) deliberately STAY
  // in the array so settled turns re-render with the new behavior, and the
  // changed identity is what breaks through memo(TurnBlock).
  const { renderers: chatPageRenderers, fallback: bubbleRenderer } = useMemo<{ renderers: readonly MessageRenderer[]; fallback: MessageRenderer }>(() => {
    /** The conversational row: user / inject (cron & recovery prose) / assistant. */
    const bubble: MessageRenderer = {
      id: 'bubble',
      roles: ['user', 'assistant', 'streaming', 'inject'],
      render: (m, ctx) => {
        const i = ctx.index
        const key = ctx.key
    // A reply that is only a steering note, in a turn whose Steered chip is
    // dropped, has nothing to draw: no empty bubble and no footer of its own
    // (`replyShowsFooter` hands that to the reply above it).
    if (m.role === 'assistant' && isHiddenReplyAt(m, ctx.messages, i)) return null
    const isUser = m.role === 'user'
    const isStreaming = m.role === 'streaming'
    const isInject = m.role === 'inject'
    // Pass a stable handleFork (useCallback) + primitive index so memo()
    // on AssistantMessage can short-circuit when only unrelated state changes.
    // visibleIndexMap is O(1) per row.
    const messageId = typeof m.meta?.mid === 'string' && m.meta.mid ? m.meta.mid : undefined
    const canResolveOnServer = !!messageId && !isStreaming && !isInject
    // Only a user or assistant row can be a fork point (the fork copies no other role).
    const forksHere = isStreaming || isInject ? [] : forkChildrenAt(forkPoints, m)
    // The reply a running Regenerate may replace: the new one streams in below it.
    const beingReplaced = !!messageId && replacingMids.has(messageId)
    // Only the first answer row after the previous reply starts the new version;
    // reasoning and tool rows between them keep their own rendering.
    const startsNewReply = i === firstNewReplyIdx
    const canFork = canResolveOnServer || canForkAtWindow({ isStreaming, isInject, slotHasMore, cursorIsForActiveSlot })
    const forkIndex = canFork ? visibleIndexMapRef.current.get(i) : undefined
    const msgTime = fmtMessageTime(m.ts)
    const msgTimeFull = fmtMessageTimeFull(m.ts)
    return (
      <MessageSearchScope key={key} messageIdx={i}>
      <div ref={quoteMark && isJumpTarget(m, highlightTs, jumpMid) && isJumpTarget(m, quoteMark.ts, quoteMark.mid) ? quoteMarkRef(quoteMark.quoted) : undefined} data-jump-target={isJumpTarget(m, landedTs, jumpMid) || isJumpTarget(m, highlightTs, jumpMid) ? m.ts : undefined} className={`group flex flex-col min-w-0 ${isUser ? 'items-end has-[[data-user-side=start]]:items-start' : ''} ${isJumpTarget(m, landedTs, jumpMid) ? 'animate-msg-landed rounded-lg' : isJumpTarget(m, highlightTs, jumpMid) ? 'animate-msg-highlight rounded-lg' : ''}`}>
        <div className={`chat-message-body flex flex-col gap-0.5 min-w-0 overflow-clip max-w-full pb-1 -mb-1 ${isUser ? 'items-end has-[[data-user-side=start]]:items-start' : ''}`}>
          {isUser ? (
            <UserMessage
              content={m.content}
              meta={m.meta}
              timestamp={chatConfig.showTimestamps ? msgTime : undefined}
              timestampTitle={msgTimeFull}
              renderContent={renderUserContentCb}
              canEdit={!slotRunning && !regenerating && !!activeSlot && !activeSlotRemoteBound && mayEdit(editViewer, m.meta as Record<string, unknown> | undefined) && !answersDecisionCard(m.meta)}
              editBlockedReason={kasRewindGuard(kasRewindRuns, activeSlot, m.ts) === 'blocked' ? i18nT('pages.chat.userMessage.edit_blocked_workflow') : undefined}
              editNote={kasRewindGuard(kasRewindRuns, activeSlot, m.ts) === 'ended' ? i18nT('pages.chat.userMessage.edit_workflow_not_undone') : undefined}
              slotRunning={rowsRun}
              showQueuedSend={!inHistory && queuedLabel.row === i}
              admissionQueued={admissionQueued}
              admissionWorkId={queuedLabel.workId}
              continuesRun={continuesAuthorRun(ctx.messages, i)}
              messageIndex={i}
              messageTs={m.ts || ''}
              onEditResend={stableEditResend}
              doubleClickToEdit={chatConfig.doubleClickToEdit}
              editRequest={!farmPassRef.current && editLast && editLast.index === i && editLast.ts === (m.ts || '') ? editLast.seq : undefined}
              onEditConsumed={farmPassRef.current ? undefined : handleEditConsumed}
              slotKey={activeSlot || undefined}
              slotTitle={activeSlotTitle}
              editSkillPicker={editSkillPicker}
              sessions={connected ? sessionTitles : undefined}
              onSessionOpen={selectSessionTab}
              mode={mode}
              pinned={m.ts && (m.meta as Record<string, unknown> | undefined)?.mid ? isPinned((m.meta as Record<string, unknown>).mid as string) : false}
              onTogglePin={m.ts && (m.meta as Record<string, unknown> | undefined)?.mid ? rowHandlersFor(m, 'user').togglePin : undefined}
              onShowPins={handleShowPins}
              onQuoteMessage={activeSlot && !activeSlotRemoteBound ? rowHandlersFor(m, 'user').quote : undefined}
              onJumpToQuote={stableJumpToQuote}
              onJumpToQuotedText={stableQuoteJumpFor}
              onSteerAction={activeSlotRemoteBound ? undefined : handleSteerAction}
              steerActionPending={messageId ? steerActionPending[messageId] : undefined}
              steerActionRefusal={messageId ? steerActionRefusals[messageId] : undefined}
              steerActionRequestFailed={messageId ? steerActionRequestFailures[messageId] : undefined}
            />
          ) : isInject ? (
            (() => {
              const cronLabel = (m.meta?.cronLabel as string) || ''
              const appLabel = (m.meta?.appLabel as string) || ''
              const webhookLabel = m.meta?.injectKind === 'webhook' ? String(m.meta.webhookLabel || i18nT('nav.webhooks')) : ''
              // Strip wrapper tags — LLM needs them for context but user sees clean content
              const stripped = cronLabel
                ? m.content.replace(/^\[Cron notification from ".*"\]\n/, '').replace(/\n\[End of cron notification\]$/, '')
                : appLabel
                  ? stripAppEnvelope(m.content)
                  : webhookLabel
                    ? stripWebhookFrame(m.content)
                    : m.content
              // A note's marker is consumed into the pill row, so rendering it too would show
              // the same choices twice. Non-note inject rows keep it: there it is prose.
              const cleanContent = isNoteRow(m) ? parseOptions(stripped).text : stripped
              return <>
                {cronLabel && <span className="text-muted text-[11px] leading-4 font-medium px-1 mb-1"><Clock className="lucide-inline" /> {cronLabel}</span>}
                {!cronLabel && appLabel && <span className="text-muted text-[11px] leading-4 font-medium px-1 mb-1 cursor-help" title={i18nT('components.mcpApp.from_app_tooltip')}><AppWindow className="lucide-inline" /> {i18nT('components.mcpApp.from_app', { app: appLabel.split('/')[0] })}</span>}
                {webhookLabel && <span className="text-muted text-[11px] leading-4 font-medium px-1 mb-1" data-testid="webhook-message-label"><Webhook className="lucide-inline" aria-hidden="true" /> {webhookLabel}</span>}
                {/* Same session wiring as the assistant branch. Without it `resolveSessionChip`
                    refuses at its first guard and a `/chat?sid=` link gains `target="_blank"`. */}
                <div className="mc-message-font-scope msg-content px-4 py-3 leading-relaxed rounded-lg bg-warn-subtle text-text ring-1 ring-inset forced-colors:border ring-warn/30 rounded-bl-[4px] overflow-hidden min-w-0" style={{ overflowWrap: 'anywhere', wordBreak: 'break-word', fontSize: 'var(--mc-message-font-size, 14px)' }}><MessageErrorBoundary rawContent={cleanContent}><MarkdownRenderer content={cleanContent} claimChatLinks onArtifactOpen={handleArtifactOpen} onSessionOpen={selectSessionTab} sessions={connected ? sessionTitles : undefined} activeSession={activeSlot || undefined} messageTs={m.ts} softBreaks /></MessageErrorBoundary></div>
                {/* No `font-mono`: a formatted date is prose, and Tailwind's
                    `font-mono` pins `var(--mono)` — a token the Font Family
                    setting never writes, so it overrode the user's choice and
                    put JetBrains Mono (no CJK coverage) under a date that a
                    zh/ja dashboard renders WITH CJK characters. `tabular-nums`
                    keeps the digits fixed-width, which is the alignment the
                    mono was actually there for. */}
                {chatConfig.showTimestamps && msgTime && <span className="text-muted text-[12px] leading-4 tabular-nums px-1" title={msgTimeFull}>{msgTime}</span>}
              </>
            })()
          ) : (
            <div className={`flex flex-col gap-0${beingReplaced ? ' opacity-60' : ''}`} data-testid={beingReplaced ? 'regenerate-previous-reply' : undefined}>
              {beingReplaced && <span className="text-muted text-[11px] leading-4 font-medium px-1 mb-1">{i18nT(newReplyStarted ? 'pages.chatPage.regenerate_previous_reply_kept_as_version' : 'pages.chatPage.regenerate_previous_reply')}</span>}
              {startsNewReply && <span className="text-muted text-[11px] leading-4 font-medium px-1 mb-1 border-t border-border pt-2" data-testid="regenerate-new-reply">{i18nT('pages.chatPage.regenerate_new_reply')}</span>}
              <AssistantMessage body={warmBriefBodyOf(m, activeSlot || undefined)} grillRowId={grillRowId(m)} grillMid={threadMidOf(m)} grillSent={grillKeysSentAfter(messagesRef.current, i)} revealActions={!!activeSlot && voiceRecoverySlot === activeSlot} suppressSteerAck={turnHadPolicyBlock(messagesRef.current, i)} prevUserText={prevUserTextFor(messagesRef.current, i)} shareEnabled={socialShareOn} linkPreviews={linkPreviewsOn} content={m.content} isStreaming={isStreaming} isRegenerating={regenerating && i === lastTextIdxRef.current} onFileOpen={handleFileOpen} onFolderOpen={handleFolderOpen} onArtifactOpen={handleArtifactOpen} onSessionOpen={selectSessionTab} sessions={connected ? sessionTitles : undefined} activeSession={activeSlot || undefined} onQuote={handleQuote} onAsk={handleAsk} copyOnSelect={copyOnSelect} slotRunning={slotRunning} planTaskId={planTaskId} timestamp={chatConfig.showTimestamps ? msgTime : undefined} timestampTitle={msgTimeFull} messageTs={m.ts} slotKey={activeSlot || undefined} slotTitle={activeSlotTitle} mode={mode} fileChanges={(m.meta as Record<string, unknown> | undefined)?.file_changes as FileChangeEntry[] | undefined} fileChangesOmittedFiles={(m.meta as Record<string, unknown> | undefined)?.file_changes_omitted_files} engineSubagents={(m.meta as Record<string, unknown> | undefined)?.engine_subagents} onOpenSubagentPanel={handleSubagentPanelOpen} blockedLinks={(m.meta as Record<string, unknown> | undefined)?.link_blocks} redactions={(m.meta as Record<string, unknown> | undefined)?.redactions} showRedactionCoach={!!m.ts && m.ts === redactionCoachTs} turnStats={chatConfig.showTurnStats ? replyTurnStats(m, messagesRef.current, i) : undefined} decisionsStrip={decisionStripFieldOf(m)} onOpenDiff={handleOpenDiff} fileChipStyle={chatConfig.fileChipStyle} artifactPaths={artifactPaths} pinned={m.ts && (m.meta as Record<string, unknown> | undefined)?.mid ? isPinned((m.meta as Record<string, unknown>).mid as string) : false} onTogglePin={m.ts && (m.meta as Record<string, unknown> | undefined)?.mid ? rowHandlersFor(m, 'assistant').togglePin : undefined} onShowPins={handleShowPins} markedUnread={!!m.ts && isMarkedReply(markedReply, m.ts, threadMidOf(m))} onToggleUnread={offersUnread && activeSlot && !activeSlotRemoteBound && !isStreaming && m.ts ? rowHandlersFor(m, 'assistant').toggleUnread : undefined} onQuoteMessage={activeSlot && !activeSlotRemoteBound && !isStreaming ? rowHandlersFor(m, 'assistant').quote : undefined} showFooter={replyShowsFooter(m, messagesRef.current, i, lastTurnOpen)} onSpeak={handleSpeak} onRegenerate={i === regenerateIdxRef.current && !slotRunning && !regenerating && activeSlot && !activeSlotRemoteBound ? stableRegenerate : undefined} variants={m.variants} variantIdx={m.variant_idx} onSwitchVariant={i === lastTextIdxRef.current && m.variants && m.variants.length > 1 && activeSlot ? (idx: number) => { api.switchVariant(activeSlot, idx).catch((e: unknown) => {
                showRefusedPress('switch_variant', e)
              }) } : undefined} onFork={embedded && !popout ? undefined : handleFork} onForkWithModel={embedded && !popout ? undefined : handleForkWithModel} onForkWithMemoryMode={embedded && !popout ? undefined : handleForkWithMemoryMode} onForkInWorktree={(embedded && !popout) || !forkWorktreeOffered ? undefined : handleForkInWorktree} forkWorktreeName={forkWorktreeName} forkWorktreeParent={forkWorktreeParent} forkWorktreeProject={forkWorktreeProject} forkSourceMemoryMode={activeSlotMemoryMode} forkDirectionChoice={forkDirectionChoice} forkHasLaterMessages={forkHasLaterMessages} forkIndex={forkIndex} forkMessageId={canResolveOnServer ? messageId : undefined} onLoadEarlier={cursorIsForActiveSlot ? handleLoadEarlier : undefined} loadingOlder={loadingOlder} earlierRemaining={slotOldestIndex} onApplyPlan={handleApplyPlan} />
              {/* Workers under the latest conductor reply (Feature Preview, off by
                  default): decides on its own whether this row is that reply. */}
              {!isStreaming && <CrewReplyStatus slotKey={activeSlot || undefined} message={m} onOpenWorkers={handleOpenCrewTab} />}
            </div>
          )}
        </div>
      </div>
      {forksHere.length > 0 && <ForkPointMarker forks={forksHere} onOpen={selectSessionTab} />}
      </MessageSearchScope>
    )
      },
    }
    // The dashboard's shared row set (pages/chat/transcriptRenderers.tsx --
    // tool lines and launch cards, thinking block, nudge, the two completion
    // cards, the error card with Continue), wired with this
    // page's behaviours through its options; ChatPane calls the same factory
    // with fewer. Only rows that are genuinely page-specific follow it. The
    // stop-event card, the notice card and the MCP OAuth banner are NOT among
    // them: the SDK defaults draw each from the same component and the same
    // inputs (`ctx.hideCardOwnedOAuth` is this page's `connectionsUiOn`), and
    // this page's `ctx.row` is a keyed passthrough, so the page reads those
    // three rows from the registry exactly as every pane does (P5-c).
    const shared = createTranscriptRenderers({
      slot: activeSlot || undefined,
      // An unparseable file row has always fallen through to the bubble on
      // this page (a pane draws nothing for it); P5-b changes no row's output.
      renderUnparsedFile: (m, ctx) => bubble.render(m, ctx),
      onFileOpen: handleFileOpen,
      onFolderOpen: handleFolderOpen,
      onOpenCrewTab: handleOpenCrewTab,
      onOpenSubagentPanel: handleSubagentPanelOpen,
      toolDisclosure,
      onToolDisclosureChange: setToolDisclosureFor,
      transcriptHot,
      inHistory,
      crewItemsOverlay,
      appInPanel: mcpAppPanel,
      onOpenApp: revealAppInPanel,
      // The Loop button is offered only when this row's own loop is the one
      // still bound to the slot, so a historical card never opens a successor
      // loop's controls (the match rule lives in the factory).
      activeNudgeLoopId: automationId,
      onOpenNudgeLoop: () => setAutomationOpen(true),
      continuable,
      interrupted,
      continuing,
      onContinue: handleContinue,
      onPickModel: openModelPickerFromError,
      onOpenDefaultModel: embedded || popout ? undefined : openDefaultModelSetting,
      onOpenSignIn: embedded || popout ? undefined : openKiroSignIn,
      kiroSignedIn,
      kiroSignInCheckError: framed && !kasStatusOutage && !isPermissionRefusal(kasStatusError) ? kasStatusError : null,
      onOpenTurnLimit: embedded || popout ? undefined : openTurnLimitSetting,
      // The repeat-start remedy (#13791). The restart itself is owner-gated on
      // the server; a refusal comes back as an ApiError the card shows.
      onRestartGateway: embedded || popout ? undefined : restartGatewayFromError,
      onOpenCapabilities: embedded || popout ? undefined : openMemberCapabilities,
      onSwitchProject: projectSwitchOff ? undefined : (path: string) => { void setProject(path) },
      onOpenProjectPicker: projectSwitchOff ? undefined : openProjectPickerFromError,
      onFreshSession: handleFreshSession,
      freshSession,
      onRepairImages: handleRepairImages,
      repairImages,
      onSessionOpen: selectSessionTab,
      sessions: connected ? sessionTitles : undefined,
      activeSession: activeSlot || undefined,
    })
    const renderers = mergeRenderers([
      ...shared,
      {
        // Approval flow: the permission cards own it; grouped, never a standalone row.
        id: 'permission',
        roles: ['permission'],
        render: () => null,
      },
      {
        // The page's undrawn set is NARROWER than the SDK default's: reasoning
        // roles without reasoning content (the old `isReasoningRole -> null`
        // arm) and the queue rail's rows draw nothing here, but `system` /
        // `done` -- lifecycle markers this store never carries -- are left
        // unclaimed on purpose, so they take the bubble fallback exactly as the
        // if-chain's fall-through did rather than vanishing.
        id: 'undrawn',
        roles: [...REASONING_ROLES, 'queued'],
        render: () => null,
      },
      {
        // A quiet monitor-loop cycle replies with a bare zero-width space
        // (U+200B): the content is truthy but renders as nothing, so the row
        // would draw as an empty bubble -- one per quiet cycle, historical
        // transcripts included. Skip it; rows carrying file-change chips still
        // render (the chips are the content). Same skip as the app-sdk registry.
        id: 'hidden_invisible_assistant',
        roles: ['*'],
        match: isHiddenInvisibleAssistantRow,
        render: () => null,
      },
      bubble,
    ])
    return { renderers, fallback: bubble }
  }, [editViewer, slotRunning, rowsRun, lastTurnOpen, inHistory, handleFileOpen, handleArtifactOpen, selectSessionTab, sessionTitles, forkPoints, connected, handleFork, handleForkWithModel, handleForkWithMemoryMode, handleForkInWorktree, forkWorktreeOffered, forkWorktreeName, forkWorktreeParent, forkWorktreeProject, activeSlotMemoryMode, forkDirectionChoice, forkHasLaterMessages, handleQuote, handleAsk, stableJumpToQuote, stableQuoteJumpFor, quoteMark, chatConfig, copyOnSelect, activeSlot, regenerating, replacingMids, firstNewReplyIdx, newReplyStarted, activeSlotRemoteBound, stableRegenerate, stableEditResend, rowHandlersFor, editLast, handleEditConsumed, slotHasMore, loadingOlder, cursorIsForActiveSlot, slotOldestIndex, handleLoadEarlier, renderUserContentCb, highlightTs, landedTs, jumpMid, activeSlotTitle, queuedLabel, admissionQueued, mode, embedded, popout, handleOpenDiff, planTaskId, artifactPaths, automationId, toolDisclosure, setToolDisclosureFor, linkPreviewsOn, socialShareOn, voiceRecoverySlot, handleSubagentPanelOpen, isPinned, markedReply, offersUnread, handleShowPins, showRefusedPress, transcriptHot, crewItemsOverlay, revealAppInPanel, continuable, interrupted, continuing, handleContinue, openModelPickerFromError, openDefaultModelSetting, openKiroSignIn, kiroSignedIn, kasStatusError, kasStatusOutage, framed, openMemberCapabilities, setProject, openProjectPickerFromError, projectSwitchOff, openTurnLimitSetting, handleFreshSession, freshSession, handleRepairImages, repairImages, handleFolderOpen, handleSpeak, handleApplyPlan, mcpAppPanel, redactionCoachTs, setAutomationOpen, farmPassRef, messagesRef, handleSteerAction, steerActionPending, steerActionRefusals, steerActionRequestFailures, handleOpenCrewTab, editSkillPicker, kasRewindRuns])

  const showSectionMarkers = useChatSetting('showSectionMarkers')
  const renderMessage = useCallback((i: number, m: ChatMessage) => {
    // Key identity rules (clientTs preference + streaming->assistant role
    // normalization) live in messageRowKey -- see its doc comment.
    if (!showSectionMarkers && isSectionMarkerRow(m)) return null
    const key = messageRowKey(m, i)
    const ctx: MessageRenderContext = {
      index: i,
      messages: messagesRef.current,
      running: rowsRun,
      key,
      onFileOpen: handleFileOpen,
      onArtifactOpen: handleArtifactOpen,
      hideCardOwnedOAuth: connectionsUiOn,
      autoDeniedIds: NO_AUTO_DENIED,
      // The shared row set returns `ctx.row(...)`; the row must be a KEYED
      // passthrough, not an element, so a tool line lands in the DOM exactly as
      // this page's own entry used to render it (the virtualizer measures the
      // row's component root). `wrapper` is reached only by a registry default
      // this page does not override (raw wire-shape tool rows).
      wrapper: (children) => <Fragment key={key}>{children}</Fragment>,
      row: (children) => <Fragment key={key}>{children}</Fragment>,
    }
    const entry = resolveRenderer(m, chatPageRenderers)
    // The bubble draws its own fork marker. Any other row a fork was cut at
    // (a compaction notice, a status card) gets the marker below it here.
    const forksHere = entry && entry !== bubbleRenderer ? forkChildrenAt(forkPoints, m) : []
    if (entry && forksHere.length > 0) {
      const out = entry.render(m, ctx)
      if (out == null) return out
      return (
        <Fragment key={key}>
          {out}
          <ForkPointMarker forks={forksHere} onOpen={selectSessionTab} />
        </Fragment>
      )
    }
    // A role nobody claims renders as the conversational bubble -- what the
    // if-chain's fall-through did, so an unknown role is visible, never lost.
    // By reference: the merged list's tail is an SDK default, not the bubble.
    return (entry ?? bubbleRenderer).render(m, ctx)
  // eslint-disable-next-line react-hooks/exhaustive-deps -- messagesRef is a useRef (stable for the page's lifetime) that the rule cannot see across the owner boundary; listing it would also put the flush-volatile `messages` name the dep-hygiene ratchet (TurnBlock.rowMemo.test.tsx) bans back in this array
  }, [chatPageRenderers, bubbleRenderer, rowsRun, handleFileOpen, handleArtifactOpen, connectionsUiOn, forkPoints, selectSessionTab, showSectionMarkers])

  // Hoisted out of the row map so every TurnBlock receives the SAME function
  // identity per render — an inline closure there re-created it per row per
  // render and defeated memo(TurnBlock) even when the turn identity was stable
  // (see createTurnGrouper). It depends on nothing row-specific.
  const renderTurnItem = useCallback((it: TurnItem, _j: number) => {
    // Skip hidden tool messages (Approved:/Refused: completions) to avoid empty py-1 wrappers
    if (it.kind === 'single' && it.msg.role === 'tool' && !isToolCallRow(it.msg.content)) return null
    // Same for hidden invisible-only assistant rows: renderMessage draws
    // nothing for them, and the bare wrapper would still stack py-1 spacers,
    // one per quiet monitor cycle.
    if (it.kind === 'single' && isHiddenInvisibleAssistantRow(it.msg)) return null
    // `empty:hidden`: a row whose content decides at render time that it draws
    // nothing (an edit folded into the run above it, see editRuns.ts) must not
    // leave its padding behind either.
    return <div key={turnLeadKey(it, stableMsgKey)} data-content-column="" className={`px-4 mx-auto w-full py-1 empty:hidden`} style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      {it.kind === 'group' ? (() => {
        const unresolvedPerms = it.msgs.filter(m => m.role === 'permission' && !m.meta?.resolved)
        // Skip group entirely if it only contains unresolved permissions (handled by ApprovalBar)
        if (it.msgs.every(m => m.role === 'permission')) return null
        return (
        <CollapsibleToolGroup
          count={it.msgs.filter(m => m.role !== 'permission').length}
          disclosureKey={`ctg-${turnLeadKey(it, stableMsgKey)}`}
          hasPermission={false}
          isRunning={false}
          permissionMeta={unresolvedPerms.at(-1)?.meta as Record<string, unknown> | undefined}
          pendingPermCount={unresolvedPerms.length}
          onApprove={(() => {
            const meta = unresolvedPerms.at(-1)?.meta as Record<string, unknown> | undefined
            return (action: string) => decideRow(meta, action)
          })()}
          onViewActivity={toggleAct}
          activityOpen={activityOpen}
        >{it.msgs.map((m, j) => <div key={msgIdentityKey(m, stableMsgKey)}>{renderMessage(it.startIdx + j, m)}</div>)}</CollapsibleToolGroup>)
      })() : renderMessage(it.idx, it.msg)}
    </div>
  }, [stableMsgKey, renderMessage, decideRow, toggleAct, activityOpen])

  // ---- Measure-farm wiring ----
  // The farm's renderItem must reproduce the transcript row wrappers EXACTLY
  // (same classes, same maxWidth, default disclosure) so an off-screen
  // measurement equals the height the row will really mount at. Group rows
  // whose members are all permissions render null in the transcript; the farm
  // mirrors that so their measured height is the wrapper's own: 0 px, since an
  // empty wrapper drops its padding (`empty:py-0`) and keeps its box, which is
  // what tells the virtualizer that the row is laid out and draws nothing.
  const buildFarmItem = useCallback((i: number): React.ReactNode => {
    const item = renderedDisplayItems[i]
    if (!item) return null
    if (item.kind === 'turn') {
      return <TurnBlock turn={item} renderItem={renderTurnItem} collapseAll={chatConfig.collapseAllSteps} appToolCallIds={appToolCallIds} disclosure={undefined} disclosureKey={`farm-${i}`} onDisclosureChange={() => {}} browserLiveSessionKey={activeSlot ?? undefined} live={turnLive?.(item)} />
    }
    return (
      <div data-content-column="" className={`px-4 mx-auto w-full ${item.kind === 'single' && isHiddenInvisibleAssistantRow(item.msg) ? '' : 'py-1'} empty:py-0`} style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
        {item.kind === 'group' ? (() => {
          if (item.msgs.every(m => m.role === 'permission')) return null
          return (
            <CollapsibleToolGroup
              count={item.msgs.filter(m => m.role !== 'permission').length}
              disclosureKey={`farm-ctg-${i}`}
              hasPermission={false}
              isRunning={false}
              permissionMeta={undefined}
              pendingPermCount={0}
              onApprove={action => decideRow(undefined, action)}
              onViewActivity={toggleAct}
              activityOpen={false}
            >{item.msgs.map((m, j) => <div key={msgIdentityKey(m, stableMsgKey)}>{renderMessage(item.startIdx + j, m)}</div>)}</CollapsibleToolGroup>
          )
        })() : renderMessage(item.idx, item.msg)}
        {turnLive?.(item) && <div className="-mx-4"><RowLiveCards sessionKey={activeSlot} live={turnLive(item)} /></div>}
      </div>
    )
  }, [renderedDisplayItems, renderTurnItem, chatConfig.collapseAllSteps, appToolCallIds, decideRow, toggleAct, stableMsgKey, renderMessage, activeSlot, turnLive])
  const renderFarmItem = useCallback((i: number): React.ReactNode => {
    farmPassRef.current = true
    try { return buildFarmItem(i) } finally { farmPassRef.current = false }
  }, [buildFarmItem, farmPassRef])
  return {
    activeSlotTitle, renderMessage, renderTurnItem, renderFarmItem,
  }
}
