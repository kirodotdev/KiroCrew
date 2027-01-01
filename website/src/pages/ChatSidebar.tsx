import { useOwnerOnlyAction } from '../hooks/sharedCrew/useOwnerOnlyAction'
import { useState, useRef, useEffect, memo, useMemo, useCallback, useContext, useId, type SyntheticEvent, type Dispatch, type SetStateAction } from 'react'
import { readsOffline, readsOfflineNow } from '../lib/offlineReading'
import { focusComposerElement, queryComposer } from './chat/composerFocus'

// shortcut: React 18 drops a boolean `inert` prop, so it is set as the empty-string
// attribute; switch to `inert` once the app is on React 19.
const SQUEEZED_LIST_PROPS = { inert: '', 'aria-hidden': true } as unknown as Record<string, unknown>
import { LayoutGroup, AnimatePresence } from 'framer-motion'
import { X, Tag as TagIcon } from 'lucide-react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { useCrewMode, usePreviewFlag } from '../hooks/usePreviewFlag'
import { selectFoldersHoldingSessions, selectMateThreadsHidingSessions, selectSlotListComplete, selectSlotListLoading, selectSlotListRestoring } from '../store/dashboardSlice'
import { selectCloseNotice } from '../store/dashboard/closeWatch'
import { PREVIEW_FOLDER_CONDUCTOR } from '../utils/previewFlags'
import { useStore } from 'react-redux'
import { useAppDispatch, useAppSelector } from '../store'
import type { RootState } from '../store'
import { useConnected, useGatewayConnecting } from '../hooks/useConnected'
import { fetchHistory, deleteHistorySession, selectOpeningSession, switchSlot, clearHistorySessions, requestFolderReveal } from '../store/chatSlice'
import { SharedCrewReadNotices, useSharedCrewListView } from './chat-sidebar/CreatorFilter'
import { isUnknownPrincipal } from '../api/sharedCrewUi'
import { useSidebarCreators } from './chat-sidebar/creators'
import { PEOPLE_POLL_ID, PEOPLE_REFRESH_MS, sharedCrewKeys } from '../hooks/sharedCrew/sharedCrewSocket'
import { requestRefresh } from '../lib/pollRule'
import { SharedCrewBylineContext } from './chat-sidebar/SessionCreatorByline'
import { SessionRefStageContext } from '../components/sessionRefStage'
import { RowStatusContext, selectActiveSlot, selectNoSlot, selectOpeningSlot, useActiveRowAmong, useRowStatusSelect, useRowStatusStore, useStableKeySet, type RowStatus } from './chat-sidebar/rowStatus'
import { codeChannelCrews } from './chat-sidebar/codeChannelCrew'
import { ChatDropTargetContext } from './chat-sidebar/dnd/targets'
import { api, SEARCH_MIN_CHARS } from '../api/client'
import { collectFolderSubtreeIds, folderNameText, orderFoldersWithPaths } from '../utils/folderTree'
import { computeRecentRank, clampTintCount } from '../utils/recencyTint'
import { useDndSensors } from '../hooks/useDndSensors'
import { useSessionPalette } from '../hooks/useSessionPalette'
import { setCrewEnabled } from '../lib/crewEnabled'
import { crewModeView, crewRootOf, slackRowHidden } from '../lib/crewMode'
import { creatorParent } from '../lib/creatorParent'
import { useReducedMotion } from '../hooks/useReducedMotion'
import { useSessionActions } from '../hooks/useSessionActions'
import { useChatPopouts } from '../hooks/useChatPopouts'
import { useImeGuard } from '../hooks/useImeGuard'
import { useIsMobile } from '../hooks/useIsMobile'
import { useIsTouchDevice } from '../hooks/useIsTouchDevice'
import { useChatSetting } from '../hooks/useChatSetting'
import ResizeHandle from '../components/ResizeHandle'
import { ListDock } from '../components/ListDock'
import { SidebarCapacityNotice } from './chat-sidebar/RowStartNow'
import { LIST_SHELL_CLS } from '../components/listShell'
import { SlotListLoadingLine } from './chat-sidebar/SlotListLoading'
import MoveUndoBar from '../components/MoveUndoBar'
import TagManagerList from '../components/TagManagerList'
import type { ChatFolder, ChatSlot } from '../types'
import { useSessionRowWindowRoot } from './chat/sessionRowWindow'
import { useSessionSort } from './chat-sidebar/sessionSort'
import { useLanguageGeneration } from '../i18n/useLanguageGeneration'

import { i18nT } from '../i18n/t'
import { uiLocation } from '../uiLocations/uiLocation'
import { useGuideDisclosureScope } from '../guide/GuideRevealScope'
import { useGuide } from '../guide/GuideContext'
import { useLaneScrollMemory } from '../hooks/useLaneScrollMemory'
import { useScrollEdges } from '../hooks/useScrollEdges'
import { compareText } from '../i18n/format'
export { sidebarCollision, isFolderNestBand } from './chat-sidebar/dnd/collision'
export { boardSidebarWidth } from './chat-sidebar/board'
import { useSessionFilterState, useSessionStatusFilters } from './chat-sidebar/filters'
import { sidebarSearchHits, useDebouncedSessionSearchState, useSearchMatches } from './chat-sidebar/search'
import { SearchScopeChip, SIDEBAR_SEARCH_SCOPE_CHIP_ID, useSearchScope, useSearchScopeState } from './chat-sidebar/searchScope'
import { makeSidebarSearchView, SearchFailedNotice, SearchFolderHits, SearchPendingLine, SearchResultsHeader, SidebarSearchContext } from './chat-sidebar/searchHits'
import { openCrewWindow, useCrewWindow } from './chat/crew-window/crewWindowStore'
import { useStableCallbackProps } from './chat/useStableCallbackProps'
import { isPeerRow, sessionRowIdentity } from './chat-sidebar/rowIdentity'
import { buildSidebarRows, guideStepOnRowControl, OPEN_CHAT_CHIPS, type RowScene, type RowShell, type SidebarRows } from './chat-sidebar/rows'
export { opensElsewhereOf } from './chat-sidebar/rows'
import { useSessionSources } from './chat-sidebar/sessionSources'
import { crewSpaceChain, useCollapsedCrews, useCollapsedCrewSpaces, useCrewEnable } from './chat-sidebar/CrewGroups'
import { crewOf, type CrewGroup } from '../hooks/useInstanceSessions'
import { useSessionRename, useSessionAutoTitle, useFolderRename } from './chat-sidebar/rename'
import { useSidebarLane, useLaneCycle, renderedLane } from './chat-sidebar/lanes'
import { useHistoryPane } from './chat-sidebar/history'
import { usePinnedSessionOrder, usePinnedOrderAuthority, usePinnedKeyboardReorder } from './chat-sidebar/pinnedOrder'
import { useManualSessionOrder, useManualKeyboardReorder } from './chat-sidebar/manualOrder'
import { useUnreadFirst } from './chat-sidebar/unreadSort'
import { useRowAnimSettled } from './chat-sidebar/rowAnimSettle'
import { useStaleCollapse, useStaleMoveWatcher, useStaleNarrowBridge } from './chat-sidebar/stale'
import { useFolderSort, useFolderVisibility, useFolderFilterReveal, useFolderFilterRows, useFolderMutations, useFolderTree, useRootFolderLanes, useUnfiledAboveFolders } from './chat-sidebar/folders'
import { unreadFolderLatest, unreadFirstComparator } from './chat-sidebar/unreadFolderFloat'
import FolderCleanupPanel from './chat-sidebar/FolderCleanupPanel'
import { useSidebarResize } from './chat-sidebar/resize'
import { useSidebarScrollPeek, useFullTitlesOnScrollSetting } from './chat-sidebar/scrollPeek'
import ScrollPeekLayer from './chat-sidebar/ScrollPeekLayer'
import NeedsMeHoverLayer from './chat-sidebar/NeedsMeHoverCard'
import { useNeedsMeHoverCardSetting } from './chat-sidebar/needsMeCardSetting'
import { useSidebarTags } from './chat-sidebar/tags'
import { useSidebarModels } from './chat-sidebar/models'
import { useBoardColumns, useColumnPopover, useBoardColumnMutations, useColumnMatches, useBoardFolderCollapse, crewLaneSets } from './chat-sidebar/board'
import { useCrewWorkClock } from '../lib/crewWork'
import { useHoverHold, useHoverPinLiveness } from './chat-sidebar/hoverHold'
import { useLineageAvailable, useConductorLane } from './chat-sidebar/conductor'
import { useShortcutOrder } from './chat-sidebar/shortcuts'
import { useFolderDropOps, useSidebarMoveUndo, useSidebarDragHandlers, useNativeSessionDrag } from './chat-sidebar/dnd/useSidebarDrag'
import { useSidebarReveal } from './chat-sidebar/reveal'
import { useHoldPinnedHeaderOnCollapse } from './chat-sidebar/stickyCollapse'
import { useFolderChatCreate, useSessionCreate, type NewChatNotice } from './chat-sidebar/create'
export { FOLDER_BODY_INSET_PX, FOLDER_BODY_CLS, BOARD_FOLDER_BODY_CLS, SIDEBAR_TEXT_CONTROL_CLS, STALE_TOGGLE_CLS } from './chat-sidebar/chrome'
export { connectedChannelLinks } from './chat-sidebar/SessionRow'
import type { ChatSidebarProps, SidebarScope } from './chat-sidebar/scope'
import { createLaneRows, RowOrderPulse } from './chat-sidebar/laneRows'
export { SIDEBAR_DISPLACEMENT_WINDOW } from './chat-sidebar/laneRows'
import { createFolderBlocks } from './chat-sidebar/folderBlocks'
import { createListLanes } from './chat-sidebar/listLanes'
import { createBoardLane } from './chat-sidebar/boardLane'
import ErrorNotice from '../components/ErrorNotice'
import { isChatPageSurface, isLegacySlackSlotKey } from '../utils/channelOrigin'
import { linkSlotKey } from '../utils/sessionKeys'
import { renderSidebarHeader } from './chat-sidebar/SidebarHeader'
import { renderSearchDock } from './chat-sidebar/SearchDock'
export { FILTER_LABEL_KEY, FILTER_DESCRIPTION_KEY, SORT_LABEL_KEY, FOLDER_SORT_LABEL_KEY } from './chat-sidebar/SearchDock'
import { renderHistoryPane } from './chat-sidebar/HistoryPane'
import { renderFolderModal } from './chat-sidebar/folderModal'
import { renderSessionCleanupPanel, useSessionCleanup } from './chat-sidebar/sessionCleanup'
import { renderBulkModelPanel, useBulkModelSwitch } from './chat-sidebar/bulkModelSwitch'
import BroadcastPanel from './chat-sidebar/BroadcastPanel'
import { makeKindOf, type KindSections } from './chat-sidebar/kindSections'
import type { HistoryItem, Slot } from './chat-sidebar/types'
export type { Slot } from './chat-sidebar/types'
export { useInterruptedRowLabel } from './chat-sidebar/interruptedRowLabel'
import { foldersForSessionList } from '../utils/mateFolders'
import type { MemorySourceRow } from '../lib/agentMemorySource'
import { useResumeAll } from './chat-sidebar/resumeAll'

/** Stable empty group list for the board, which groups nothing. */
const NO_CREW_GROUPS: CrewGroup[] = []
/** Stable empty picker rows for a host that passes none, so `rowShell` keeps
 *  its identity across renders. */
const NO_MEMORY_ROWS: MemorySourceRow[] = []
/** Stable empty folder list while the folders read is pending. */
const NO_FOLDERS: ChatFolder[] = []

import { SIDEBAR_MIN } from './chat/sidebarWidth'
import { askAppConfirm } from '../lib/appConfirm'
import { jobsLine, reportingJobNames } from '../lib/closeConfirmPrompt'
import type { ErrorReport } from '../utils/errorReport'
export { SIDEBAR_MIN, SIDEBAR_MAX } from './chat/sidebarWidth'

/**
 * The Sessions sidebar: composes the owners under ./chat-sidebar/ (state, projections,
 * drag and drop, reveal, search) and renders what they produce.
 *
 * Owner hooks are called where their block used to sit, so React runs their effects in
 * the order the sidebar has always run them; ChatSidebar.ownerComposition.test.ts pins
 * that call order. Which rows pass the filters, their order, their lane and folder, and
 * what each one shows come from the row model (./chat-sidebar/rows), which reads local
 * key-indexed state for the rows it builds only after its one origin check. After its
 * last hook call the shell builds one scope (./chat-sidebar/scope) and hands it to the
 * render owners, which call no hooks: the lane-row and folder-block factories (built once
 * per render, so the row stamps belong to that pass), the lanes, the header, the dock and
 * the Older Sessions pane. What stays here: every hook call, the row actions and row shell
 * the row memo compares, the destructive-action confirmations and the root region. The owner table and the pin list are in
 * docs/system-specs/modules/history.md.
 */
function ChatSidebarBody({
  // Bound as `localSlots`, NOT `slots`. This component now holds TWO
  // collections — the caller's local tabs and `allRows`, which also carries
  // live peer rows — and a site that reads the wrong one fails silently: a
  // local-only read under-reports the rendered set, and a merged read leaks
  // local key-indexed state onto a colliding peer key. Neither shows up as a
  // crash, so the names are the guard. The prop itself keeps its public name;
  // only the binding is scoped, which forces every call site inside this file
  // to say which collection it means.
  slots: slotsProp, history, historyHasMore,
  defaultAgent, installedAgents, rowAgents, rowChoices, mode, onWidthChange, onDragChange, onFoldLockChange, fillsHost, embedded, onSelectSlot, onOpenSlotInNewTab, onOpenSource, onOpenPeerSession, collapsible,
  onDropSessionRef, onShowSessionInPane, staticRows,
}: ChatSidebarBodyProps) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  // The person's list. A Crew Mode root's crew members are its side panel's to
  // show (`crewModeView`): they never reach a lane, the Broadcast dialog or any
  // other reader of this collection. The server keeps them in the slot frame
  // (`?crew=all`), so the one filter is here, at the sidebar's door.
  const crewMode = useCrewMode()
  // A live mate thread's sessions leave it too, unless its Bot shows them in this
  // list; the mate threads are read off the full store, which this prop no longer holds.
  const mateThreads = useAppSelector(selectMateThreadsHidingSessions)
  // Whether a folder is empty counts those sessions too, as the server does.
  const foldersHoldingSessions = useAppSelector(selectFoldersHoldingSessions)
  // The open session keeps its row when the Slack setting would hide it, so the
  // list reads the open session only when it is one of those rows.
  const slackHiddenKeys = useMemo(() => new Set(slotsProp.filter(s => slackRowHidden(s, null)).map(s => s.key)), [slotsProp])
  const openSlackHidden = useRowStatusSelect(useCallback(
    (st: RowStatus) => (st.activeSlot && slackHiddenKeys.has(st.activeSlot) ? st.activeSlot : null), [slackHiddenKeys]))
  // eslint-disable-next-line react-hooks/exhaustive-deps -- crewMode stands for the read crewModeView makes
  const localSlots = useMemo(() => crewModeView(slotsProp, false, mateThreads, openSlackHidden), [slotsProp, crewMode, mateThreads, openSlackHidden])
  const dispatch = useAppDispatch()
  const queryClient = useQueryClient()
  // Read-only store handle for point-in-time reads inside async callbacks (the
  // rename-recovery compare-and-set in ./chat-sidebar/rename). useAppSelector subscribes and would
  // re-render; useStore().getState() reads the live value without subscribing.
  const store = useStore<RootState>()
  const ime = useImeGuard()
  const isMobile = useIsMobile()
  const isTouchDevice = useIsTouchDevice()

  // Sidebar-only state
  const [seedError, setSeedError] = useState('')
  const [seedErrorReport, setSeedErrorReport] = useState<{ message: string; report: ErrorReport | undefined } | null>(null)
  // The board/list toggle also persists a chat-config field (`tagColumnsEnabled`)
  // via `saveChatConfig`, which returns false and rolls back when storage cannot
  // hold the write (GPT 6.1, errors-use-error-notice). That reuses the seedError
  // notice slot below, but with a save-specific title — this flag picks it.
  const [toggleSaveFailed, setToggleSaveFailed] = useState(false)
  // Shared failure line for the board's column mutations (delete / reorder /
  // add-after / card drop) — one state, because they all edit the same strip and
  // a second banner per verb would stack. Server-side inputs only, so a failed
  // write leaves nothing to re-enter; the caches are re-synced alongside.
  const [boardError, setBoardError] = useState('')
  // Same shape for the folder mutations (create / delete / update): the optimistic
  // update already rolls the cache back, but a rolled-back rename with no message
  // reads as a dead click.
  const [folderActionError, setFolderActionError] = useState('')
  // Kept apart from the error above because nothing was sent: an offline refusal
  // is status text, and routing it through the danger surface would claim a failure.
  const [folderOfflineNotice, setFolderOfflineNotice] = useState('')
  // A failed "New chat" (any local variant) used to be a silent no-op: the
  // react-query rejection was swallowed and nothing rendered. Mirrors
  // remoteCrewError below, but lives above the list rather than in the menu,
  // because the plain entries close the menu on select.
  const [newChatError, setNewChatError] = useState('')
  // The same place's notice for a create that worked but made another type
  // than its row named (a default folder pinned to a conductor): nothing failed.
  const [newChatNotice, setNewChatNotice] = useState<NewChatNotice | null>(null)
  // A refused "Refresh PR status": same placement as newChatError, for the same
  // reason (the row closes the menu on select).
  const [prStatusRefreshError, setPrStatusRefreshError] = useState('')
  // Inline failure reason for "New chat on crew" — a crew create can 502 and
  // leave nothing behind, so its reason is shown in the submenu rather than lost.
  const remoteCrewErrorId = useId()
  const [remoteCrewError, setRemoteCrewError] = useState('')
  // Controlled open for the New-chat menu, so a successful crew create can close
  // it (the crew rows preventDefault to stay open on failure) and closing clears
  // any stale remoteCrewError.
  const [newChatMenuOpen, setNewChatMenuOpen] = useState(false)
  const [slotFilter, setSlotFilter] = useState('')
  const [historyFilter, setHistoryFilter] = useState('')
  const [historySearchRefresh, setHistorySearchRefresh] = useState(0)
  const searchScopeState = useSearchScopeState()
  // Folders via React Query. The scoped searches need this same cache before the
  // folder owners below so a subtree change can invalidate their backend results.
  const { data: allFolders = NO_FOLDERS, isSuccess: foldersLoaded, isError: foldersFailed, isFetching: foldersFetching, error: foldersError, refetch: refetchFolders } = useQuery<ChatFolder[]>({ queryKey: ['chat-folders'], queryFn: () => api.chatFolders() })
  const folderScopeDigest = useMemo(() => {
    if (searchScopeState.folderId == null) return ''
    const ids = collectFolderSubtreeIds(allFolders, searchScopeState.folderId)
    return allFolders
      .filter(folder => ids.has(folder.id))
      .map(folder => folder.id + '\u0000' + (folder.parent_id || ''))
      .sort().join('\u0001')
  }, [allFolders, searchScopeState.folderId])
  // A resumed history row whose surface ChatPage cannot display used to succeed
  // on the wire and then silently bounce the user back to whatever slot was
  // already open, indistinguishable from a dead click (#3624). Neither the
  // check nor the notice lives here any more: `resumeFromHistory` records the
  // outcome on the chat slice and ChatPage renders it above the composer, so
  // the four sibling resume entry points get the same feedback (#5925).
  // Digest of session keys + titles (NOT status), fed to both searches as their
  // revalidate signal. Sorted+joined so reordering `slots` alone cannot refetch.
  // While a folder scope is set it carries each tab's folder plus the scope's
  // folder ids and parent links: both change which sessions the server includes.
  const scopedSearch = searchScopeState.folderId != null
  const slotTitleDigest = useMemo(
    () => localSlots
      .map(s => s.key + '\u0000' + (s.title || '') + (scopedSearch ? '\u0000' + (s.folder_id || '') : ''))
      .sort().join('\u0001') + (scopedSearch ? '\u0002' + folderScopeDigest : ''),
    [localSlots, scopedSearch, folderScopeDigest],
  )
  const historySearchSignal = slotTitleDigest + '\u0003' + historySearchRefresh
  const {
    historySearchResults, historySearchFailed, historySearchScan, historySearchSemantic, historyOlder, instancesList, instanceSessions, remoteSessionsError,
    allRows, allLiveSlots, selectInstance, crewGroups,
  } = useSessionSources({ historyFilter, slotTitleDigest: historySearchSignal, localSlots, searchScopeId: searchScopeState.folderId })
  const refreshNewestSearch = historyOlder.refreshNewest
  useEffect(() => { setHistorySearchRefresh(refreshNewestSearch) }, [refreshNewestSearch])
  // Folder membership can change while the selected scope id stays the same.
  // Discard positional windows before the refreshed newest window answers.
  const resetOlderSearch = historyOlder.reset
  useEffect(() => { resetOlderSearch() }, [folderScopeDigest, resetOlderSearch])
  // Whether any row renders a runs-elsewhere chip, i.e. whether this sidebar
  // issues the ['instances'] read that RemoteCrewNamesError reports on.
  const hasRemoteExecutedRow = useMemo(
    () => allRows.some(r => r.executor === 'remote' && !!r.instance_id),
    [allRows],
  )
  // Opening a crew row is local and instant: the window reads the peer's slot
  // itself, so nothing is created here and there is nothing to wait on.
  const crewWindow = useCrewWindow()
  const onOpenPeerSessionRef = useRef(onOpenPeerSession)
  onOpenPeerSessionRef.current = onOpenPeerSession
  const openPeerSession = useCallback((instanceId: string, remoteSlot: string) => {
    // A host with no chat pane of its own (the embedded Sessions list) says
    // where the window opens; otherwise it opens over this page's pane.
    if (onOpenPeerSessionRef.current) onOpenPeerSessionRef.current(instanceId, remoteSlot)
    else openCrewWindow({ instanceId, key: remoteSlot })
  }, [])
  // Connected crews, for the "New chat on crew" entry. `warm` is the authority
  // on which peers hold a live tunnel (it holds the loopback port + minted
  // token); `instancesList` only supplies the display name, so a crew missing
  // from the query still offers its id rather than vanishing from the menu.
  //
  // Select the `warm` OBJECT, never a derived array. react-redux compares a
  // selector's result by reference, so returning `Object.keys(...)` allocates a
  // fresh array on every call, never equals the previous one, and re-renders the
  // sidebar in a loop until the heap dies. That is why `hasWarmInstances`
  // (./chat-sidebar/sessionSources) selects a primitive (`.length > 0`) instead. Deriving happens in the memo.
  const warmMap = useAppSelector(s => s.instances?.warm)
  const warmCrews = useMemo(
    () => Object.keys(warmMap ?? {})
      .map(id => ({ id, name: instancesList.find(i => i.id === id)?.name || id }))
      // compareText, not `localeCompare`: a bare localeCompare collates in the
      // HOST locale and ignores the app language entirely, so the crew list
      // would order itself differently from every other list on the page.
      .sort((a, b) => compareText(a.name, b.name)),
    [warmMap, instancesList],
  )
  // Which folder groups are collapsed in the grouped search-results view.
  // Ephemeral: reset on every query change so a fresh search shows all groups.
  const [collapsedHistoryGroups, setCollapsedHistoryGroups] = useState<Set<string>>(() => new Set())
  useEffect(() => { setCollapsedHistoryGroups(new Set()) }, [historyFilter])
  // Backend relevance rank per slot key (0 = best). A Map instead of a Set so
  // `filteredSlots` can ORDER matches by the backend's ranking (title matches
  // carry a strong field boost server-side) rather than re-sorting them by
  // date, which buries a title match below every fresher session that merely
  // mentions the query in its body. The reply's snippets and scan note ride
  // along for the search lane (./chat-sidebar/searchHits).
  const { result: slotSearch, failed: slotSearchFailed } = useDebouncedSessionSearchState(slotFilter, sidebarSearchHits, slotTitleDigest, false, searchScopeState.folderId)
  const slotSearchRanks = slotSearch?.ranks ?? null
  const {
    renamingSlot, renameScope, renameValue, renameError, setRenameError, renameInputRef,
    suppressMenuRestore, disarmMenuRestore, onRenameStart, onRenameChange, onRenameCancel, onRenameCommit, renameAnnouncement, slotRenameEnterRef,
    renameOfflineSlot, renameOfflineScope,
    onMenuCloseAutoFocus,
  } = useSessionRename({ dispatch, store, queryClient })
  const { autoTitleError, setAutoTitleError, onAutoTitle } = useSessionAutoTitle({ dispatch, store })
  // Folder create / settings modal target. One modal instance is rendered at the
  // sidebar root, so — unlike the inline inputs it replaced — it needs no column
  // scope: a folder rendered in several board columns can only have one modal.
  // `parentId` is the fixed destination for 'create' ('' = top level).
  const [folderModal, setFolderModal] = useState<
    { mode: 'create'; parentId: string } | { mode: 'edit'; folderId: string } | null
  >(null)
  // The session sort lives in the gateway config (dashboard.session_sort), so a
  // pick follows the person to every browser.
  const { sortKey, setSortKey, sortError, dismissSortError } = useSessionSort({ queryClient })
  const { lane, setLanePersisted, setFlatView } = useSidebarLane()
  /** Derived, so every existing `flatView` read site keeps its exact meaning. */
  const flatView = lane === 'flat'
  const conductorView = lane === 'conductor'
  const {
    activeFilters, pausedFilters, filtersPaused, setAllFiltersPaused, toggleFilterPaused, clearAllFilters,
    filterHiddenFolders, setFilterHiddenFolders, toggleFolderFilter, unhideFolderChain,
    showAllFolders, filterTagIds, toggleTagFilter, clearTagFilter, foldersShelved, setFoldersShelved,
    toggleFoldersShelved, foldersUnreadFirst, toggleFoldersUnreadFirst, toggleFilter, disableFilter, enableFilter, groupByKind, toggleGroupByKind,
    hiddenFilters, toggleHideFilter, clearHiddenFilters,
    filterModelKeys, filterModelsExcluded, toggleModelFilter, setModelFilterExcluded, clearModelFilter,
  } = useSessionFilterState()
  const {
    slotsLoaded, workflowActiveSet, automationRunningSet, subagentCounts, subagentStartedCounts, subagentApprovalCounts, unreadSet,
    recentWindowMs, recentAmountDraft, setRecentAmountDraft, recentUnitDraft, selectRecentPreset,
    commitRecentAmount, changeRecentUnit, runningSet, recentSet,
  } = useSessionStatusFilters({ activeFilters, pausedFilters, enableFilter, localSlots, disableFilter })
  const creatingSlot = useAppSelector(s => s.chat.creatingSlot)
  const connected = useConnected()
  const gatewayConnecting = useGatewayConnecting()
  // Shared Crew "Started by" filter: a client-side filter dimension like the
  // model one (`./chat-sidebar/creators`). The selection is remembered per Crew;
  // a personal Crew shows no section, chip or bylines.
  const creatorView = useSharedCrewListView()
  const { creatorFilterShown, creatorKeys, toggleCreator, clearCreators } = creatorView
  const refreshTrigger = useAppSelector(s => s.dashboard.refreshTrigger)
  useEffect(() => {
    // New sessions change who has started what, so People re-reads.
    requestRefresh(queryClient, PEOPLE_POLL_ID, sharedCrewKeys.people, PEOPLE_REFRESH_MS)
  }, [queryClient, localSlots, history, refreshTrigger])
  // An offline refusal stops being true once the gateway is back, so retire it on
  // the disconnected -> connected transition only.
  const wasConnected = useRef(connected)
  useEffect(() => {
    if (connected && !wasConnected.current) setFolderOfflineNotice('')
    wasConnected.current = connected
  }, [connected])
  const {
    historyOpen, setHistoryOpen, openHistoryPane, historyHeight, historyDragging, historyResize,
  } = useHistoryPane({ setHistoryFilter, slotFilter, dispatch })
  const [cleanupOpen, setCleanupOpen] = useState(false)
  const [folderCleanupOpen, setFolderCleanupOpen] = useState(false)  // header ⋮ → "Clean up empty folders" panel
  const [folderCleanupRoot, setFolderCleanupRoot] = useState<ChatFolder | null>(null)  // folder ⋮ → "Close sessions and delete…"
  const [folderCloseAllRoot, setFolderCloseAllRoot] = useState<ChatFolder | null>(null)  // folder ⋮ → "Close all sessions"
  const [manageTagsOpen, setManageTagsOpen] = useState(false)  // header ⋮ → "Manage tags…" panel (list-view tag CRUD)
  const [broadcastOpen, setBroadcastOpen] = useState(false)  // header ⋮ → "Broadcast message…" panel
  // 'folders': the board notice's Show opened the menu for its folder list (SearchDock).
  const [filterSortOpen, setFilterSortOpenRaw] = useState<boolean | 'folders'>(false)
  // Its trigger is held offline and its folder-order and sort rows write to the
  // gateway, so a Sort and filter menu left open closes on the drop and every
  // open request (the trigger, the board notice's Show) is refused while
  // offline: a pick made now would queue and run on reconnect.
  const filterMenuHeld = readsOffline() && !connected && !gatewayConnecting
  const filterMenuHeldRef = useRef(filterMenuHeld)
  filterMenuHeldRef.current = filterMenuHeld
  const setFilterSortOpen = useCallback<Dispatch<SetStateAction<boolean | 'folders'>>>((v) => {
    setFilterSortOpenRaw((prev) => {
      const next = typeof v === 'function' ? v(prev) : v
      return filterMenuHeldRef.current && next !== false ? false : next
    })
  }, [])
  useEffect(() => { if (filterMenuHeld) setFilterSortOpenRaw(false) }, [filterMenuHeld])
  // The preview excludes the open session, so the panel reads it while it is open.
  const cleanupOpenSlot = useRowStatusSelect(cleanupOpen ? selectActiveSlot : selectNoSlot)
  const sessionCleanup = useSessionCleanup({ cleanupOpen, setCleanupOpen, activeSlot: cleanupOpenSlot, dispatch, queryClient })

  const dashboardSlots: (Slot & Pick<ChatSlot, 'history_key' | 'linked_session_key'>)[] = useAppSelector(s => s.dashboard.slots)
  // The tab an Older Sessions hit is open in (`HistoryPane`): a live slot here, the ones
  // the Sessions list hides included, that reads the hit's transcript and that the chat
  // page can show. A hit's key is that transcript's file stem: the server folds the
  // transcript key a slot reports (`history._safe_key`), keeps a pre-migration Slack
  // thread under its bare `<ts>` (`transcript_stems`) and collapses the stacked
  // `dashboard_` prefix a resume round trip leaves (`_canonical_key`). A slot's own name
  // is no proof, since a dashboard chat can be named like another transcript's stem.
  const openHitSlot = useCallback((hitKey: string): string | null => {
    const stems = (key: string) => {
      const bare = key.startsWith('slack:') ? key.slice('slack:'.length) : ''
      return [key.replace(/[^\p{L}\p{N}_.-]/gu, '_'), ...(isLegacySlackSlotKey(bare) ? [bare] : [])]
    }
    const hitKeys = [hitKey, hitKey.replace(/^(?:dashboard_)+(?=.)/, 'dashboard_')]
    return dashboardSlots.find(s => !s.peer_id && isChatPageSurface(s.surface ?? s.mode) && [s.history_key, s.linked_session_key]
      .some(key => !!key && stems(key).some(stem => hitKeys.includes(stem))))?.key ?? null
  }, [dashboardSlots])
  const openingSlot = useRowStatusSelect(selectOpeningSlot)
  const bulkSlots = useMemo(() => dashboardSlots.filter(s => !s.peer_id), [dashboardSlots])
  const bulkModel = useBulkModelSwitch({ localSlots, slots: bulkSlots })
  const resumeAll = useResumeAll({ localSlots, connected, restoring: useAppSelector(selectSlotListRestoring) })

  const pendingPinnedSortSave = useRef<Promise<boolean> | null>(null)
  const {
    pinned, pinnedOrder, pinnedRank, reorderPinned, pinAtDrop, pinnedOrderError, setPinnedOrderError,
    orderState: pinnedOrderState,
  } = usePinnedSessionOrder({ localSlots, sortKey, pendingPinnedSortSave })
  // While a drag is in flight the row model keeps the filtered list it had when the
  // drag started, so the lanes hold still under the pointer.
  const [dragFrozen, setDragFrozen] = useState(false)
  // The native counterpart of `dragFrozen`: the board card in flight, which no DndContext sees.
  const { nativeSessionDrag, startNativeSessionDrag, endNativeSessionDrag } = useNativeSessionDrag()
  const holdUnreadOrder = foldersUnreadFirst || sortKey === 'unread-then-date'
  // Whether the pointer is over the sessions list (set by the list root below).
  // Only the unread holds read it (unread folders first, and the "Unread, then
  // newest" sort), so it is set only while one is on: with both off a hover
  // re-renders nothing. The ref tracks the pointer either
  // way, so turning the option on from the menu (inside the list) holds at once.
  const [listHovered, setListHovered] = useState(false)
  const pointerInListRef = useRef(false)
  useEffect(() => { if (holdUnreadOrder) setListHovered(pointerInListRef.current) }, [holdUnreadOrder])
  // A touch press or a key press inside the list while the option is on holds the
  // order; a mouse or pen press, any press outside the list, or a mouse or pen
  // leaving it ends the hold. The root records the native event so the document
  // listener skips it.
  const [listPressed, setListPressed] = useState(false)
  const insidePressRef = useRef<Event | null>(null)
  const pressListInside = (e: SyntheticEvent) => {
    if (!holdUnreadOrder) return
    insidePressRef.current = e.nativeEvent
    setListPressed(true)
  }
  useEffect(() => {
    if (!listPressed) return
    const release = (e: Event) => { if (e !== insidePressRef.current) setListPressed(false) }
    document.addEventListener('pointerdown', release)
    document.addEventListener('keydown', release)
    return () => {
      document.removeEventListener('pointerdown', release)
      document.removeEventListener('keydown', release)
    }
  }, [listPressed])
  // "Unread, then newest": the unread rows first, with the opened chat held in
  // their part until another chat opens, and no re-sort under the pointer or a
  // key press inside the list (`unreadSort.ts`).
  const unreadSortOpenSlot = useRowStatusSelect(sortKey === 'unread-then-date' ? selectActiveSlot : selectNoSlot)
  const unreadFirst = useUnreadFirst({
    unread: unreadSet,
    openKey: unreadSortOpenSlot ?? null,
    frozen: sortKey === 'unread-then-date' && (listHovered || listPressed || dragFrozen || nativeSessionDrag !== null),
  })
  // The manual order (sort "Manual"): the unpinned rows' places, the drop that
  // writes them in any sort, and the "Sorted by hand" undo it offers.
  const {
    manualRank, drawnIndex, drawnOrder, sortedPins, reorderManual, sortPinnedByHand, notePinnedMove, pickSort, manualOrderError, setManualOrderError,
    offer: manualSortOffer, undo: undoManualSort, dismiss: dismissManualSort, bar: manualSortBar,
  } = useManualSessionOrder({ localSlots, pinned, running: runningSet, unreadFirst, sortKey, setSortKey, frozen: dragFrozen, pendingPinnedSortSave })
  // The pinned rows in the order they are drawn: the stored order under Manual,
  // the sort's otherwise. A pinned move and its insertion line read it.
  const drawnPinnedOrder = sortKey === 'manual' ? pinnedOrder : sortedPins
  const drawnPinnedRank = useMemo(() => (sortKey === 'manual' ? pinnedRank : new Map(sortedPins.map((key, index) => [key, index]))),
    [sortKey, pinnedRank, sortedPins])
  // Outside Manual, paint the move at once and save the sort before the order.
  // A failed pin write restores the previous sort; pinned moves offer no Undo.
  const reorderPinnedShown = useCallback((activeKey: string, overKey: string, shown?: readonly string[]) => {
    if (sortKey === 'manual') {
      if (reorderPinned(activeKey, overKey)) notePinnedMove()
      return
    }
    reorderPinned(activeKey, overKey, sortedPins, sortPinnedByHand, shown)
  }, [sortKey, sortedPins, reorderPinned, sortPinnedByHand, notePinnedMove])

  const {
    staleCollapseMs, setStaleCollapseMs, staleExpanded, setStaleExpanded, setStaleRecentlyMoved,
    isStaleExempt,
  } = useStaleCollapse({ pinned, localSlots, runningSet, subagentCounts, unreadSet })

  // Ranks up to the configured count of sessions by settled recency for the sidebar tint —
  // see ../utils/recencyTint. Count = server-side dashboard.recent_tint_count (shared
  // kirocrewConfig query); recomputes when the slots or the configured count change.
  const { data: mcCfg, status: mcCfgStatus, error: mcCfgError, errorUpdatedAt: mcCfgErrorUpdatedAt } = useQuery({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig() })
  const recentTintCount = clampTintCount(mcCfg?.dashboard?.recent_tint_count)
  const recentRank = useMemo(() => computeRecentRank(localSlots, recentTintCount), [localSlots, recentTintCount])
  // Settings → Display → Sidebar. Only a literal `false` hides the per-row dot.
  const showUnreadDot = mcCfg?.dashboard?.show_unread_dot !== false
  // Same page. Only a literal `true` starts each row's linked-items strip open.
  const expandLinkedItems = mcCfg?.dashboard?.expand_linked_items === true

  const {
    folderSortRead, folderSortMode, folderCompare: folderModeCompare, folderReorderable: folderModeReorderable,
    folderDragWithheld, folderReorderHint, folderReorderHintRef, showFolderReorderHint, hideFolderReorderHint, folderSortMut,
  } = useFolderSort({ queryClient, mcCfg, mcCfgStatus, mcCfgError, mcCfgErrorUpdatedAt, setFolderActionError })
  const { unfiledAboveFolders, toggleUnfiledAboveFolders, unfiledAboveFoldersError, dismissUnfiledAboveFoldersError } = useUnfiledAboveFolders({ queryClient, mcCfg })

  const {
    folderEditInputRef, folderCancelEscapeRef, editingId, setEditingId, editScope, setEditScope, editName, setEditName,
  } = useFolderRename({ renamingSlot, disarmMenuRestore })
  const [folderRenameAnnouncement, setFolderRenameAnnouncement] = useState('')

  // `isSuccess` gates the stale-collapse move watcher below: before folder data
  // has actually ARRIVED `allFolders` is the [] default, so every filed slot
  // would read as "just moved" the moment real data lands. Hydration is not user
  // movement. isSuccess (not isFetched, which is also true after a FAILED first
  // fetch) stays false through an error window until the websocket seed or a retry
  // backfills.
  // A Bot's home leaves this list while none of its sessions is listed here,
  // so a Bot whose sessions moved to its own page leaves no empty row behind.
  const folders = useMemo(() => foldersForSessionList(allFolders, localSlots), [allFolders, localSlots])
  // A folder-path open waits on this before it decides a folder is gone. Only
  // an answered fetch can show that: a failed one says nothing about the
  // folder, and a retry or the websocket seed can still list it.
  const foldersSettled = !foldersFetching && foldersLoaded
  const searchScope = useSearchScope(searchScopeState, allFolders, foldersSettled)

  const {
    tagsData, tagsQueryFailed, refetchTags, tagById, activeTagIds, tagFilterRows, activeTagNames,
  } = useSidebarTags({ filterTagIds, localSlots })
  const { modelFilterRows, activeModelKeys, activeModelRows, modelFilterPasses } = useSidebarModels({ filterModelKeys, filterModelsExcluded, localSlots })
  // The direction is only ON when it has something to invert: a stored exclude
  // whose keys no session uses any more must not draw a ticked invert row (or
  // mark rows as hidden) while the next tick would narrow to "only X".
  const modelFilterInverted = filterModelsExcluded && activeModelKeys.size > 0
  const { creatorFilterRows, activeCreatorKeys, activeCreatorRows, creatorFilterPasses } = useSidebarCreators({
    shown: creatorFilterShown, selectedKeys: creatorKeys, people: creatorView.people, viewerIds: creatorView.viewerIds, rows: allRows,
  })
  const {
    rawColumns, tagColumnsSettled, columnsFailed, columnsError, refetchColumns, tagColumnsEnabled,
    columnsReady, boardColumnsLoading, hideEmptyFolderBody, countSubfolderContents, hideEmptyFolders, compactSessionCards, orderedColumns,
  } = useBoardColumns()
  // After the columns: only board view may widen the sidebar past SIDEBAR_MAX.
  const {
    paintedSidebarWidth, foldLocked, listSqueezed, rootStyle, sidebarMax, paintedWidthRef, sidebarResize, nudgeSidebar, widenForBoard, restorePreBoardWidth,
  } = useSidebarResize({ onWidthChange, onDragChange, onFoldLockChange, fillsHost, embedded, boardActive: orderedColumns.length > 0 })
  const fullTitlesOnScroll = useFullTitlesOnScrollSetting()
  const needsMeHoverCard = useNeedsMeHoverCardSetting()
  // Which edges of the board's lane strip hide lanes. A window too narrow for
  // every lane clips the strip at the sidebar's edge, and an overlay scrollbar
  // leaves no standing sign that more lanes sit past it, so the strip paints an
  // edge cue from these (the session tab strip's cue width). The box
  // observer covers a resize; a lane added or removed changes only the
  // content, so the column count re-measures it.
  const [attachStripEdges, stripEdges, remeasureStripEdges] = useScrollEdges<HTMLDivElement>()
  useEffect(() => { remeasureStripEdges() }, [orderedColumns.length, remeasureStripEdges])
  const slotListLoading = useAppSelector(selectSlotListLoading)
  // A half-restored list would rank only the pins that are back.
  const slotListComplete = useAppSelector(selectSlotListComplete)
  usePinnedOrderAuthority({ orderState: pinnedOrderState, slotsLoaded: slotListComplete, tagColumnsSettled, boardProjection: orderedColumns.length > 0 })
  const {
    columnEditId, setColumnEditId, popoverPos, columnPopoverRef, columnPopoverImeLatch, closeColumnPopover,
  } = useColumnPopover()

  const {
    updateColumnMutation, deleteColumnMutation, reorderColumnsMutation, addColumnAfterMutation,
    dropSlotMutation, missingLanes, seedStateLanesMutation,
  } = useBoardColumnMutations({ queryClient, setBoardError, orderedColumns, rawColumns, columnsReady, paintedWidthRef, widenForBoard, setSeedError, setSeedErrorReport })
  // Read over every row, crew members included: a worker the person's list leaves
  // out still decides whether its conductor's crew is moving.
  // Re-read at each item's stale moment, so the lanes move on a quiet board too.
  const crewWorkTick = useCrewWorkClock(slotsProp.map(s => s.crew_work))
  // eslint-disable-next-line react-hooks/exhaustive-deps -- crewWorkTick stands for the clock crewLaneSets reads
  const { busy: crewBusySet, open: crewOpenSet, stalled: crewStalledSet, person: crewPersonSet, approval: crewApprovalSet } = useMemo(() => crewLaneSets(slotsProp, Date.now()), [slotsProp, crewWorkTick])
  const {
    columnMatches,
  } = useColumnMatches({ subagentStartedCounts, subagentApprovalCounts, workflowActiveSet, automationRunningSet, crewBusySet, crewOpenSet, crewStalledSet, crewPersonSet, crewApprovalSet })

  // Tracks the item currently being dragged, for the DragOverlay preview.
  const [activeDrag, setActiveDrag] = useState<{ type: string; id: string } | null>(null)
  const {
    slotFolders, foldersWithActiveSubtree, setRevealForcedVisible, isFolderHidden, filterHiddenSubtree, effectiveHiddenFolders, pinnedFolderSubtree, pinnedFolderAncestors,
  } = useFolderVisibility({
    folders, localSlots, filterHiddenFolders,
    // A dragged session needs every folder as a drop target, the empty ones too.
    hideEmptyFolders: hideEmptyFolders && activeDrag?.type !== 'session',
  })

  useStaleMoveWatcher({ foldersLoaded, localSlots, slotFolders, setStaleRecentlyMoved })

  // The drawn folder order: the mode's order, with unread folders first when the
  // person turned that on. While it is on, a sibling drag would be judged against
  // an order that is not the stored one, so reordering (and its hint) is off.
  const liveUnreadLatest = useMemo(
    () => (foldersUnreadFirst ? unreadFolderLatest(folders, localSlots, slotFolders, unreadSet) : null),
    [foldersUnreadFirst, folders, localSlots, slotFolders, unreadSet])
  // A chat turning unread must not re-sort the folders under the pointer, while
  // the pointer is over the list, a press inside it holds, or a dnd-kit / native
  // board-card drag runs: keep the snapshot taken when that began and pick up the
  // live one once it ends. A touch tap leaves the list before its click and a key
  // press may come with the pointer elsewhere, hence the press hold.
  // Turning the option on or off is never held back. The snapshot is what the
  // last commit drew, recorded after it commits, so a render React throws away
  // cannot move it.
  const unreadFrozen = listHovered || listPressed || dragFrozen || nativeSessionDrag !== null
  const drawnUnreadRef = useRef(liveUnreadLatest)
  const drawnUnread = drawnUnreadRef.current
  const unreadLatest = unreadFrozen && (drawnUnread === null) === (liveUnreadLatest === null) ? drawnUnread : liveUnreadLatest
  useEffect(() => { drawnUnreadRef.current = unreadLatest }, [unreadLatest])
  const folderCompare = useMemo(
    () => (unreadLatest ? unreadFirstComparator(folderModeCompare, unreadLatest) : folderModeCompare),
    [unreadLatest, folderModeCompare])
  const folderReorderable = folderModeReorderable && !foldersUnreadFirst
  const reorderHintShown = useCallback(() => { if (!foldersUnreadFirst) showFolderReorderHint() }, [foldersUnreadFirst, showFolderReorderHint])

  const {
    searchRanked, folderNameMatchIds,
  } = useSearchMatches({ slotFilter, slotSearchRanks, folders, isFolderHidden, scopeIds: searchScope.ids })

  // Is the search box in use? A query is an explicit request for a specific
  // session, so it wins over the browsing filters: the folder filter below, and
  // the tag filter and status chips inside the row model (`makeDimensions`), all
  // go inert while this is true. The chips stay set and the dock draws them
  // paused; clearing the search resumes them unchanged.
  const slotSearchActive = slotFilter.trim() !== ''
  // The folder filter goes inert while searching, in BOTH views: a query must
  // reach every match, so an unchecked folder can never become a search dead
  // end. Everything that consults the filter routes through this flag.
  const folderFilterActive = !slotSearchActive && filterHiddenFolders.size > 0

  // Layout-projection budget: every enrolled session row belongs to one
  // LayoutGroup, and Framer measures getBoundingClientRect for each enrolled
  // node on a commit. renderSessionRow therefore enrolls only the first
  // SIDEBAR_DISPLACEMENT_WINDOW paint positions; later rows stay ordinary
  // motion divs and snap. Reduced motion disables even that bounded window.
  // The shared live reader (not framer's useReducedMotion): the sidebar test
  // files mock framer-motion per-file, and the hook reads the media query
  // directly and re-renders on change.
  const reduceMotion = useReducedMotion()

  // The reveal's ways to drop the search and a row's folder hide (the hidden ancestor
  // chain, walked over the current folders). The tag and status clears are stable
  // owner callbacks. The folder scope narrows the list even with an empty box, so
  // dropping the search drops it too.
  const clearSearchScope = searchScopeState.clear
  const clearSearch = useCallback(() => { setSlotFilter(''); clearSearchScope() }, [clearSearchScope])
  const clearFolderHide = useCallback((folderId: string | undefined) => unhideFolderChain(folderId, folders),
    [unhideFolderChain, folders])
  // Per-machine groups (preview): a row a crew owns, or a local slot whose turns
  // run on it, leaves the Local lanes and renders under that crew's group, in the
  // same filtered order. The board keeps every row in its columns, so it groups
  // nothing.
  const shownCrewGroups = orderedColumns.length > 0 ? NO_CREW_GROUPS : crewGroups
  // The row model (./chat-sidebar/rows): which rows pass the filters, the one lane
  // order, the lanes' and folders' populations, the reveal registry and the chip
  // counts. Live sessions from connected remote instances are merged in ahead of the
  // filter and the sort, so a remote row is narrowed and ordered by exactly the same
  // rules as a local one, while local key-indexed state is read only after the
  // model's origin check. Rebuilt every render from the previous result: each
  // memoized output keeps its identity while the inputs it reads hold still; the
  // result, its `lanes`, `staleSplit` and `views` are fresh per build.
  // Read only while one of `OPEN_CHAT_CHIPS` is on, so a chat switch does not re-render the body otherwise.
  const chipOpenSlot = useRowStatusSelect([...OPEN_CHAT_CHIPS].some(key => activeFilters.has(key)) ? selectActiveSlot : selectNoSlot)
  const previousRowsRef = useRef<SidebarRows | null>(null)
  const sidebarRows = buildSidebarRows({
    rows: allRows,
    local: {
      folderOf: slotFolders, pinned, pinnedRank: drawnPinnedRank, unread: unreadSet, running: runningSet, recent: recentSet,
      searchRanks: searchRanked, manualRank, drawnIndex, openKey: chipOpenSlot ?? null, unreadFirst, unreadOpenKey: unreadSortOpenSlot ?? null,
    },
    filters: {
      tags: { resolved: activeTagIds, raw: filterTagIds },
      models: { passes: modelFilterPasses, active: activeModelKeys.size > 0 },
      creators: { passes: creatorFilterPasses, active: activeCreatorKeys.size > 0 },
      search: { text: slotFilter, folderMatches: folderNameMatchIds, scope: searchScope.ids },
      status: { active: activeFilters, hidden: hiddenFilters, paused: pausedFilters, recentWindowMs },
      folders: { hiddenSubtree: filterHiddenSubtree, pinnedSubtree: pinnedFolderSubtree, active: folderFilterActive },
    },
    clears: { tags: clearTagFilter, models: clearModelFilter, creators: clearCreators, search: clearSearch, status: clearAllFilters, folder: clearFolderHide, hides: clearHiddenFilters },
    crewGroups: shownCrewGroups,
    sortKey,
    clock: Date.now,
    frozen: dragFrozen,
  }, previousRowsRef.current)
  previousRowsRef.current = sidebarRows
  const creatorFilter = useMemo(() => ({
    rows: creatorFilterRows, activeRows: activeCreatorRows, counts: sidebarRows.creatorCounts, toggle: toggleCreator, clear: clearCreators,
  }), [creatorFilterRows, activeCreatorRows, sidebarRows.creatorCounts, toggleCreator, clearCreators])
  const { listNarrowed, pinnedExemptNarrowing, revealBlockingFilters, laneOrder, isRowFolderHidden, isRowStatusHidden } = sidebarRows
  // "Group by kind" (the filter menu's view option). Off while a search ranks the
  // list: the ranking is the answer, and splitting it would bury the best match.
  const kindSections = useMemo<KindSections | null>(
    // The roster the row tint reads (`rowAgents`, kept across a session switch),
    // so a kind-less crewmate chat does not drop to Normal while the switch
    // empties the scoped `installedAgents`.
    () => (groupByKind && !searchRanked ? { kindOf: makeKindOf(allLiveSlots as unknown as Slot[], rowAgents ?? installedAgents) } : null),
    [groupByKind, searchRanked, allLiveSlots, rowAgents, installedAgents],
  )
  // Caption shown at the top of the pinned band only when a filter that exempts
  // pinned rows narrows the list (the row model decides which ones) and the search
  // box is empty. Passed into scope so createListLanes can render it.
  const pinnedBandCaption = pinnedExemptNarrowing && !slotSearchActive
    ? i18nT('pages.chatSidebar.pinned_always_shown')
    : undefined
  // `laneSlots` is the Local lanes' rows: `filteredSlots` minus every row a crew
  // group holds. `shownCrewRows` is each crew group's rows, the folder hide applied.
  const {
    main: laneSlots, crew: shownCrewRows, crewRowCount: shownCrewRowCount,
    flat: flatSlots, ungrouped: ungroupedSlots, boardPeerCount,
  } = sidebarRows.lanes
  const filterCounts = sidebarRows.statusCounts
  const [collapsedCrews, toggleCrewCollapsed, expandCrew] = useCollapsedCrews()
  const [collapsedSpaces, toggleSpaceCollapsed, expandSpaces] = useCollapsedCrewSpaces()
  const enableCrew = useCallback((id: string) => setCrewEnabled(dispatch, id, true)
    .finally(() => { void queryClient.invalidateQueries({ queryKey: ['instances'] }) }), [dispatch, queryClient])
  const crewEnable = useCrewEnable(enableCrew, id => instancesList.find(i => i.id === id)?.name || id)

  const { hoverPinRef, heldDisplacedRef, releaseHoverPin, heldLane, onRootPointerOver } = useHoverHold({
    isPinned: searchRanked ? null : sidebarRows.isPinned,
  })

  /**
   * Is the conductor PIN on? Settings > Developer > Feature Previews, default
   * off (see `utils/previewFlags.ts`).
   *
   * It gates the pinned card, its accent bar and its tag -- the three things
   * that change the resting list -- and nothing else. Neither way to REACH the
   * conductor is gated on it: not the row's chat button, and not the same action
   * in the folder's two menus. Both are ingresses that move nothing on the list,
   * and holding them would leave a conducted folder with no way to the
   * conversation it is drawn around.
   */
  const folderConductorPin = usePreviewFlag(PREVIEW_FOLDER_CONDUCTOR)

  const { lineageAvailable } = useLineageAvailable({ allRows })
  // Which lane the sidebar is actually rendering (see `renderedLane`). The tag-column
  // board wins when columns exist — flat view does not replace it, it applies INSIDE
  // each column (folders skipped, the column's rows render flat). The conductor lane
  // is gated on `lineageAvailable` as well as the board, and the reason is the toggle:
  // it renders only when more than one lane is available, so with a persisted
  // conductor preference, no edges and no folders the cycle holds `tree` alone, the
  // button is not drawn at all, and an ungated lane would render a layout the user has
  // no control to leave. The folder filter applies to the flat lane and the tree, NOT
  // to the board.
  // Only once the server has answered (or failed): before the first reply the list
  // has no ranks or snippets yet, so the chosen lane stays, narrowed locally as it
  // always was, instead of a ranked lane that reads "0 matches" for a moment.
  const searchSent = slotFilter.trim().length >= SEARCH_MIN_CHARS
  const searchActive = searchSent && (slotSearch !== null || slotSearchFailed)
  const shownLane = renderedLane({ lane, boardColumns: orderedColumns.length, folders: folders.length, lineageAvailable, searching: searchActive })
  const boardLaneActive = shownLane === 'board' || shownLane === 'board-flat'
  const flatLaneActive = shownLane === 'flat'
  const conductorLaneActive = shownLane === 'conductor'
  // The search lane: a list lane drawn for an active query, in relevance order -- the
  // flat lane in place of the tree (see `renderedLane`), or the conductor lane, which
  // flattens itself for a query.
  const searchLaneActive = searchActive && (flatLaneActive || conductorLaneActive)
  // Whether the shown lane draws folder rows: the tree, and the board unless
  // flat view empties its columns of folders (`relevantFolders`). The flat lane
  // explodes chats out of their folders and the conductor lane nests by lineage.
  // A tree with no folders yet counts, because a folder row appears there the
  // moment one is created. Gates the menu's copy about dragging folders (the
  // reorder note) and the unfiled-placement checkbox row, which has no effect
  // where no folder is drawn. The folder order itself is read and offered in
  // every lane.
  const folderRowsDrawn = shownLane === 'tree' || shownLane === 'board'

  // Scroll memory for the session lane. Collapsing the sessions sidebar (or
  // closing the mobile drawer) UNMOUNTS ChatSidebar — OverlayDrawer gates its
  // children on `open` — so the lane remounted at the top and a user who had
  // scrolled deep into a long list was thrown back on every reopen. Anchored
  // on the top visible ROW rather than a pixel offset: rows are
  // `content-visibility: auto` with a 60px intrinsic placeholder, so a fresh
  // mount lays never-rendered rows out taller than rendered ones and the same
  // scrollTop lands on a different session. One entry per lane kind (flat and
  // tree keep independent positions); board columns are their own scrollers
  // and out of scope here. See useLaneScrollMemory.
  const laneScrollRef = useRef<HTMLDivElement | null>(null)
  // Row windowing (pages/chat/sessionRowWindow): the lane scroller is the
  // observer root, so the one callback ref feeds both the scroll memory's ref
  // object and the window. Stable, so React does not detach and re-attach it on
  // every commit.
  const laneRowWindow = useSessionRowWindowRoot()
  const setLaneRowWindowRoot = laneRowWindow.setRoot
  const setLaneScrollEl = useCallback((el: HTMLDivElement | null) => {
    laneScrollRef.current = el
    setLaneRowWindowRoot(el)
  }, [setLaneRowWindowRoot])
  const laneScrollMemory = useLaneScrollMemory(
    // The search lane remembers nothing: a search neither lands on a lane's
    // remembered row nor moves it, so clearing the query restores the lane the
    // person was browsing at the row they left.
    boardLaneActive || searchLaneActive ? null : `chat-sidebar-lane:${conductorLaneActive ? 'conductor' : flatLaneActive ? 'flat' : 'tree'}`,
    laneScrollRef,
  )
  // Each query opens at the top, where its best match and the count line are. The
  // lane element stays mounted across queries, so its scroll would carry over.
  const searchQuery = slotFilter.trim()
  useEffect(() => {
    if (searchLaneActive && laneScrollRef.current) laneScrollRef.current.scrollTop = 0
  }, [searchLaneActive, searchQuery])
  // What a search-lane row shows: its snippet and its folder (./chat-sidebar/searchHits).
  const searchSnippets = slotSearch?.snippets
  const searchMarks = slotSearch?.marks
  const searchRelated = slotSearch?.related
  const searchView = useMemo(() => (searchLaneActive
    ? makeSidebarSearchView(slotFilter, searchSnippets, slotFolders,
      new Map(orderFoldersWithPaths(folders, folderSortMode).map(o => [o.folder.id, typeof o.path === 'string' ? o.path : folderNameText(o.folder)])),
      searchMarks, searchRelated)
    : null), [searchLaneActive, slotFilter, searchSnippets, searchMarks, slotFolders, folders, folderSortMode, searchRelated])

  useHoverPinLiveness({ hoverPinRef, releaseHoverPin, filteredSlots: laneSlots, boardLaneActive, flatLaneActive, conductorLaneActive, orderedColumns })

  useStaleNarrowBridge({ listNarrowed, filteredSlots: laneSlots, staleCollapseMs, sortKey, isStaleExempt, setStaleExpanded, slotFolders })
  // Reduced motion disables every row. Otherwise renderSessionRow enrolls only
  // the first SIDEBAR_DISPLACEMENT_WINDOW paint positions in layout projection,
  // bounding Framer's measurement set without a total-list-size cliff.
  // `rowAnimEnabled` itself is derived below the pinned-header hold, which
  // also turns it off (see `instantCloseId`).

  const {
    isFolderFilteredOut, revealedContainers, toggleReveal, hiddenByContainer, allHiddenFolders,
    hiddenFolderCount,
  } = useFolderFilterReveal({ folderFilterActive, effectiveHiddenFolders, folders, isFolderHidden, folderCompare: folderModeCompare, boardFoldersDrawn: shownLane === 'board' })
  const {
    citedCreatorExists, conductorRows, conductorMatching, lineage, conductorExpanded, toggleConductorExpanded,
    expandConductorAncestors, openConductor,
  } = useConductorLane({ conductorLaneActive, allRows, allLiveSlots, isRowFolderHidden, isRowStatusHidden, laneOrder, flatSlots })
  // Reveal opens the crew group holding the target, then the lane's own ancestors.
  // Looked up in `allRows`: the reveal may be clearing the filter that hides it.
  const expandRevealAncestors = useCallback((identity: string) => {
    const row = allRows.find(s => sessionRowIdentity(s) === identity)
    const crew = row ? crewOf(row) : undefined
    if (crew && shownCrewRows.has(crew)) {
      expandCrew(crew)
      // And the crew's own spaces above the row, so the reveal lands on it.
      const folders = shownCrewGroups.find(g => g.id === crew)?.folders ?? []
      expandSpaces(...crewSpaceChain(crew, folders, row?.peer_folder_id))
    }
    expandConductorAncestors(identity)
    // The folder view folds a Slack code channel conductor's workers under its
    // row: a reveal aimed at one of them opens that fold (codeChannelCrew.ts).
    const cited = row && !isPeerRow(row) ? creatorParent(row.parent)?.key : undefined
    const creator = cited ? allRows.find(s => !isPeerRow(s) && s.key === cited && s.code_channel
      // The fold only holds workers filed beside their conductor, as the fold
      // itself resolves folders.
      && (slotFolders[s.key] ?? '') === (slotFolders[row!.key] ?? '')) : undefined
    if (creator) openConductor(sessionRowIdentity(creator))
  }, [allRows, shownCrewRows, shownCrewGroups, expandCrew, expandSpaces, expandConductorAncestors, openConductor, slotFolders])

  const {
    availableLanes, nextLane, laneSwitchLabel, cycleLane,
  } = useLaneCycle({ lineageAvailable, boardLaneActive, folders, lane, setLanePersisted })

  const sidebarRootRef = useRef<HTMLDivElement>(null)
  // A list made inert while focus sat inside it would strand that focus on a
  // hidden control: hand it to the chat composer, or release it to the page.
  // When the list is usable again, focus goes back to that control unless the
  // person has moved it somewhere else, or typed or clicked, in the meantime:
  // a draft they are writing keeps its focus.
  useEffect(() => {
    if (!listSqueezed) return
    const active = document.activeElement
    if (!(active instanceof HTMLElement) || !sidebarRootRef.current?.contains(active)) return
    const composer = queryComposer()
    if (composer) focusComposerElement(composer)
    else active.blur()
    const handedTo = document.activeElement
    let used = false
    const markUsed = () => { used = true }
    document.addEventListener('input', markUsed, true)
    document.addEventListener('pointerdown', markUsed, true)
    return () => {
      document.removeEventListener('input', markUsed, true)
      document.removeEventListener('pointerdown', markUsed, true)
      const now = document.activeElement
      if (!used && (now === handedTo || now === document.body || now === null) && active.isConnected) active.focus()
    }
  }, [listSqueezed])
  // Scroll peek (list lanes of a sidebar with a chat beside it); see
  // chat-sidebar/scrollPeek. Desktop-only by design (the
  // narrow-viewport-required exemption): the peek draws a clipped title in
  // full past the sidebar's edge, over the chat beside it. A host that fills
  // its pane (the phone drawer, the sessions embed) has no chat beside it and
  // no room right of the pane, so `fillsHost` turns the peek off; there the
  // row's `title` attribute and the rename box stay the path to the full
  // string. The board lane has no list rows to peek.
  const peekTitles = useSidebarScrollPeek({
    enabled: fullTitlesOnScroll && !fillsHost && !boardLaneActive,
    rootRef: sidebarRootRef,
    laneRef: laneScrollRef,
  })
  const { digitModifierHeld, shortcutDigitByKey } = useShortcutOrder({ sidebarRootRef, dispatch, localSlots })

  const {
    folderFilterRows,
  } = useFolderFilterRows({ folderTree: sidebarRows.folderTree, folders, folderCompare: folderModeCompare, filterHiddenFolders, filterHiddenSubtree, pinnedFolderSubtree, pinnedFolderAncestors })

  const {
    createFolderMutation, deleteFolderMutation, updateFolderMutation, toggleCollapse, collapseAllFolders,
  } = useFolderMutations({ queryClient, setFolderActionError, setFolderOfflineNotice, folders, connected })
  // The list view's toggle. Its folder headers are sticky, so a collapse also
  // moves the lane to keep a pinned header where it is painted, in the commit
  // that hides the body (see stickyCollapse.ts); `from` is the pressed control,
  // inside the folder block.
  const { armHold, disarm: disarmHold, instantCloseId } = useHoldPinnedHeaderOnCollapse(laneScrollRef, folders)
  // A collapse from a pinned header takes the reduced-motion path for its one
  // commit (`instantCloseId`, see stickyCollapse.ts).
  const rowAnimEnabled = !reduceMotion && instantCloseId === null
  // The lane's first population moves rows without animating them, until they
  // have painted (see rowAnimSettle.ts). A separate flag, not a term of
  // `rowAnimEnabled`: Framer reads a row's layout props once, when it mounts.
  // `slotsGeneration` counts slot lists applied since page load and, unlike
  // `slotsLoaded`, a socket (re)connect does not reset it, so an empty gateway
  // whose list already landed is not waited on forever.
  const slotListLanded = useAppSelector(s => (s.dashboard.slotsGeneration ?? 0) > 0)
  const rowAnimSettled = useRowAnimSettled((slotsLoaded || slotListLanded) && (foldersLoaded || foldersFailed) && tagColumnsSettled)

  const { clearBoardCollapse, boardFolderCollapsed, toggleColumnCollapse } = useBoardFolderCollapse()

  // ── Folder drag-to-reorder ──
  // Mouse and touch are split on purpose; the split and its WebKit reasoning
  // live in the shared hook. 5px of mouse travel is this list's own choice -
  // rows are tightly packed and a click only selects, so the threshold can sit
  // lower than the Apps nav rail's. `keyboard` is on because this IS a sortable
  // ring, so the sortable coordinate getter has somewhere to move.
  const dndSensors = useDndSensors({ distance: 5, keyboard: true })
  // The derived lane a session card hovers right now. Such a lane refuses the
  // drop, and its header's hover title is out of sight mid-drag, so the lane
  // says why in a visible line instead. It shows only while `nativeSessionDrag`
  // is set, so the card drag's own end hides it; a new drag starts it clean.
  const [derivedHintCol, setDerivedHintCol] = useState<string | null>(null)
  const startBoardCardDrag = useCallback((key: string) => {
    setDerivedHintCol(null)
    startNativeSessionDrag(key)
  }, [startNativeSessionDrag])
  const {
    reorderFolders, moveFolderTo,
  } = useFolderDropOps({ folderReorderable, queryClient, setFolderActionError, setFolderOfflineNotice, updateFolderMutation, connected })
  const { folderSubtrees, expandFolderAncestors } = useFolderTree({ folders, updateFolderMutation, clearBoardCollapse })

  const {
    revealFlash,
  } = useSidebarReveal({ sidebarRootRef, rowsWithheld: boardColumnsLoading, dispatch, localSlots, revealBlockingFilters, staleCollapseMs, sortKey, isStaleExempt, slotFolders, setStaleExpanded, expandFolderAncestors, expandConductorAncestors: expandRevealAncestors, folders: allFolders, drawnFolders: folders, foldersSettled, clearSearch, setFilterHiddenFolders, setRevealForcedVisible, setFlatView, hideEmptyFolders })
  const renameCommit = useCallback((id: string, name: string): boolean => {
    // Re-checked here, not only where the editor opens: the gateway can drop
    // while an editor is open. Keep the editor and its draft, and say why,
    // instead of firing a PATCH whose rollback would discard the typed name.
    // Returns false when the commit is refused (editor stays open); callers
    // skip the focus-restore rAF so keyboard focus stays in the input.
    if (!connected) {
      setFolderOfflineNotice(i18nT('utils.offline.gateway_offline_reconnect', { action: i18nT('utils.offline.rename_folders') }))
      return false
    }
    const trimmed = name.trim()
    if (trimmed) {
      setFolderRenameAnnouncement('')
      updateFolderMutation.mutate({ id, body: { name: trimmed }, onCommitted: () => setFolderRenameAnnouncement(i18nT('pages.chatSidebar.folder_renamed_to', { name: trimmed })) })
    }
    setEditingId(null)
    return true
  }, [updateFolderMutation, setEditingId, connected, setFolderOfflineNotice, setFolderRenameAnnouncement])
  const {
    dragMove, undoDragMove, undoBar, folderMove, undoFolderMove, folderUndoBar, moveByDrag, moveFolderByDrag,
    dismissMoves,
  } = useSidebarMoveUndo({ localSlots, folders, moveFolderTo, queryClient })
  // The "Sorted by hand" offer shares the move bars' slot: at most one offer,
  // and one ⌘Z listener, at a time. Each side retires the other when it arms.
  const manualSortOfferId = manualSortOffer?.id
  useEffect(() => { if (manualSortOfferId !== undefined) dismissMoves() }, [manualSortOfferId, dismissMoves])
  const moveOfferId = dragMove?.id ?? folderMove?.id
  useEffect(() => { if (moveOfferId !== undefined) dismissManualSort() }, [moveOfferId, dismissManualSort])
  // Surface-agnostic session actions (duplicate/read/pin/copy/move/close) shared
  // by all three row menus AND the row's non-menu buttons (Duplicate/Close) so
  // each behaviour has one definition. Rename + Tags stay local (they drive this
  // component's inline-edit + tag-popover state).
  const sessionActions = useSessionActions(mode, { onOpened: onSelectSlot })
  const closeRefused = useAppSelector(selectCloseNotice)
  const { forkError: duplicateError, clearForkError: clearDuplicateError } = sessionActions
  // Which sessions are currently open in a popped-out window (shared singleton).
  const { poppedOut } = useChatPopouts()
  // "Group by kind" in a list lane: no manual-order moves for unpinned rows (see
  // `RowShell.manualReorderOff`). The tag board does not group, so it keeps them.
  const manualReorderOff = kindSections !== null && !boardLaneActive
  // The rows' drop targets and Alt+Arrow are off then; the move itself refuses too,
  // so no path that reaches it (a drop resolved before the frame that disabled the
  // targets) writes an order the sections do not draw.
  const reorderManualShown = useCallback((activeKey: string, overKey: string) => {
    if (!manualReorderOff) reorderManual(activeKey, overKey)
  }, [manualReorderOff, reorderManual])
  // A session dragged onto the open chat must not reference that chat itself: the
  // drop zone reads the open session while a session drag is in flight, and the
  // drop re-decides from the store at drop time.
  const dragOpenSlot = useRowStatusSelect(activeDrag?.type === 'session' ? selectActiveSlot : selectNoSlot)
  const rowStatusStore = useContext(RowStatusContext)
  const readOpenSlot = useCallback(() => rowStatusStore.get().activeSlot, [rowStatusStore])
  const { pin: pinSession } = sessionActions
  const pinByDrop = useCallback((key: string, overKey: string, place: 'before' | 'after') => {
    pinAtDrop(key, overKey, place, pinSession)
  }, [pinAtDrop, pinSession])
  const {
    handleSidebarDragStart, reportDndActive, handleSidebarDragEnd, handleSidebarDragCancel,
    handleSidebarDragOver,
  } = useSidebarDragHandlers({ releaseHoverPin, setDragFrozen, hideFolderReorderHint, setActiveDrag, activeDrag, dragFrozen, folderReorderable, folderSortRead, showFolderReorderHint: reorderHintShown, moveFolderByDrag, reorderFolders, searchRanked, pinned, reorderPinned: reorderPinnedShown, pinByDrop, reorderManual: reorderManualShown, localSlots, readOpenSlot, onDropSessionRef, moveByDrag, folders, boardFolderCollapsed, updateFolderMutation, clearBoardCollapse })
  const {
    folderCreateError, setFolderCreateError, createChatInFolder, refuseCreateOffline,
  } = useFolderChatCreate({ folders, mode, dispatch, dropSlotMutation, onOpenSlotInNewTab, onSelectSlot, updateFolderMutation, clearBoardCollapse, connected, setFolderOfflineNotice })

  const {
    remoteCrewChatPreview,
    createChatMutation, createRemoteChatMutation, createEphemeralChatMutation, createAppSessionMutation,
    createFavoriteChatMutation,
  } = useSessionCreate({ setNewChatError, setNewChatNotice, dispatch, mode, onOpenSlotInNewTab, onSelectSlot, setRemoteCrewError, setNewChatMenuOpen, onOpenPeerSession })
  // A conductor-lane member anchor opens on the Members page (see renderSessionRow).
  const navigate = useNavigate()

  // Session colors
  const { paletteColors, boost, boostFor, colorMode } = useSessionPalette()

  const {
    startsAutomaticSection, reorderPinnedByKeyboard,
  } = usePinnedKeyboardReorder({ searchRanked, isPinned: sidebarRows.isPinned, pinnedOrder: drawnPinnedOrder, sortKey, slotFolders, reorderPinned: reorderPinnedShown, releaseHoverPin })
  const reorderManualByKeyboard = useManualKeyboardReorder({ searchRanked, drawnOrder, slotFolders, reorderManual: reorderManualShown })

  // A row whose session belongs to another page (a crew member's own DM thread,
  // admitted to the conductor lane as a creator anchor) opens where it lives. Read
  // through a ref so the row actions stay ONE stable object across route changes.
  const navigateRef = useRef(navigate)
  navigateRef.current = navigate
  const openElsewhere = useCallback((path: string) => { navigateRef.current(path) }, [])
  // The caller's source-reveal handler is rebuilt whenever its own inputs move,
  // and a new identity here would rebuild `rowActions` and re-render every row.
  // Rows only ever CALL it, so they get a stable forwarder to the latest one;
  // an absent handler stays undefined, which the chips read as "cannot reveal".
  const { onOpenSource: stableOpenSource } = useStableCallbackProps({ onOpenSource })
  // What every session row can do, built once: the row's memo compares this one
  // reference, so none of these may take a new identity per render.
  const rowActions = useMemo(() => ({
    renameInputRef, onRenameStart, onRenameChange, onRenameCommit, onRenameCancel, onAutoTitle, slotRenameEnterRef,
    renameOfflineSlot, renameOfflineScope,
    onDuplicate: sessionActions.duplicate, onCloseSession: sessionActions.close,
    onMenuCloseAutoFocus, onSelectSlot, onOpenSlotInNewTab, onOpenSource: stableOpenSource,
    onOpenPeerSession: openPeerSession,
    onNativeDragStart: startBoardCardDrag, onNativeDragEnd: endNativeSessionDrag,
    onPinnedKeyboardReorder: reorderPinnedByKeyboard, onManualKeyboardReorder: reorderManualByKeyboard,
    openElsewhere, toggleConductor: toggleConductorExpanded,
    onDropSessionRef,
  }), [
    renameInputRef, onRenameStart, onRenameChange, onRenameCommit, onRenameCancel, onAutoTitle, slotRenameEnterRef,
    renameOfflineSlot, renameOfflineScope,
    sessionActions.duplicate, sessionActions.close, onMenuCloseAutoFocus, onSelectSlot, onOpenSlotInNewTab,
    stableOpenSource, openPeerSession, startBoardCardDrag, endNativeSessionDrag, reorderPinnedByKeyboard,
    reorderManualByKeyboard, openElsewhere, toggleConductorExpanded,
    onDropSessionRef,
  ])
  // The values every row shows the same way, ONE object per change of any of them:
  // each view holds it by reference, so it re-renders every row exactly when one of
  // these moves. The drag members are reduced to primitives first, so a drag-over
  // that rebuilds `activeDrag` with the same session leaves the rows alone.
  const dragInFlight = !!activeDrag
  const activeDraggedKey = activeDrag?.type === 'session' ? activeDrag.id : null
  const activeDraggedPinnedIndex = activeDraggedKey !== null ? (drawnPinnedRank.get(activeDraggedKey) ?? -1) : -1
  const activeDraggedDrawnIndex = activeDraggedKey !== null ? (drawnIndex.get(activeDraggedKey) ?? -1) : -1
  const manualSort = sortKey === 'manual'
  const tintAgents = rowAgents ?? installedAgents
  const memoryRows = rowChoices ?? NO_MEMORY_ROWS
  // A live guide step pointing at a row control (`sessions.row-menu`, or a
  // `ui.find` whose opener is it) needs the open row's actions shown with no
  // pointer on the row. Only a step GuideLayer draws here counts (owned by this
  // tab, entered). Read once here so rows re-render only when it flips.
  const guideView = useGuide()?.view
  const guideOnRowControl = guideStepOnRowControl(guideView?.ownedHere && !guideView.needsEnter ? guideView.step : null, compactSessionCards)
  const rowShell: RowShell = useMemo(() => ({
    connected, gatewayConnecting, mode, defaultAgent, installedAgents: tintAgents, memoryRows, tagById, paletteColors, boost, boostFor, colorMode, recentTintCount, showUnreadDot, expandLinkedItems, compactSessionCards,
    // A session row on any touch screen (an iPad too) gets the single ⋯ menu,
    // not the overlay cluster.
    isMobile: isMobile || isTouchDevice,
    dragInFlight, activeDraggedKey, activeDraggedPinnedIndex, activeDraggedDrawnIndex, manualSort, manualReorderOff, guideOnRowControl,
  }), [
    connected, gatewayConnecting, mode, defaultAgent, tintAgents, memoryRows, tagById, paletteColors, boost, boostFor, colorMode, recentTintCount, showUnreadDot, expandLinkedItems, compactSessionCards,
    isMobile, isTouchDevice, dragInFlight, activeDraggedKey, activeDraggedPinnedIndex, activeDraggedDrawnIndex,
    manualSort, manualReorderOff, guideOnRowControl,
  ])
  // What this render shows rows with. The row model reads the local-only members
  // for a local row alone. The open row's highlight, its dividers and its
  // never-stub hold are the rows' own reads of the row-status store.
  const rowScene: RowScene = {
    crewWindow, shell: rowShell,
    local: {
      recentRank, subagentCounts, subagentApprovalCounts, poppedOut,
      digits: digitModifierHeld ? shortcutDigitByKey : null,
      renaming: { key: renamingSlot, scope: renameScope, value: renameValue },
      revealFlash, nativeDragKey: nativeSessionDrag,
    },
    drag: activeDrag,
  }
  const rowViews = sidebarRows.views(rowScene)
  // A code-channel worker that is the open session never folds under its
  // conductor. The list reads the open session only among those workers.
  const crewWorkers = useMemo(() => [...codeChannelCrews(allRows).values()].flat(), [allRows])
  const openCrewWorker = useActiveRowAmong(crewWorkers)
  const keepCrewWorkerShown = useCallback((w: Slot) => pinned.has(w.key)
    || (openCrewWorker !== null && sessionRowIdentity(w) === sessionRowIdentity(openCrewWorker)), [openCrewWorker, pinned])

  const {
    rootFolders, visibleRootFolders, rootFolderIds,
  } = useRootFolderLanes({ folders, folderCompare, isFolderHidden, isFolderFilteredOut })

  // The Older Sessions pane's guide scope (`open:chat.older-sessions`).
  useGuideDisclosureScope('chat.older-sessions', historyOpen)

  // The destructive-action confirmations the render owners call. Each asks
  // through the in-app dialog (`askAppConfirm`), never the browser's native
  // confirm(): in the desktop app that one can leave the window unable to take
  // input once it closes. A long sentence goes in `body`, which wraps; the
  // title is one line and truncates.
  const deleteFolderWithConfirm = (folder: ChatFolder) => {
    void askAppConfirm({
      title: i18nT('pages.chatSidebar.delete_folder'),
      body: i18nT('pages.chatSidebar.delete_folder_confirm', { name: folder.name }),
      confirmLabel: i18nT('pages.chatSidebar.delete_folder'),
    }).then(ok => { if (ok) deleteFolderMutation.mutate(folder.id) })
  }
  const deleteColumnWithConfirm = (columnId: string) => {
    void askAppConfirm({
      title: i18nT('pages.chatSidebar.delete_this_column'),
      body: i18nT('pages.chatSidebar.delete_column_body'),
      confirmLabel: i18nT('pages.chatSidebar.delete_column'),
    }).then(ok => { if (ok) deleteColumnMutation.mutate(columnId) })
  }
  const clearSessionsHeld = useOwnerOnlyAction('sessions.clear')
  const clearClosedSessionsWithConfirm = async () => {
    const ok = await askAppConfirm({
      title: i18nT('pages.chatSidebar.clear'),
      body: i18nT('pages.chatSidebar.clear_closed_sessions_active_tabs_and_pinned_ses'),
      confirmLabel: i18nT('pages.chatSidebar.clear'),
    })
    // The link can drop while the confirm is open: a delete sent then would
    // fail against the unreachable gateway.
    if (ok && !readsOfflineNow(store.getState().dashboard)) {
      const action = await dispatch(clearHistorySessions())
      if (clearHistorySessions.fulfilled.match(action)) historyOlder.reset()
      dispatch(fetchHistory(false))
    }
  }
  const deleteHeld = useOwnerOnlyAction('session.delete')
  const mayDeleteHistorySession = (session: HistoryItem) => {
    const creator = session.attribution?.creator
    return !deleteHeld || (!!creator && !isUnknownPrincipal(creator) && creatorView.viewerIds.has(creator.id))
  }
  const deleteHistorySessionWithConfirm = (key: string) => {
    // A delete releases the jobs this chat owns (they keep running, ownerless).
    const jobs = jobsLine(reportingJobNames(key), 'delete')
    void askAppConfirm({
      title: i18nT('pages.chatSidebar.delete_history_session'),
      body: jobs
        ? <div className="flex flex-col gap-2"><p className="m-0">{i18nT('pages.chatSidebar.are_you_sure_you_want_to_delete_this_history_ses')}</p><p className="m-0">{jobs}</p></div>
        : i18nT('pages.chatSidebar.are_you_sure_you_want_to_delete_this_history_ses'),
      confirmLabel: i18nT('pages.chatSidebar.delete_history_session'),
    }).then(async ok => {
      if (!ok || readsOfflineNow(store.getState().dashboard)) return
      const action = await dispatch(deleteHistorySession(key))
      if (deleteHistorySession.fulfilled.match(action)) historyOlder.drop(key)
    })
  }

  // Above the search lane's rows: the match count (every row drawn, crew groups
  // included), "Clear filters" while a filter narrows the list (the query stays), and
  // why the list may be short. The folder filter is not among them: it is inert
  // while the box holds text.
  // Then the folders the query named, which the lane draws no blocks for.
  const searchHeader = searchLaneActive ? (
    <>
      <SearchResultsHeader
        count={flatSlots.length + shownCrewRowCount}
        filtersOn={sidebarRows.filtersNarrowing}
        onClearFilters={() => { clearAllFilters(); clearHiddenFilters(); clearTagFilter(); clearModelFilter(); clearCreators() }}
        failed={slotSearchFailed}
        scan={slotSearch?.scan ?? null}
        scope={searchScope}
        semantic={slotSearch?.semantic ?? null}
      />
      <SearchFolderHits
        folders={folders} sortMode={folderSortMode} query={slotFilter} matchIds={folderNameMatchIds} isFolderHidden={isFolderHidden}
        // Every drawn result, crew-group rows included; `folderOf` refuses peer rows.
        rows={sidebarRows.filteredSlots} folderOf={sidebarRows.folderOf}
        onOpen={id => { setSlotFilter(''); dispatch(requestFolderReveal(id)) }}
      />
    </>
  ) : null

  // Everything the render owners draw from, built after the last hook call. The
  // factories run once per render, so the row stamps belong to this pass.
  const scope: SidebarScope = { searchHeader, searchLaneActive, activeDrag, activeFilters, activeModelKeys, activeModelRows, dragOpenSlot,
    activeTagIds, activeTagNames, addColumnAfterMutation, allHiddenFolders, armHold, attachStripEdges,
    autoTitleError, availableLanes, boardColumnsLoading, boardError, boardFolderCollapsed, boardLaneActive, boardPeerCount,
    broadcastOpen, bulkModel, changeRecentUnit, citedCreatorExists, cleanupOpen,
    clearClosedSessionsWithConfirm, clearSessionsHeld, clearHiddenFilters, clearModelFilter, clearTagFilter, closeColumnPopover,
    closeRefused, collapseAllFolders, collapsedCrews, collapsedHistoryGroups, collapsedSpaces, collapsible, columnEditId,
    columnMatches, columnPopoverImeLatch, columnPopoverRef, columnsError, columnsFailed, columnsReady, commitRecentAmount, creatorFilter,
    conductorExpanded, conductorMatching, conductorRows, conductorView, connected, gatewayConnecting, createChatInFolder,
    createAppSessionMutation, createChatMutation, createEphemeralChatMutation, createFavoriteChatMutation, createFolderMutation, createRemoteChatMutation,
    creatingSlot, crewEnable, cycleLane, defaultAgent, deleteColumnWithConfirm,
    deleteFolderWithConfirm, deleteHistorySessionWithConfirm, mayDeleteHistorySession, derivedHintCol, disarmHold, dismissSortError, dismissUnfiledAboveFoldersError, dispatch,
    dndSensors, dropSlotMutation, editingId, editName, editScope, filterCounts, filterHiddenFolders,
    filterSortOpen, filtersPaused, pausedFilters, flatLaneActive, flatSlots, flatView, folderActionError, folderCleanupOpen, folderOfflineNotice,
    folderCompare, folderConductorPin, countSubfolderContents, folderCreateError, folderDragWithheld, folderEditInputRef, folderCancelEscapeRef,
    folderFilterRows, folderModeCompare, folderNameMatchIds, folderReorderable, folderReorderHint, folderReorderHintRef,
    folderRowsDrawn, folders, allFolders, foldersError, foldersFailed, folderSortMode, folderSortMut, folderSortRead,
    foldersShelved, foldersUnreadFirst, groupByKind, kindSections, toggleGroupByKind, folderSubtrees, foldersHoldingSessions, foldersWithActiveSubtree, pinnedFolderSubtree, pinnedFolderAncestors, handleSidebarDragCancel, handleSidebarDragEnd,
    handleSidebarDragOver, handleSidebarDragStart, hasRemoteExecutedRow, heldDisplacedRef, heldLane,
    hiddenByContainer, hiddenFilters, hiddenFolderCount, hideEmptyFolderBody, hideEmptyFolders, history, historyDragging,
    historyFilter, historyHasMore, historyHeight, historyOpen, historyResize, historySearchFailed, historySearchResults,
    historySearchScan, historySearchSemantic, historyOlder, hoverPinRef, ime, installedAgents, instanceSessions, instantCloseId, isFolderFilteredOut,
    isFolderHidden, isMobile, isStaleExempt, keepCrewWorkerShown, lane, laneRowWindow, laneScrollMemory, laneSlots,
    laneSwitchLabel, lineage, listNarrowed, localSlots, missingLanes, modelFilterInverted, modelFilterRows,
    moveByDrag, moveFolderTo, nativeSessionDrag, navigate, newChatError, newChatNotice, newChatMenuOpen, nextLane, prStatusRefreshError,
    onDropSessionRef, onShowSessionInPane, onMenuCloseAutoFocus, onOpenSlotInNewTab, onSelectSlot,
    openHistoryPane, openHitSlot, openingSlot, orderedColumns, paintedSidebarWidth, pinned, pinnedBandCaption, pinnedOrderError, popoverPos, queryClient, rawColumns,
    recentAmountDraft, recentUnitDraft, recentWindowMs, refetchColumns, refetchFolders, refetchTags,
    remoteCrewChatPreview, remoteCrewError, remoteCrewErrorId, remoteSessionsError, renameCommit,
    renameError, reorderColumnsMutation, reportDndActive, restorePreBoardWidth, resumeAll, revealedContainers,
    revealFlash, rootFolderIds, rootFolders, rowActions, rowAnimEnabled, rowMotionHeld: !rowAnimSettled, rowViews, searchRanked, seedError, seedErrorReport,
    seedStateLanesMutation, selectInstance, selectRecentPreset, sessionCleanup, setAllFiltersPaused, toggleFilterPaused,
    setAutoTitleError, setBoardError, setCleanupOpen, setCollapsedHistoryGroups, setColumnEditId,
    setDerivedHintCol, setEditingId, setEditName, setEditScope, setFilterSortOpen, setFlatView,
    setFolderActionError, setFolderCleanupOpen, setFolderCleanupRoot, setFolderCloseAllRoot, setFolderOfflineNotice, refuseCreateOffline, setFolderCreateError, setFolderModal, setFoldersShelved,
    setHistoryFilter, setHistoryOpen, setLaneScrollEl, setBroadcastOpen, setManageTagsOpen, setModelFilterExcluded,
    setNewChatError, setNewChatNotice, setNewChatMenuOpen, setPinnedOrderError, setPrStatusRefreshError, setRecentAmountDraft, setRemoteCrewError, setRenameError,
    setSeedError, setSlotFilter, setSortKey: pickSort, setStaleCollapseMs, setStaleExpanded, setToggleSaveFailed,
    manualOrderError, setManualOrderError,
    showAllFolders, shownCrewGroups, shownCrewRowCount, shownCrewRows, sidebarRows, slotFilter, slotFolders, slotListLoading, slotSearchActive,
    sortError, sortKey, staleCollapseMs, staleExpanded, startsAutomaticSection, staticRows, stripEdges,
    subagentApprovalCounts, suppressMenuRestore, tagById, tagColumnsEnabled, tagFilterRows, tagsData,
    tagsQueryFailed, tintAgents, toggleCollapse, toggleColumnCollapse, toggleCrewCollapsed, toggleFilter,
    toggleFolderFilter, toggleFoldersShelved, toggleFoldersUnreadFirst, toggleHideFilter, toggleModelFilter, toggleReveal,
    toggleSaveFailed, toggleSpaceCollapsed, toggleTagFilter, toggleUnfiledAboveFolders, unfiledAboveFolders, unfiledAboveFoldersError, ungroupedSlots, unreadSet, updateColumnMutation,
    updateFolderMutation, visibleRootFolders, warmCrews, searchScope }
  const searchDock = renderSearchDock(scope)
  const laneRows = createLaneRows(scope)
  const folderBlocks = createFolderBlocks({ ...scope, ...laneRows })
  const lanes = createListLanes({ ...scope, ...laneRows, ...folderBlocks })
  const board = createBoardLane({ ...scope, ...laneRows, ...folderBlocks })

  return (
    <SharedCrewBylineContext.Provider value={creatorView.bylines}>
    {/* stable theming hook 'sidebar' — see website/docs/theming-contract.md
        The region is the session picker a guide's "choose the session" step
        points at (`sessions.list`): both layouts draw their rows inside it. */}
    <>
      <span className="sr-only" role="status" aria-live="polite" aria-atomic="true" data-testid="slot-rename-status">{renameAnnouncement}</span>
      <span className="sr-only" role="status" aria-live="polite" aria-atomic="true" data-testid="folder-rename-status">{folderRenameAnnouncement}</span>
      <div role="region" aria-label={i18nT('pages.chatSidebar.sessions')} {...uiLocation('sessions.list', sidebarRootRef)} data-row-anim={rowAnimSettled ? 'settled' : 'holding'} onPointerOver={onRootPointerOver} onPointerEnter={() => { pointerInListRef.current = true; if (holdUnreadOrder) setListHovered(true) }} onPointerLeave={e => { pointerInListRef.current = false; releaseHoverPin(); if (holdUnreadOrder || listHovered) setListHovered(false); if (listPressed && e.pointerType !== 'touch') setListPressed(false) }} onPointerDownCapture={e => { if (e.pointerType === 'touch') pressListInside(e) }} onKeyDownCapture={pressListInside} className={`${LIST_SHELL_CLS} flex flex-col shrink-0 relative h-full`} style={rootStyle} {...(listSqueezed ? SQUEEZED_LIST_PROPS : {})}>
      {/* Scroll peek: full titles in a floating, click-through layer. The
          card itself keeps `sidebarWidth`. */}
      <ScrollPeekLayer titles={peekTitles} />
      {/* Hovering a needs-me row opens its recap, asks and quick reply beside it (desktop pointer only). */}
      {needsMeHoverCard && <NeedsMeHoverLayer rootRef={sidebarRootRef} />}
      {/* Outside the row list on purpose: a notice under a row adds a line every session
          pays for in above-fold density (AUTOSDE session-row-fixed-height). */}
      {duplicateError ? (
        <ErrorNotice
          message={duplicateError.message}
          report={duplicateError.report}
          variant="inline"
          askAgent
          onDismiss={clearDuplicateError}
          testId={`sidebar-duplicate-error-${duplicateError.slotKey}`}
          className="mx-1 mt-1 mb-0 min-w-0 flex-wrap shrink-0"
          messageClassName="min-w-0 break-words"
        />
      ) : null}
      {/* Drag handle — the shared column grip (components/ResizeHandle), so
          this edge looks and behaves exactly like the Crew Members roster's and
          the app workspaces'. Positioned absolutely on the card's right border
          (the default is an in-flow flex sibling); `inset` is the card's
          rounded-xl radius so the accent bar spans exactly the straight
          segment of the border. `sidebar-resize-handle` stays as the hook the
          mobile overlay and the split-pane host use to hide it. */}
      {!foldLocked && (
      <ResizeHandle
        handleProps={sidebarResize}
        label={i18nT('pages.chatSidebar.resize_sidebar')}
        onNudge={nudgeSidebar}
        value={paintedSidebarWidth}
        min={SIDEBAR_MIN}
        max={sidebarMax}
        inset={12}
        // z-40: above the floating search dock (ListDock, z-30). Once a filter
        // chip or a notice mounts, the dock's opaque shelf spans the card's full
        // width, and at z-10 it took the inner half of the grip's 6px strip.
        className="sidebar-resize-handle absolute top-0 -right-[3px] h-full z-40"
      />
      )}

      {/* Header — all elements ("Sessions" title, kebab, New button) centered
          on one line 23px from the panel top (1px card border + mt-0.5, then
          centered in a 40px row) — the shared control baseline: the nav rail
          header, chat title row, and activity strip icons center on the same
          line.
          px-2 is symmetric so the New button ends 9px from the card's right
          edge (8 + 1px border) — the same as its 9px gap to the top edge
          (1px border + mt-0.5 + 6px of the h-10 row around the h-7 button). */}
      {renderSidebarHeader(scope)}
      {creatorView.noticesAvailable && <SharedCrewReadNotices />}

      {/* Split View (session grid) has no entry here on purpose: this sidebar is a
       *  navigation surface, and the grid's own affordances live next to the
       *  transcript they act on — the chat header's Columns2 button (⌘D) opens it,
       *  and the header's "in split" badge is the way back into a live split. */}

      {/* Clean Up dialog */}
      {/* The full list: the server names folders this list may not draw, such as an empty folder inside a hidden Bot home. */}
      {folderCleanupOpen && <FolderCleanupPanel folders={allFolders} onClose={() => setFolderCleanupOpen(false)} />}
      {folderCloseAllRoot && <FolderCleanupPanel key={`close-all-${folderCloseAllRoot.id}`} folders={allFolders} root={folderCloseAllRoot} closeOnly onClose={() => setFolderCloseAllRoot(null)} />}
      {folderCleanupRoot && <FolderCleanupPanel key={folderCleanupRoot.id} folders={allFolders} root={folderCleanupRoot} onClose={() => setFolderCleanupRoot(null)} />}
      {cleanupOpen && renderSessionCleanupPanel(scope)}

      {/* Switch-all-to-model dialog — mirrors the Clean Up panel. Picking a
       *  model applies it to every live session; running sessions are skipped
       *  by default. A switch restarts each session's agent process and keeps
       *  its conversation: the next turn resumes it on the new model. The one
       *  thing a switch can destroy is a reply in flight, and only for a
       *  running session left unskipped, so the red caveat renders only once
       *  the skip box is cleared with some session running. */}
      {bulkModel.bulkModelOpen && renderBulkModelPanel(scope)}

      {/* Broadcast dialog — one message steered into every session the pick
       *  reaches: a running turn takes it after its current tool call, an idle
       *  session starts a new turn. Crewmate chats are left out by default. */}
      {broadcastOpen && (
        <BroadcastPanel slots={localSlots} folders={folders} tags={tagsData ?? []} agents={installedAgents} signals={{ subagentStartedCounts, subagentApprovalCounts, workflowActiveSet, automationRunningSet, crewBusySet, crewOpenSet, crewStalledSet, crewPersonSet, crewApprovalSet }} onClose={() => setBroadcastOpen(false)} onOpenSession={key => { dispatch(switchSlot({ key, announceOnMissing: true, gesture: true })); onSelectSlot?.(key) }} />
      )}

      {/* Manage-tags panel — mirrors the Clean Up / Switch All panels. Renders
       *  the shared TagManagerList in 'manage' mode (no column context), so tag
       *  CRUD is reachable in list view too, not only from a board column. */}
      {manageTagsOpen && (
        <div data-testid="manage-tags-panel" className="mx-2 mb-2 p-3 rounded-lg bg-bg border border-border shadow-md text-sm animate-rise">
          <div className="flex items-center justify-between mb-2">
            <div className="font-medium text-text-strong"><TagIcon size={14} className="lucide-inline" /> {i18nT('pages.chatSidebar.manage_tags_2')}</div>
            <button type="button" className="text-muted hover:text-text bg-transparent border-none cursor-pointer p-0 leading-none" onClick={() => setManageTagsOpen(false)} aria-label={i18nT('pages.chatSidebar.close')}><X size={13} /></button>
          </div>
          <div className="text-muted text-[12px] mb-2">{i18nT('pages.chatSidebar.rename_flag_as_status_or_delete_tags_changes_app')}</div>
          <TagManagerList mode="manage" />
        </div>
      )}

      {/* The floating dock (components/ListDock): the glass search capsule, the
          filter chips and the list-level notices hover over the lanes, and
          every lane's scroller pads its top by the dock's live height. */}
      <ListDock {...searchDock} shelf={<>
        {searchDock.shelf}
        <SidebarCapacityNotice listRef={sidebarRootRef} />
        <SearchScopeChip scope={searchScope} id={SIDEBAR_SEARCH_SCOPE_CHIP_ID} />
        {searchSent && !searchActive && <SearchPendingLine />}
        {searchSent && slotSearchFailed && <SearchFailedNotice />}
      </>}>
      <LayoutGroup id="chat-slots">
        {boardColumnsLoading && !searchActive ? (
          board.renderColumnsLoading()
        ) : conductorLaneActive ? (
          <SidebarSearchContext.Provider value={searchView}>{lanes.renderConductorLane()}</SidebarSearchContext.Provider>
        ) : flatLaneActive ? (
          <SidebarSearchContext.Provider value={searchView}>{lanes.renderFlatLane()}</SidebarSearchContext.Provider>
        ) : orderedColumns.length === 0 ? (
          lanes.renderTreeLane()
        ) : (
          board.renderBoardLane()
        )}
        {/* After the lanes: it reads the order the rows above rendered in. */}
        <RowOrderPulse pass={laneRows.orderPass} />
      </LayoutGroup>
      </ListDock>
      <SlotListLoadingLine />

      {/* Drag-move confirmation + undo. Deliberately a SIBLING of the lanes and
          a sibling ABOVE the separator, so it never covers the row that just
          moved and never covers the persistent "Older Sessions" control — the
          footer shifts down by its height while it is up. Session moves and
          folder re-parents share the slot: arming either dismisses the other,
          so at most one offer (and one ⌘Z listener) exists at a time. */}
      <AnimatePresence initial={false}>
        {dragMove?.live && (
          <MoveUndoBar key={dragMove.id} moved={dragMove}
            onUndo={() => undoDragMove(dragMove.id)}
            onHoldChange={undoBar.onHoldChange}
            remainingMs={undoBar.remainingMs}
            paused={undoBar.paused}
            /* Same width ladder as the header's compact/tiny steps: below this the
               prefix + shortcut would eat the row and truncate the destination. */
            compact={paintedSidebarWidth < 220} />
        )}
        {folderMove?.live && (
          <MoveUndoBar key={folderMove.id} moved={folderMove}
            onUndo={() => undoFolderMove(folderMove.id)}
            onHoldChange={folderUndoBar.onHoldChange}
            remainingMs={folderUndoBar.remainingMs}
            paused={folderUndoBar.paused}
            compact={paintedSidebarWidth < 220} />
        )}
        {/* A drop between two rows switched the list to Manual (or moved a row
            in it): Undo puts back the sort and the row's old place. */}
        {manualSortOffer && (
          <MoveUndoBar key={`manual-${manualSortOffer.id}`} testId="manual-sort-undo"
            message={i18nT('pages.chatSidebar.sorted_by_hand')}
            onUndo={() => undoManualSort(manualSortOffer.id)}
            onHoldChange={manualSortBar.onHoldChange}
            remainingMs={manualSortBar.remainingMs}
            paused={manualSortBar.paused} />
        )}
      </AnimatePresence>

      {/* When expanded: doubles as the resize handle (accent on hover, drag to resize, dbl-click to collapse).
          When collapsed: just a static 1px divider between sessions and the Older Sessions footer. */}
      {renderHistoryPane(scope)}

      {/* One folder create/settings modal for the whole sidebar. Rendered here
       *  rather than per-row so a folder shown in several board columns can only
       *  ever open one, and so the ProjectPicker it hosts has a single owner. */}
      {folderModal && renderFolderModal(scope, folderModal)}
    </div>
    </>
    </SharedCrewBylineContext.Provider>
  )
}

type ChatSidebarBodyProps = Omit<ChatSidebarProps, 'activeSlot' | 'unreadSlots' | 'canStageSessionRef' | 'chatDropTarget'>
const ChatSidebarBodyMemo = memo(ChatSidebarBody)
const NO_FORKING: string[] = []

/**
 * The sessions sidebar. This outer layer takes the open session and the unread
 * keys, which change on every chat switch, and keeps them in the row-status store
 * (./chat-sidebar/rowStatus) instead of handing them down (and whether a session
 * reference can be staged and where a dragged session lands, which the first open
 * sets, in their contexts): the body below never
 * receives them, so a switch re-renders the two rows whose answer flips (and the
 * few structural reads that select the open session for a reason of their own)
 * rather than the whole list.
 */
function ChatSidebar({ activeSlot, unreadSlots, canStageSessionRef, chatDropTarget, ...body }: ChatSidebarProps) {
  useLanguageGeneration() // memo() bails out of the provider-level repaint; subscribe directly
  const crewMode = useCrewMode()
  const crewWindow = useCrewWindow()
  const opening = useAppSelector(selectOpeningSession)
  const openingSlot = opening && linkSlotKey(opening.key)
  const notShown = useAppSelector(s => s.chat.slotOpenFailed != null && s.chat.slotOpenFailed === activeSlot) || !!opening
  // The caller recomputes the unread keys on every chat switch; the set keeps its
  // identity while they hold.
  const unread = useStableKeySet(unreadSlots)
  // In the row store like `unread`, so a fork starting or settling repaints its one row.
  const forking = useStableKeySet(useAppSelector(s => s.chat.forkingSources ?? NO_FORKING))
  // A worker in the pane is not listed, so its root's row is marked as its parent.
  // Through the conductor mode read (`crewMode` above re-renders on the edition lock).
  const crewParent = (crewMode && activeSlot && crewRootOf(body.slots.find(s => s.key === activeSlot))) || null
  // Settings -> Chat -> Side panel can turn the open row's side-panel click off.
  // Only a stored false does: the loader coerces anything else to on.
  const reclickOff = useChatSetting('sidePanelReclick') === false
  const store = useRowStatusStore({ activeSlot, crewWindow, crewParent, splitMode: !!body.splitMode, notShown, openingSlot, reclickOff, unread, forking })
  return (
    <SessionRefStageContext.Provider value={!!canStageSessionRef}>
      <ChatDropTargetContext.Provider value={chatDropTarget ?? null}>
        <RowStatusContext.Provider value={store}>
          <ChatSidebarBodyMemo {...body} />
        </RowStatusContext.Provider>
      </ChatDropTargetContext.Provider>
    </SessionRefStageContext.Provider>
  )
}

export default memo(ChatSidebar)
