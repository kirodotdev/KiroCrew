/** The sidebar shell's interface: the props `ChatSidebar` takes, and the scope it
 *  hands the render owners it composes. */
import type { useConnected, useGatewayConnecting } from '../../hooks/useConnected'
import type { useDndSensors } from '../../hooks/useDndSensors'
import type { useImeGuard } from '../../hooks/useImeGuard'
import type { CrewGroup } from '../../hooks/useInstanceSessions'
import type { useIsMobile } from '../../hooks/useIsMobile'
import type { useLaneScrollMemory } from '../../hooks/useLaneScrollMemory'
import type { usePreviewFlag } from '../../hooks/usePreviewFlag'
import type { ScrollEdges } from '../../hooks/useScrollEdges'
import type { RootState, useAppDispatch } from '../../store'
import type { ChatFolder } from '../../types'
import type { KindSections } from './kindSections'
import type { SortKey } from '../chat/sessionOrder'
import type { useSessionRowWindowRoot } from '../chat/sessionRowWindow'
import type { useCollapsedCrewSpaces, useCollapsedCrews, useCrewEnable } from './CrewGroups'
import type { SessionRow } from './SessionRow'
import type { useBoardColumnMutations, useBoardColumns, useBoardFolderCollapse, useColumnMatches, useColumnPopover } from './board'
import type { useBulkModelSwitch } from './bulkModelSwitch'
import type { useConductorLane } from './conductor'
import type { NewChatNotice, useFolderChatCreate, useSessionCreate } from './create'
import type { useFolderDropOps, useNativeSessionDrag, useSidebarDragHandlers, useSidebarMoveUndo } from './dnd/useSidebarDrag'
import type { useSessionFilterState, useSessionStatusFilters } from './filters'
import type { useFolderFilterReveal, useFolderFilterRows, useFolderMutations, useFolderSort, useFolderTree, useFolderVisibility, useRootFolderLanes, useUnfiledAboveFolders } from './folders'
import type { useHistoryPane } from './history'
import type { useHoverHold } from './hoverHold'
import type { useLaneCycle, useSidebarLane } from './lanes'
import type { useSidebarModels } from './models'
import type { CreatorFilterMenuView } from './creatorFilterMenu'
import type { usePinnedKeyboardReorder, usePinnedSessionOrder } from './pinnedOrder'
import type { useFolderRename, useSessionAutoTitle, useSessionRename } from './rename'
import type { useSidebarResize } from './resize'
import type { useResumeAll } from './resumeAll'
import type { useSidebarReveal } from './reveal'
import type { SidebarRows } from './rows'
import type { useSearchMatches } from './search'
import type { SearchScope } from './searchScope'
import type { useSessionCleanup } from './sessionCleanup'
import type { SessionSortError } from './sessionSort'
import type { useSessionSources } from './sessionSources'
import type { useStaleCollapse } from './stale'
import type { useHoldPinnedHeaderOnCollapse } from './stickyCollapse'
import type { useSidebarTags } from './tags'
import type { AgentInfo, HistoryItem, Slot } from './types'
import type { MemorySourceRow } from '../../lib/agentMemorySource'
import type { UseQueryResult, useQueryClient } from '@tanstack/react-query'
import type { useNavigate } from 'react-router-dom'
import type { ErrorReport } from '../../utils/errorReport'

export interface ChatSidebarProps {
  slots: Slot[]
  activeSlot: string | null
  unreadSlots: string[]
  history: HistoryItem[]
  historyHasMore: boolean
  defaultAgent: string
  installedAgents: AgentInfo[]
  /** What row and history labels are TINTED from (agent colour, inherited
   *  session colour). The host passes the last loaded roster so a session
   *  switch, which empties `installedAgents` until the new fetch lands, does
   *  not flash every label to muted and back. Display only: pickers such as
   *  FolderConfigModal keep reading the scoped `installedAgents`. Defaults to it. */
  rowAgents?: AgentInfo[]
  /** The agent picker's rows, unfolded (a crewmate and a custom agent of one
   *  name are two rows), as last loaded. A row label whose agent has such a
   *  pair says which memory the session runs on (#19472). Display only.
   *  Absent: no row is marked. */
  rowChoices?: MemorySourceRow[]
  mode?: string
  onWidthChange?: (w: number) => void
  onDragChange?: (dragging: boolean) => void
  /** Told whether the fold owns the list's width (see useSidebarResize). */
  onFoldLockChange?: (locked: boolean) => void
  /** The host stretches the sidebar to its own width (the mobile drawer, the
   *  sessions embed), so its paint reserves no chat pane beside it. */
  fillsHost?: boolean
  /** Not the dashboard's own chat page (ChatPage decides it): the list is
   *  never placed against a fold. */
  embedded?: boolean
  /** Optional callback fired when the user explicitly clicks a slot.
   *  When provided, this fires AFTER the switchSlot dispatch so consumers
   *  can react to user-driven selection (e.g. to navigate the URL). */
  onSelectSlot?: (key: string) => void
  /** The chat page is in Split View. A click on the open chat's row then means
   *  "leave the split for this chat", so it does not toggle the side panel and
   *  the row offers no tooltip saying it would. */
  splitMode?: boolean
  /**
   * Render session rows WITHOUT Framer layout projection (`layout`/`layoutId`).
   *
   * Set by the mobile sessions drawer, whose slide runs on the COMPOSITOR
   * (WAAPI — see `registerDrawerTargets` in useDrawerSwipe). Projection only
   * stays correct while framer owns every animated ancestor transform: under a
   * compositor-driven ancestor it attributes the panel's travel to the rows
   * themselves and compounds a corrective transform per re-measure (measured
   * >4,000px — the rows visibly flew in from the panel's right edge). The rows
   * are the sidebar's ONLY projection nodes, so this one switch is the whole
   * containment. Costs on mobile: reorders/pin moves snap instead of glide,
   * and the flat↔tree toggle loses its row-morph continuity.
   */
  staticRows?: boolean
  /** Open a session as a TAB on the host surface instead of switching to it,
   *  bound to middle-click, modifier-click and the row menu's "Open in a session
   *  tab".
   *
   *  `background` follows the pointer/menu split every browser and editor uses:
   *  a middle-click or modifier-click QUEUES the session without moving the user
   *  (that is what makes triaging three rows in a row useful), while the menu
   *  item is a deliberate "take me there" and opens in the foreground.
   *
   *  Omitted on surfaces with no tab strip (the embed sessions list, a popped-out
   *  window), and an omitted callback leaves the gestures unbound rather than
   *  falling back to a plain switch — a middle-click that quietly navigated
   *  would be indistinguishable from a misfire. */
  onOpenSlotInNewTab?: (key: string, opts?: { background?: boolean; requestSeq?: number }) => void
  /** Reveal a session's pull request / issue in the side panel instead of
   *  leaving for the provider's website.
   *
   *  Fires AFTER the row's own switchSlot dispatch, so the consumer can address
   *  the panel of the session the chip belongs to. Returns whether the panel took
   *  the link: FALSE (or an omitted callback) falls back to plain link
   *  navigation, which is the correct behaviour both on a surface with no side
   *  panel (the `/embed/sessions` list) and for a url the panel cannot resolve. */
  onOpenSource?: (slotKey: string, link: { url: string; kind: 'change' | 'issue' }) => boolean
  /** When true, SessionsSidebarChrome floats a hide-sidebar button over this
   *  header's top-left (open state), so the header reserves left space for it.
   *  Omitted in embed/sessions mode where the sidebar is the whole view. */
  collapsible?: boolean
  /** Element to portal the "drag a session into the chat" drop zone into —
   *  ChatPage's chat-pane wrapper. The zone renders inside this component's
   *  DndContext (so dnd-kit sees it) but measures against the pane's rect, which
   *  is what makes the whole pane a valid target rather than just the composer.
   *  Omit to disable the gesture (embed/sessions mode has no chat pane). */
  chatDropTarget?: HTMLElement | null
  /** Called when a session is dropped on the chat pane. Receives a snapshot,
   *  not a live slot, because the composer stages it until send. Never fired for
   *  incognito/temporary sessions or for the already-active session. */
  onDropSessionRef?: (ref: { key: string; title: string; messages?: number }) => void
  /** Whether staging a session reference has a composer to land in right now —
   *  `chatDropTarget`'s gate outside Split View, passed through on its own
   *  because the row menu's "Reference in chat" item needs the boolean (the drop
   *  zone needs the element). False/omitted hides the menu item: an embed
   *  sessions list, split view, or no active slot has no composer, so the row
   *  would stage a reference nothing renders. The per-row incognito/temporary/
   *  self refusals are decided in the row from `sessionRefBlockReason`. */
  canStageSessionRef?: boolean
  /** Split View only: show a session dropped on a pane (`leafId`) in that pane.
   *  Set, the drag's targets in `chatDropTarget` are the panes, not the
   *  composer; unset, Split View panes take no drop. */
  onShowSessionInPane?: (leafId: string, key: string) => void
  /** Where a crew row's window opens, for a host with no chat pane of its
   *  own (embed/sessions). Omit to open it over this page's pane. */
  onOpenPeerSession?: (instanceId: string, key: string) => void
}

/** A setter from `useState`. */
type SetState<T> = React.Dispatch<React.SetStateAction<T>>

/** The folder the create / settings modal is open for. */
export type FolderModalTarget = { mode: 'create'; parentId: string } | { mode: 'edit'; folderId: string }

/** What the sidebar shell hands its render owners (./laneRows, ./folderBlocks,
 *  ./listLanes, ./boardLane, ./SidebarHeader, ./SearchDock,
 *  ./HistoryPane, ./folderModal, ./sessionCleanup, ./bulkModelSwitch) for one
 *  render: its props, its own state, what its owner hooks returned and the
 *  callbacks that keep the native confirm dialogs in ChatSidebar.tsx. The shell
 *  builds it after its last hook call; owners read it and call no hooks. */
export interface SidebarScope {
  // Its props
  localSlots: ChatSidebarProps['slots']
  /** The open session while a session drag is in flight, else null: the chat-pane
   *  drop zone refuses a reference to the open chat itself. */
  dragOpenSlot: string | null
  history: ChatSidebarProps['history']
  historyHasMore: ChatSidebarProps['historyHasMore']
  defaultAgent: ChatSidebarProps['defaultAgent']
  installedAgents: ChatSidebarProps['installedAgents']
  onSelectSlot: ChatSidebarProps['onSelectSlot']
  onOpenSlotInNewTab: ChatSidebarProps['onOpenSlotInNewTab']
  collapsible: ChatSidebarProps['collapsible']
  onDropSessionRef: ChatSidebarProps['onDropSessionRef']
  onShowSessionInPane: ChatSidebarProps['onShowSessionInPane']
  staticRows: ChatSidebarProps['staticRows']

  // Its own state and what it derives
  seedError: string
  /** The report behind `seedError`, only while `message` is still the line showing. */
  seedErrorReport: { message: string; report: ErrorReport | undefined } | null
  setSeedError: SetState<string>
  toggleSaveFailed: boolean
  setToggleSaveFailed: SetState<boolean>
  boardError: string
  setBoardError: SetState<string>
  folderActionError: string
  setFolderActionError: SetState<string>
  /** An offline refusal: neutral status text, never the failure surface. */
  folderOfflineNotice: string
  setFolderOfflineNotice: SetState<string>
  newChatError: string
  setNewChatError: SetState<string>
  newChatNotice: NewChatNotice | null
  setNewChatNotice: SetState<NewChatNotice | null>
  prStatusRefreshError: string
  setPrStatusRefreshError: SetState<string>
  remoteCrewErrorId: string
  remoteCrewError: string
  setRemoteCrewError: SetState<string>
  newChatMenuOpen: boolean
  setNewChatMenuOpen: SetState<boolean>
  slotFilter: string
  /** `slotFilter` holds a query: the browsing filters are paused and the dock draws
   *  their chips so (the one trim; see `ChatSidebar`). */
  slotSearchActive: boolean
  /** The list may still be missing chats (`selectSlotListLoading`). */
  slotListLoading: boolean
  setSlotFilter: SetState<string>
  /** "Search in this folder": the folder the session search keeps to (./searchScope). */
  searchScope: SearchScope
  historyFilter: string
  setHistoryFilter: SetState<string>
  hasRemoteExecutedRow: boolean
  warmCrews: { id: string; name: string }[]
  collapsedHistoryGroups: Set<string>
  setCollapsedHistoryGroups: SetState<Set<string>>
  setFolderModal: SetState<FolderModalTarget | null>
  sortKey: SortKey
  /** The sort menu's pick: Manual with nothing saved seeds the order on screen first. */
  setSortKey: (key: SortKey) => void
  /** The last sort pick that did not save (null for none), and its dismiss. */
  sortError: SessionSortError | null
  dismissSortError: () => void
  /** Why the last manual-order write did not take ('' for none), and its setter. */
  manualOrderError: string
  setManualOrderError: (message: string) => void
  flatView: boolean
  conductorView: boolean
  creatingSlot: RootState['chat']['creatingSlot']
  cleanupOpen: boolean
  setCleanupOpen: SetState<boolean>
  folderCleanupOpen: boolean
  setFolderCleanupOpen: SetState<boolean>
  /** Opens the folder cleanup on one folder's tree (folder ⋮ → "Close sessions and delete…"). */
  setFolderCleanupRoot: SetState<ChatFolder | null>
  /** Opens the close-only panel on one folder's tree (folder ⋮ → "Close all sessions"); no folder is deleted. */
  setFolderCloseAllRoot: SetState<ChatFolder | null>
  setManageTagsOpen: SetState<boolean>
  broadcastOpen: boolean
  setBroadcastOpen: SetState<boolean>
  /** `'folders'`: opened by the board notice's Show, for the menu's folder list. */
  filterSortOpen: boolean | 'folders'
  setFilterSortOpen: SetState<boolean | 'folders'>
  folders: ChatFolder[]
  /** Every folder, including the Bot homes `folders` leaves out: for readers
   *  that name a folder the Sessions list may not draw (History search groups). */
  allFolders: ChatFolder[]
  foldersFailed: boolean
  foldersError: Error | null
  refetchFolders: UseQueryResult<ChatFolder[]>['refetch']
  modelFilterInverted: boolean
  /** The "Sort & filter" menu's "Started by" section and chip. */
  creatorFilter: CreatorFilterMenuView
  shownCrewGroups: CrewGroup[]
  sidebarRows: SidebarRows
  listNarrowed: SidebarRows['listNarrowed']
  laneSlots: SidebarRows['lanes']['main']
  shownCrewRows: SidebarRows['lanes']['crew']
  shownCrewRowCount: SidebarRows['lanes']['crewRowCount']
  flatSlots: SidebarRows['lanes']['flat']
  ungroupedSlots: SidebarRows['lanes']['ungrouped']
  boardPeerCount: SidebarRows['lanes']['boardPeerCount']
  filterCounts: SidebarRows['statusCounts']
  boardLaneActive: boolean
  flatLaneActive: boolean
  /** The flat lane is drawn for an active search: rows in relevance order. */
  searchLaneActive: boolean
  /** The count / clear-filters line above the search lane's rows; null otherwise. */
  searchHeader: React.ReactNode
  folderRowsDrawn: boolean
  setLaneScrollEl: (el: HTMLDivElement | null) => void
  rowAnimEnabled: boolean
  /** True until the lane's first population has painted (see rowAnimSettle.ts). */
  rowMotionHeld: boolean
  activeDrag: { type: string; id: string } | null
  derivedHintCol: string | null
  setDerivedHintCol: SetState<string | null>
  renameCommit: (id: string, name: string) => boolean
  closeRefused: RootState['chat']['closeRefused']
  rowActions: React.ComponentProps<typeof SessionRow>['actions']
  tintAgents: AgentInfo[]
  rowViews: ReturnType<SidebarRows['views']>
  /** A code-channel worker that never folds under its conductor: the open one, or a pinned one. */
  keepCrewWorkerShown: (worker: Slot) => boolean

  // The confirming callbacks (the native dialogs stay in ChatSidebar.tsx)
  clearClosedSessionsWithConfirm: () => Promise<void>
  /** Clearing them all is the Crew owner's, and this tab is not. */
  clearSessionsHeld: boolean
  deleteColumnWithConfirm: (columnId: string) => void
  deleteFolderWithConfirm: (folder: ChatFolder) => void
  deleteHistorySessionWithConfirm: (key: string) => void
  /** Whether this tab may delete that past session: the owner any, a teammate their own. */
  mayDeleteHistorySession: (session: HistoryItem) => boolean

  // From `useAppDispatch`
  dispatch: ReturnType<typeof useAppDispatch>

  // From `useQueryClient`
  queryClient: ReturnType<typeof useQueryClient>

  // From `useImeGuard`
  ime: ReturnType<typeof useImeGuard>

  // From `useIsMobile`
  isMobile: ReturnType<typeof useIsMobile>

  // From `useSessionSources`
  historySearchResults: ReturnType<typeof useSessionSources>['historySearchResults']
  historySearchFailed: ReturnType<typeof useSessionSources>['historySearchFailed']
  historySearchScan: ReturnType<typeof useSessionSources>['historySearchScan']
  historySearchSemantic: ReturnType<typeof useSessionSources>['historySearchSemantic']
  historyOlder: ReturnType<typeof useSessionSources>['historyOlder']
  instanceSessions: ReturnType<typeof useSessionSources>['instanceSessions']
  remoteSessionsError: ReturnType<typeof useSessionSources>['remoteSessionsError']
  selectInstance: ReturnType<typeof useSessionSources>['selectInstance']

  // From `useSessionRename`
  renameError: ReturnType<typeof useSessionRename>['renameError']
  setRenameError: ReturnType<typeof useSessionRename>['setRenameError']
  suppressMenuRestore: ReturnType<typeof useSessionRename>['suppressMenuRestore']
  onMenuCloseAutoFocus: ReturnType<typeof useSessionRename>['onMenuCloseAutoFocus']

  // From `useSessionAutoTitle`
  autoTitleError: ReturnType<typeof useSessionAutoTitle>['autoTitleError']
  setAutoTitleError: ReturnType<typeof useSessionAutoTitle>['setAutoTitleError']

  // From `useSidebarLane`
  lane: ReturnType<typeof useSidebarLane>['lane']
  setFlatView: ReturnType<typeof useSidebarLane>['setFlatView']

  // From `useSessionFilterState`
  activeFilters: ReturnType<typeof useSessionFilterState>['activeFilters']
  filtersPaused: ReturnType<typeof useSessionFilterState>['filtersPaused']
  setAllFiltersPaused: ReturnType<typeof useSessionFilterState>['setAllFiltersPaused']
  pausedFilters: ReturnType<typeof useSessionFilterState>['pausedFilters']
  toggleFilterPaused: ReturnType<typeof useSessionFilterState>['toggleFilterPaused']
  filterHiddenFolders: ReturnType<typeof useSessionFilterState>['filterHiddenFolders']
  toggleFolderFilter: ReturnType<typeof useSessionFilterState>['toggleFolderFilter']
  showAllFolders: ReturnType<typeof useSessionFilterState>['showAllFolders']
  toggleTagFilter: ReturnType<typeof useSessionFilterState>['toggleTagFilter']
  clearTagFilter: ReturnType<typeof useSessionFilterState>['clearTagFilter']
  foldersShelved: ReturnType<typeof useSessionFilterState>['foldersShelved']
  groupByKind: ReturnType<typeof useSessionFilterState>['groupByKind']
  toggleGroupByKind: ReturnType<typeof useSessionFilterState>['toggleGroupByKind']
  /** "Group by kind" while it applies (./kindSections), or null. */
  kindSections: KindSections | null
  setFoldersShelved: ReturnType<typeof useSessionFilterState>['setFoldersShelved']
  toggleFoldersShelved: ReturnType<typeof useSessionFilterState>['toggleFoldersShelved']
  foldersUnreadFirst: ReturnType<typeof useSessionFilterState>['foldersUnreadFirst']
  toggleFoldersUnreadFirst: ReturnType<typeof useSessionFilterState>['toggleFoldersUnreadFirst']
  toggleFilter: ReturnType<typeof useSessionFilterState>['toggleFilter']
  hiddenFilters: ReturnType<typeof useSessionFilterState>['hiddenFilters']
  toggleHideFilter: ReturnType<typeof useSessionFilterState>['toggleHideFilter']
  clearHiddenFilters: ReturnType<typeof useSessionFilterState>['clearHiddenFilters']
  toggleModelFilter: ReturnType<typeof useSessionFilterState>['toggleModelFilter']
  setModelFilterExcluded: ReturnType<typeof useSessionFilterState>['setModelFilterExcluded']
  clearModelFilter: ReturnType<typeof useSessionFilterState>['clearModelFilter']

  // From `useSessionStatusFilters`
  subagentApprovalCounts: ReturnType<typeof useSessionStatusFilters>['subagentApprovalCounts']
  unreadSet: ReturnType<typeof useSessionStatusFilters>['unreadSet']
  recentWindowMs: ReturnType<typeof useSessionStatusFilters>['recentWindowMs']
  recentAmountDraft: ReturnType<typeof useSessionStatusFilters>['recentAmountDraft']
  setRecentAmountDraft: ReturnType<typeof useSessionStatusFilters>['setRecentAmountDraft']
  recentUnitDraft: ReturnType<typeof useSessionStatusFilters>['recentUnitDraft']
  selectRecentPreset: ReturnType<typeof useSessionStatusFilters>['selectRecentPreset']
  commitRecentAmount: ReturnType<typeof useSessionStatusFilters>['commitRecentAmount']
  changeRecentUnit: ReturnType<typeof useSessionStatusFilters>['changeRecentUnit']
  /** The key of a tab here that reads an Older Sessions hit's transcript and that the
   *  chat page can show, or null when there is none. */
  openHitSlot: (hitKey: string) => string | null
  /** The slot key the closed session on its way will have (`RowStatus.openingSlot`). */
  openingSlot: string | null

  // From `useConnected`
  connected: ReturnType<typeof useConnected>
  // From `useGatewayConnecting`: the first socket is still opening, not an outage
  gatewayConnecting: ReturnType<typeof useGatewayConnecting>

  // From `useHistoryPane`
  historyOpen: ReturnType<typeof useHistoryPane>['historyOpen']
  setHistoryOpen: ReturnType<typeof useHistoryPane>['setHistoryOpen']
  openHistoryPane: ReturnType<typeof useHistoryPane>['openHistoryPane']
  historyHeight: ReturnType<typeof useHistoryPane>['historyHeight']
  historyDragging: ReturnType<typeof useHistoryPane>['historyDragging']
  historyResize: ReturnType<typeof useHistoryPane>['historyResize']

  // From `useSessionCleanup`
  sessionCleanup: ReturnType<typeof useSessionCleanup>

  // From `useBulkModelSwitch`
  bulkModel: ReturnType<typeof useBulkModelSwitch>

  // From `useResumeAll`
  resumeAll: ReturnType<typeof useResumeAll>

  // From `usePinnedSessionOrder`
  pinned: ReturnType<typeof usePinnedSessionOrder>['pinned']
  pinnedOrderError: ReturnType<typeof usePinnedSessionOrder>['pinnedOrderError']
  setPinnedOrderError: ReturnType<typeof usePinnedSessionOrder>['setPinnedOrderError']
  pinnedBandCaption: string | undefined

  // From `useStaleCollapse`
  staleCollapseMs: ReturnType<typeof useStaleCollapse>['staleCollapseMs']
  setStaleCollapseMs: ReturnType<typeof useStaleCollapse>['setStaleCollapseMs']
  staleExpanded: ReturnType<typeof useStaleCollapse>['staleExpanded']
  setStaleExpanded: ReturnType<typeof useStaleCollapse>['setStaleExpanded']
  isStaleExempt: ReturnType<typeof useStaleCollapse>['isStaleExempt']

  // From `useFolderSort`
  folderSortRead: ReturnType<typeof useFolderSort>['folderSortRead']
  folderSortMode: ReturnType<typeof useFolderSort>['folderSortMode']
  /** The mode order without the unread-first view. */
  folderModeCompare: ReturnType<typeof useFolderSort>['folderCompare']
  folderCompare: ReturnType<typeof useFolderSort>['folderCompare']
  folderReorderable: ReturnType<typeof useFolderSort>['folderReorderable']
  folderDragWithheld: ReturnType<typeof useFolderSort>['folderDragWithheld']
  folderReorderHint: ReturnType<typeof useFolderSort>['folderReorderHint']
  folderReorderHintRef: ReturnType<typeof useFolderSort>['folderReorderHintRef']
  folderSortMut: ReturnType<typeof useFolderSort>['folderSortMut']

  // From `useUnfiledAboveFolders`
  unfiledAboveFolders: ReturnType<typeof useUnfiledAboveFolders>['unfiledAboveFolders']
  toggleUnfiledAboveFolders: ReturnType<typeof useUnfiledAboveFolders>['toggleUnfiledAboveFolders']
  unfiledAboveFoldersError: ReturnType<typeof useUnfiledAboveFolders>['unfiledAboveFoldersError']
  dismissUnfiledAboveFoldersError: ReturnType<typeof useUnfiledAboveFolders>['dismissUnfiledAboveFoldersError']

  // From `useFolderRename`
  folderEditInputRef: ReturnType<typeof useFolderRename>['folderEditInputRef']
  folderCancelEscapeRef: ReturnType<typeof useFolderRename>['folderCancelEscapeRef']
  editingId: ReturnType<typeof useFolderRename>['editingId']
  setEditingId: ReturnType<typeof useFolderRename>['setEditingId']
  editScope: ReturnType<typeof useFolderRename>['editScope']
  setEditScope: ReturnType<typeof useFolderRename>['setEditScope']
  editName: ReturnType<typeof useFolderRename>['editName']
  setEditName: ReturnType<typeof useFolderRename>['setEditName']

  // From `useSidebarTags`
  tagsData: ReturnType<typeof useSidebarTags>['tagsData']
  tagsQueryFailed: ReturnType<typeof useSidebarTags>['tagsQueryFailed']
  refetchTags: ReturnType<typeof useSidebarTags>['refetchTags']
  tagById: ReturnType<typeof useSidebarTags>['tagById']
  activeTagIds: ReturnType<typeof useSidebarTags>['activeTagIds']
  tagFilterRows: ReturnType<typeof useSidebarTags>['tagFilterRows']
  activeTagNames: ReturnType<typeof useSidebarTags>['activeTagNames']

  // From `useSidebarModels`
  modelFilterRows: ReturnType<typeof useSidebarModels>['modelFilterRows']
  activeModelKeys: ReturnType<typeof useSidebarModels>['activeModelKeys']
  activeModelRows: ReturnType<typeof useSidebarModels>['activeModelRows']

  // From `useBoardColumns`
  rawColumns: ReturnType<typeof useBoardColumns>['rawColumns']
  columnsFailed: ReturnType<typeof useBoardColumns>['columnsFailed']
  columnsReady: ReturnType<typeof useBoardColumns>['columnsReady']
  boardColumnsLoading: ReturnType<typeof useBoardColumns>['boardColumnsLoading']
  columnsError: ReturnType<typeof useBoardColumns>['columnsError']
  refetchColumns: ReturnType<typeof useBoardColumns>['refetchColumns']
  tagColumnsEnabled: ReturnType<typeof useBoardColumns>['tagColumnsEnabled']
  hideEmptyFolderBody: ReturnType<typeof useBoardColumns>['hideEmptyFolderBody']
  countSubfolderContents: ReturnType<typeof useBoardColumns>['countSubfolderContents']
  hideEmptyFolders: ReturnType<typeof useBoardColumns>['hideEmptyFolders']
  orderedColumns: ReturnType<typeof useBoardColumns>['orderedColumns']

  // From `useSidebarResize`
  paintedSidebarWidth: ReturnType<typeof useSidebarResize>['paintedSidebarWidth']
  restorePreBoardWidth: ReturnType<typeof useSidebarResize>['restorePreBoardWidth']

  // From `useScrollEdges`
  attachStripEdges: (node: HTMLDivElement | null) => void
  stripEdges: ScrollEdges

  // From `useColumnPopover`
  columnEditId: ReturnType<typeof useColumnPopover>['columnEditId']
  setColumnEditId: ReturnType<typeof useColumnPopover>['setColumnEditId']
  popoverPos: ReturnType<typeof useColumnPopover>['popoverPos']
  columnPopoverRef: ReturnType<typeof useColumnPopover>['columnPopoverRef']
  columnPopoverImeLatch: ReturnType<typeof useColumnPopover>['columnPopoverImeLatch']
  closeColumnPopover: ReturnType<typeof useColumnPopover>['closeColumnPopover']

  // From `useBoardColumnMutations`
  updateColumnMutation: ReturnType<typeof useBoardColumnMutations>['updateColumnMutation']
  reorderColumnsMutation: ReturnType<typeof useBoardColumnMutations>['reorderColumnsMutation']
  addColumnAfterMutation: ReturnType<typeof useBoardColumnMutations>['addColumnAfterMutation']
  dropSlotMutation: ReturnType<typeof useBoardColumnMutations>['dropSlotMutation']
  missingLanes: ReturnType<typeof useBoardColumnMutations>['missingLanes']
  seedStateLanesMutation: ReturnType<typeof useBoardColumnMutations>['seedStateLanesMutation']

  // From `useColumnMatches`
  columnMatches: ReturnType<typeof useColumnMatches>['columnMatches']

  /** Every folder that a live session of the full slot store is filed in,
   *  including the sessions this list leaves out (`selectFoldersHoldingSessions`). */
  foldersHoldingSessions: ReadonlySet<string>

  // From `useFolderVisibility`
  slotFolders: ReturnType<typeof useFolderVisibility>['slotFolders']
  foldersWithActiveSubtree: ReturnType<typeof useFolderVisibility>['foldersWithActiveSubtree']
  isFolderHidden: ReturnType<typeof useFolderVisibility>['isFolderHidden']
  pinnedFolderSubtree: ReturnType<typeof useFolderVisibility>['pinnedFolderSubtree']
  pinnedFolderAncestors: ReturnType<typeof useFolderVisibility>['pinnedFolderAncestors']

  // From `useSearchMatches`
  searchRanked: ReturnType<typeof useSearchMatches>['searchRanked']
  folderNameMatchIds: ReturnType<typeof useSearchMatches>['folderNameMatchIds']

  // From `useCollapsedCrews`
  collapsedCrews: ReturnType<typeof useCollapsedCrews>[0]
  toggleCrewCollapsed: ReturnType<typeof useCollapsedCrews>[1]

  // From `useCollapsedCrewSpaces`
  collapsedSpaces: ReturnType<typeof useCollapsedCrewSpaces>[0]
  toggleSpaceCollapsed: ReturnType<typeof useCollapsedCrewSpaces>[1]

  // From `useCrewEnable`
  crewEnable: ReturnType<typeof useCrewEnable>

  // From `useHoverHold`
  hoverPinRef: ReturnType<typeof useHoverHold>['hoverPinRef']
  heldDisplacedRef: ReturnType<typeof useHoverHold>['heldDisplacedRef']
  heldLane: ReturnType<typeof useHoverHold>['heldLane']

  // From `usePreviewFlag`
  folderConductorPin: ReturnType<typeof usePreviewFlag>

  // From `useSessionRowWindowRoot`
  laneRowWindow: ReturnType<typeof useSessionRowWindowRoot>

  // From `useLaneScrollMemory`
  laneScrollMemory: ReturnType<typeof useLaneScrollMemory>

  // From `useFolderFilterReveal`
  isFolderFilteredOut: ReturnType<typeof useFolderFilterReveal>['isFolderFilteredOut']
  revealedContainers: ReturnType<typeof useFolderFilterReveal>['revealedContainers']
  toggleReveal: ReturnType<typeof useFolderFilterReveal>['toggleReveal']
  hiddenByContainer: ReturnType<typeof useFolderFilterReveal>['hiddenByContainer']
  allHiddenFolders: ReturnType<typeof useFolderFilterReveal>['allHiddenFolders']
  hiddenFolderCount: ReturnType<typeof useFolderFilterReveal>['hiddenFolderCount']

  // From `useConductorLane`
  citedCreatorExists: ReturnType<typeof useConductorLane>['citedCreatorExists']
  conductorRows: ReturnType<typeof useConductorLane>['conductorRows']
  conductorMatching: ReturnType<typeof useConductorLane>['conductorMatching']
  lineage: ReturnType<typeof useConductorLane>['lineage']
  conductorExpanded: ReturnType<typeof useConductorLane>['conductorExpanded']

  // From `useLaneCycle`
  availableLanes: ReturnType<typeof useLaneCycle>['availableLanes']
  nextLane: ReturnType<typeof useLaneCycle>['nextLane']
  laneSwitchLabel: ReturnType<typeof useLaneCycle>['laneSwitchLabel']
  cycleLane: ReturnType<typeof useLaneCycle>['cycleLane']

  // From `useFolderFilterRows`
  folderFilterRows: ReturnType<typeof useFolderFilterRows>['folderFilterRows']

  // From `useFolderMutations`
  createFolderMutation: ReturnType<typeof useFolderMutations>['createFolderMutation']
  updateFolderMutation: ReturnType<typeof useFolderMutations>['updateFolderMutation']
  toggleCollapse: ReturnType<typeof useFolderMutations>['toggleCollapse']
  collapseAllFolders: ReturnType<typeof useFolderMutations>['collapseAllFolders']

  // From `useHoldPinnedHeaderOnCollapse`
  armHold: ReturnType<typeof useHoldPinnedHeaderOnCollapse>['armHold']
  disarmHold: ReturnType<typeof useHoldPinnedHeaderOnCollapse>['disarm']
  instantCloseId: ReturnType<typeof useHoldPinnedHeaderOnCollapse>['instantCloseId']

  // From `useBoardFolderCollapse`
  boardFolderCollapsed: ReturnType<typeof useBoardFolderCollapse>['boardFolderCollapsed']
  toggleColumnCollapse: ReturnType<typeof useBoardFolderCollapse>['toggleColumnCollapse']

  // From `useDndSensors`
  dndSensors: ReturnType<typeof useDndSensors>

  // From `useNativeSessionDrag`
  nativeSessionDrag: ReturnType<typeof useNativeSessionDrag>['nativeSessionDrag']

  // From `useFolderDropOps`
  moveFolderTo: ReturnType<typeof useFolderDropOps>['moveFolderTo']

  // From `useFolderTree`
  folderSubtrees: ReturnType<typeof useFolderTree>['folderSubtrees']

  // From `useSidebarReveal`
  revealFlash: ReturnType<typeof useSidebarReveal>['revealFlash']

  // From `useSidebarMoveUndo`
  moveByDrag: ReturnType<typeof useSidebarMoveUndo>['moveByDrag']

  // From `useSidebarDragHandlers`
  handleSidebarDragStart: ReturnType<typeof useSidebarDragHandlers>['handleSidebarDragStart']
  reportDndActive: ReturnType<typeof useSidebarDragHandlers>['reportDndActive']
  handleSidebarDragEnd: ReturnType<typeof useSidebarDragHandlers>['handleSidebarDragEnd']
  handleSidebarDragCancel: ReturnType<typeof useSidebarDragHandlers>['handleSidebarDragCancel']
  handleSidebarDragOver: ReturnType<typeof useSidebarDragHandlers>['handleSidebarDragOver']

  // From `useFolderChatCreate`
  folderCreateError: ReturnType<typeof useFolderChatCreate>['folderCreateError']
  setFolderCreateError: ReturnType<typeof useFolderChatCreate>['setFolderCreateError']
  createChatInFolder: ReturnType<typeof useFolderChatCreate>['createChatInFolder']
  refuseCreateOffline: ReturnType<typeof useFolderChatCreate>['refuseCreateOffline']

  // From `useSessionCreate`
  remoteCrewChatPreview: ReturnType<typeof useSessionCreate>['remoteCrewChatPreview']
  createChatMutation: ReturnType<typeof useSessionCreate>['createChatMutation']
  createRemoteChatMutation: ReturnType<typeof useSessionCreate>['createRemoteChatMutation']
  createEphemeralChatMutation: ReturnType<typeof useSessionCreate>['createEphemeralChatMutation']
  createFavoriteChatMutation: ReturnType<typeof useSessionCreate>['createFavoriteChatMutation']
  createAppSessionMutation: ReturnType<typeof useSessionCreate>['createAppSessionMutation']

  // From `useNavigate`
  navigate: ReturnType<typeof useNavigate>

  // From `usePinnedKeyboardReorder`
  startsAutomaticSection: ReturnType<typeof usePinnedKeyboardReorder>['startsAutomaticSection']

  // From `useRootFolderLanes`
  rootFolders: ReturnType<typeof useRootFolderLanes>['rootFolders']
  visibleRootFolders: ReturnType<typeof useRootFolderLanes>['visibleRootFolders']
  rootFolderIds: ReturnType<typeof useRootFolderLanes>['rootFolderIds']
}
