/** The sidebar's row model: which rows pass the filters and in what order, which lane
 *  and folder each one lands in, and what each rendered row shows.
 *
 *  The list mixes two origins. A LOCAL row is this machine's slot; a PEER row is a live
 *  session a connected crew owns (`peer_id`), and its raw `key` can be byte-identical to
 *  a local one because the two gateways do not share a key namespace. Every piece of
 *  local sidebar state here (folder, pin, pinned rank, unread, running, recent, search
 *  rank, rename, reveal flash, digit badge, popped-out, sub-agent counts, the active
 *  slot) is indexed by LOCAL key. This module is where that state is read for a row, and
 *  it is read only after the one origin check in `localKeyOf`, so a peer row never
 *  carries another session's local state into a filter, a lane, a folder or a
 *  `SessionRowView`.
 *
 *  Pure: no React, no storage, no clock of its own (`clock` is injected). The facade
 *  calls `buildSidebarRows` on every render with the previous result; each memoized
 *  output (the lists, the lane populations, the order, the predicates, the reveal
 *  registry, the chip counts) keeps its identity while the inputs it reads are
 *  unchanged (the same `Object.is` test a `useMemo` dependency list applies), so an
 *  effect keyed on `filteredSlots` or a memo keyed on `laneOrder` re-runs only when that
 *  output can have changed. The result object, its `lanes` container, `staleSplit` and
 *  `views` are fresh per build: read their members, never key on them. */
import type { ChatFolder, ChatTag } from '../../types'
import type { GuideStepPlan } from '../../guide/guideActions'
import type { PaletteBoost } from '../../utils/sessionColors'
import { isChatPageSurface } from '../../utils/channelOrigin'
import { compareBySort, compareManual, comparePinnedThenSort, lastActivityEpoch, slotActivityTs, staleCollapseApplies, type SortKey } from '../chat/sessionOrder'
import { crewOf } from '../../hooks/useInstanceSessions'
import { isWithinRecentWindow } from '../recentWindow'
import { splitStaleSlots, type StaleSplit } from '../staleCollapse'
import { isPeerRow, sessionRowIdentity } from './rowIdentity'
import type { MemorySourceRow } from '../../lib/agentMemorySource'
import { sameCrewView, type CodeChannelCrewView } from './codeChannelCrew'
import type { AgentInfo, FilterDimension, RevealBlockingFilter, SessionFilterKey, SidebarSourceLink, Slot } from './types'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { includesFolded } from '../../utils/fuzzyMatch'
import { folderNameText, orderFoldersWithPaths } from '../../utils/folderTree'

/** What the chip prints. The serializer decides it; this only covers its absence,
 * which means a bundle newer than the gateway it is talking to.
 *
 * Deliberately DUMB -- `#N` for anything, with no provider branch. Reaching for the
 * provider's real convention here would be a second implementation of the
 * serializer's rule, and a fallback that is a near-copy of the real rule is the kind
 * that drifts silently. `#N` is recognisably the object and recognisably generic. The
 * search box matches this same label, so a chip and the query that finds it cannot
 * disagree. */
export function chipLabel(link: SidebarSourceLink): string {
  return link.label ?? `#${link.number}`
}

/** Every piece of local sidebar state a filter, a lane or the order reads, each
 *  indexed by LOCAL slot key. Never consulted for a peer row. */
export interface LocalRowIndex {
  /** Local slot key -> the folder it is filed in (valid folders only). */
  folderOf: Readonly<Record<string, string>>
  pinned: ReadonlySet<string>
  /** Position inside the pinned section as drawn: the manual pinned order
   *  under Manual, the sort's order otherwise. */
  pinnedRank: ReadonlyMap<string, number>
  unread: ReadonlySet<string>
  /** The widened running signal: own turn, a live workflow or an active loop. */
  running: ReadonlySet<string>
  /** Inside the Recent window (a running row is recent by definition). */
  recent: ReadonlySet<string>
  /** The backend's relevance order while a content search is active, else null. */
  searchRanks: ReadonlyMap<string, number> | null
  /** Place in the manual order (sort "Manual"), drawn below the pinned section. */
  manualRank: ReadonlyMap<string, number>
  /** Each unpinned row's position in the order it is drawn in now, whatever the
   *  sort: where a manual drop's insertion line goes. */
  drawnIndex: ReadonlyMap<string, number>
  /** The chat open in the main pane, or null. The `OPEN_CHAT_CHIPS` let it through
   *  while it is open instead of dropping the row the person is working in. */
  openKey: string | null
  /** The unread rows "Unread, then newest" draws first: `unread` plus the open chat
   *  that was unread when it was opened, held while the list is hovered or pressed
   *  (`unreadSort.ts`). Absent reads as `unread`. */
  unreadFirst?: ReadonlySet<string>
  /** The chat open in the main pane while "Unread, then newest" is on, else null:
   *  the one row the held ring (`SessionRowView.heldUnread`) can mark. */
  unreadOpenKey?: string | null
}

export interface SidebarRowFilters {
  /** `resolved` narrows (only ids the loaded vocabulary knows); `raw` is the stored
   *  selection a reveal clears, so a reveal arriving before the vocabulary loads still
   *  clears it instead of leaving the row to be re-hidden mid-flight. */
  tags: { resolved: ReadonlySet<string>; raw: ReadonlySet<string> }
  /** The search box. `folderMatches` is the folders (with their subtrees) whose NAME
   *  the query matched, or null when none did. `scope` is the folder subtree the
   *  search is scoped to ("Search in this folder"), or null: while it is set, a row
   *  outside it never matches, even with an empty box. */
  search: { text: string; folderMatches: ReadonlySet<string> | null; scope?: ReadonlySet<string> | null }
  /** The status chips. `paused` is the active ones that keep their chip but narrow
   *  nothing. `hidden` is the chips whose eye button is on: their matches are
   *  dropped, paused or not. */
  status: { active: ReadonlySet<SessionFilterKey>; hidden: ReadonlySet<SessionFilterKey>; paused: ReadonlySet<SessionFilterKey>; recentWindowMs: number }
  /** The filter menu's folder hides. `active` is false while the search box holds
   *  text, so a hidden folder never becomes a search dead end. `pinnedSubtree` is
   *  the folders a folder pin covers (the pinned folders and everything under
   *  them): a row filed there is exempt from the tag and status chips the way a
   *  pinned session is, and `hiddenSubtree` never names one of them. */
  folders: { hiddenSubtree: ReadonlySet<string>; pinnedSubtree: ReadonlySet<string>; active: boolean }
  /** The model filter. `passes` is the include-or-exclude predicate the model
   *  vocabulary owns (`useSidebarModels`), already answering true for every row
   *  while nothing is selected; `active` is whether a selection narrows. */
  models: { passes: (slot: Slot) => boolean; active: boolean }
  /** The Shared Crew "Started by" filter, the same shape as `models`: `passes`
   *  comes from the creator vocabulary (`useSidebarCreators`). */
  creators: { passes: (slot: Slot) => boolean; active: boolean }
}

/** How a reveal drops each dimension. Carried, never called, by this module. */
export interface SidebarRowClears {
  tags: () => void
  /** Drop the model selection and its direction. */
  models: () => void
  /** Drop the "Started by" selection. */
  creators: () => void
  search: () => void
  status: () => void
  /** Un-hide this folder and its ancestor chain; a no-op for `undefined`. */
  folder: (folderId: string | undefined) => void
  /** Drop every status hide. */
  hides: () => void
}

export interface SidebarRowInputs {
  /** The rendered row set: local tabs plus live peer rows, deduplicated by identity. */
  rows: Slot[]
  local: LocalRowIndex
  filters: SidebarRowFilters
  clears: SidebarRowClears
  /** The per-machine crew groups the list shows, in order (none on the board, which
   *  groups nothing). A filtered row whose crew (`crewOf`: the peer that owns it, or
   *  the crew a local slot's turns run on) has a group here leaves the `Local` lanes
   *  and renders under that group instead. */
  crewGroups: readonly { id: string }[]
  sortKey: SortKey
  /** Read lazily, at the moment a peer row's recency or a stale split is asked for. */
  clock: () => number
  /** While a drag is in flight the lanes keep the order they had when it started:
   *  `filteredSlots` stays the previous result's list until the drag ends. */
  frozen: boolean
}

/** The conductor lane's additions to a row, and nothing more. Every field is a fact
 *  the LANE knows and the row cannot: how deep it sits, how many sessions it opened,
 *  whether those are hidden right now, and what its subtree asks for while they are.
 *  The row renders them and derives none of them, so the flat lane's row and this one
 *  stay one component with the same data. They are handed INTO the row rather than
 *  wrapped around it: a wrapper that put the chevron and the counts beside the card
 *  narrowed the card itself. Compared by value, so a lane render that rebuilds this
 *  object leaves an unchanged row alone. */
export interface ConductorRowView {
  /** 0 for a root. Indents the row up to the facade's indent cap. */
  depth: number
  /** Direct children. 0 renders no chevron and no count. */
  childCount: number
  expanded: boolean
  /** The collapsed subtree's asks, or null while it is open -- an open conductor's
   *  children show their own, and both at once would count a session twice. */
  aggregate: { needsYou: number; running: number } | null
  /** The creator this row cites but could not nest under, because it has closed. */
  orphanOf: string | null
  /** That closed creator's last-known title, or null when the gateway does not
   *  remember one (the glyph then reads the generic "a closed session"). */
  orphanTitle: string | null
  /** The creator this row cites while the lane is NOT nesting it -- search flattens
   *  every match to one level, so a child would otherwise be indistinguishable from a
   *  session nobody opened. Distinct from `orphanOf`: that creator is gone, this one
   *  is present and simply not above this row right now. */
  citesParent: string | null
  /** On screen only to hold its workers together: the active filter does not admit
   *  it, but something in its subtree needs it as the row the nesting hangs from. */
  anchorOnly: boolean
}

/** Where one rendered copy of a row sits. A row can render in several places at once
 *  (one board column per matching tag), so these are per placement, not per row. */
export interface RowPlacement {
  /** Namespaces the layoutId and the inline rename target per render location. */
  scope: string
  navScope: string
  holdContainer: string
  /** The row drawn below this one when a divider may separate the two, else null.
   *  The row hides the divider while it or this next row is the open row, which it
   *  reads from the row-status store (./rowStatus). */
  dividerNext: Slot | null
  /** Layout projection on for this copy (the facade's displacement-window gate). */
  rowAnimEnabled: boolean
  /** The lane's first population is still settling: the row keeps its projection
   *  but snaps instead of springing and skips its mount slide-in (rowAnimSettle.ts). */
  rowMotionHeld?: boolean
  conductor?: ConductorRowView
  /** This copy is the one its FOLDER is drawn around: lifted to the top of the
   *  folder body, before the sub-folders and before the sorted rows. It is NOT a
   *  parent of the rows below it -- they are its siblings at the same left edge,
   *  drawn exactly as a plain folder's cards are, and only this one is marked.
   *  One boolean rather than a `ConductorRowView`, because the folder lane knows
   *  none of that view's facts -- it does not nest, so there is no depth, no
   *  chevron and no collapsed aggregate to carry. All the row does with it is wear
   *  the tag that says WHY it is up there. */
  folderConductor?: boolean
  /** A Slack code channel's conductor in the folder view, with its workers folded
   *  under it (`codeChannelCrew.ts`). Absent on every other row. */
  crew?: CodeChannelCrewView
}

/** What a flat-view row says about the folder its session is filed in. The flat view
 *  drops the folder headers, so without this a row no longer says where it lives. */
export interface FolderLabel {
  name: string
  /** The folder's full path from `orderFoldersWithPaths`, the same one the search
   *  lane prints, for the hover title. Equals `name` for a top-level folder. */
  path: string
  color?: string
  icon?: string
}

/** One label per folder id. Each object is built once per `folders` value, so a row
 *  compares its label by reference. */
export function buildFolderLabels(folders: readonly ChatFolder[]): Record<string, FolderLabel> {
  // No prototype: a hand-edited id such as `constructor` must look up as absent.
  const labels: Record<string, FolderLabel> = Object.create(null)
  for (const o of orderFoldersWithPaths(folders)) {
    const name = folderNameText(o.folder)
    labels[o.folder.id] = { name, path: typeof o.path === 'string' ? o.path : name, color: o.folder.color, icon: o.folder.icon }
  }
  return labels
}

/** The shell values every row shows the same way. The shell builds it once per change
 *  of any member, and a view holds it by reference, so a change here re-renders every
 *  row and nothing else does. */
export interface RowShell {
  connected: boolean
  /** `useGatewayConnecting()`: the page's first socket is still opening. */
  gatewayConnecting: boolean
  mode: string | undefined
  /** A phone-width viewport or any touch screen: the single ⋯ menu instead of the
   *  hover-revealed action cluster. */
  isMobile: boolean
  /** Show only each session title, hiding card metadata and activity details. */
  compactSessionCards: boolean
  colorMode: string
  defaultAgent: string
  installedAgents: AgentInfo[]
  /** The picker's unfolded rows: a row whose agent has a same-name crewmate and
   *  custom agent says which memory it runs on (#19472). */
  memoryRows: MemorySourceRow[]
  tagById: Record<string, ChatTag>
  paletteColors: string[]
  boost: PaletteBoost
  boostFor: (hex: string) => PaletteBoost
  recentTintCount: number
  /** `dashboard.show_unread_dot`: false hides the per-row unread dot. Absent reads as shown. */
  showUnreadDot?: boolean
  /** `dashboard.expand_linked_items`: true starts each row's linked-items strip open. Absent reads as folded. */
  expandLinkedItems?: boolean
  /** "Group by kind" splits the list (`./kindSections`): the unpinned rows are then
   *  no manual-order targets, like a ranked search, since the drawn order is the
   *  sections' and a place between two rows would not be the one the order saves.
   *  The pinned band keeps its own order. Absent reads as off. */
  manualReorderOff?: boolean
  /** A dnd-kit drag is in flight, the raw LOCAL key of a dragged session (only local
   *  rows can be dragged), and that session's pinned rank and drawn position. */
  dragInFlight: boolean
  activeDraggedKey: string | null
  activeDraggedPinnedIndex: number
  activeDraggedDrawnIndex: number
  /** The sort is Manual: unpinned local rows show their drag handle. */
  manualSort: boolean
  /** The open row's action (`sessions.row-*`) a guide step points at: the
   *  open row keeps its action group shown with no pointer on it. */
  guideOnRowControl: string | undefined
}

/** The values one render shows rows with. */
export interface RowScene {
  /** The crew window open over the pane, naming a peer's own slot by (crew, key), or
   *  null. Every row withholds "Reference in chat" while one is open. */
  crewWindow: { instanceId: string; key: string } | null
  // The open session, the crew-parent mark, Split View, a failed open and unread
  // reach rows through the row-status store (./rowStatus).
  shell: RowShell
  /** Folder id -> its label, set only while the flat view is on (list or board); null
   *  in the folder tree, where the folder header already says it. */
  folderLabels: Readonly<Record<string, FolderLabel>> | null
  /** Local state that only some rows carry, every member keyed by LOCAL slot key. */
  local: {
    recentRank: ReadonlyMap<string, number>
    subagentCounts: Readonly<Record<string, number>>
    subagentApprovalCounts: Readonly<Record<string, number>>
    poppedOut: ReadonlySet<string>
    /** The chat-jump digits while the modifier is held, else null. */
    digits: ReadonlyMap<string, string> | null
    /** The inline rename in progress: which slot, in which placement, and its draft. */
    renaming: { key: string | null; scope: string | null; value: string }
    revealFlash: { kind: string; key: string; fading: boolean } | null
    /** The board card whose native HTML5 drag is in flight. */
    nativeDragKey: string | null
  }
  /** The dnd-kit drag in flight, if any. */
  drag: { type: string; id: string } | null
}

/** Everything one session row renders from, already resolved for its origin. A peer
 *  view's local fields hold what a row with no local state shows. */
export interface SessionRowView {
  slot: Slot
  /** Origin-qualified: unique across local and peer rows. */
  identity: string
  /** The key the row's own slot-scoped store subscriptions read; '' for a peer row,
   *  whose raw key names a DIFFERENT local session's live state. */
  localKey: string
  /** The owning crew, set only on a peer row: every local-only affordance is gated on
   *  its absence. */
  peerId: string | undefined
  peerName: string | undefined
  scope: string
  navScope: string
  holdContainer: string
  dividerNext: Slot | null
  rowAnimEnabled: boolean
  rowMotionHeld: boolean
  conductor: ConductorRowView | null
  /** See `RowPlacement.folderConductor`. False in every lane but the folder tree. */
  folderConductor: boolean
  /** See `RowPlacement.crew`. */
  crew: CodeChannelCrewView | null
  // Active, the open-row reclick, the crew-parent mark and unread are not view
  // fields: the row reads them from the row-status store (./rowStatus), so a chat
  // switch repaints only the rows whose answer flips.
  /** Whether a crew window is open over the chat pane. While it is, the active
   *  session's composer is hidden under an opaque cover (`ChatPaneChrome`), so a
   *  staged reference would land on a composer the user cannot see — the same
   *  "no visible composer to land in" case `canStageSessionRef` guards. "Reference
   *  in chat" is withheld on EVERY row while it is true, not just the active one.
   *  Scene-global, carried per-row so the menu's availability tracks it. */
  crewWindowCovers: boolean
  isOut: boolean
  isPinned: boolean
  /** A peer row reports its own `running`; a local row the widened running set. */
  isRunning: boolean
  /** "Unread, then newest" keeps this open chat in the unread part though it is
   *  read: the row shows a hollow ring. */
  heldUnread: boolean
  recent: number | undefined
  subagentCount: number
  subagentApprovalCount: number
  digitBadge: string | undefined
  isRenaming: boolean
  /** The inline edit is pinned to THIS placement. */
  renamingHere: boolean
  /** The live draft on the one placement being renamed, '' everywhere else, so a
   *  keystroke re-renders one row instead of all of them. */
  renameValue: string
  revealFlash: 'flash' | 'fade' | null
  pinnedOrderIndex: number
  /** While a drag is in flight, an unpinned row's position in the order drawn now
   *  (-1 for a pinned or peer row, and for every row at rest): a manual drop's
   *  insertion line compares it with the dragged row's. */
  drawnOrderIndex: number
  /** Drop and Alt+Arrow reorder this row: off for a peer row and while a search
   *  ranks the list. The pinned and the manual order both read it. */
  pinnedReorderEnabled: boolean
  /** A LOCAL row whose surface this page does not render (a crew member's own DM
   *  thread, admitted to the conductor lane as a creator anchor) opens here instead
   *  of switching to it; null for every other row. */
  opensElsewhere: string | null
  /** The folder a LOCAL row is filed in, while the flat view is on; null otherwise and
   *  for every peer row (a peer's folder ids are not this sidebar's). */
  folder: FolderLabel | null
  shell: RowShell
}

/** What the windowed stub of a row needs: its title, and whether the row must never
 *  stub because it holds state a remount would drop. Kept out of `SessionRowView`, so
 *  a change that only the window answers (a native drag starting) does not re-render
 *  the row. */
export interface RowWindow {
  title: string
  keepMounted: boolean
}

export interface SidebarRowViews {
  view: (slot: Slot, placement: RowPlacement) => SessionRowView
  windowOf: (slot: Slot) => RowWindow
}

export interface SidebarRows {
  /** Every row passing every filter dimension, in lane order. */
  filteredSlots: Slot[]
  /** Is any dimension narrowing the list right now? */
  listNarrowed: boolean
  /** Is a dimension that lets pinned rows through (tags, status chips) narrowing
   *  the list right now? Then a visible pinned row may be there only because it is
   *  pinned, which the pinned-band caption says. */
  pinnedExemptNarrowing: boolean
  /** Do pinned rows follow the other status chips (Pinned paused while another chip
   *  narrows)? The filter pass and the chip counts read this same value, so a label
   *  that names the mode cannot disagree with what the list shows. */
  pinsFollowStatus: boolean
  /** Is a dimension OTHER than the search box narrowing the list right now? Then a
   *  search may be missing hits these filters hide. */
  filtersNarrowing: boolean
  /** One entry per dimension, in declaration order: does it hide THIS row, and how to
   *  drop it. The reveal effect walks this instead of naming the dimensions. */
  revealBlockingFilters: RevealBlockingFilter[]
  /** Status-chip badges, counted over every row (the collection the filter renders). */
  statusCounts: Record<SessionFilterKey, number>
  /** While the "Started by" filter narrows: of the rows every OTHER dimension keeps,
   *  how many it shows (`matching`) and how many it leaves out (`hidden`). Both 0
   *  while it is off. */
  creatorCounts: CreatorCounts
  /** The one order every lane uses: the search relevance while a content search is
   *  active, otherwise the local pinned section first, then the sort key. */
  laneOrder: (a: Slot, b: Slot) => number
  /** Does the folder filter conceal this row?
   *
   *  ONE definition because every lane that renders sessions has to ask it, and each
   *  asks it where it builds its row POPULATION rather than at its render site: the
   *  tree lane drops an unchecked folder's whole block, the flat lane and the board
   *  strip the rows, and the conductor lane keeps them out of its lineage. Asked at a
   *  render site instead, a lane would have to remember to ask again for every set it
   *  derives -- its matches, its context anchors, its collapsed aggregates -- and the
   *  one it forgot would put a row on screen the person asked not to see.
   *
   *  Distinct from the folder's OWN hide-when-empty attribute. This one is the
   *  person's choice in the filter menu, and it is off entirely while the search box
   *  has text, so a hidden folder never becomes a search dead-end. */
  isRowFolderHidden: (slot: Slot) => boolean
  /** Does a status hide (the eye on Unread, In progress or Pinned) conceal this row?
   *  The one predicate the hides dimension filters with. The conductor lane asks it
   *  where it builds its population, so "hide In progress" cannot put a running
   *  conductor back on screen as a dimmed anchor above a stopped child. */
  isRowStatusHidden: (slot: Slot) => boolean
  lanes: {
    /** The rows the `Local` lanes draw: every filtered row no shown crew group holds
     *  (all of them while no group shows). Every lane below, and the folder index,
     *  starts from this list. */
    main: Slot[]
    /** Each shown crew group's rows, in lane order, the folder hide applied (crew rows
     *  obey the folder filter like every lane's own rows). A key for every shown group,
     *  empty or not. */
    crew: ReadonlyMap<string, Slot[]>
    /** How many rows the crew groups show in all. */
    crewRowCount: number
    /** The flat lane: the `Local` rows minus every row the folder filter conceals. */
    flat: Slot[]
    /** The tree lane's root bucket: every `Local` row filed in no local folder. */
    ungrouped: Slot[]
    /** The board's pool: the `Local` LOCAL-origin rows the folder filter does not
     *  conceal. A board column writes tags and state, which no peer row can take, and a
     *  column has no reveal row, so the hide is absolute there. */
    board: Slot[]
    /** `Local` peer rows the board leaves out, for its notice. */
    boardPeerCount: number
  }
  folderTree: {
    /** The `Local` rows filed directly in this folder, in lane order. */
    rowsIn: (folderId: string) => Slot[]
    /** Every row filed directly in this folder, BEFORE any filter -- the folder's
     *  membership, not its current render.
     *
     *  For the questions whose answer is a fact about the folder rather than about
     *  what is on screen: who opened whom inside it (`detectFolderConductor`). Asked
     *  against `rowsIn`, a search or a status hide that conceals the real root makes
     *  the next row down look like a root, and the claim drawn from it -- "this is the
     *  chat that started the others" -- is then false. A caller that also has to put
     *  the answer on screen checks it against `rowsIn` itself.
     *
     *  Unordered: it is a membership set, and every caller either sorts it or asks a
     *  question whose answer does not depend on the order. */
    allRowsIn: (folderId: string) => Slot[]
  }
  /** The local folder this row is filed in; undefined for a peer row. */
  folderOf: (slot: Slot) => string | undefined
  /** Locally pinned; false for a peer row. */
  isPinned: (slot: Slot) => boolean
  /** A peer row's own `running`, else the widened local running set. */
  isRunning: (slot: Slot) => boolean
  /** A row the sort draws above the dated rest: running under "In progress, then
   *  newest", unread under "Unread, then newest"; false under every other sort. */
  isLifted: (slot: Slot) => boolean
  /** The dormant-session split of one container's rows. Inert while the list is
   *  narrowed (a filter must reach every match) and under any sort but newest-first,
   *  which is the only order whose stale rows form a truthful contiguous tail. */
  staleSplit: (list: Slot[], stale: { collapseMs: number; isExempt: (slot: Slot) => boolean }) => StaleSplit<Slot>
  views: (scene: RowScene) => SidebarRowViews
}

/** THE origin check. A peer row has no local key, whatever its raw key spells. */
function localKeyOf(slot: Pick<Slot, 'key' | 'peer_id'>): string | null {
  return isPeerRow(slot) ? null : slot.key
}

interface Memo<T> { deps: readonly unknown[]; value: T }

/** `previous`'s value while every dependency is identical, the `useMemo` rule. */
function reuse<T>(previous: Memo<T> | undefined, deps: readonly unknown[], compute: () => T): Memo<T> {
  if (previous && previous.deps.length === deps.length && previous.deps.every((d, i) => Object.is(d, deps[i]))) return previous
  return { deps, value: compute() }
}

interface BuildMemos {
  folderOf: Memo<SidebarRows['folderOf']>
  isPinned: Memo<SidebarRows['isPinned']>
  isRunning: Memo<SidebarRows['isRunning']>
  isLifted: Memo<SidebarRows['isLifted']>
  laneOrder: Memo<SidebarRows['laneOrder']>
  statusMatches: Memo<Record<SessionFilterKey, (slot: Slot) => boolean>>
  isRowStatusHidden: Memo<SidebarRows['isRowStatusHidden']>
  dimensions: Memo<FilterDimension[]>
  statusCounts: Memo<Record<SessionFilterKey, number>>
  creatorCounts: Memo<CreatorCounts>
  filteredSlots: Memo<Slot[]>
  revealBlockingFilters: Memo<RevealBlockingFilter[]>
  isRowFolderHidden: Memo<SidebarRows['isRowFolderHidden']>
  crewRows: Memo<Map<string, Slot[]>>
  main: Memo<Slot[]>
  crew: Memo<ReadonlyMap<string, Slot[]>>
  crewRowCount: Memo<number>
  flat: Memo<Slot[]>
  ungrouped: Memo<Slot[]>
  board: Memo<Slot[]>
  boardPeerCount: Memo<number>
  folderTree: Memo<SidebarRows['folderTree']>
}

const memosOf = new WeakMap<SidebarRows, BuildMemos>()
const NO_ROWS: Slot[] = []

export interface CreatorCounts { matching: number; hidden: number }
const NO_CREATOR_COUNTS: CreatorCounts = { matching: 0, hidden: 0 }

// Every closure the model hands out is made by a module-level factory below, from only
// the values it is declared to read. A closure created inside `buildSidebarRows` would
// share that call's whole scope -- its rows, and the previous result it was given -- so
// an output reused across builds would hold every earlier build alive behind it.

function makeFolderOf(slotFolders: Readonly<Record<string, string>>): SidebarRows['folderOf'] {
  return slot => {
    const key = localKeyOf(slot)
    return key === null ? undefined : slotFolders[key]
  }
}

function makeIsPinned(pinned: ReadonlySet<string>): SidebarRows['isPinned'] {
  return slot => {
    const key = localKeyOf(slot)
    return key !== null && pinned.has(key)
  }
}

function makeIsRunning(running: ReadonlySet<string>): SidebarRows['isRunning'] {
  return slot => {
    const key = localKeyOf(slot)
    return key === null ? slot.running === true : running.has(key)
  }
}

function makeLaneOrder(
  searchRanks: ReadonlyMap<string, number> | null,
  sortKey: SortKey,
  pinned: ReadonlySet<string>,
  pinnedRank: ReadonlyMap<string, number>,
  isPinned: SidebarRows['isPinned'],
  manualRank: ReadonlyMap<string, number>,
  isLifted: SidebarRows['isLifted'],
): SidebarRows['laneOrder'] {
  // Search relevance, not the sort: pinning is a reachability promise for browsing,
  // not a ranking hint inside explicit search results. A peer row is never ranked,
  // because the ranks are keyed by LOCAL key.
  const rank = (slot: Slot) => {
    const key = localKeyOf(slot)
    return (key !== null && searchRanks ? searchRanks.get(key) : undefined) ?? Infinity
  }
  return (a, b) => {
    // Ranked rows first, best first. Two rows the server did not rank (a folder-name
    // match, a title or PR-chip match it did not return, a peer row) subtract to
    // NaN, which `sort` reads as a tie of unspecified order; they take the browsing
    // order below instead.
    if (searchRanks) {
      const d = rank(a) - rank(b)
      if (d) return d
    }
    // The pinned SECTION is decided here, per origin; the pinned ORDER inside it
    // still has exactly one implementation, delegated to below.
    const aPinned = isPinned(a)
    const bPinned = isPinned(b)
    if (aPinned !== bPinned) return aPinned ? -1 : 1
    if (aPinned && bPinned) return comparePinnedThenSort(a, b, sortKey, pinned, pinnedRank, isLifted)
    if (sortKey === 'manual') {
      // Manual places are LOCAL, so a peer row, which no drag can place, sits
      // after the local rows instead of floating above them as unplaced.
      const aLocal = localKeyOf(a)
      const bLocal = localKeyOf(b)
      if ((aLocal === null) !== (bLocal === null)) return aLocal === null ? 1 : -1
      return compareManual(a, b, slot => (localKeyOf(slot) === null ? undefined : manualRank.get(slot.key)))
    }
    return compareBySort(a, b, sortKey, isLifted)
  }
}

const NEVER_LIFTED: SidebarRows['isLifted'] = () => false

/** The rows a `liftsRows` sort draws first. Unread is local-only: a peer row is never unread. */
function makeIsLifted(sortKey: SortKey, isRunning: SidebarRows['isRunning'], unreadFirst: ReadonlySet<string>): SidebarRows['isLifted'] {
  if (sortKey === 'active-then-date') return isRunning
  if (sortKey === 'unread-then-date') return slot => { const key = localKeyOf(slot); return key !== null && unreadFirst.has(key) }
  return NEVER_LIFTED
}

/** A scheduled job's tab (`cron-<job id>`, a run-stamped one `cron-<job id>-<run>`)
 *  or a chat a job opened: the gateway stamps both `origin: "cron"`. The key shape
 *  also counts, for a tab restored from a transcript written before the origin was
 *  stored. */
const CRON_TAB_KEY_RE = /^cron-[0-9a-f]{8}(?:-|$)/
export function isCronChat(slot: Slot): boolean {
  return slot.origin === 'cron' || CRON_TAB_KEY_RE.test(slot.key)
}

type StatusMatches = Record<SessionFilterKey, (slot: Slot) => boolean>

/** Exhaustive over `SessionFilterKey`: a new chip key is a type error here instead of
 *  a predicate that silently matches nothing. A peer row answers from its own fields. */
function makeStatusMatches(
  unread: ReadonlySet<string>,
  isRunning: SidebarRows['isRunning'],
  recent: ReadonlySet<string>,
  recentWindowMs: number,
  clock: () => number,
): StatusMatches {
  return {
    unread: slot => { const key = localKeyOf(slot); return key !== null && unread.has(key) },
    running: isRunning,
    pinned: slot => localKeyOf(slot) !== null && !!slot.pinned,
    crew: slot => !!slot.crew_mode_root,
    cron: isCronChat,
    recent: slot => {
      const key = localKeyOf(slot)
      return key === null
        ? isWithinRecentWindow(slotActivityTs(slot), clock(), recentWindowMs)
        : recent.has(key)
    },
  }
}

/** A hide drops exactly the rows its chip's predicate matches. Not paused by the
 *  pause, and not exempting pinned rows: like a folder hide, it means "hide all of
 *  these". */
function makeIsRowStatusHidden(hidden: ReadonlySet<SessionFilterKey>, matches: StatusMatches): SidebarRows['isRowStatusHidden'] {
  const hiddenKeys = (Object.keys(matches) as SessionFilterKey[]).filter(key => hidden.has(key))
  return slot => hiddenKeys.some(key => matches[key](slot))
}

/**
 * THE single declaration of every filter dimension. `filteredSlots`, `listNarrowed`
 * and `revealBlockingFilters` all derive from this list, so adding a dimension is one
 * entry here -- the required fields force a decision per consumer, and those three
 * consumers cannot drift because none of them enumerates dimensions itself.
 *
 * The consumers legitimately answer different questions:
 * - the folder dimension filters no rows (`filtersRow: null` -- it drops whole folder
 *   blocks and lanes through `isRowFolderHidden` and the facade's folder render) and
 *   never narrows (`narrows: null`);
 * - tags narrow by the RESOLVED ids but hide by the raw stored ones (see
 *   `SidebarRowFilters.tags`).
 */
function makeDimensions(
  filters: SidebarRowFilters,
  matches: StatusMatches,
  isRowStatusHidden: SidebarRows['isRowStatusHidden'],
  searchRanks: ReadonlyMap<string, number> | null,
  folderOf: SidebarRows['folderOf'],
  clears: SidebarRowClears,
  openKey: string | null,
  pinsFollowStatus: boolean,
): FilterDimension[] {
  const { tags, models, creators, search, status, folders: folderFilter } = filters
  // A paused filter keeps its chip but narrows nothing, so only the unpaused ones count.
  const activeStatus = (Object.keys(matches) as SessionFilterKey[]).filter(key => status.active.has(key) && !status.paused.has(key))
  // Is the search box in use? A query is an explicit request for a specific session,
  // so it wins over the browsing filters: the tag filter and the status chips go
  // inert while this is true (the folder filter does the same through
  // `folders.active`, which the sidebar derives from the same trim), and the search
  // dimension itself narrows only when this is true, so the three cannot disagree
  // about when a search starts. The chips stay set: clearing the search resumes them.
  const searching = search.text.trim() !== ''
  // A pinned session is one the person chose to keep in sight, and the pinned band is
  // the stable top of the list (`laneOrder`). The two property filters (tags, status
  // chips) therefore exempt it: the band stays, the narrowed rows sit under it, and the
  // chip counts still count matches (`countStatus` reads the predicates, not the
  // filtered list). The search is NOT exempt -- a query names one session, and a
  // non-matching pinned row in its results is noise -- and neither is a folder hide,
  // which means "hide all of this". Same predicate as the Pinned chip, so a peer row
  // (never pinned) is never exempt. `narrows` is untouched: the list IS narrowed; the
  // pinned rows are exempt from it.
  //
  // A folder pin extends the same exemption to every row filed in the pinned
  // folder or under it: the folder pin is the person's standing answer to "do I
  // want to see these", and a chip is the narrower, momentary one. The rows are
  // not pinned themselves (no band, no row glyph), so the exemption is the only
  // thing the two pins share. `folderOf` refuses a peer row, so a colliding peer
  // key cannot ride a local folder's pin into the list.
  const inPinnedFolder = makeInPinnedFolder(folderOf, folderFilter.pinnedSubtree)
  const pinnedBypass = (slot: Slot): boolean => matches.pinned(slot) || inPinnedFolder(slot)
  const isOpen = makeIsOpen(openKey)
  const passesChip = makePassesChip(matches, isOpen)
  // Paused Pinned withdraws only the row pin's status-chip exemption; tags and folder pins keep theirs.
  const statusBypass = (slot: Slot): boolean => (!pinsFollowStatus && matches.pinned(slot)) || inPinnedFolder(slot)
  // Does the search keep this row? Text search: title and source links, never
  // key/agent once the backend has ranked (rows it excluded) -- a badge id is a
  // card-visible PROPERTY. Only meaningful while `searchNarrows`.
  const searchKeeps = (slot: Slot): boolean => {
    // A peer row is never in a local folder, so a folder scope never keeps one.
    const container = folderOf(slot)
    if (search.scope && !(container && search.scope.has(container))) return false
    if (!searching) return true
    const text = search.text.trim()
    const q = text.toLowerCase()
    // The row's own CONTAINER matched by name: the query named the folder, so
    // everything filed in it is what was asked for.
    if (search.folderMatches && container && search.folderMatches.has(container)) return true
    const titleMatch = includesFolded(slot.title || '', text)
    // Both id spellings match by PREFIX, so progressive typing works while an
    // interior run of the digits -- an accident, not an id -- does not.
    const sourceMatch = (slot.source_links ?? []).some(link =>
      String(link.number).startsWith(q)
      || chipLabel(link).toLowerCase().startsWith(q))
    // The ranks are LOCAL keys: a peer row matches on its own visible fields.
    if (searchRanks) {
      const key = localKeyOf(slot)
      return (key !== null && searchRanks.has(key)) || titleMatch || sourceMatch
    }
    return sourceMatch
      || includesFolded((slot.title || '') + slot.key + (slot.agent || ''), text)
  }
  // While searching, the tag and status `hides` answer only for a row the SEARCH
  // drops. List membership (`excluded`) is the wrong test there: the model, creator
  // and status-hide filters keep narrowing during a search, so a row one of them
  // dropped would read as hidden by the paused chips and its reveal would wipe them.
  const searchDrops = (slot: Slot) => !searchKeeps(slot)
  // The search dimension narrows while the box holds text or a folder scope is set
  // ("Search in this folder"), which narrows even with an empty box. Only text
  // pauses the chips: a scope alone is browsing one folder, not a query.
  const searchNarrows = searching || Boolean(search.scope)
  return [
    {
      // Tags. Inert while searching, like the folder filter and the status chips
      // below: a query must reach every match, so a tag the row does not carry can
      // never become a search dead end. While searching, `hides` answers only for a
      // row the SEARCH drops (`searchDrops`, not list membership): the reveal clears
      // the search in the same one pass, that resumes this filter, and the resumed
      // filter would hide the revealed row on the next commit, after the pass that
      // could have cleared it. A row the search keeps is already on screen, and the
      // filter stays set for when it resumes.
      filtersRow: slot => searching || tags.resolved.size === 0 || pinnedBypass(slot) || (slot.tags ?? []).some(id => tags.resolved.has(id)),
      narrows: () => !searching && tags.resolved.size > 0,
      exemptsPinned: true,
      isSearch: false,
      // The pinned exemption is restated here because this predicate never asks list
      // membership: a reveal of a pinned row must not clear a tag filter that was
      // never hiding it.
      hides: slot => tags.raw.size > 0 && !pinnedBypass(slot) && (!searching || searchDrops(slot))
        && !(slot.tags ?? []).some(id => tags.raw.has(id)),
      clear: () => clears.tags(),
    },
    {
      // Text search (see `searchKeeps`). `hides` asks the same predicate, not list
      // membership: a row the model filter or a status hide dropped is not the
      // search's doing, and clearing the search for it would resume the chips.
      filtersRow: slot => !searchNarrows || searchKeeps(slot),
      narrows: () => searchNarrows,
      exemptsPinned: false,
      isSearch: true,
      hides: slot => searchNarrows && searchDrops(slot),
      clear: () => clears.search(),
    },
    {
      // Status chips. Active chips OR together: a row passes when any active chip
      // matches it. A pinned row passes unless the Pinned chip is paused (see `statusBypass`),
      // and the `OPEN_CHAT_CHIPS` pass the open chat (`LocalRowIndex.openKey`).
      // Inert while searching too, for the same reason as tags above.
      // `hides` also asks the chips' predicate, so a row only the search dropped never
      // clears them. While searching it answers, like the tag `hides`, only for a row
      // the search drops (`searchDrops`, not list membership). A chip paused by its own
      // pause is not in `activeStatus`, so it hides nothing here either: clearing the
      // search does not resume it.
      filtersRow: slot => searching || activeStatus.length === 0 || statusBypass(slot) || activeStatus.some(key => passesChip(key, slot)),
      narrows: () => !searching && activeStatus.length > 0,
      exemptsPinned: !pinsFollowStatus,
      isSearch: false,
      hides: (slot, excluded) => activeStatus.length > 0 && !statusBypass(slot)
        && (searching ? searchDrops(slot) : excluded(slot))
        && !activeStatus.some(key => passesChip(key, slot)),
      clear: () => clears.status(),
    },
    {
      // Folder filter: no row filtering and no narrowing (see above). Its clear
      // un-hides the row's own ancestor chain rather than clearing globally.
      filtersRow: null,
      narrows: null,
      exemptsPinned: false,
      isSearch: false,
      hides: slot => {
        const folderId = folderOf(slot)
        return !!folderId && folderFilter.hiddenSubtree.has(folderId)
      },
      clear: slot => clears.folder(folderOf(slot)),
    },
    {
      // Status-chip HIDES. A separate dimension from the include chips because it
      // composes the other way: include chips OR together, while a hide drops its
      // matches from whatever the rest of the list kept, so "Unread + hide In
      // progress" is unread AND not running. Being its own entry also means revealing
      // a hidden row clears only the hide, not the include chips set alongside it.
      filtersRow: slot => !isRowStatusHidden(slot),
      narrows: () => status.hidden.size > 0,
      exemptsPinned: false,
      isSearch: false,
      // A hide answers for the row itself; list membership would let a row the search
      // dropped clear every hide on reveal.
      hides: slot => isRowStatusHidden(slot),
      clear: () => clears.hides(),
    },
    {
      // Model. Not suspended by search, unlike the tag and status chips above. The
      // vocabulary is the row list itself (no async fetch), so the selection is
      // settled on the same render as the rows: one predicate serves both roles.
      // No pinned exemption: the filter exists to find every session on a model,
      // and in exclude mode a pinned row on the hidden model is exactly what was
      // asked to leave the list.
      filtersRow: models.passes,
      narrows: () => models.active,
      exemptsPinned: false,
      isSearch: false,
      hides: slot => !models.passes(slot),
      clear: () => clears.models(),
    },
    {
      // "Started by". A session property like the model, with no pinned exemption
      // for the same reason: it is asked to find whose sessions these are.
      filtersRow: creators.passes,
      narrows: () => creators.active,
      exemptsPinned: false,
      isSearch: false,
      hides: slot => !creators.passes(slot),
      clear: () => clears.creators(),
    },
  ]
}

function makeInPinnedFolder(folderOf: SidebarRows['folderOf'], pinnedSubtree: ReadonlySet<string>): (slot: Slot) => boolean {
  return slot => {
    const folderId = folderOf(slot)
    return !!folderId && pinnedSubtree.has(folderId)
  }
}

/** The "Started by" line's two numbers: the rows every other dimension keeps,
 *  split by whether this filter shows them. */
function countCreators(rows: Slot[], dimensions: FilterDimension[], creators: SidebarRowFilters['creators']): CreatorCounts {
  if (!creators.active) return NO_CREATOR_COUNTS
  let matching = 0
  let hidden = 0
  for (const slot of rows) {
    if (!dimensions.every(d => d.filtersRow === null || d.filtersRow === creators.passes || d.filtersRow(slot))) continue
    if (creators.passes(slot)) matching += 1
    else hidden += 1
  }
  return { matching, hidden }
}

/** Over every row -- the collection the filter RENDERS -- not over the local ones. The
 *  two diverge for `running` and `recent`, whose predicates match peer rows: counting
 *  locals made those two badges under-report by exactly the remote rows the filter goes
 *  on to show. `unread` and `pinned` are local-only predicates, so the wider collection
 *  cannot add a match to them. */
function countStatus(
  rows: Slot[],
  matches: StatusMatches,
  status: SidebarRowFilters['status'],
  pinsFollowStatus: boolean,
  inPinnedFolder: (slot: Slot) => boolean,
  openKey: string | null,
): Record<SessionFilterKey, number> {
  const keys = Object.keys(matches) as SessionFilterKey[]
  const counts = {} as Record<SessionFilterKey, number>
  for (const key of keys) counts[key] = rows.filter(matches[key]).length
  // A paused Pinned chip counts only the pinned rows the other status chips still list.
  if (pinsFollowStatus) {
    const narrowing = keys.filter(key => status.active.has(key) && !status.paused.has(key))
    const passesChip = makePassesChip(matches, makeIsOpen(openKey))
    counts.pinned = rows.filter(slot => matches.pinned(slot) && (inPinnedFolder(slot) || narrowing.some(key => passesChip(key, slot)))).length
  }
  return counts
}

function makeIsOpen(openKey: string | null): (slot: Slot) => boolean {
  return slot => openKey !== null && localKeyOf(slot) === openKey
}

/** The chips the open chat can stop matching while you are in it: opening it marks
 *  it read, its turn ends, its last turn leaves the Recent window. Each passes it. */
export const OPEN_CHAT_CHIPS: ReadonlySet<SessionFilterKey> = new Set(['unread', 'running', 'recent'])

/** A status chip's admission: its own match, plus the open chat under `OPEN_CHAT_CHIPS`. */
function makePassesChip(matches: StatusMatches, isOpen: (slot: Slot) => boolean): (key: SessionFilterKey, slot: Slot) => boolean {
  return (key, slot) => matches[key](slot) || (OPEN_CHAT_CHIPS.has(key) && isOpen(slot))
}

/** Paused Pinned while another status chip narrows: pinned rows then follow the chips. */
function pinnedFollowsStatus(status: Pick<SidebarRowFilters['status'], 'active' | 'paused'>): boolean {
  return status.active.has('pinned') && status.paused.has('pinned') && [...status.active].some(key => !status.paused.has(key))
}

/** Peer rows are narrowed and ordered by exactly the same rules as local ones; only
 *  the local state each rule reads is origin-checked. */
function filterRows(rows: Slot[], dimensions: FilterDimension[], laneOrder: SidebarRows['laneOrder']): Slot[] {
  return rows
    .filter(slot => dimensions.every(d => d.filtersRow === null || d.filtersRow(slot)))
    .sort(laneOrder)
}

/** Outside a search, the status chips defer to list membership: `unread` ranks
 *  against backend state a single row cannot answer for alone. */
function makeRevealRegistry(dimensions: FilterDimension[], filteredSlots: Slot[]): RevealBlockingFilter[] {
  const shown = new Set(filteredSlots.map(sessionRowIdentity))
  const excluded = (slot: Slot) => !shown.has(sessionRowIdentity(slot))
  return dimensions.map(d => ({
    hides: (slot: Slot) => d.hides(slot, excluded),
    clear: d.clear,
  }))
}

function makeIsRowFolderHidden(
  active: boolean,
  hiddenSubtree: ReadonlySet<string>,
  folderOf: SidebarRows['folderOf'],
): SidebarRows['isRowFolderHidden'] {
  return slot => {
    if (!active) return false
    const folderId = folderOf(slot)
    return !!folderId && hiddenSubtree.has(folderId)
  }
}

/** Each shown crew group's filtered rows, in lane order: one key per group, so an
 *  empty group still has an entry. A row whose crew has no group stays out. */
function groupByCrew(groups: readonly { id: string }[], filteredSlots: Slot[]): Map<string, Slot[]> {
  const byCrew = new Map<string, Slot[]>(groups.map(g => [g.id, []]))
  for (const slot of filteredSlots) {
    const id = crewOf(slot)
    if (id) byCrew.get(id)?.push(slot)
  }
  return byCrew
}

function hideInCrews(byCrew: Map<string, Slot[]>, hidden: SidebarRows['isRowFolderHidden']): ReadonlyMap<string, Slot[]> {
  const out = new Map<string, Slot[]>()
  for (const [id, list] of byCrew) out.set(id, list.filter(slot => !hidden(slot)))
  return out
}

function indexByFolder(slots: readonly Slot[], folderOf: SidebarRows['folderOf']): Map<string, Slot[]> {
  const index = new Map<string, Slot[]>()
  for (const slot of slots) {
    const folderId = folderOf(slot)
    if (!folderId) continue
    const list = index.get(folderId)
    if (list) list.push(slot); else index.set(folderId, [slot])
  }
  return index
}

/** Two indices over the same membership rule: what this folder DRAWS, and what it
 *  HOLDS. Built together because they differ in exactly one input -- the row list --
 *  and a second walk written elsewhere would be free to disagree about which folder a
 *  row is filed in. */
function makeFolderTree(filteredSlots: Slot[], allSlots: Slot[], folderOf: SidebarRows['folderOf']): SidebarRows['folderTree'] {
  const shown = indexByFolder(filteredSlots, folderOf)
  const all = indexByFolder(allSlots, folderOf)
  return {
    rowsIn: folderId => shown.get(folderId) ?? NO_ROWS,
    allRowsIn: folderId => all.get(folderId) ?? NO_ROWS,
  }
}

function makeStaleSplit(listNarrowed: boolean, sortKey: SortKey, clock: () => number): SidebarRows['staleSplit'] {
  return (list, stale) => {
    const active = !listNarrowed && staleCollapseApplies(sortKey)
    return splitStaleSlots(list, active ? stale.collapseMs : 0, clock(), slot => lastActivityEpoch(slot) * 1000, stale.isExempt)
  }
}

interface ViewModel {
  pinned: ReadonlySet<string>
  pinnedRank: ReadonlyMap<string, number>
  isRunning: (slot: Slot) => boolean
  searchRanks: ReadonlyMap<string, number> | null
  drawnIndex: ReadonlyMap<string, number>
  /** The read open chat "Unread, then newest" still draws in the unread part. */
  heldUnread: ReadonlySet<string>
  folderOf: SidebarRows['folderOf']
}

const NO_KEYS: ReadonlySet<string> = new Set()

/** The open chat "Unread, then newest" still draws in the unread part though it
 *  is read. A row kept there only because the list is held still gets no mark:
 *  it moves once the pointer or keyboard leaves, not when another chat opens. */
function heldUnreadKeys(sortKey: SortKey, unreadFirst: ReadonlySet<string>, unread: ReadonlySet<string>, openKey: string | null): ReadonlySet<string> {
  if (sortKey !== 'unread-then-date' || openKey === null || unread.has(openKey) || !unreadFirst.has(openKey)) return NO_KEYS
  return new Set([openKey])
}

function makeViews(model: ViewModel): SidebarRows['views'] {
  return scene => {
    return {
      view: (slot, placement) => rowView(slot, placement, scene, model),
      windowOf: slot => {
        const key = localKeyOf(slot)
        const { renaming, revealFlash, nativeDragKey } = scene.local
        return {
          title: sessionDisplayTitle(slot),
          // The renaming, dragged and revealed rows never stub: each holds state a
          // remount would drop (the open row too, which laneRows reads from the
          // row-status store). The dnd-kit clause compares the raw key, as the drag
          // id is one; no peer row can be dragged.
          keepMounted: (key !== null && revealFlash?.kind === 'session' && revealFlash.key === key)
            || (key !== null && renaming.key === key)
            || (scene.drag?.type === 'session' && scene.drag.id === slot.key)
            || (key !== null && nativeDragKey === key),
        }
      },
    }
  }
}

/** Build the row model. Pass the previous result to keep the identity of every memoized
 *  output whose inputs did not change (and, while `frozen`, its filtered list). */
export function buildSidebarRows(inputs: SidebarRowInputs, previous?: SidebarRows | null): SidebarRows {
  const prev = previous ? memosOf.get(previous) : undefined
  const { rows, local, filters, clears, crewGroups, sortKey, clock, frozen } = inputs
  const { folderOf: slotFolders, pinned, pinnedRank, unread, running, recent, searchRanks, manualRank, drawnIndex, openKey } = local
  const { tags, search, status, folders: folderFilter } = filters
  // Read here, outside every compute: the drag freeze is the one place a build reads
  // the previous one's output.
  const frozenList = frozen ? (prev?.filteredSlots.value ?? NO_ROWS) : null

  const folderOfMemo = reuse(prev?.folderOf, [slotFolders], () => makeFolderOf(slotFolders))
  const isPinnedMemo = reuse(prev?.isPinned, [pinned], () => makeIsPinned(pinned))
  const isRunningMemo = reuse(prev?.isRunning, [running], () => makeIsRunning(running))
  const folderOf = folderOfMemo.value
  const isPinned = isPinnedMemo.value
  const isRunning = isRunningMemo.value

  // The running set re-sorts only `active-then-date` and the unread one only
  // `unread-then-date`, the sorts that read them.
  const unreadFirst = local.unreadFirst ?? unread
  const liftedSet = sortKey === 'active-then-date' ? running : sortKey === 'unread-then-date' ? unreadFirst : null
  const isLiftedMemo = reuse(prev?.isLifted, [sortKey, isRunning, liftedSet], () => makeIsLifted(sortKey, isRunning, unreadFirst))
  const isLifted = isLiftedMemo.value
  const laneOrder = reuse(prev?.laneOrder, [searchRanks, sortKey, pinned, pinnedRank, manualRank, liftedSet], () =>
    makeLaneOrder(searchRanks, sortKey, pinned, pinnedRank, isPinned, manualRank, isLifted))
  const statusMatches = reuse(prev?.statusMatches, [unread, running, recent, status.recentWindowMs, clock], () =>
    makeStatusMatches(unread, isRunning, recent, status.recentWindowMs, clock))
  const pinsFollowStatus = pinnedFollowsStatus(status)
  const isRowStatusHidden = reuse(prev?.isRowStatusHidden, [status.hidden, statusMatches.value], () =>
    makeIsRowStatusHidden(status.hidden, statusMatches.value))
  const dimensions = reuse(prev?.dimensions, [
    status.active, status.paused, status.hidden, tags.resolved, tags.raw, filters.models.passes, filters.models.active,
    filters.creators.passes, filters.creators.active,
    search.text, search.folderMatches, search.scope, searchRanks,
    statusMatches.value, isRowStatusHidden.value, folderFilter.hiddenSubtree, folderFilter.pinnedSubtree, slotFolders,
    clears.tags, clears.models, clears.creators, clears.search, clears.status, clears.folder, clears.hides, openKey,
  ], () => makeDimensions(filters, statusMatches.value, isRowStatusHidden.value, searchRanks, folderOf, clears, openKey, pinsFollowStatus))

  // Before the filter pass, as the chip counts always were: both read the clock for a
  // peer row's recency, and this keeps the two reads in their order.
  const statusCounts = reuse(prev?.statusCounts, [rows, statusMatches.value, status.active, status.paused, folderFilter.pinnedSubtree, slotFolders, openKey], () =>
    countStatus(rows, statusMatches.value, status, pinsFollowStatus, makeInPinnedFolder(folderOf, folderFilter.pinnedSubtree), openKey))
  const filteredSlots = reuse(prev?.filteredSlots, [rows, dimensions.value, laneOrder.value, frozen], () =>
    frozenList ?? filterRows(rows, dimensions.value, laneOrder.value))
  const creatorCounts = reuse(prev?.creatorCounts, [rows, dimensions.value, filters.creators.passes, filters.creators.active], () =>
    countCreators(rows, dimensions.value, filters.creators))
  const listNarrowed = dimensions.value.some(d => d.narrows !== null && d.narrows())
  const pinnedExemptNarrowing = dimensions.value.some(d => d.exemptsPinned && d.narrows !== null && d.narrows())
    && !pinsFollowStatus
  const filtersNarrowing = dimensions.value.some(d => !d.isSearch && d.narrows !== null && d.narrows())
  const revealBlockingFilters = reuse(prev?.revealBlockingFilters, [dimensions.value, filteredSlots.value], () =>
    makeRevealRegistry(dimensions.value, filteredSlots.value))

  const isRowFolderHidden = reuse(prev?.isRowFolderHidden, [folderFilter.active, folderFilter.hiddenSubtree, slotFolders], () =>
    makeIsRowFolderHidden(folderFilter.active, folderFilter.hiddenSubtree, folderOf))
  const hidden = isRowFolderHidden.value
  // The per-machine split: a crew group takes its rows out of the `Local` lanes, in
  // the same filtered order.
  const crewRows = reuse(prev?.crewRows, [crewGroups, filteredSlots.value], () =>
    groupByCrew(crewGroups, filteredSlots.value))
  const main = reuse(prev?.main, [crewRows.value, filteredSlots.value], () => (crewRows.value.size === 0
    ? filteredSlots.value
    : filteredSlots.value.filter(slot => !crewRows.value.has(crewOf(slot) ?? ''))))
  const crew = reuse(prev?.crew, [crewRows.value, hidden], () => hideInCrews(crewRows.value, hidden))
  const crewRowCount = reuse(prev?.crewRowCount, [crew.value], () =>
    [...crew.value.values()].reduce((n, list) => n + list.length, 0))
  const lane = main.value
  const flat = reuse(prev?.flat, [lane, folderFilter.active, hidden], () =>
    (folderFilter.active ? lane.filter(slot => !hidden(slot)) : lane))
  const ungrouped = reuse(prev?.ungrouped, [lane, slotFolders], () =>
    lane.filter(slot => !folderOf(slot)))
  const board = reuse(prev?.board, [lane, hidden], () =>
    lane.filter(slot => !isPeerRow(slot) && !hidden(slot)))
  const boardPeerCount = reuse(prev?.boardPeerCount, [lane], () =>
    lane.filter(isPeerRow).length)
  const folderTree = reuse(prev?.folderTree, [lane, rows, slotFolders], () =>
    makeFolderTree(lane, rows, folderOf))

  const result: SidebarRows = {
    filteredSlots: filteredSlots.value,
    listNarrowed,
    pinnedExemptNarrowing,
    pinsFollowStatus,
    filtersNarrowing,
    revealBlockingFilters: revealBlockingFilters.value,
    statusCounts: statusCounts.value,
    creatorCounts: creatorCounts.value,
    laneOrder: laneOrder.value,
    isRowFolderHidden: hidden,
    isRowStatusHidden: isRowStatusHidden.value,
    lanes: {
      main: lane,
      crew: crew.value,
      crewRowCount: crewRowCount.value,
      flat: flat.value,
      ungrouped: ungrouped.value,
      board: board.value,
      boardPeerCount: boardPeerCount.value,
    },
    folderTree: folderTree.value,
    folderOf,
    isPinned,
    isRunning,
    isLifted,
    staleSplit: makeStaleSplit(listNarrowed, sortKey, clock),
    views: makeViews({ pinned, pinnedRank, isRunning, searchRanks, drawnIndex, heldUnread: heldUnreadKeys(sortKey, unreadFirst, unread, local.unreadOpenKey ?? null), folderOf }),
  }
  memosOf.set(result, {
    folderOf: folderOfMemo, isPinned: isPinnedMemo, isRunning: isRunningMemo, isLifted: isLiftedMemo,
    laneOrder, statusMatches, isRowStatusHidden, dimensions, statusCounts, creatorCounts, filteredSlots, revealBlockingFilters,
    isRowFolderHidden, crewRows, main, crew, crewRowCount, flat, ungrouped, board, boardPeerCount, folderTree,
  })
  return result
}

/** One placement's view. The origin is checked once, here: `local` is the row's local
 *  key or null, and every local key-indexed value below is read only through it. */
function rowView(slot: Slot, placement: RowPlacement, scene: RowScene, model: ViewModel): SessionRowView {
  const local = localKeyOf(slot)
  const identity = sessionRowIdentity(slot)
  const { renaming, revealFlash, digits } = scene.local
  const isRenaming = local !== null && renaming.key === local
  const renamingHere = isRenaming && renaming.scope === placement.scope
  const revealing = local !== null && revealFlash?.kind === 'session' && revealFlash.key === local
  return {
    slot,
    identity,
    localKey: local ?? '',
    peerId: local === null ? slot.peer_id : undefined,
    peerName: local === null ? (slot.peer_name || slot.peer_id) : undefined,
    scope: placement.scope,
    navScope: placement.navScope,
    holdContainer: placement.holdContainer,
    dividerNext: placement.dividerNext,
    rowAnimEnabled: placement.rowAnimEnabled,
    rowMotionHeld: placement.rowMotionHeld ?? false,
    conductor: placement.conductor ?? null,
    folderConductor: placement.folderConductor ?? false,
    crew: placement.crew ?? null,
    // A crew window covers the chat pane, so no composer is visible to stage a
    // reference into — withhold "Reference in chat" on every row, same reason as
    // the no-active-slot case.
    crewWindowCovers: scene.crewWindow !== null,
    isOut: local !== null && scene.local.poppedOut.has(local),
    isPinned: local !== null && model.pinned.has(local),
    isRunning: model.isRunning(slot),
    heldUnread: local !== null && model.heldUnread.has(local),
    recent: local === null ? undefined : scene.local.recentRank.get(local),
    subagentCount: local === null ? 0 : (scene.local.subagentCounts[local] || 0),
    subagentApprovalCount: local === null ? 0 : (scene.local.subagentApprovalCounts[local] || 0),
    digitBadge: local !== null && digits ? digits.get(local) : undefined,
    isRenaming,
    renamingHere,
    renameValue: renamingHere ? renaming.value : '',
    revealFlash: revealing ? (revealFlash!.fading ? 'fade' : 'flash') : null,
    // A pinned rank is a LOCAL ordering: a peer row sits outside the pinned band and
    // refuses keyboard reorder, so a key collision cannot rewrite the local pin order.
    pinnedOrderIndex: local === null ? -1 : (model.pinnedRank.get(local) ?? -1),
    // Only while a drag is in flight, the one time the insertion line reads it: a
    // new row shifts every row's position, so carried at rest it would re-render
    // every row on every insertion (the displacement window exists to prevent
    // that). A drag start already re-renders every row through the shell.
    drawnOrderIndex: local === null || !scene.drag ? -1 : (model.drawnIndex.get(local) ?? -1),
    pinnedReorderEnabled: !model.searchRanks && local !== null,
    opensElsewhere: opensElsewhereOf(slot),
    folder: local !== null && scene.folderLabels ? (scene.folderLabels[model.folderOf(slot) ?? ''] ?? null) : null,
    shell: scene.shell,
  }
}

/** The page a LOCAL row's session lives on when the chat page does not render its
 *  surface, else null; a peer row opens as a window instead. A row's click goes
 *  there rather than switching the pane (`SessionRowView.opensElsewhere`). */
export function opensElsewhereOf(slot: Slot): string | null {
  return localKeyOf(slot) !== null && !isChatPageSurface(slot.surface ?? slot.mode)
    ? (slot.mode === 'member' && slot.agent ? `/members?member=${encodeURIComponent(slot.agent)}` : '/members')
    : null
}

/** Every `SessionRowView` field. A `Record` over `keyof`, so a field added to the view
 *  without a line here is a type error rather than a field equality never compares. */
const VIEW_FIELDS: Record<keyof SessionRowView, true> = {
  slot: true, identity: true, localKey: true, peerId: true, peerName: true, scope: true, navScope: true,
  holdContainer: true, dividerNext: true, rowAnimEnabled: true, rowMotionHeld: true, conductor: true,
  folderConductor: true, crew: true,
  crewWindowCovers: true, isOut: true, isPinned: true, isRunning: true, heldUnread: true, recent: true,
  subagentCount: true, subagentApprovalCount: true, digitBadge: true, isRenaming: true, renamingHere: true,
  renameValue: true, revealFlash: true, pinnedOrderIndex: true, drawnOrderIndex: true, pinnedReorderEnabled: true,
  opensElsewhere: true, folder: true, shell: true,
}
const VIEW_KEYS = Object.keys(VIEW_FIELDS) as (keyof SessionRowView)[]

/** Every `ConductorRowView` field, for the same reason as `VIEW_FIELDS`. */
const CONDUCTOR_FIELDS: Record<keyof ConductorRowView, true> = {
  depth: true, childCount: true, expanded: true, aggregate: true, orphanOf: true, orphanTitle: true, citesParent: true, anchorOnly: true,
}
const CONDUCTOR_KEYS = Object.keys(CONDUCTOR_FIELDS) as (keyof ConductorRowView)[]

function sameConductor(a: ConductorRowView | null, b: ConductorRowView | null): boolean {
  if (a === b) return true
  if (!a || !b) return false
  for (const key of CONDUCTOR_KEYS) {
    if (key === 'aggregate') {
      const x = a.aggregate
      const y = b.aggregate
      if (x === y) continue
      if (!x || !y || x.needsYou !== y.needsYou || x.running !== y.running) return false
    } else if (!Object.is(a[key], b[key])) {
      return false
    }
  }
  return true
}

/** Do two views render the same row? Field by field with `Object.is` (references for
 *  the slot and the shared shell), the conductor extras by value. This is the row's
 *  memo comparison, so a view rebuilt from unchanged inputs leaves the row alone. */
export function sameRowView(a: SessionRowView, b: SessionRowView): boolean {
  if (a === b) return true
  for (const key of VIEW_KEYS) {
    if (key === 'conductor') {
      if (!sameConductor(a.conductor, b.conductor)) return false
    } else if (key === 'crew') {
      if (!sameCrewView(a.crew, b.crew)) return false
    } else if (!Object.is(a[key], b[key])) {
      return false
    }
  }
  return true
}

/** The session-row action a guide step points at (`sessions.row-*`), if any:
 *  the row menu, also for a `ui.find` whose opener it is (a menu item under
 *  it), or the row control a `ui.find` is located on (fork, ✕), and on a
 *  title-only card (`compact`) at that find's open step too. */
export function guideStepOnRowControl(step: GuideStepPlan | null | undefined, compact: boolean): string | undefined {
  const t = step?.target
  const sought = compact && step?.complete.kind === 'reach' ? step.complete.targets[0] : undefined
  const id = t?.kind === 'location' ? t.id
    : t?.kind === 'find-container' ? t.opener ?? (sought?.kind === 'find' ? sought.query.location : undefined)
      : t?.kind === 'find' ? t.query.location
        : undefined
  return id?.startsWith('sessions.row-') ? id : undefined
}
