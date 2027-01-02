import { APP_STATE_EVENT } from '../app-sdk/appState'
import { isRelayCrewWindow } from '../utils/offlineReason'
import { useEffect, useRef, useCallback } from 'react'
import { isLookPreviewFrame } from '../utils/lookPreview'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { applyBackgroundTaskMessage, clearWakeTurn, refetchAllBackgroundTasks } from '../pages/chat/backgroundTasks/backgroundTasksData'
import { useAppDispatch } from '../store'
import { sseTodoUpdate, sseMcpReportUpdate, sseSlotTitle, triggerRefresh, triggerRefreshExceptCatalog, triggerLiveRefresh, triggerCronRefresh, fetchSlots, remoteSlotRead } from '../store/dashboardSlice'
import { addInboxDismissed, addNotification, ackNotificationByTs, setNotificationFeedback, noteRepeated, unackNotificationByTs, applyNotificationDismiss, clearAllNotifications, refetchFullRing } from '../store/notificationsSlice'
import { NOTIFICATION_BOT_RULES_KEY } from '../api/noteFeedback'
import { refreshDashboardReads } from '../api/dashboardRefresh'
import { dispatchLiveNotification } from './notificationEvent'
import { ringNote } from './smartSound'
import { NOTIFICATION_DND_KEY, notificationDndQueryOptions, parseNotificationDnd } from './useNotificationDnd'
import { quietsWorkerNote } from './quietWorkerChats'
import { hostDndQuietsNote } from './hostDnd'
import {
  fetchHistory, sseChatMessage, sseChatMessageUpdate, sseChatMessagePatchByTs, refreshSlot, retireSwappedRows, warmSlotCache, sseContextUsage, clearMessages, clearSlotCache, resolveElicitationRow, sseSubagentPending, setSubagentApprovalTarget, sseSubagentSpawn, sseSubagentQueued, sseSubagentTool, sseSubagentComputerUse, sseSubagentToolResult, sseSubagentStalled, sseSubagentRetrying, sseSubagentDone, sseSubagentSnapshot, subagentReplayDone, subagentReplayTruncated, sseSubagentBatchUpdate, sseSubagentBatchChunks, sseToolResult, sseActivityEvent, sseSideResult, sseWorkflowEvent, removeQueuedMessage, appendQueuedMessage, cancelQueuedMessage, editQueuedMessage, reorderQueuedMessages, sseMcpAppRender, sseSideQueue, sideClose, sideClosedElsewhere, queueEntryAttachments, isTerminalWorkflowStatus,
  forgetSideSteerSubmittedText, noteSideQueueDroppedByClose, readSideSteerSubmittedText,
  takeSideQueueEditForClose, abortActiveOlderFetch, selectSlotMessages,
} from '../store/chatSlice'
import { store } from '../store'
import { showPreviewList } from '../store/shortList'
import { TAB_ID } from '../api/tabId'
import { readSideChatDraft, writeSideChatDraft } from '../chat-core/composer/sideChatDrafts'
import { mergeIntoDraft } from '../utils/chatDrafts'
import { applyGuideUpdate } from '../api/guide'
import { patchPromptAbove } from '../api/promptAbove'
import { promptHistoryQueryKey } from '../components/useSentPromptHistory'
import { handleGuideObserveFrame } from '../guide/liveObservation'
import { applyCardUpdate } from '../api/cards'
import { coordinatorDenyOverrideMeta } from '../api/client/approvals'
import { applyDecisionCardsFrame, decisionCardsSocket, DECISION_CARDS_WS_EVENT } from '../api/decisionCards'
import type { Notification, TodoList, McpSessionReport, SubagentToolCallRecord } from '../types'
import { i18nT } from '../i18n/t'
import { BOTS_MISSING_QUERY_KEY } from '../pages/settings/botsMissingQuery'
import { CONFIG_PENDING_QUERY_KEY } from '../pages/settings/configPendingQuery'
import { MCP_GATEWAY_STATUS_QUERY_KEY } from '../pages/overview/mcpShareRefusedQuery'
import { teamRoots } from '../pages/chat/command-center/model'
import { historyPaneIsOpen } from './historyPaneOpen'
import {
  applySessionProjection,
  readSessionProjectionFrame,
  refetchSessionProjections,
} from './websocket/sessionProjection'
import {
  onUsageFrame,
  rereadAllContextTraces,
  resetContextTraceRefresh,
} from './websocket/contextTraceRefresh'
import {
  fetchingAnyFoldQuery,
  resetSlotProjectionRevisions,
  seedFoldedProjection,
  takeFoldedSlotProjection,
} from './websocket/slotProjection'
import { useSocketConnection } from './websocket/connection'
import { markGatewayConnected } from './websocket/gatewayConnectivity'
import { refreshBranding } from './websocket/serverState'
import { createFoldWatch, FOLD_HELLO_FRAME, type FoldWatch } from './websocket/foldWatch'
import { applySlotFoldFrame, readSlotFoldFrame, resetWorkDeltaBases, SLOT_DELTA_FRAME, type SlotFoldFrame, type SlotFoldOutcome } from './websocket/workDelta'
import { noteAppEventFrame } from '../utils/appEvents'
import { appWatchedSlots, noteAppSlotChanged, noteAppSlotFrame, onAppWatchedSlotsChange } from '../utils/appSlotPush'
import { catchupSlots, createChunkWatch, type ChunkWatch } from './websocket/chunkWatch'
import { spawnApprovalParts } from '../utils/spawnApprovalText'
import { SilenceWatchdog, type SilenceWatchdogHost } from '../utils/socketSilenceWatchdog'
import { decodeFrame } from './websocket/frames'
import { useStreamBuffers } from './websocket/streamBuffers'
import { useVoicePlayback } from './websocket/voicePlayback'
import { useRowDeliveryWatchdog } from './websocket/rowDeliveryWatchdog'
import { attachReturnResync } from './websocket/paneResync'
import { useApprovalRegistry } from './websocket/approvals'
import { useComposerCards } from './websocket/composerCards'
import { useAutomationSeed } from './websocket/automationSeed'
import { useMonitorContract } from './useMonitorContract'
import { useWorkflowRunReconcile } from './websocket/workflowRuns'
import { useSlotListSync } from './websocket/slotList'
import { useBundleReload, handleUpdateProgress } from './websocket/bundleReload'
import {
  handleArtifactUpdate,
  handleCredentialRedactionChanged,
  handleDashboardMoved,
  handleMemberProjection,
  handleMembersSubscribed,
  handleSlotFoldMoved,
  handleSourceStatus,
  handleThreadReply,
  invalidateChatPins,
  invalidateRefreshQueries,
  refreshMayChangeCatalog,
} from './websocket/serverState'
import { DASHBOARD_FIELDS_FRAME, handleDashboardFields } from './websocket/dashboardFields'
import {
  KAS_STEP_TRANSCRIPT_FRAME,
  KAS_WORKFLOW_REVISION_FRAME,
  refreshKasStepTranscript,
  refreshKasWorkflowReads,
  refreshKasWorkflowState,
} from './websocket/kasWorkflows'
import { useChatStream } from './websocket/chatStream'
import { useTurnCompletion } from './websocket/turnCompletion'
import { attachFocusRelay, focusedSlotForCurrentSurface, recordShown } from './websocket/attention'
import { emitAppReload, emitChannelEvent, emitComputerUseFrame, emitCronHistory, emitResumeAllDone } from './websocket/browserEvents'
import { createReconnectSnapshotWait, runFirstConnect, runReconnectCatchUp, type ReconnectSnapshotWait } from './websocket/reconnectCatchUp'
import { browserLiveStore } from './useBrowserLive'
import { computerUseLiveStore } from './useComputerUseLive'
import { DESKTOP_AGENT_STATE_FRAME, handleDesktopAgentStateFrame } from './websocket/desktopAgentState'
import { DESKTOP_AGENT_OPEN_FRAME, handleDesktopAgentOpenFrame } from './websocket/desktopAgentOpen'
import { applySharedCrewFrame, onSharedCrewSocketOpen, setSharedCrewSender } from './sharedCrew/sharedCrewSocket'
import { autoBatched, batchedUnlessAnyOpen, batchedUnlessOpen } from '../lib/streamBatch'
import { ackRead } from '../lib/readOutbox'
import { noteShownHere } from '../lib/slotReadRelay'
import { noteCrewSteerReceipt } from '../lib/crewSteerNotice'
import { noteSocketSettled } from '../lib/firstScreen'
import { attachSkillListRefresh } from '../lib/skillsCache'

/* The dashboard's single multiplexed WebSocket. `useWebSocket` composes the
   owners under ./websocket — connection, stream buffers, voice, approvals,
   composer cards, automations, workflow runs, the slot list, status and
   update reloads, server-state caches, the transcript stream, turn
   completion, attention and browser events — and keeps the wiring between
   them: the connect handlers, the frame routing table, the mount and unmount
   order, the transcript rows the router synthesizes (the `approval`,
   `chat_segment` and `chat_done` arms), and the silence watchdog, whose
   constants and thaw grace test/test_ws_status_cadence_contract.py reads
   from this file. Every export below keeps its original import path. */
export { __resetRedactionHealForTests, __resetTurnEndCronRefreshForTests, healRedactionSwitchAfterReconnect, invalidateRefreshQueries, TURN_END_CRON_REFRESH_MS } from './websocket/serverState'
// The crewmate dashboard's cache prefix and its frame handler, reached through
// this facade like every other owner binding. Both are named so a caller can
// invalidate the same key the handler invalidates: a second spelling of that
// prefix would let a refresh reach a different cache entry from the frame.
export { MEMBER_DASHBOARD_QUERY_PREFIX, SESSION_DASHBOARD_QUERY_PREFIX, handleDashboardMoved } from './websocket/serverState'
export { DASHBOARD_FIELDS_FRAME, subscribeDashboardFields } from './websocket/dashboardFields'
export { identityOf, askIdsOf, reconcileQuestions, staleAskIds, useComposerCards } from './websocket/composerCards'
export { resolvedSince } from './websocket/retiredIds'
export { UPDATE_RESTART_LATCH_KEY, UPDATE_RESTART_LATCH_TTL_MS, consumeUpdateRestartLatch, handleUpdateProgress } from './websocket/bundleReload'
export { emitSlotFocused, endSplitPaneFocus } from './websocket/attention'
export { handleDesktopAgentOpenFrame, listenDesktopAgentOpen, type DesktopAgentOpenRequest } from './websocket/desktopAgentOpen'
export { markGatewayConnected } from './websocket/gatewayConnectivity'
// The revision ledger is module state, so it has one home and is reached through
// this facade like every other owner binding.
// The crew-log panel's cache key and frame applier, reached through this facade
// like every other owner binding.
export {
  applySessionProjection,
  crewLogProjectionsKey,
  readSessionProjectionFrame,
  refetchSessionProjections,
} from './websocket/sessionProjection'
export {
  COALESCE_MS as CONTEXT_TRACE_COALESCE_MS,
  contextTraceKey,
  onUsageFrame,
  rereadAllContextTraces,
  resetContextTraceRefresh,
} from './websocket/contextTraceRefresh'
export {
  fetchingAnyFoldQuery,
  resetSlotProjectionRevisions,
  seedFoldedProjection,
  takeFoldedSlotProjection,
} from './websocket/slotProjection'

export { reReadPane } from './websocket/paneResync'
export { ROW_STALL_MS, ROW_STALL_TICK_MS } from './websocket/rowDeliveryWatchdog'
export { RECONNECT_HEALTHY_MS } from '../utils/reconnectBackoff'
export { RECONNECT_SNAPSHOT_WAIT_MS } from './websocket/reconnectCatchUp'

// The silence-watchdog timing constants are owned by the shared helper so the
// dashboard socket and the two app sockets cannot drift. Re-exported here
// because existing dashboard consumers (and tests) import them from this module.
export { WS_SILENCE_MS, WS_SILENCE_CHECK_MS, WS_SILENCE_MAX_MS } from '../utils/socketSilenceWatchdog'

/** Single multiplexed WebSocket replacing all SSE + polling connections. */
const getDashboardState = () => store.getState().dashboard

export function useWebSocket() {
  const dispatch = useAppDispatch()
  const queryClient = useQueryClient()
  // Completion reads the cache even in panes without the header or Settings.
  // Keep it observed for loading/refetching, without re-rendering the socket.
  useQuery({ ...notificationDndQueryOptions, notifyOnChangeProps: [] })
  const socket = useSocketConnection()
  const { reconnectingRef } = socket
  // The silence watchdog: one instance for the hook's whole lifetime, re-seeded
  // by `markOpen` on each socket open and fed `markFrame` on every delivered
  // frame. Its timing state (visible-time stamps, hidden skip, thaw grace,
  // window doubling) lives in the shared helper, not here. It reads its host
  // through `silenceHostRef`, which the arming effect below points at the
  // current socket and `forceReconnect`.
  const silenceHostRef = useRef<SilenceWatchdogHost>({ isOpen: () => false, onDead: () => {} })
  const silenceRef = useRef<SilenceWatchdog | null>(null)
  if (silenceRef.current === null) {
    silenceRef.current = new SilenceWatchdog({
      isOpen: () => silenceHostRef.current.isOpen(),
      onDead: () => silenceHostRef.current.onDead(),
    })
  }
  // The reconnect catch-up window, closed by the new socket's connect snapshot.
  const reconnectSnapshotRef = useRef<ReconnectSnapshotWait | null>(null)
  if (reconnectSnapshotRef.current === null) {
    reconnectSnapshotRef.current = createReconnectSnapshotWait(
      dispatch, reconnectingRef, queryClient, () => socket.sendIfOpen({ type: 'slots_resync' }),
    )
  }
  const reconnectSnapshot = reconnectSnapshotRef.current
  const voice = useVoicePlayback(dispatch)
  const automations = useAutomationSeed(dispatch, queryClient)
  // Prefer the gateway's runtime monitor kind list over the bundled snapshot so
  // a contributed kind is not shown as blocked. When it adds kinds,
  // re-run the automation seed so the Redux projection (which a contributed-kind
  // record entered as non-actionable before the contract arrived) is
  // re-normalized. Fallback-safe: an older gateway 404s and the bundled list
  // stays in force. Mounted here, beside the seed it drives, rather than at the
  // app root.
  useMonitorContract(automations.seedAutomations)
  const approvals = useApprovalRegistry(dispatch, queryClient)
  const cards = useComposerCards(dispatch)
  const syncWorkflowRuns = useWorkflowRunReconcile(dispatch, queryClient)
  const buffers = useStreamBuffers({ dispatch, socket, onVoiceSlotFlushed: voice.speakStreamedDelta })
  const slotList = useSlotListSync(dispatch, queryClient, buffers)
  const bundle = useBundleReload(dispatch, getDashboardState)
  const chatStream = useChatStream({ dispatch, queryClient, buffers, voice, reconnectingRef })
  const turnCompletion = useTurnCompletion({ dispatch, queryClient, reconnectingRef })
  // Which work boards this tab shows, sent as `fold_watch` once a gateway that
  // routes by watch set says `fold_hello`. Created with the hook's lifetime.
  const foldWatchRef = useRef<FoldWatch | null>(null)
  // Which slots this tab renders a stream for, sent as `chunk_watch` on every
  // open and change. Created with the hook's lifetime.
  const chunkWatchRef = useRef<ChunkWatch | null>(null)

  /** Reconcile coordinator approvals against the authority on every open.
   *  The registry decides what to retire and adopt; the permission row an
   *  adopted approval raises in its chat is written here, beside the live
   *  `approval` arm's copy of the same row. Both rows carry the untranslated
   *  `[source] tool` fallback, so they stay put: moved, the line would be new
   *  untranslated copy, and translating it would change the row every
   *  non-English locale shows. */
  const syncPendingApprovals = useCallback(async () => {
    try {
      await approvals.reconcilePending((a, slot, target) => {
        if (slot) {
          dispatch(sseChatMessage({
            slot, role: 'permission',
            content: `[${a.source || 'agent'}] ${a.tool || 'Unknown'}`,
            ts: String(a.ts || Date.now() / 1000),
            meta: { tool_input: a.tool_input || '', approval_id: a.id, source: a.source, registry: 'coordinator', approval_target: target, ...(a.tool_call_id ? { tool_call_id: a.tool_call_id } : {}), ...(a.aws_first_use ? { aws_first_use: '1' } : {}), ...(a.safety_flagged ? { safety_flagged: '1' } : {}), ...(a.soft_confirm ? { soft_confirm: a.soft_confirm, soft_confirm_why: a.soft_confirm_why || '' } : {}), ...(a.session_allow ? { session_allow: a.session_allow } : {}), ...coordinatorDenyOverrideMeta(a) },
          }))
        }
      })
    } catch { /* ignore */ }
  }, [dispatch, approvals])

  const connect = useCallback(() => {
    const ws = socket.open()
    if (!ws) return
    // This socket's decision cards read, started by its first frame (see `decisionCardsSocket`).
    let decisionCardsFrame = (): void => {}
    // The gateway answers the handshake, then awaits (a cold GitLab allowlist,
    // an app's scope) before it registers the socket, so an `instance_label` frame sent
    // in that gap reaches no socket of this tab. A frame only reaches a
    // registered socket: the first one re-reads the instance label, once. Delete
    // this when `dashboard/ws.py` registers the socket before those awaits.
    let brandingReadAfterRegistration = false

    ws.onopen = () => {
      // Not a backoff reset: a socket that drops before it proves healthy keeps
      // the backoff growing (see `RECONNECT_HEALTHY_MS`).
      socket.noteOpen()
      decisionCardsFrame = decisionCardsSocket(queryClient)
      silenceRef.current?.markOpen()
      slotList.resetForConnection()
      // A new socket starts unwatched; the gateway's hello re-sends the set.
      foldWatchRef.current?.reset()
      // The desktop view's live stream: a later socket asks a watching panel to join
      // again, so the gateway tells it the stream's state again.
      computerUseLiveStore.opened()
      // The gateway scopes stream frames per socket, so a new one starts empty.
      chunkWatchRef.current?.onOpen()
      // A fold revision is minted by the gateway process that folded, so numbers
      // from the previous socket are not comparable with this one's: carried over,
      // a restarted gateway's frames would all read as stale.
      resetSlotProjectionRevisions()
      // Same reason for the work boards' delta bases: the next read re-labels them.
      resetWorkDeltaBases(queryClient)
      // The crew-log panel's cached read carries the PREVIOUS process's revisions,
      // which a restarted gateway's frames would all fall below. One re-read per
      // connection re-bases it on the process now serving.
      void queryClient.invalidateQueries({ queryKey: ['crew-log-projections'] }, { cancelRefetch: false })
      // `config_pending_changed` and `bots_missing_changed` are one-shot: a change
      // while the socket was down is only seen by re-reading.
      void queryClient.invalidateQueries({ queryKey: CONFIG_PENDING_QUERY_KEY }, { cancelRefetch: false })
      void queryClient.invalidateQueries({ queryKey: BOTS_MISSING_QUERY_KEY }, { cancelRefetch: false })
      // A refused share is recorded when the gateway starts, which this tab sees
      // as a new connection: the waiting-share count on Customize re-reads it here.
      void queryClient.invalidateQueries({ queryKey: MCP_GATEWAY_STATUS_QUERY_KEY }, { cancelRefetch: false })
      // Background-task updates missed while the socket was down are not replayed.
      refetchAllBackgroundTasks(queryClient)
      // The Kiro Workflows frames are one-shot too: a run or a step transcript
      // that moved while the socket was down is only seen by re-reading them.
      refreshKasWorkflowReads(queryClient)
      // The Context tab's usage revisions belong to the previous process too.
      resetContextTraceRefresh()
      // Cache auto-speak preference
      voice.refreshAutoSpeak()
      // Shared Crew: this socket carries the tab's activity frames, and its
      // presence, work and decision state is re-read from the server.
      setSharedCrewSender(payload => socket.sendIfOpen(payload))
      onSharedCrewSocketOpen(queryClient)
      const catchUp = {
        dispatch,
        queryClient,
        socket,
        buffers,
        seedAutomations: automations.seedAutomations,
        syncPendingApprovals,
        syncPendingQuestions: cards.syncPendingQuestions,
        syncWorkflowRuns,
        focusedSlot: focusedSlotForCurrentSurface,
        recordShown,
        reconnectSnapshot,
      }
      if (socket.wasConnectedRef.current) {
        // No frame could arrive while the socket was down (a gateway restart is
        // one), so the Context tab's trace may have moved unseen: read it once.
        rereadAllContextTraces(queryClient)
        runReconnectCatchUp(ws, catchUp)
        return
      }
      runFirstConnect(ws, catchUp)
      // Last, so the reads above are among those the end of the first screen lets out.
      noteSocketSettled()
    }

    // The routing table: one arm per frame type. An arm whose frame family
    // has an owner calls it and hands it exactly what the frame needs, so no
    // handler context is shared; the other arms are written inline. One
    // try/catch covers the table: a throw ends that frame's effects and the
    // next frame routes normally.
    // Binary messages arrive as ArrayBuffer, never Blob: a Blob needs an async
    // read, which would reorder frames behind the JSON events that follow them.
    ws.binaryType = 'arraybuffer'

    ws.onmessage = (e) => {
      if (socket.wsRef.current === ws) {
        silenceRef.current?.markFrame()
        if (socket.noteFrame()) markGatewayConnected(dispatch)
        decisionCardsFrame()
      }
      // The look-preview frame (utils/lookPreview.ts) is a still picture of the
      // product drawn from fixtures: no live frame may repaint it with the
      // user's real sessions, runs or notices. The socket stays open only so
      // the frame never shows a disconnected state.
      if (isLookPreviewFrame()) { showPreviewList(dispatch); return }
      if (!brandingReadAfterRegistration && socket.wsRef.current === ws) {
        brandingReadAfterRegistration = true
        refreshBranding(queryClient)
      }
      // The binary family: a live frame (owner sockets only), for the desktop
      // view or the live-browser card by its header type. It never touches the
      // JSON router, the store or React: each live store paints and acks it.
      if (e.data instanceof ArrayBuffer) {
        if (!computerUseLiveStore.applyBinary(e.data)) browserLiveStore.applyBinary(e.data)
        return
      }
      if (typeof Blob !== 'undefined' && e.data instanceof Blob) {
        // A socket that ignored `binaryType` (a test double, an old shim):
        // still a frame, read asynchronously.
        e.data.arrayBuffer().then((buf) => {
          if (!computerUseLiveStore.applyBinary(buf)) browserLiveStore.applyBinary(buf)
        }, () => {})
        return
      }
      try {
        const { type, data, msg } = decodeFrame(e.data)
        // App embeds watching this frame's slot re-read it (utils/appSlotPush.ts).
        noteAppSlotFrame(type, data)
        noteAppEventFrame(type, data)
        switch (type) {
          case 'dashboard':
            bundle.onDashboardStatus(data)
            break
          case 'slots':
            slotList.onSlots(msg, data, e.data as string)
            if (socket.wsRef.current === ws) reconnectSnapshot.onSlots(data)
            break
          case 'shared_crew.presence':
          case 'shared_crew.work':
          case 'shared_crew.decision':
          case 'shared_crew.capacity':
          case 'shared_crew.send_state':
          case 'shared_crew.typing_lease':
          case 'shared_crew.memory_change':
          case 'shared_crew.people':
          case 'shared_crew.kept_draft_refused':
            applySharedCrewFrame(queryClient, data)
            break
          case 'slots_diff':
            slotList.onSlotsDiff(data, e.data as string, () => {
              if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'slots_resync' }))
            })
            break
          case 'credential_redaction_changed':
            handleCredentialRedactionChanged(queryClient, msg.data as { enabled?: unknown; changed_at?: unknown } | undefined)
            break
          case 'config_pending_changed':
            // Owner-only frame: a settings file edited outside the dashboard went
            // pending or was resolved. The Settings nav dot and the Security cards
            // read this one query (pages/settings/configPendingQuery.ts).
            void queryClient.invalidateQueries({ queryKey: CONFIG_PENDING_QUERY_KEY })
            break
          case KAS_WORKFLOW_REVISION_FRAME:
            refreshKasWorkflowState(queryClient)
            break
          case KAS_STEP_TRANSCRIPT_FRAME:
            refreshKasStepTranscript(queryClient, data)
            break
          case 'bots_missing_changed':
            // Owner-only frame: Bots went missing from the settings, or the owner answered.
            void queryClient.invalidateQueries({ queryKey: BOTS_MISSING_QUERY_KEY })
            break
          case 'skills.pending_changed': {
            // A skill candidate (new or an update proposal) was just staged for
            // review. Refresh the pending queue so an already-open Skills tab
            // shows it without a reload; ['skills'] is invalidated too because
            // the panel's visibility depends on the pending count. The overlap
            // audit is re-read as well, so the new candidate gets its
            // related-skill hints and existing rows drop stale ones.
            queryClient.invalidateQueries({ queryKey: ['skills-pending'] })
            queryClient.invalidateQueries({ queryKey: ['skills'] })
            queryClient.invalidateQueries({ queryKey: ['skills-audit'] })
            break
          }
          case 'skills.drafting_changed':
            // The pending read carries `drafting` (components/SkillDraftingStatus.tsx). Cancel first:
            // an invalidate joins a first read still in flight, whose answer may predate this frame.
            void queryClient.cancelQueries({ queryKey: ['skills-pending'] })
            queryClient.invalidateQueries({ queryKey: ['skills-pending'] })
            break
          case 'guide_update': {
            // Owner-only frame; folded into the pending-guides cache, which
            // is also re-read on reconnect (frames are one-shot).
            applyGuideUpdate(queryClient, (data as { guide?: unknown }).guide)
            break
          }
          case 'guide_observe': {
            // Owner-only frame naming ONE tab; that tab answers with ids and
            // enum states only, every other tab ignores it.
            handleGuideObserveFrame(data)
            break
          }
          case DECISION_CARDS_WS_EVENT: {
            // Owner-only frame carrying the whole open list; the dock also reads it
            // again on each socket's first frame (frames are one-shot). Sent only with
            // the preview on.
            applyDecisionCardsFrame(queryClient, data)
            break
          }
          case 'card_update': {
            // Owner-only frame; folded into that slot's change-cards cache,
            // which is also re-read on reconnect (frames are one-shot).
            applyCardUpdate(queryClient, (data as { card?: unknown }).card)
            break
          }
          case 'todo_update': {
            const d = data as unknown as { slot?: string; todo?: TodoList | null }
            if (d.slot) dispatch(sseTodoUpdate({ slot: d.slot, todo: d.todo ?? null }))
            break
          }
          case 'mcp_report_update': {
            // A null report is a real value here, not a missing one: the gateway
            // sends it when a session reset invalidates the previous report.
            const d = data as unknown as { slot?: string; mcp_report?: McpSessionReport | null }
            if (d.slot) {
              dispatch(sseMcpReportUpdate({ slot: d.slot, mcp_report: d.mcp_report ?? null }))
            }
            break
          }
          case 'slot_title':
            dispatch(sseSlotTitle(data as { key: string; title: string }))
            break
          case 'slot_patch':
            slotList.onSlotPatch(data)
            break
          case 'dashboard_card': {
            const { slot, removed } = data as { slot?: string; removed?: boolean }
            if (slot) {
              // Invalidating alone leaves stale content available on remount.
              // Ordinary updates retain last-good content; removals must not.
              if (removed) queryClient.resetQueries({ queryKey: ['dashboard-card', slot] })
              else queryClient.invalidateQueries({ queryKey: ['dashboard-card', slot] })
            }
            break
          }
          case 'session_summary': {
            // A turn finished and the backend regenerated this session's intent
            // summary. Invalidate so the panel picks it up immediately.
            //
            // This event is why the summary panel does not poll: the summary is
            // deliberately a pull-friendly artifact — a panel on an interval
            // would reward refreshing, which is the checking loop the feature
            // exists to remove. Push-on-change gives freshness without it.
            const key = (data as { key?: string }).key
            if (key) {
              queryClient.invalidateQueries({ queryKey: ['session-summary', key] })
              // The bell's inbox briefs carry the summary's intent.
              queryClient.invalidateQueries({ queryKey: ['notifications', 'inbox'] })
            }
            break
          }
          case 'pins_changed': {
            // A pin was created or deleted on another tab (or via the API).
            // Invalidate only the affected slot's cache so the pin affordance
            // and pin list stay in sync without a remount. The payload carries
            // slot_key only — no pin content — so nothing sensitive crosses the
            // WebSocket to any listener.
            const slotKey = (data as { slot_key?: string }).slot_key
            if (slotKey) invalidateChatPins(queryClient, slotKey)
            break
          }
          case 'memory_activity':
            // Owner-only frame: memory ids a recall or a session start just read,
            // no text. An open memory graph lights them (MemoryGraphTab).
            window.dispatchEvent(new CustomEvent('mc:memory-activity', { detail: data }))
            break
          case 'crew_steer_unrecorded': {
            // Owner-only frame: a steer into a Crew Mode worker was delivered but
            // its background ledger record failed. Same note a receipt's
            // `ledger_error` sets under the worker's composer.
            const { slot, reason } = data as { slot?: unknown; reason?: unknown }
            if (typeof slot === 'string' && typeof reason === 'string') {
              noteCrewSteerReceipt(slot, { ledger_error: reason })
            }
            break
          }
          case 'artifact_update':
            handleArtifactUpdate(queryClient, data)
            break
          case 'resume_all_done':
            // Owner-only frame: one bulk Resume run's outcome. The sidebar row
            // that started the run shows it; the slots push already moved the rows.
            emitResumeAllDone(data)
            break
          case 'notification': {
            const n = data as Notification
            dispatch(addNotification(n))
            // Also fire MC_NOTIFICATION_EVENT so useNotificationSound plays the
            // configured sound — the Redux action alone only drives the
            // toast/badge, not the sound.
            // RFC Phase 3: muted-channel (silenced) and passive notes are
            // feed-only — no sound. So is a quiet replacement: a keyed note
            // moving along its lifecycle at no higher priority. A no_sound note
            // keeps every other surface and only plays no sound. With "Silence chats opened by Bots and scheduled jobs"
            // on, a note a worker chat published plays none either.
            // Nor does a routine note in a crew pane while the hub's Do Not Disturb is on.
            if (!n.silenced && n.priority !== 'passive' && !n.quiet && !n.no_sound && !hostDndQuietsNote(n)
              && !quietsWorkerNote(store.getState().dashboard.slots, n)) {
              ringNote(n)
            }
            // The in-app banner hears LIVE arrivals only. A reconnect catch-up
            // replays every frame missed while the socket was down, and those
            // notes are already in the bell (the reconnect refetch lands them);
            // bannering them would re-announce history as news — the same
            // suppression the turn-done chime applies via `reconnectingRef`.
            // The boot snapshot never reaches here at all (it arrives through
            // `fetchNotifications`, not this frame), so mount replay is
            // excluded by construction.
            if (!reconnectingRef.current && !n.quiet) dispatchLiveNotification(n)
            break
          }
          case 'panel_published':
            // A crew published new panel data, which its dashboard page may read,
            // so the page re-reads. The frame is slug-only on purpose: the
            // ownership digest must not reach a client, and the refetch re-asks
            // the server, which re-checks ownership.
            handleDashboardMoved(queryClient, data)
            break
          case DASHBOARD_FIELDS_FRAME:
            // The fields that MOVED, pushed rather than refetched. Handed to the
            // dashboard showing that crewmate, which posts it into its iframe; a
            // query invalidation would re-read the whole page and throw away the
            // page's own state on every value change.
            handleDashboardFields(data)
            break
          case 'dashboard_value_written':
          case 'dashboard_instance_changed':
            // A crewmate or a root session wrote one of its own dashboard fields, or
            // changed its page, mid-turn. The frame carries only {slug} or {slot};
            // the tab's refetch re-asks the server, which re-composes the page and
            // re-checks ownership.
            handleDashboardMoved(queryClient, data)
            break
          case 'dashboard_instance_changed':
            // The crewmate's dashboard PAGE changed: a template applied or a
            // version rolled back. Same {slug}-only frame, same re-read.
            handleDashboardMoved(queryClient, data)
            break
          case 'notification_ack':
            dispatch(ackNotificationByTs(data.ts))
            dispatch(refetchFullRing())
            break
          case 'notification_feedback':
            // The machine owner's or an admitted teammate's answer was stored: {ts, feedback}.
            dispatch(setNotificationFeedback({ ts: data?.ts, feedback: data?.feedback }))
            break
          case 'notification_repeat':
            dispatch(noteRepeated({ ts: data?.ts, repeats: data?.repeats, repeated_at: data?.repeated_at }))
            break
          case 'notification_bot_rules':
            // A learned rule was made, replaced or undone; the frame is empty.
            refreshDashboardReads(queryClient, NOTIFICATION_BOT_RULES_KEY)
            break
          case 'notification_unack':
            dispatch(unackNotificationByTs(data.ts))
            dispatch(refetchFullRing())
            break
          case 'notification_dismiss':
            // The note's publisher withdrew it; every view drops it.
            dispatch(applyNotificationDismiss(data.ts))
            break
          case 'notifications_clear':
            // Another view cleared the inbox; drop this view's copy so the
            // bell badge (derived from items) converges to 0. Idempotent.
            dispatch(clearAllNotifications())
            break
          case 'notification_inbox_dismissed':
            if (Array.isArray(data.ids)) dispatch(addInboxDismissed(data.ids))
            break
          case 'notification_dnd':
            // Do Not Disturb started or ended from another view: {until, manual} as the GET returns it.
            void queryClient.cancelQueries({ queryKey: NOTIFICATION_DND_KEY })
            queryClient.setQueryData(NOTIFICATION_DND_KEY, parseNotificationDnd(data))
            break
          case 'approval': {
            // The approvals module refreshes the shared `global-approvals` cache,
            // which the command center reads too.
            // The registry, the chime, the feed note and the live banner; the
            // owning slot comes back ('' for an unowned approval).
            const { slot: targetSlot, target } = approvals.onApprovalFrame(data, reconnectingRef.current)
            // Inject inline in the OWNING chat only. An approval with no
            // explicit slot has no owning conversation (an unowned cron /
            // taskrunner command): falling back to activeSlot planted the card
            // in whatever chat the user happened to be viewing, where its
            // Trust control resolved against that innocent slot and the card
            // 404'd as soon as the short background window elapsed. Unowned
            // approvals live on the global surface (notification feed) only —
            // the feed note above already delivered it there.
            // A frame that names no request (no instance) raises nothing to
            // decide: every control below is bound to the target.
            if (targetSlot && target) {
              dispatch(sseChatMessage({
                slot: targetSlot,
                role: 'permission',
                content: `[${data.source || 'agent'}] ${data.tool || 'Unknown'}`,
                ts: String(data.ts || Date.now() / 1000),
                meta: { tool_input: data.tool_input || '', approval_id: data.id, source: data.source, registry: 'coordinator', approval_target: target, ...(data.tool_call_id ? { tool_call_id: data.tool_call_id } : {}), ...(data.aws_first_use ? { aws_first_use: '1' } : {}), ...(data.safety_flagged ? { safety_flagged: '1' } : {}), ...(data.soft_confirm ? { soft_confirm: data.soft_confirm, soft_confirm_why: data.soft_confirm_why || '' } : {}), ...(data.session_allow ? { session_allow: data.session_allow } : {}), ...coordinatorDenyOverrideMeta(data) },
              }))
              // For spawn approvals, create a pending subagent entry instead of a toolLog approval.
              // Require an explicit slot from the event: falling back to activeSlot would
              // misattribute cards from other sessions/crons to whatever chat the user is
              // viewing (ghost "Starting…" cards with empty input that never resolve).
              const rid = data.id as string
              if (rid?.startsWith('spawn:')) {
                if (data.slot) {
                  const agentId = rid.replace('spawn:', '')
                  const { task, reason } = spawnApprovalParts(data.tool as string || '')
                  dispatch(sseSubagentPending({ slot: data.slot, id: agentId, task, ...(reason ? { reason } : {}), approval_id: rid }))
                  if (target) dispatch(setSubagentApprovalTarget({ slot: data.slot, id: agentId, approval_target: target }))
                }
              } else if (data.source !== 'subagent') {
                dispatch(sseActivityEvent({ slot: targetSlot, kind: 'approval', text: data.tool || i18nT('hooks.useWebSocket.unknown'), approval_id: data.id, approval_type: 'chat', approval_target: target }))
              }
            }
            break
          }
          case 'approval_resolved':
            // The approvals module refreshes the shared `global-approvals` cache,
            // which the command center reads too.
            approvals.onApprovalResolved(data)
            break
          case 'elicitation_resolved':
            // An MCP server's question was answered (by the person, or cancelled
            // when its window ran out): stamp the card's row so it stops offering
            // buttons. Only an elicitation row: the one the frame's mid names
            // when it names one.
            if (typeof data.id === 'string' && typeof data.slot === 'string') {
              dispatch(resolveElicitationRow({
                id: data.id,
                slot: data.slot,
                decision: String(data.action || 'cancel'),
                ...(typeof data.mid === 'string' && data.mid ? { mid: data.mid } : {}),
                // The accepted form's values, so the card's summary fills in
                // without waiting for a transcript reload.
                ...(data.answer && typeof data.answer === 'object' && !Array.isArray(data.answer) ? { answer: data.answer as Record<string, unknown> } : {}),
              }))
            }
            break
          case 'refresh': {
            const kinds: string[] = Array.isArray(data.kinds) ? data.kinds.filter((k: unknown): k is string => typeof k === 'string') : []
            // A rename changes the branding answer and nothing else: no page on
            // screen follows it (`liveRefreshTrigger` would have the Memory view
            // probe its stores) and no failed read is tried again for it.
            if (kinds.length && kinds.every(kind => kind === 'instance_label')) {
              refreshBranding(queryClient)
              break
            }
            // A turn-end frame inside the window re-reads none of the config caches,
            // but the page on screen still follows it (`liveRefreshTrigger`).
            let othersNow = false
            invalidateRefreshQueries(queryClient, kinds, () => dispatch(triggerCronRefresh()), () => {
              othersNow = true
              dispatch(refreshMayChangeCatalog(kinds) ? triggerRefresh() : triggerRefreshExceptCatalog())
            })
            if (!othersNow) dispatch(triggerLiveRefresh())
            if (kinds.includes('history') && historyPaneIsOpen()) dispatch(fetchHistory(false))
            if (kinds.includes('voice')) voice.followVoiceConfig()
            break
          }
          case 'slot_clear': {
            // /clear command — backend already appended its confirmation row.
            // Active slot clears the live pane; a background slot clears its
            // cached page instead, so neither a grid pane nor a failed-switch
            // restore can resurrect the discarded transcript (#6364 review).
            const clearSlot = data.slot as string
            // Drop the slot's buffered stream text (content + thinking) too:
            // an entry buffered before the /clear would otherwise flush on the
            // next frame and resurrect discarded text into the just-cleared
            // pane. Keyed delete — other slots' in-flight buffers are theirs.
            buffers.dropSlotChunks(clearSlot)
            // ↑ offers none of the cleared conversation's prompts. Emptied, not
            // invalidated: the transcript on disk still holds them. A read in
            // flight would land them back, so it is cancelled first; the
            // cancel reverts the query synchronously, before the empty write.
            // A chat no composer holds has no list to empty: the next one to
            // open it reads the list when ↑ needs it, as on any open.
            const promptsKey = promptHistoryQueryKey(clearSlot)
            if (queryClient.getQueryState(promptsKey)) {
              void queryClient.cancelQueries({ queryKey: promptsKey, exact: true })
              queryClient.setQueryData(promptsKey, { prompts: [] })
            }
            if (clearSlot === store.getState().chat.activeSlot) {
              // An older page still loading would land the cleared rows back.
              abortActiveOlderFetch()
              dispatch(clearMessages())
            } else dispatch(clearSlotCache(clearSlot))
            break
          }
          case 'slot_agent_switch': {
            // /agent command — refresh slot metadata to pick up new agent label
            dispatch(fetchSlots())
            break
          }
          case 'member_projection':
            handleMemberProjection(data)
            // A fold advanced. Every number on a crewmate's dashboard but its own
            // agentic writes comes from a fold, so this is the other half of the
            // tab's liveness -- see `handleDashboardMoved`.
            handleDashboardMoved(queryClient, data)
            break
          case 'members_subscribed':
            handleMembersSubscribed(queryClient, data)
            break
          case 'chat_message':
            chatStream.onChatMessage(data)
            break
          case 'chat_message_update':
            // Server emits this for two distinct flows: tool_call_id-keyed
            // updates from claude-agent-acp tool_call_update, and row-keyed
            // patches for mcp_oauth banner state flips. Route by which key
            // the payload carries. The row-keyed branch prefers `mid` (the
            // server-minted row identity) over `ts`, which two restored rows
            // can share.
            if ((data as { tool_call_id?: string }).tool_call_id) {
              dispatch(sseChatMessageUpdate(data as { slot: string; tool_call_id: string; content?: string; meta?: Record<string, unknown> }))
            } else {
              const patch = data as { slot: string; ts: string; mid?: string; meta?: Record<string, unknown>; content?: string }
              // It may be for text that still waits in the buffer.
              if (patch.meta?.turn_end) buffers.flushChunks()
              dispatch(sseChatMessagePatchByTs(patch))
              // The prompt above a loaded page has no row in the store to patch.
              patchPromptAbove(patch.slot, patch)
            }
            break
          case 'queue_pop':
            dispatch(removeQueuedMessage(data))
            break
          case 'queue_push':
            dispatch(appendQueuedMessage(data))
            // A send that lands behind a busy turn is still user input, so it
            // settles the session's rank now rather than only when the queue pops
            // — otherwise typing into a working session leaves it where it was.
            if (data.slot) {
              buffers.bufferSlotActivity(data.slot, (data as { ts?: string }).ts || new Date().toISOString(), true)
            }
            break
          case 'steer_push':
            chatStream.onSteerPush(data)
            break
          case 'queue_cancel':
            dispatch(cancelQueuedMessage(data))
            // A cancelled queued message is an answer that never lands. The
            // card was cleared optimistically when it was submitted, so without
            // this the slot would keep reporting needs_input with nothing on
            // screen to answer or dismiss. Re-syncing brings the card back from
            // the server's own record — the question is genuinely unanswered
            // again. Harmless when the cancelled message was not an answer: the
            // snapshot then lists nothing for the slot and adds nothing.
            cards.syncPendingQuestions(data.slot)
            break
          case 'queue_edit':
            // The frame's `meta` is the entry's post-edit attachment lists;
            // `attachments` (present even when empty) tells the reducer this
            // is the server's word on them, not an optimistic local edit.
            dispatch(editQueuedMessage({ ...data, attachments: queueEntryAttachments((data as { meta?: unknown }).meta) }))
            break
          case 'queue_reorder':
            dispatch(reorderQueuedMessages(data))
            break
          case 'chat_chunk':
            chatStream.onChatChunk(data)
            break
          case 'tool_call':
            chatStream.onToolCall(data)
            break
          case 'tool_result':
            dispatch(batchedUnlessOpen(data.slot, sseToolResult(data as { slot: string; output: string; tool_call_id?: string; final?: boolean; slim?: boolean })))
            break
          case 'mcp_app_render':
            // MCP App (SEP-1865) render payload from the gateway. Stored by
            // tool_call_id; ToolCallLine mounts an McpAppFrame below the row.
            dispatch(sseMcpAppRender(data as Parameters<typeof sseMcpAppRender>[0]))
            break
          case 'question_card':
            queryClient.invalidateQueries({ queryKey: ['command-center', 'questions'] })
            cards.onQuestionCard(data, reconnectingRef.current)
            break
          case 'question_card_resolved':
            queryClient.invalidateQueries({ queryKey: ['command-center', 'questions'] })
            cards.onQuestionCardResolved(data)
            break
          case 'followup_card':
            cards.onFollowupCard(data)
            break
          case 'slot_read': {
            // Another window read this slot (relayed via the gateway): retire
            // the bubble here too, honoring the read watermark — a badge lit
            // by a message NEWER than what the reader saw stays lit, and a
            // manual mark-as-unread is never cleared remotely. remoteSlotRead
            // (never the emitter) so a relayed read can't echo back out.
            const r = data as { slot?: string; read_ts?: string; stored?: boolean }
            if (typeof r.slot === 'string' && r.slot) {
              const readTs = typeof r.read_ts === 'string' && r.read_ts ? r.read_ts : undefined
              // Only the echo sent once the gateway's write lands confirms a kept read.
              if (r.stored === true) ackRead(r.slot, readTs)
              else noteShownHere(r.slot, readTs)
              dispatch(remoteSlotRead({ slot: r.slot, readTs }))
            }
            break
          }
          case 'slot_folder_suggestion':
            cards.onFolderSuggestion(data)
            break
          case 'activity_event': {
            const ev = data as { slot: string; kind: string; text: string; spawned?: boolean }
            // A session was just created or resumed, which is the ONLY moment the
            // backend learns what this account is entitled to run (it comes from
            // session/new's advertised list). /api/models narrows its catalog to
            // that set, so refetch it then — a cold gateway answered the first
            // fetch from the unnarrowed catalog and, being a live 200, stopped
            // the self-heal poll, leaving the picker offering models no turn can
            // use for the rest of the page's life.
            //
            // Gated on `spawned`, not on the frame's presence: this frame is also
            // emitted on warm turns, where nothing was respawned and the
            // advertised list cannot have changed. /api/models SPAWNS
            // `kiro chat --list-models`, so refetching per prompt would run a
            // subprocess on every message. An absent flag is treated as "not
            // spawned" so an unexpected emitter cannot reintroduce that.
            if (ev.kind === 'session' && ev.spawned === true) {
              queryClient.invalidateQueries({ queryKey: ['available-models'] })
            }
            dispatch(sseActivityEvent(ev))
            break
          }
          case 'models_changed':
            // A cold model list was filled by a background session the server
            // started for it (no chat spawned, so no `spawned` frame came).
            queryClient.invalidateQueries({ queryKey: ['available-models'] })
            break
          // Every per-slot sub-agent arm defers its store notification for a
          // session that is not open (lib/streamBatch.ts), as the chat-stream
          // frames beside them do: a busy install runs sub-agents in several
          // sessions at once, and `subagent_tool` alone fires per tool call AND
          // per refinement of each. The reducer still runs at dispatch, so
          // `getState()` is current at once; only subscribers hear about it at
          // the next frame, and only for sessions nobody is looking at.
          case 'subagent_spawn':
            dispatch(batchedUnlessOpen(data.slot, sseSubagentSpawn(data as { slot: string; id: string; task: string; agent: string; label?: string; model?: string; requested_model?: string; batch_id?: string })))
            break
          case 'subagent_queued':
            // The count plus the gate's optional `reason` label (absent from an
            // older gateway); the reducer parses the label.
            dispatch(batchedUnlessOpen(data.slot, sseSubagentQueued(data as { slot: string; queued: number; reason?: string; available_gb?: number; required_gb?: number })))
            break
          case 'subagent_chunk': {
            // Buffer and flush per-frame, mirroring chat_chunk.
            const { slot: chunkSlot, id: chunkId, text: chunkText } = data as { slot: string; id: string; text: string }
            if (chunkSlot && chunkId && chunkText) buffers.bufferSubagentChunk(chunkSlot, chunkId, chunkText)
            break
          }
          case 'subagent_thinking': {
            // An agent's reasoning: buffered beside its card's text, kept apart.
            const { slot: thinkSlot, id: thinkId, text: thinkText } = data as { slot: string; id: string; text: string }
            if (thinkSlot && thinkId && typeof thinkText === 'string' && thinkText) buffers.bufferSubagentThinking(thinkSlot, thinkId, thinkText)
            break
          }
          case 'subagent_tool':
            dispatch(batchedUnlessOpen(data.slot, sseSubagentTool(data as { slot: string; id: string; tool: string; tool_kind?: string; turns?: number; tool_count?: number; tool_call_id?: string; is_update?: boolean })))
            break
          case 'subagent_tool_result':
            dispatch(batchedUnlessOpen(data.slot, sseSubagentToolResult(data as SubagentToolCallRecord & { slot: string; id: string })))
            break
          case 'subagent_stalled':
            dispatch(batchedUnlessOpen(data.slot, sseSubagentStalled(data as { slot: string; id: string; stalled: boolean; idle_secs?: number })))
            break
          case 'subagent_retrying':
          case 'subagent_recovering':
            // Flush any buffered chunks before the retry event, so a stale
            // chunk flush cannot land after the retry dispatch and clear it.
            buffers.flushSubagentChunks()
            dispatch(batchedUnlessOpen(data.slot, sseSubagentRetrying(data as { slot: string; id: string; attempt?: number })))
            break
          case 'subagent_done':
            // Flush any buffered chunks before the done event, so the final
            // streaming text is visible before the agent transitions to done.
            buffers.flushSubagentChunks()
            // The flush above is a dispatch of its own, so the chunks reach the
            // reducer before this transition whether or not either is deferred;
            // deferring both only moves when subscribers are told, and they are
            // told once, after both have run.
            dispatch(batchedUnlessOpen(data.slot, sseSubagentDone(data as { slot: string; id: string; elapsed: number; credits?: number; error?: string; stopped?: boolean; outcome?: 'completed' | 'failed' | 'stopped'; task?: string; agent?: string; label?: string; model?: string; requested_model?: string; batch_id?: string; result?: string })))
            break
          case 'app_reload':
            emitAppReload(data as { app: string })
            break
          case 'app_state': {
            // An app was turned on or off (this tab, another tab, the gateway): the
            // shell re-reads the app list (mc:apps-changed), and a mounted BrowserView
            // of that app follows the frame itself (mc:app-state), because an app
            // page reads its app once and does not re-read that list.
            const d = data as { app?: unknown; enabled?: unknown; seq?: unknown; boot?: unknown }
            if (typeof d?.app === 'string' && typeof d.enabled === 'boolean') {
              window.dispatchEvent(new CustomEvent(APP_STATE_EVENT, { detail: { app: d.app, enabled: d.enabled, seq: d.seq, boot: d.boot } }))
            }
            window.dispatchEvent(new Event('mc:apps-changed'))
            break
          }
          case 'subagent_computer_use':
            dispatch(batchedUnlessOpen(data.slot, sseSubagentComputerUse(data as { slot: string; id: string; child_session?: string; computer_use?: unknown })))
            break
          case 'subagent_snapshot': {
            // Clear any buffered chunks for this agent — the snapshot's streaming
            // field is authoritative and already includes any in-flight text.
            const snapData = data as { id: string; slot: string; task: string; agent: string; label?: string; model?: string; requested_model?: string; batch_id?: string; streaming: string; last_tool: string; last_tool_call_id?: string; started: number; tool_count?: number; stalled?: boolean }
            buffers.dropSubagentKey(snapData.slot, snapData.id)
            dispatch(batchedUnlessOpen(snapData.slot, sseSubagentSnapshot(snapData)))
            break
          }
          case 'subagent_batch_update': {
            // Per-key flush for retry items: a deferred chunk must land before
            // the retry flag is set, else the chunk flush clears retrying.
            const updates = (data as { updates?: { id: string; slot: string; attempt?: number }[] }).updates || []
            for (const u of updates) {
              if (typeof u.attempt === 'number' && u.slot && u.id) buffers.flushSubagentKey(u.slot, u.id)
            }
            // One action spanning several sessions: deferred only when none of
            // its entries is the open one.
            dispatch(batchedUnlessAnyOpen(updates.map(u => u.slot), sseSubagentBatchUpdate(data as { updates: { id: string; slot: string; tool?: string; tool_count?: number; stalled?: boolean; attempt?: number }[] })))
            break
          }
          case 'subagent_batch_chunks': {
            // chunks must dispatch before newer server-batched chunks arrive.
            buffers.flushSubagentChunks()
            const chunks = (data as { chunks?: { id: string; slot: string; text: string; thinking?: string }[] }).chunks || []
            dispatch(batchedUnlessAnyOpen(chunks.map(c => c.slot), sseSubagentBatchChunks(data as { chunks: { id: string; slot: string; text: string; thinking?: string }[] })))
            break
          }
          case 'subagent_snapshot_batch': {
            // Reconnect replay collapsed into one frame at scale — fan the
            // items into the existing snapshot/done reducers (React 18
            // batches all dispatches from one message into a single render).
            //
            // Each item defers its notification unconditionally: this frame is
            // a reconnect burst over every session at once, and the
            // `subagent_replay_done` that closes the replay is untagged, so the
            // whole set reaches subscribers together on the frame it lands.
            const items = (data as { items?: { type: string; data: Record<string, unknown> }[] }).items || []
            for (const item of items) {
              if (item.type === 'subagent_snapshot') {
                // Clear any buffered chunks for this agent — the snapshot's streaming
                // field is authoritative and already includes any in-flight text.
                const snapItem = item.data as { slot?: string; id?: string }
                if (snapItem.slot && snapItem.id) buffers.dropSubagentKey(snapItem.slot, snapItem.id)
                dispatch(autoBatched(sseSubagentSnapshot(item.data as unknown as Parameters<typeof sseSubagentSnapshot>[0])))
              }
              else if (item.type === 'subagent_done') {
                // Per-key flush: emit only this agent's chunk, not all agents'.
                // A whole-buffer flush would race with later snapshot items.
                const doneItem = item.data as { slot?: string; id?: string }
                if (doneItem.slot && doneItem.id) buffers.flushSubagentKey(doneItem.slot, doneItem.id)
                dispatch(autoBatched(sseSubagentDone(item.data as unknown as Parameters<typeof sseSubagentDone>[0])))
              }
            }
            break
          }
          case 'subagent_replay_done':
            // The replay above is complete: drop the cards it did not name.
            dispatch(subagentReplayDone())
            break
          case 'subagent_replay_truncated':
            // Per slot, how many finished runs the durable replay left out; the
            // reducer validates each entry.
            dispatch(subagentReplayTruncated(data as { slots?: unknown }))
            break
          case 'spawn_batch_started':
          case 'batch_finished':
            // Wave lifecycle markers — no dedicated UI yet; the chip derives
            // its histogram from per-agent state. Reserved for wave grouping.
            break
          case 'session_projection': {
            // One SESSION fold the gateway folded as its entry landed: the crew-log
            // panel's value, pushed instead of re-read. Applied by revision; a frame
            // the cache cannot take (another unit, a read in flight) prompts one read.
            const frame = readSessionProjectionFrame(data)
            if (!frame) break
            if (applySessionProjection(queryClient, frame) === 'refetch') {
              refetchSessionProjections(queryClient, frame.slot)
            }
            // A `usage` frame also means the Context tab's trace moved. The frame
            // is one unit's fold and the trace joins the slot's units, so it is a
            // signal to re-read, not a value to apply.
            onUsageFrame(queryClient, frame)
            break
          }
          case 'chunk_watch_ack':
            // Slots that joined this tab's watch set mid-turn: their earlier
            // chunks were held back, so re-read them now that every later one
            // reaches this socket. The same pair the reconnect catch-up uses,
            // plus any app embed showing the slot, which reads its own query.
            for (const slot of catchupSlots(data)) {
              if (slot === store.getState().chat.activeSlot) dispatch(refreshSlot(slot))
              else dispatch(warmSlotCache(slot))
              noteAppSlotChanged(slot)
            }
            break
          case FOLD_HELLO_FRAME:
            // This gateway sends a board's slot-fold frames only to tabs that
            // watch it: tell it which boards this tab shows.
            foldWatchRef.current?.onHello()
            break
          case 'slot_projection/subscribed':
            // The revisions this process has published per cell, carrying no
            // values. Nothing acts on it: a revision this tab has not received
            // the value for is not a floor it may judge a read or a frame by,
            // and the catch-up it used to trigger is already covered -- a
            // reconnect invalidates the whole `command-center` prefix, and the
            // work board pulls on its own timer besides.
            break
          case SLOT_DELTA_FRAME: {
            // A work board's advance as a delta on a base revision, sent instead
            // of `slot_projection` to a tab that declared `fold_delta.2` and
            // watches the board. Applied on the cached board when its base is the
            // one held; otherwise the board is re-read (see workDelta.ts).
            if (typeof data.slot !== 'string') break
            const frame = readSlotFoldFrame(data)
            if (!frame) break
            const roots = teamRoots(store.getState().dashboard.slots, data.slot)
            const pull = (next: SlotFoldFrame, outcome: SlotFoldOutcome, all: readonly string[]) => {
              if (outcome === 'stale') return
              // The frame's own board needs a read only when the delta could not
              // be applied. An ancestor reads ITS OWN board over a different unit
              // set, so it is re-read on every frame, exactly as for
              // `slot_projection`.
              for (const root of all) {
                if (root === next.slot && outcome !== 'snapshot' && outcome !== 'ignored') continue
                const key = ['command-center', root, 'work']
                const inFlight = queryClient.getQueryCache().find({ queryKey: key, exact: true })
                if (inFlight?.state.fetchStatus === 'fetching' && inFlight.promise) {
                  void inFlight.promise.catch(() => undefined).finally(() => { void queryClient.invalidateQueries({ queryKey: key, exact: true }, { cancelRefetch: false }) })
                } else queryClient.invalidateQueries({ queryKey: key, exact: true }, { cancelRefetch: false })
              }
            }
            // A held frame replayed after a read pulls only its own board: the
            // ancestors were re-read when it first arrived.
            const outcome = applySlotFoldFrame(queryClient, frame, (next, replayed) => pull(next, replayed, [next.slot]))
            pull(frame, outcome, roots)
            // Even on `stale`: that means the work BOARD already holds this
            // revision (its own poll can land first), not that the separately
            // cached Overview does.
            handleSlotFoldMoved(queryClient, roots)
            break
          }
          case 'slot_projection': {
            // A slot's crew log grew. A work board folds its conductor's units
            // with its bound workers', so the boards that move are this slot's
            // and every ancestor's. A read in flight is never cancelled -- a
            // steady stream of frames would restart a whole-log fold forever --
            // but it may have folded before this growth, so one more read
            // follows it once it settles.
            if (typeof data.slot !== 'string') break
            // The VALUED shape, which an eager advance sends: the fold is already
            // done, so the frame replaces the read rather than prompting one.
            const read = takeFoldedSlotProjection(data)
            // A revision at or below what this tab holds is a duplicate delivery.
            // Dropped outright -- re-reading there would spend the request the
            // revision exists to save.
            if (read.kind === 'stale') break
            // SEEDING IS REFUSED WHILE A READ IS IN FLIGHT. A REST response that
            // is already on the wire resolves into this same cache entry and
            // overwrites whatever is there, so a value written now is replaced by
            // an OLDER one with nothing left to correct it. The fall-through below
            // is the path that already handles a read in flight: it waits for the
            // promise and invalidates after it settles.
            //
            // ONLY THE FRAME'S OWN BOARD IS SEEDED. The value is the board of
            // `frame.slot`; an ancestor root reads ITS OWN board over a different
            // unit set, so writing this value under the ancestor's key would show
            // one board's items as another's. Ancestors are re-read below instead.
            let seededRoot: string | null = null
            if (read.kind === 'folded' && !fetchingAnyFoldQuery(queryClient, read.frame)) {
              // A fold this tab caches under no key of its own falls through to
              // the invalidate below, so its own reader still learns the board
              // moved -- the push is an optimisation, never the only channel.
              if (seedFoldedProjection(queryClient, read.frame.slot, read.frame)) seededRoot = read.frame.slot
            }
            const roots = teamRoots(store.getState().dashboard.slots, data.slot)
            for (const root of roots) {
              if (root === seededRoot) continue
              const key = ['command-center', root, 'work']
              const inFlight = queryClient.getQueryCache().find({ queryKey: key, exact: true })
              if (inFlight?.state.fetchStatus === 'fetching' && inFlight.promise) {
                void inFlight.promise.catch(() => undefined).finally(() => { void queryClient.invalidateQueries({ queryKey: key, exact: true }, { cancelRefetch: false }) })
              } else queryClient.invalidateQueries({ queryKey: key, exact: true }, { cancelRefetch: false })
            }
            handleSlotFoldMoved(queryClient, roots)
            break
          }
          case 'workflow_run_event': {
            // Dynamic-workflow run events folded into chat.workflowRuns and
            // surfaced by WorkflowProgressBar above the chat input.
            const event = data as { run_id: string; seq?: number; ts?: number; type: string; data?: Record<string, unknown> }
            dispatch(sseWorkflowEvent(event))
            // The command center lays live runs over its REST snapshot and does
            // not poll it; once a finished run's live entry is cleared, the
            // snapshot must already say it finished.
            // A run's terminal events are `run_<status>` for the terminal statuses.
            if (event.type.startsWith('run_') && isTerminalWorkflowStatus(event.type.slice('run_'.length))) {
              queryClient.invalidateQueries({ queryKey: ['command-center', 'workflows'] })
            }
            break
          }
          case 'chat.side_result':
            dispatch(sseSideResult(data as { slot: string; run_id: string; role: 'user' | 'assistant'; content: string; ts?: number; final?: boolean; is_error?: boolean; steer?: boolean; message_id?: string; link_blocks?: unknown; redactions?: unknown }))
            break
          case 'chat.side_closed': {
            // The slot's side conversation was closed (Refresh context in another
            // tab, or an app), so this tab clears it too: its next question would
            // otherwise open a fresh conversation under rows the model has
            // dropped. The tab that closed it cleared its panel when it sent the close.
            const closed = data as { slot?: unknown; origin_client?: unknown; dropped?: unknown }
            if (typeof closed.slot !== 'string') break
            const slot = closed.slot
            const dropped: { queueId: string; steerId?: string }[] = Array.isArray(closed.dropped)
              ? closed.dropped
                .flatMap(entry => {
                  if (typeof entry !== 'object' || entry === null) return []
                  const queueId = (entry as Record<string, unknown>).queue_id
                  const steerId = (entry as Record<string, unknown>).steer_id
                  if (typeof queueId !== 'string' || queueId.length === 0) return []
                  return [{
                    queueId,
                    ...(typeof steerId === 'string' && steerId.length > 0 ? { steerId } : {}),
                  }]
                })
                .slice(0, 50)
              : []
            const handBackOrNoteDropped = (
              handedBackQueueIds: ReadonlySet<string> = new Set(),
              handedBackSteerIds: ReadonlySet<string> = new Set(),
            ): boolean => {
              const unowned: { queueId: string; steerId?: string }[] = []
              let handedBack = false
              for (const entry of dropped) {
                if (handedBackQueueIds.has(entry.queueId)
                  || (!!entry.steerId && handedBackSteerIds.has(entry.steerId))) continue
                const content = entry.steerId
                  ? readSideSteerSubmittedText(slot, entry.steerId)
                  : undefined
                if (content !== undefined && entry.steerId) {
                  writeSideChatDraft(slot, mergeIntoDraft(readSideChatDraft(slot), content))
                  forgetSideSteerSubmittedText(slot, entry.steerId)
                  handedBack = true
                } else unowned.push(entry)
              }
              noteSideQueueDroppedByClose(slot, unowned)
              return handedBack
            }
            let closing = store.getState().chat.slotSide[closed.slot]
            // This tab clears before sending the request. Rows, a run id, or a queue
            // card present on its echo therefore came back from the gateway after that
            // clear and still belong to the conversation the close dropped. A lone
            // optimistic row, accepted or not, has no frame ahead of the echo, so its
            // send belongs to the conversation that follows the close.
            const hasGatewayState = !!closing && (
              closing.messages.some(message => !message.optimistic)
              || typeof closing.lastRunId === 'string'
              || !!closing.queue?.length
            )
            if (closed.origin_client === TAB_ID && !hasGatewayState) {
              handBackOrNoteDropped()
              break
            }
            // A panel can be showing another slot, or be unmounted, when the requeued
            // card arrives. Mark only cards whose submitted steer text this tab retained;
            // a raw card already holds newer local wording and remains authoritative.
            for (const entry of closing?.queue ?? []) {
              if (entry.raw || !entry.steerId) continue
              const content = readSideSteerSubmittedText(closed.slot, entry.steerId)
              if (content !== undefined) {
                dispatch(sseSideQueue({
                  slot: closed.slot,
                  action: 'edit',
                  queue_id: entry.id,
                  content,
                  raw: true,
                }))
              }
            }
            closing = store.getState().chat.slotSide[closed.slot]
            // The gateway dropped the queue with the conversation. A question this tab
            // typed into it has no other copy, so it goes back to this tab's composer,
            // after one already cancelled here that still waits for this slot's panel.
            if (closing?.releasedText) {
              writeSideChatDraft(closed.slot, mergeIntoDraft(readSideChatDraft(closed.slot), closing.releasedText))
            }
            const handedBackQueueIds = new Set<string>()
            const handedBackSteerIds = new Set<string>()
            for (const entry of closing?.queue ?? []) {
              if (entry.raw) {
                const content = takeSideQueueEditForClose(closed.slot, entry.id) ?? entry.content
                writeSideChatDraft(closed.slot, mergeIntoDraft(readSideChatDraft(closed.slot), content))
                handedBackQueueIds.add(entry.id)
                if (entry.steerId) handedBackSteerIds.add(entry.steerId)
              }
              if (entry.steerId) forgetSideSteerSubmittedText(closed.slot, entry.steerId)
            }
            const handedBackDropped = handBackOrNoteDropped(handedBackQueueIds, handedBackSteerIds)
            dispatch(sideClose(closed.slot))
            // Another tab's Refresh context emptied this panel, or took back a question
            // this tab had in the conversation. Without a word the conversation just
            // vanishes and the question returns unsent, so the panel says why.
            const closedByAnotherTab = typeof closed.origin_client === 'string'
              && closed.origin_client !== '' && closed.origin_client !== TAB_ID
            const showedConversation = !!closing && (closing.messages.length > 0 || !!closing.queue?.length)
            const handedBack = !!closing?.releasedText || handedBackQueueIds.size > 0 || handedBackDropped
            if (closedByAnotherTab && (showedConversation || handedBack)) dispatch(sideClosedElsewhere(closed.slot))
            break
          }
          case 'chat.thread_reply':
            handleThreadReply(queryClient, data)
            break
          case 'chat.side_queue': {
            // `raw` marks content the LOCAL client typed; broadcast payloads are scrubbed by
            // definition. Stripped rather than merely left out of the cast, so a future
            // server-side field of the same name could never vouch for redacted text.
            const { raw: _wireRaw, ...sideQueueFrame } = data as Record<string, unknown>
            // An echo of THIS tab's own cancel, or of another tab's. Only the tab that
            // cancelled takes the question back; every tab still drops the card. An absent
            // origin releases, which keeps a lone frame (HTTP response lost) from losing it.
            const frameOrigin = sideQueueFrame.origin_client
            const foreignCancel = typeof frameOrigin === 'string' && frameOrigin !== TAB_ID
            dispatch(sseSideQueue({
              ...(sideQueueFrame as unknown as { slot: string; action: 'push' | 'edit' | 'cancel' | 'drain'; queue_id: string; content?: string; ts?: number; front?: boolean; steer_id?: string }),
              ...(foreignCancel ? { suppressRelease: true } : {}),
            }))
            break
          }
          case 'heartbeat':
            break
          case 'background_task_update':
          case 'background_tasks_reset':
          case 'background_wake_state':
            applyBackgroundTaskMessage(queryClient, type, data)
            break
          case 'background_wake_turn':
            // The rows the chat has now: the wake turn's are the ones after them.
            applyBackgroundTaskMessage(queryClient, type, data, typeof data.slot === 'string' ? selectSlotMessages(store.getState(), data.slot) : [])
            break
          case 'background_wake_turn_end':
            applyBackgroundTaskMessage(queryClient, type, data)
            break
          case 'context_usage':
            dispatch(sseContextUsage(data as { slot: string; pct?: number; used_tokens?: number; window_tokens?: number; reset?: boolean }))
            break
          case 'chat_thinking':
            chatStream.onChatThinking(data)
            break
          case 'chat_phase':
            chatStream.onChatPhase(data)
            break
          case 'tool_status':
            chatStream.onToolStatus(data)
            break
          case 'chat_segment': {
            buffers.flushChunks()
            voice.speakSegmentTail(data.slot as string)
            dispatch(sseChatMessage({ ...data, role: '_segment' }))
            break
          }
          case 'chat_status':
            // Buffered with the slot's chunks: the label and the text around
            // it land in the frame's one flush, in arrival order.
            if (data.slot && data.status) {
              // The generic thinking status is the one label the server sends
              // in a fixed English phrase; store it as the bare `thinking`
              // phase so `toolStatusLabel` resolves the catalog key in the
              // current UI language instead of painting the English text
              // verbatim. Any other (genuinely distinct) server label still
              // passes through unchanged.
              const isGenericThinking =
                data.status === i18nT('pages.chatSidebar.thinking', { lng: 'en' })
              buffers.bufferStatusLabel(
                data.slot,
                isGenericThinking ? { kind: 'thinking' } : { kind: 'thinking', label: data.status },
              )
            }
            break
          case 'chat_variant_switch':
            if (data.slot) {
              // A Regenerate swap names the rows it retired: drop them first, so
              // the refetch's decided-row merge cannot re-seat a retired card.
              const retired = data.retired as { mids?: unknown; approval_ids?: unknown } | undefined
              if (retired) dispatch(retireSwappedRows({ slot: data.slot, mids: retired.mids, approvalIds: retired.approval_ids }))
              dispatch(refreshSlot(data.slot))
              // The bell's briefs quote that chat's reply.
              queryClient.invalidateQueries({ queryKey: ['notifications', 'inbox'] })
            }
            break
          case 'chat_done': {
            buffers.flushChunks()
            if (data.slot) buffers.dropSlotChunks(data.slot)
            voice.speakTurnTail(data.slot)
            dispatch(sseChatMessage({ ...data, role: '_done' }))
            // The turn ended: an announced wake turn is no longer running.
            // `background_wake_turn_end` says so too, also on a queue hand-off
            // that sends no `chat_done`.
            clearWakeTurn(data.slot)
            turnCompletion.afterDone(data)
            voice.refreshAutoSpeakIfSilent(data.slot)
            break
          }
          case 'autonudge_state':
            automations.onAutonudgeState(data)
            break
          case 'voice_chunk':
            voice.onVoiceChunk(data)
            break
          case 'voice_complete':
            voice.onVoiceComplete(data)
            break
          case 'voice_error':
            voice.onVoiceError(data)
            break
          case 'log':
            socket.logCbRef.current?.(data)
            break
          case 'sessions_restarting':
            // Backend pushed session restart status (restarting/ready)
            dispatch(triggerRefresh())
            invalidateRefreshQueries(queryClient, undefined, () => dispatch(triggerCronRefresh()))
            break
          case 'update_progress':
            handleUpdateProgress(dispatch, data)
            break
          case 'refine':
            // Handled by ProjectsPage via Redux
            dispatch(triggerRefresh())
            invalidateRefreshQueries(queryClient, undefined, () => dispatch(triggerCronRefresh()))
            break
          case 'channel_message':
          case 'channel_agent_status':
          case 'channel_created':
          case 'channel_closed':
          case 'channel_agent_joined':
          case 'channel_agent_left':
            emitChannelEvent(type, data)
            break
          case 'cron_history':
            emitCronHistory(data)
            queryClient.invalidateQueries({ queryKey: ['cron-history'] })
            queryClient.invalidateQueries({ queryKey: ['cron-history-all'] })
            break
          case 'source_status':
            handleSourceStatus(dispatch, queryClient, data)
            break
          case 'computer_use_frame':
            emitComputerUseFrame(data)
            break
          case 'computer_use_live':
            // The desktop view's live stream state (owner sockets only).
            computerUseLiveStore.applyEvent(data)
            break
          case DESKTOP_AGENT_STATE_FRAME:
            // The desktop agent's run and slot (owner sockets only).
            handleDesktopAgentStateFrame(queryClient, data)
            break
          case DESKTOP_AGENT_OPEN_FRAME:
            // A session or place for the desktop agent's panel to bring up.
            handleDesktopAgentOpenFrame(data)
            break
          case 'browser_live':
            // The live-browser card's state (owner sockets only). The store
            // checks every field; the card reads it through useBrowserLive.
            browserLiveStore.applyEvent(data)
            break
        }
      } catch { /* ignore malformed */ }
    }

    ws.onclose = (ev) => {
      noteSocketSettled()
      if (socket.wsRef.current === ws) {
        reconnectSnapshot.disarm()
        computerUseLiveStore.reset()
      }
      socket.handleClose(ws, dispatch, voice.releaseVoiceOnSocketLoss, connect, ev?.code, ev?.reason, ev?.wasClean)
    }

    ws.onerror = () => { /* onclose will fire */ }
  }, [dispatch, queryClient, socket, reconnectingRef, reconnectSnapshot, voice, automations, approvals, cards, syncWorkflowRuns, buffers, slotList, bundle, chatStream, turnCompletion, syncPendingApprovals])

  /** Replace the socket now (see `SocketConnection.forceReconnect`): the
   *  health probe's recovery path and the silence watchdog's remedy. */
  const forceReconnect = useCallback(() => {
    socket.forceReconnect(voice.releaseVoiceOnSocketLoss, connect)
  }, [socket, voice, connect])
  useRowDeliveryWatchdog(dispatch, forceReconnect)

  /** Replace a socket that is OPEN but has stopped delivering.
   *
   *  The rule and its visible-time bookkeeping live in the shared
   *  `SilenceWatchdog` (see `utils/socketSilenceWatchdog`), so this socket and
   *  the mochi panel socket cannot drift. Here we only
   *  wire it to this hook's connection: `isOpen` reads the live socket's
   *  `readyState`, and `onDead` is `forceReconnect`, whose catch-up re-reads
   *  every frame family. The agent-armed `autonudge_state` is the visible case a
   *  dead-but-open socket drops, since no local mutation writes that record. */
  useEffect(() => {
    // The instance outlives this effect: a re-run only re-points the host and
    // re-arms the timer, so the silent-replacement streak and the visible-time
    // stamps survive it.
    silenceHostRef.current = {
      isOpen: () => socket.wsRef.current?.readyState === WebSocket.OPEN,
      // Through the relay a silent socket means the Crew's host stopped
      // answering: the relay keeps the page's socket open and accepts the next
      // upgrade without the host, so a plain replacement would read as
      // connected. It goes offline until the host sends a frame again.
      onDead: isRelayCrewWindow()
        ? () => socket.noteHostSilent(dispatch, voice.releaseVoiceOnSocketLoss, connect)
        : forceReconnect,
    }
    const watchdog = silenceRef.current
    watchdog?.start()
    return () => {
      watchdog?.stop()
    }
  }, [dispatch, socket, forceReconnect, voice, connect])

  useEffect(() => {
    socket.resume()
    const foldWatch = createFoldWatch(
      queryClient,
      (payload) => socket.sendIfOpen(payload),
      () => store.getState().dashboard.slots.map(s => s.key),
    )
    foldWatchRef.current = foldWatch
    const chunkWatch = createChunkWatch({
      queryClient,
      activeSlot: () => store.getState().chat.activeSlot,
      appSlots: appWatchedSlots,
      hidden: () => document.hidden,
    }, (payload) => socket.sendIfOpen(payload))
    chunkWatchRef.current = chunkWatch
    let watchedActive = store.getState().chat.activeSlot
    let watchedSlots = store.getState().dashboard.slots
    const detachActiveWatch = store.subscribe(() => {
      // A Bot page's roots are its thread's slot keys, read from the slot list.
      const slots = store.getState().dashboard.slots
      if (slots !== watchedSlots) {
        watchedSlots = slots
        foldWatch.sync()
      }
      const active = store.getState().chat.activeSlot
      if (active === watchedActive) return
      watchedActive = active
      chunkWatch.sync()
    })
    const detachAppWatch = onAppWatchedSlotsChange(chunkWatch.sync)
    document.addEventListener('visibilitychange', chunkWatch.sync)
    // A page that comes back may hold a socket that died while it was frozen;
    // re-read what is on screen over HTTP rather than wait for the watchdog.
    const detachReturnResync = attachReturnResync(dispatch, queryClient)
    const detachSkillLists = attachSkillListRefresh(queryClient)
    connect()
    const detachQuestionRetirements = store.subscribe(cards.onQuestionStateChange)
    const detachVoice = voice.attachWindowEvents()
    const detachFocus = attachFocusRelay({
      socket,
      flushSlotActivity: buffers.flushSlotActivity,
      onActiveSlotChange: voice.resetForNewTurn,
    })
    return () => {
      socket.beginClosing()
      reconnectSnapshot.disarm()
      buffers.flushForUnmount()
      socket.closeForUnmount()
      voice.dispose()
      slotList.dispose()
      detachQuestionRetirements()
      detachVoice()
      detachFocus()
      foldWatch.dispose()
      if (foldWatchRef.current === foldWatch) foldWatchRef.current = null
      detachActiveWatch()
      detachAppWatch()
      document.removeEventListener('visibilitychange', chunkWatch.sync)
      chunkWatch.dispose()
      detachReturnResync()
      detachSkillLists()
      if (chunkWatchRef.current === chunkWatch) chunkWatchRef.current = null
    }
  }, [socket, connect, voice, buffers, cards, queryClient, reconnectSnapshot, dispatch, slotList])

  return { subscribeLogs: socket.subscribeLogs, subscribeSubagents: socket.subscribeSubagents, forceReconnect }
}
