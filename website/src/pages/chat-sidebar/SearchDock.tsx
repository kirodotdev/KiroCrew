/** The dock over the lanes. Its field is the search row's controls: the lane
 *  cycle button and the sort and filter menu (status chips with the Recent
 *  window, sort, folder order, dormant collapse, tags, models, "Started by",
 *  folders), with the label tables its rows and chips name. Its shelf, under the
 *  search capsule, holds the active filter chips (tags, models, "Started by",
 *  status, hides) and the
 *  list-level notices (seed, crew names, read failures, close refusal, folder
 *  writes and order, create, rename, title, peer sessions). */
import { offlineProps } from '../../utils/offline'
import { readsOffline } from '../../lib/offlineReading'
import { Fragment, useId, useLayoutEffect, useRef } from 'react'
import { AnimatePresence, motion } from 'framer-motion'
import { X, ArrowUpDown, TextSearch, EyeOff, ZapOff, ChevronRight, Clock, Check, List, ListTree, Pin, RotateCcw, Rows3, Server, Pause, Play, WifiOff, Loader2 } from 'lucide-react'
import ErrorNotice, { HiddenWhileWaiting } from '../../components/ErrorNotice'
import { NewChatNoticeBanner } from './NewChatNoticeBanner'
import FolderGlyph from '../../components/FolderGlyph'
import { useQuery } from '@tanstack/react-query'
import { useLocation } from 'react-router-dom'
import { DropdownMenu, DropdownMenuTrigger, DropdownMenuGroup, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuSub, DropdownMenuSubTrigger, DropdownMenuSubContent } from '../../components/ui/dropdown-menu'
import { setCloseRefused } from '../../store/chatSlice'
import { api } from '../../api/client'
import { isPermissionRefusal } from '../../api/apiError'
import { isInstancesDisabledError } from '../../utils/instancesDisabled'
import { errMessage } from '../../utils/thunkError'
import { Btn, IconButton } from '../../components/ui'
import SimpleSelect from '../../components/SimpleSelect'
import { isEmbeddedPane } from '../../lib/embedded'
import { crewModeEnabled } from '../../lib/crewMode'
import { SearchFilterBar, FilterMenuButton, FilterChip, FILTER_CHIP_ROW_CLS, FilterMenuLabel, FilterMenuContent, type FilterChipPause } from '../../components/SearchFilterBar'
import { FOLDER_SORT_MODES, folderHasCreatedStamp, type FolderSortMode } from '../../utils/folderTree'
import { type RecentUnit, RECENT_WINDOW_PRESETS, formatRecentWindow } from '../recentWindow'
import { STALE_COLLAPSE_PRESETS_MS } from '../staleCollapse'
import { SORT_LABEL_KEY, staleCollapseApplies, type SortKey } from '../chat/sessionOrder'
import { i18nT } from '../../i18n/t'
import { openGlobalChatSearch } from '../../components/globalChatSearch/globalChatSearchStore'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { fmtList } from '../../i18n/format'
import type { SessionFilterKey } from './types'
import { SESSION_FILTERS } from './filters'
import { modelFilterLabel } from './models'
import { CreatorFilterChip, CreatorFilterSection } from './creatorFilterMenu'
import { SIDEBAR_SEARCH_INPUT_ID, SIDEBAR_SEARCH_SCOPE_CHIP_ID, sessionSearchPlaceholder } from './searchScope'
import { DisclosureChevron } from './chrome'
import { keepRowInMenuView } from '../../lib/menuRowReveal'
import { RadioChipGroup, radioChip } from '../../components/RadioChipGroup'
import { renderResumeAllRow } from './resumeAll'
import type { SidebarScope } from './scope'
import RemoveMergedCrChips from './RemoveMergedCrChips'

/** The unread-first toggle's note, which the toggle names as its description. One
 *  sort menu is open at a time and its content mounts only while open, so one id. */
const UNREAD_FIRST_NOTE_ID = 'folder-order-unread-first-note'
/** The sort rows' caption while a search ranks the list, named by each row as its description. */
const SEARCH_SORT_CAPTION_ID = 'sidebar-search-sort-caption'

/**
 * The menu's Folders section, its separator included. Opened for it (`reveal`, the board
 * notice's Show), it takes focus on its heading and stays in view while the menu settles:
 * it sits last, so a menu taller than the room below the funnel would otherwise open with
 * it out of sight, and a keyboard reader's first arrow would start from the top. Radix
 * leaves a focus already inside the menu where it is.
 */
function FoldersSection({ reveal, children }: { reveal: boolean; children: React.ReactNode }) {
  const ref = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const el = ref.current
    const menu = reveal ? el?.closest<HTMLElement>('[role="menu"]') : null
    if (!menu || !el) return
    el.querySelector<HTMLElement>('[role="menuitem"]')?.focus({ preventScroll: true })
    return keepRowInMenuView(menu, () => el)
  }, [reveal])
  return (
    <DropdownMenuGroup ref={ref} data-testid="folder-filter-section">
      <DropdownMenuSeparator />
      {children}
    </DropdownMenuGroup>
  )
}

/**
 * A pill for one duration choice, shared by the Recent window presets and — on a
 * phone, where those options render inline rather than in a flyout — the
 * dormant-collapse thresholds. One component so the two lists cannot drift, and
 * so the duplicated class/style pair does not read as copy-paste.
 *
 * `role="radio"`, not the toggle-button `aria-pressed`: each list is one choice
 * out of a mutually exclusive set, so a screen reader must hear "which one is in
 * effect", not "this toggle is on". The caller wraps the chips in the shared
 * `RadioChipGroup` so the set is one named group, matching the desktop
 * submenu's `menuitemradio` grammar. The group owns the roving tab stop (the
 * checked chip, or the first when a custom Recent window matches no preset) and
 * the arrow keys; `selectOnArrow` keeps #22330's "arrow moves AND selects", since
 * a duration pick here is cheap and undone by the next arrow.
 */
function DurationChip({ label, selected, onSelect }: { label: string; selected: boolean; onSelect: () => void }) {
  return (
    <button
      type="button"
      {...radioChip(selected)}
      className="px-2 py-0.5 rounded-full text-[11px] cursor-pointer border transition-colors"
      style={selected
        ? { background: 'color-mix(in srgb, var(--ok) 12%, transparent)', color: 'var(--ok)', borderColor: 'color-mix(in srgb, var(--ok) 35%, transparent)' }
        : { background: 'transparent', color: 'var(--muted)', borderColor: 'var(--border)' }}
      // A plain button is not a menu item, so clicking it leaves the host menu
      // open on its own — Radix dismisses on an item select or an outside
      // pointer-down, neither of which this is (verified in a browser).
      onClick={onSelect}
    >
      {label}
    </button>
  )
}

/**
 * Catalog keys for the filter rows, chips and tooltips.
 *
 * Keys, not copy: these tables are module-level, so an `i18nT()` call here would
 * resolve once at boot and never follow a language switch — the lookup happens
 * where each label renders. Shaped as flat `Record`s of full literal keys and
 * indexed inline at the `i18nT()` call, because that is the form
 * `scripts/check-i18n-keys.mjs` can resolve statically; a key it cannot resolve
 * is a key it cannot verify exists.
 */
export const FILTER_LABEL_KEY: Record<SessionFilterKey, string> = {
  unread: 'pages.chatSidebar.filter_unread',
  running: 'pages.chatSidebar.filter_running',
  pinned: 'pages.chatSidebar.filter_pinned',
  recent: 'pages.chatSidebar.filter_recent',
  cron: 'pages.chatSidebar.filter_cron',
  crew: 'pages.chatSidebar.filter_crew',
}
export const FILTER_DESCRIPTION_KEY: Record<SessionFilterKey, string> = {
  unread: 'pages.chatSidebar.filter_unread_description',
  running: 'pages.chatSidebar.filter_running_description',
  pinned: 'pages.chatSidebar.filter_pinned_description',
  recent: 'pages.chatSidebar.filter_recent_description',
  cron: 'pages.chatSidebar.filter_cron_description',
  crew: 'pages.chatSidebar.filter_crew_description',
}

/** The status chips drawn in a row of their own above the shared status-chip row,
 *  which holds the first four and must not grow (max-two-buttons-per-row). */
const OWN_ROW_CHIPS: ReadonlySet<SessionFilterKey> = new Set(['cron', 'crew'])

/** Sort options, in menu order. The label lives in `SORT_LABEL_KEY`. */
const SORT_OPTIONS: { value: SortKey }[] = [
  { value: 'date-desc' },
  { value: 'date-asc' },
  { value: 'created-desc' },
  { value: 'created-asc' },
  { value: 'name-asc' },
  { value: 'name-desc' },
  // The person's own drag order, under Name. A drop between two rows in any
  // sort switches to it, so it is checked whenever the list is in that order.
  { value: 'manual' },
  // The running sessions on top, the rest newest first. Last, so the rows above
  // keep the places people know them by.
  { value: 'active-then-date' },
  // The unread sessions on top, the rest newest first.
  { value: 'unread-then-date' },
]
// Kept beside `SortKey`, where the manual order's notice reads it too.
export { SORT_LABEL_KEY }
/** Catalog key per folder sort mode -- the "Folder order" rows in the same menu.
 *  Three rows because there are three modes; the list itself is
 *  `FOLDER_SORT_MODES`, so a fourth mode fails typing here rather than rendering
 *  with no label. */
export const FOLDER_SORT_LABEL_KEY: Record<FolderSortMode, string> = {
  custom: 'pages.chatSidebar.folder_order_custom',
  name: 'pages.chatSidebar.folder_order_name',
  created: 'pages.chatSidebar.folder_order_created',
}

/** The ONE notice for a failed ['instances'] read issued by the rows'
 *  runs-elsewhere chips, mounted only where InstanceTabBar is not: an embedded pane (the bar never
 *  polls there) and a top-level /embed/* route (that layout has no top bar).
 *  Everywhere else the bar shows the same failure, so a second notice would
 *  duplicate it. Both stay silent on two denials: `instances_disabled` (the feature
 *  is off, `isInstancesDisabledError`) and `owner_only` (the list is not this
 *  person's to read, `isPermissionRefusal`). The route's other 403s
 *  (Slack-origin) are real authorization failures and show on both. */
function RemoteCrewNamesError() {
  const { pathname } = useLocation()
  const topBarAbsent = isEmbeddedPane() || pathname.startsWith('/embed/')
  // Same key and fetcher as the chips, so this observer adds no request.
  const { error } = useQuery({
    queryKey: ['instances'],
    queryFn: () => api.listInstances(),
    enabled: topBarAbsent,
  })
  if (!topBarAbsent || !error || isInstancesDisabledError(error) || isPermissionRefusal(error)) return null
  // Lead with what failed in product terms; the server's text follows it.
  const detail = errMessage(error)
  return (
    <div className="mx-2 mt-2 shrink-0">
      <ErrorNotice
        variant="inline"
        className="flex-wrap w-full"
        title={detail ? i18nT('components.instanceTabBar.instances_load_failed') : undefined}
        message={detail || i18nT('components.instanceTabBar.instances_load_failed')}
        askAgent
        testId="remote-crew-names-error"
      />
    </div>
  )
}

/** The tag filter's one aggregate chip: every active tag as a swatch plus its name,
 *  one click clears them all. Not a `FilterChip`, whose label is a string, but it
 *  wears the same paused look (dashed border, dimmed) with `pausedLabel`, the
 *  reason the search lifted it, as tooltip and `aria-describedby` text: the person
 *  did not choose this pause, and focus never shows a native tooltip. */
function TagFilterChip({ tags, clearLabel, pausedLabel, onClear }: {
  tags: { id: string; name: string; color: string }[]
  clearLabel: string
  pausedLabel?: string
  onClear: () => void
}) {
  const pausedId = useId()
  return (
    <button
      type="button"
      data-testid="tag-filter-chip"
      className={`inline-flex items-center gap-1 max-w-full pl-2 pr-1 py-0.5 rounded-full text-[11px] cursor-pointer transition-colors bg-bg-elevated/60 border border-border text-muted hover:text-text${pausedLabel ? ' border-dashed opacity-70' : ''}`}
      onClick={onClear}
      // Paused keeps the clear action in the hover text, as `FilterChip` does.
      title={pausedLabel ? `${pausedLabel} · ${clearLabel}` : clearLabel}
      aria-label={clearLabel}
      aria-describedby={pausedLabel ? pausedId : undefined}
    >
      {pausedLabel && <span id={pausedId} className="sr-only">{pausedLabel}</span>}
      {/* Swatch carries the colour, the name stays in body text: a pale
          tag on this surface can fall near 2:1 contrast at 11px. */}
      <span className="truncate inline-flex items-center gap-1.5">
        {tags.map(t => (
          <span key={t.id} className="inline-flex items-center gap-1">
            <span
              aria-hidden="true"
              className="w-2 h-2 shrink-0 rounded-full border border-border"
              style={{ background: t.color }}
            />
            {t.name}
          </span>
        ))}
      </span>
      <X size={11} className="shrink-0" />
    </button>
  )
}

/** The dock's two slots, field first, as `ListDock` takes them. */
export function renderSearchDock(shell: SidebarScope): { field: React.ReactNode; shelf: React.ReactNode } {
  const { activeFilters, activeModelKeys, activeModelRows, activeTagIds, activeTagNames, autoTitleError,
    availableLanes, boardLaneActive, changeRecentUnit, clearHiddenFilters, clearModelFilter, clearTagFilter,
    closeRefused, columnsError, columnsFailed, columnsReady, creatorFilter, commitRecentAmount, conductorView, connected, cycleLane, dismissSortError,
    dismissUnfiledAboveFoldersError, dispatch,
    filterCounts, filterHiddenFolders, filterSortOpen, filtersPaused, pausedFilters, flatLaneActive, folderActionError, groupByKind, toggleGroupByKind,
    folderFilterRows, folderOfflineNotice, gatewayConnecting, folderReorderHint, folderReorderHintRef, folderRowsDrawn, folderSortMode,
    folderSortMut, folderSortRead, folders, foldersError, foldersFailed, foldersShelved,
    hasRemoteExecutedRow, hiddenFilters, hiddenFolderCount, instanceSessions, isMobile, lane,
    laneSwitchLabel, listNarrowed, manualOrderError, modelFilterInverted, modelFilterRows, newChatError, newChatNotice, nextLane, pinnedOrderError, prStatusRefreshError,
    recentAmountDraft, recentUnitDraft, recentWindowMs, refetchColumns, refetchFolders, remoteSessionsError,
    renameError, searchRanked, seedError, seedErrorReport, seedStateLanesMutation, selectRecentPreset, setAllFiltersPaused, toggleFilterPaused,
    setAutoTitleError, setFilterSortOpen, setFolderActionError, setFolderOfflineNotice, setManualOrderError, setModelFilterExcluded, setNewChatError, setNewChatNotice,
    setPinnedOrderError, setPrStatusRefreshError, setRecentAmountDraft, setRenameError, setSeedError, setSlotFilter, setSortKey, setStaleCollapseMs,
    setToggleSaveFailed, showAllFolders, slotFilter, slotSearchActive, sortError, sortKey, staleCollapseMs, tagFilterRows, toggleFilter,
    toggleFolderFilter, toggleFoldersShelved, toggleFoldersUnreadFirst, foldersUnreadFirst, toggleHideFilter, toggleModelFilter, toggleSaveFailed,
    toggleTagFilter, toggleUnfiledAboveFolders, unfiledAboveFolders, unfiledAboveFoldersError } = shell
  // The folder order is saved on the gateway, so an embedded pane offline
  // holds the reorder hint's switch.
  const sortHeld = readsOffline() && !connected && !gatewayConnecting
  // Each list read's notice text, also given to the Retry beside it (HiddenWhileWaiting).
  const foldersNotice = errMessage(foldersError) || i18nT('components.errorBoundary.something_went_wrong')
  const columnsNotice = errMessage(columnsError) || i18nT('components.errorBoundary.something_went_wrong')
  // The Pinned wording only when pins really follow the other chips; otherwise a plain pause.
  const pinsFollow = shell.sidebarRows.pinsFollowStatus
  const pausedSuffix = (key: SessionFilterKey): string => key === 'pinned' && pinsFollow
    ? i18nT('pages.chatSidebar.pinned_paused_suffix')
    : i18nT('pages.chatSidebar.filter_paused_suffix')
  const chipPause = (key: Parameters<typeof toggleFilterPaused>[0], filterLabel: string): FilterChipPause => ({
    paused: pausedFilters.has(key),
    onToggle: () => toggleFilterPaused(key),
    pauseLabel: i18nT('pages.chatSidebar.pause_named_filter', { filter: filterLabel }),
    resumeLabel: key === 'pinned' && pinsFollow
      ? i18nT('pages.chatSidebar.paused_pinned_chip_title', { filter: filterLabel })
      : i18nT('pages.chatSidebar.resume_named_filter', { filter: filterLabel }),
    pausedText: pausedSuffix(key),
    pauseHint: i18nT('pages.chatSidebar.filter_chip_pause_hint'),
    resumeHint: i18nT('pages.chatSidebar.filter_chip_resume_hint'),
  })
  const field = (
        // Search with inline sort/filter control — the shared list-panel
        // search row (components/SearchFilterBar), also mounted by the Crew
        // Members roster.
      <SearchFilterBar
        placeholder={sessionSearchPlaceholder(shell.searchScope)}
        clearLabel={i18nT('pages.chatSidebar.clear_search')}
        value={slotFilter} id={SIDEBAR_SEARCH_INPUT_ID}
        aria-describedby={shell.searchScope.folder ? SIDEBAR_SEARCH_SCOPE_CHIP_ID : undefined}
        onChange={setSlotFilter}
        readOnly={(readsOffline() && !connected && !gatewayConnecting) || undefined}
        {...(readsOffline() && !connected && !gatewayConnecting ? offlineProps(false, i18nT('utils.offline.search_sessions')) : {})}
        trailingCount={availableLanes.length > 1 ? 2 : 1}
        trailing={(
          <>
            {/* ONE button cycling tree -> conductor -> flat, skipping any lane that
             *  cannot render (see `availableLanes`). Deliberately not a segmented
             *  control: the sidebar's chrome stays Raycast-plain, so the icon shows
             *  the lane you are IN and the copy names where the next press goes.
             *  Hidden entirely when only the tree is available, which is the
             *  pre-existing "no folders, nothing to flatten" case. */}
            {availableLanes.length > 1 && (
            <IconButton
              /* This row's 24px box and lane tint, with no press scale, like the funnel beside it. */
              className={`relative w-6 h-6 p-0 flex items-center justify-center transition-colors active:scale-100 ${lane !== 'tree' ? 'text-accent bg-accent-subtle hover:text-accent hover:bg-accent-subtle' : ''}`}
              onClick={cycleLane}
              /* The name describes the ACTION and is derived from `nextLane`, not
               * from the lane in view: this is the feature's only entry point, so a
               * label naming the current lane tells every user -- and every screen
               * reader -- that the press goes somewhere it does not.
               *
               * With a board configured the toggle flattens INSIDE each column rather
               * than producing the single flat lane, so the copy must not promise
               * "all chats without folders" (one combined list).
               *
               * No `title`: `IconButton` shows this name as its hint, on hover and
               * on keyboard focus, where a native tooltip never shows. */
              aria-label={laneSwitchLabel}
              /* NOT `aria-pressed`. This cycles three positions, and a boolean would
               * announce the same "pressed" for conductor and for flat -- two different
               * states told apart by nothing a screen reader hears. The lane in view is
               * named instead, which is the fact a reader actually wants. */
              data-lane={lane}
              data-next-lane={nextLane}
              data-testid="flat-view-toggle"
            >
              {/* Crossfaded rather than hard-swapped. One persistent button showing two
                * different drawings on press reads as two different buttons -- a blind
                * read of this control reported exactly that confusion -- and a short
                * dissolve is what says "the same button changed" instead.
                *
                * The icon takes no pointer events, so the node under the cursor is the
                * button that carries the hint's handlers, never the animated span. */}
              <AnimatePresence mode="wait" initial={false}>
                <motion.span
                  key={conductorView ? 'conductor' : 'list'}
                  initial={{ opacity: 0 }}
                  animate={{ opacity: 1 }}
                  exit={{ opacity: 0 }}
                  transition={{ duration: 0.12 }}
                  className="flex items-center justify-center pointer-events-none"
                  data-testid="flat-view-toggle-icon"
                >
                  {conductorView ? <ListTree size={14} /> : <List size={14} />}
                </motion.span>
              </AnimatePresence>
            </IconButton>
            )}
            <DropdownMenu open={filterSortOpen !== false} onOpenChange={setFilterSortOpen}>
              <DropdownMenuTrigger asChild>
                {/* The funnel holds the way back, so while a hide withholds rows its
                    title says both that something is withheld and how much.

                    Warn, not accent: the view toggle immediately beside it tints accent
                    to mean "this lane is active", so one accent doing both jobs reads as
                    the toggle's own state rather than as a population kept off screen.

                    The count does NOT go in the accessible name. A button's name names
                    the button; a count that changes under the reader belongs in content,
                    and every lane draws it as content — a reveal row where there are
                    folder headers to hang one from, the lane notice in a board. That also
                    keeps the name stable for a reader navigating by control name. Both
                    numbers read `hiddenFolderCount`, so they cannot disagree. */}
                <FilterMenuButton
                  title={hiddenFolderCount > 0
                    ? i18nT('pages.chatSidebar.sort_filter_sessions_hidden', { count: hiddenFolderCount })
                    : i18nT('pages.chatSidebar.sort_filter_sessions')}
                  aria-label={i18nT('pages.chatSidebar.sort_and_filter_sessions')}
                  {...(readsOffline() && !connected && !gatewayConnecting ? offlineProps(false, i18nT('utils.offline.filter_sessions')) : {})}
                  badge={filterCounts['unread']}
                  className={hiddenFolderCount > 0 ? 'text-warn' : undefined}
                  data-folder-hide-active={hiddenFolderCount > 0 ? String(hiddenFolderCount) : undefined}
                />
              </DropdownMenuTrigger>
              <FilterMenuContent align="end">
                {/* Built only while the menu is open: Radix mounts the content
                    on open, and this closure runs then. Built inline it ran on
                    every render of the sidebar, menu closed, and its labels (the
                    window presets' number formatting among them) were part of the
                    longest task of opening the chat page. */}
                <RenderWhenOpen render={() => (<>
                {/* Search all chats: every matching message across chats (⌘⇧F). */}
                <DropdownMenuItem onSelect={openGlobalChatSearch} data-testid="search-all-chats">
                  <TextSearch size={14} className="shrink-0" aria-hidden="true" />
                  <span className="flex-1 truncate">{i18nT('components.globalChatSearch.title')}</span>
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <FilterMenuLabel>{i18nT('pages.chatSidebar.filter')}</FilterMenuLabel>
                {SESSION_FILTERS.map(filterDef => {
                  const active = activeFilters.has(filterDef.key)
                  const hidden = hiddenFilters.has(filterDef.key)
                  const slotCount = filterCounts[filterDef.key] ?? 0
                  // The Crew Mode row is offered once a chat runs on the conductor
                  // (a row the server stamps `crew_mode_root`), and stays while the
                  // filter is on. With no such chat, on a gateway without Crew Mode
                  // included, the menu reads as it does today.
                  // In a build without conductor mode (LTS) the row is never offered.
                  // The Scheduled jobs row follows the same rule: offered once a job's
                  // chat is listed, and kept while its show-only or hide is on.
                  if (filterDef.key === 'crew' && (!crewModeEnabled() || (!active && !hidden && slotCount === 0))) return null
                  if (filterDef.key === 'cron' && !active && !hidden && slotCount === 0) return null
                  const isRecent = filterDef.key === 'recent'
                  if (isRecent) {
                    // The window picker is a NESTED FLYOUT on a wide viewport and
                    // renders INLINE on a phone. Radix hardcodes a submenu to
                    // side="right" and only lets its popper shift on the cross
                    // axis, so at phone width neither side fits: the flyout lands
                    // on whichever side overflows less and is cut off by the
                    // viewport (measured at 390px: 249px wide, 192px of it past
                    // the right edge, --radix-popper-available-width: 57px). No
                    // width or padding tuning can recover that — the flyout has
                    // nowhere to go beside a menu that already spans most of the
                    // screen, so on a phone the options come inline instead.
                    const picker = (
                      // Non-menu-item controls: stop click/keydown from reaching
                      // Radix so choosing a window doesn't dismiss the menu
                      // (mirrors the folder-rename input pattern).
                      // eslint-disable-next-line jsx-a11y/no-static-element-interactions -- the three handlers only stopPropagation, so this wrapper has no action of its own for a keyboard to reach; the chips and the number input inside are the real controls and each is separately focusable
                      <div
                        onClick={e => e.stopPropagation()}
                        onMouseDown={e => e.stopPropagation()}
                        onKeyDown={e => e.stopPropagation()}
                      >
                        <RadioChipGroup selectOnArrow ariaLabel={i18nT(FILTER_LABEL_KEY.recent)} className="flex flex-wrap gap-1 px-1 mb-2">
                          {RECENT_WINDOW_PRESETS.map(preset => (
                            <DurationChip
                              key={preset.ms}
                              label={preset.label}
                              selected={recentWindowMs === preset.ms}
                              onSelect={() => selectRecentPreset(preset.ms)}
                            />
                          ))}
                        </RadioChipGroup>
                        <div className="px-1 text-[12px] text-muted">
                          <div className="mb-1">{i18nT('pages.chatSidebar.custom')}</div>
                          <div className="flex items-center gap-1.5">
                            {/* Draft-string value so the field can be cleared
                                / partially typed; commit + clamp on blur or
                                Enter. Unit changes commit immediately but keep
                                the amount as-typed (no re-derivation flip). */}
                            <input
                              type="number"
                              min={1}
                              max={9999}
                              value={recentAmountDraft}
                              onChange={e => setRecentAmountDraft(e.target.value)}
                              onBlur={commitRecentAmount}
                              onKeyDown={e => { if (e.key === 'Enter') { e.preventDefault(); commitRecentAmount() } }}
                              aria-label={i18nT('pages.chatSidebar.custom_recency_amount')}
                              className="w-12 shrink-0 px-1.5 py-0.5 rounded border border-border bg-bg-elevated text-text text-[12px]"
                            />
                            <SimpleSelect
                              value={recentUnitDraft}
                              onChange={v => changeRecentUnit(v as RecentUnit)}
                              className="px-1.5 py-0.5 text-[12px] rounded"
                              options={['minutes', 'hours', 'days']}
                              optionLabels={[i18nT('pages.chatSidebar.min'), i18nT('pages.chatSidebar.hours'), i18nT('pages.chatSidebar.days')]}
                              aria-label={i18nT('pages.chatSidebar.custom_recency_unit')}
                              // Was `flex-1 min-w-0` on the old <select>; the
                              // trigger's chrome is fixed inside ui/select.tsx,
                              // but the flex sizing has to survive on the
                              // wrapper div that replaces it as the flex item.
                              style={{ flex: '1 1 0%', minWidth: 0 }}
                            />
                          </div>
                        </div>
                      </div>
                    )
                    const rowBody = (
                      <>
                        {filterDef.icon(active)}
                        <span className="flex-1 truncate">
                          {i18nT(FILTER_LABEL_KEY[filterDef.key])}
                          <span className="text-muted"> · {formatRecentWindow(recentWindowMs)}</span>
                          {slotCount > 0 ? ` (${slotCount})` : ''}
                          {active && pausedFilters.has('recent') && <span className="text-muted"> · {i18nT('pages.chatSidebar.filter_paused_suffix')}</span>}
                        </span>
                        {active && (pausedFilters.has('recent') ? <Pause size={14} className="text-muted shrink-0" aria-hidden="true" /> : <Check size={14} className="text-accent shrink-0" />)}
                      </>
                    )
                    if (isMobile) {
                      // Inline: the row keeps its only job (toggle the filter) and
                      // the window options sit under it, one tap each. No chevron
                      // — there is nothing left to open.
                      //
                      // The picker is NOT gated on the filter being active. It was,
                      // on the reasoning that picking a window did not enable the
                      // filter so an always-visible picker reported an effect it
                      // was not having — and picking now DOES enable it, at the
                      // commit seam, for every viewport. Keeping the gate would be
                      // the per-modality thinking that caused this defect.
                      return (
                        <Fragment key={filterDef.key}>
                          <DropdownMenuItem
                            onSelect={e => { e.preventDefault(); toggleFilter('recent') }}
                          >
                            {rowBody}
                          </DropdownMenuItem>
                          <div className="px-2 pb-1">{picker}</div>
                        </Fragment>
                      )
                    }
                    // Flyout. The whole row is a single SubTrigger (one focusable
                    // menu item with correct roving-tabindex). Toggling the
                    // filter must be reachable by every input modality:
                    //  - pointer: onClick toggles; we deliberately do NOT
                    //    preventDefault so Radix's own click-to-open still fires.
                    //  - keyboard: Radix routes Enter/Space/ArrowRight to open the
                    //    submenu and the SubTrigger is a div (no synthetic click),
                    //    so onClick never fires for keys. onKeyDown toggles on
                    //    Enter/Space (preventDefault suppresses Radix's open for
                    //    just those keys); ArrowRight falls through and opens.
                    return (
                      <DropdownMenuSub key={filterDef.key}>
                        <DropdownMenuSubTrigger
                          onClick={() => toggleFilter('recent')}
                          onKeyDown={e => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault()
                              toggleFilter('recent')
                            }
                          }}
                        >
                          {rowBody}
                          <ChevronRight size={13} className="text-muted shrink-0" />
                        </DropdownMenuSubTrigger>
                        <DropdownMenuSubContent className="min-w-[190px] p-2">
                          {picker}
                        </DropdownMenuSubContent>
                      </DropdownMenuSub>
                    )
                  }
                  const filterLabel = i18nT(FILTER_LABEL_KEY[filterDef.key])
                  const canHide = !!filterDef.hideStorageKey
                  const showRow = (
                    <DropdownMenuItem
                      key={filterDef.key}
                      // Keep the menu open so multiple filters can be toggled.
                      onSelect={e => { e.preventDefault(); toggleFilter(filterDef.key) }}
                      className={canHide ? 'flex-1 min-w-0' : undefined}
                    >
                      {filterDef.icon(active)}
                      <span className="flex-1 truncate">{filterLabel}{slotCount > 0 ? ` (${slotCount})` : ''}{active && pausedFilters.has(filterDef.key) && <span className="text-muted"> · {pausedSuffix(filterDef.key)}</span>}</span>
                      {active && (pausedFilters.has(filterDef.key) ? <Pause size={14} className="text-muted shrink-0" aria-hidden="true" /> : <Check size={14} className="text-accent shrink-0" />)}
                    </DropdownMenuItem>
                  )
                  if (!canHide) return showRow
                  // Two menu items drawn as one row, not a button nested in one: a
                  // focusable control inside a menuitem is skipped by the menu's
                  // roving focus and read as part of the row's name. The second
                  // item sits where the check mark would go and is offered only
                  // while show-only is OFF: with it on, the row carries its check
                  // like every other filter row, so a click anywhere on it, the
                  // check included, turns show-only off as it always did, and going
                  // from show-only straight to a hide is two clicks on purpose.
                  // While the chip is hiding the item draws the lit hide icon;
                  // otherwise the icon appears on row hover or focus, and always on
                  // touch screens, which have no hover. The wrapper stays in place
                  // either way so the row is not remounted, which would drop the
                  // menu's focus from it, when show-only flips. The styling sits on
                  // the wrapper and the icon slot, not on the menu primitives.
                  // The wrapper fades with the same `transition-colors` the menu
                  // items carry: an instant wrapper over fading items leaves the
                  // eye item's own padded focus box behind for a beat when the
                  // pointer leaves the row.
                  const hideLabel = hidden
                    ? i18nT('pages.chatSidebar.filter_unhide_named', { filter: filterLabel })
                    : i18nT('pages.chatSidebar.filter_hide_named', { filter: filterLabel })
                  // "In progress" gets a named "Not in progress" row instead of the
                  // hover-only EyeOff button, so hiding running sessions is discoverable
                  // without hovering. Unread, Pinned, Scheduled jobs and Conductor mode keep the EyeOff. The row stays
                  // in the menu while show-only is on, so the menu keeps its shape:
                  // toggleHideFilter clears show-only and toggleFilter drops the hide,
                  // so one click moves between the two.
                  const notRow = filterDef.key === 'running'
                  return (
                    <Fragment key={filterDef.key}>
                      <div
                        role="group"
                        className="group/filter flex items-center rounded-md transition-colors hover:bg-bg-hover focus-within:bg-bg-hover"
                      >
                        {showRow}
                        {!active && !notRow && (
                          <DropdownMenuItem
                            aria-label={hideLabel}
                            title={hideLabel}
                            onSelect={e => { e.preventDefault(); toggleHideFilter(filterDef.key) }}
                            className="group/hide shrink-0"
                            data-testid={`filter-hide-${filterDef.key}`}
                            data-filter-hidden={hidden ? 'true' : undefined}
                          >
                            <span
                              className={hidden
                                ? 'inline-flex size-3.5 items-center justify-center rounded bg-accent-subtle text-accent ring-4 ring-accent-subtle'
                                : 'inline-flex size-3.5 items-center justify-center text-muted group-focus/hide:text-text'}
                            >
                              <EyeOff
                                size={12}
                                className={hidden ? undefined : 'opacity-0 group-hover/filter:opacity-100 group-focus-within/filter:opacity-100 [@media(hover:none)]:opacity-100'}
                              />
                            </span>
                          </DropdownMenuItem>
                        )}
                      </div>
                      {notRow && (
                        <DropdownMenuItem
                          title={i18nT('pages.chatSidebar.filter_not_running_description')}
                          onSelect={e => { e.preventDefault(); toggleHideFilter(filterDef.key) }}
                          data-testid={`filter-not-${filterDef.key}`}
                          data-filter-hidden={hidden ? 'true' : undefined}
                          role="menuitemcheckbox"
                          aria-checked={hidden}
                        >
                          <ZapOff size={12} className={hidden ? 'text-[var(--warn)]' : 'text-muted'} />
                          <span className="flex-1 truncate">{i18nT('pages.chatSidebar.filter_not_running')}</span>
                          {hidden && <Check size={14} className="text-accent shrink-0" />}
                        </DropdownMenuItem>
                      )}
                    </Fragment>
                  )
                })}
                {/* Lift every active status filter at once; a chip pauses just
                    itself. A menu row, not another chip-row control, per AUTOSDE
                    max-two-buttons-per-row. Reads "Resume all" only once every
                    filter is paused. Hidden with no active filter. */}
                {activeFilters.size > 0 && (
                  <DropdownMenuItem
                    data-testid="filter-pause-all"
                    aria-pressed={filtersPaused}
                    onSelect={e => { e.preventDefault(); setAllFiltersPaused(!filtersPaused) }}
                  >
                    {filtersPaused ? <Play size={12} className="text-muted" aria-hidden="true" /> : <Pause size={12} className="text-muted" aria-hidden="true" />}
                    <span className="flex-1 truncate">{filtersPaused ? i18nT('pages.chatSidebar.resume_all_filters') : i18nT('pages.chatSidebar.pause_all_filters')}</span>
                  </DropdownMenuItem>
                )}
                {/* Why a Crew Mode chat's own sessions are not rows here: they are
                    listed in its side panel. One line, so the absence is explained;
                    shown with the Crew Mode row, so a list with no such chat says
                    nothing about one. */}
                {crewModeEnabled() && ((filterCounts['crew'] ?? 0) > 0 || activeFilters.has('crew')) && (
                  <p className="px-2 pt-1 pb-1.5 text-[11px] text-muted max-w-[16rem]" data-testid="filter-crew-hint">{i18nT('pages.chatSidebar.filter_crew_hint')}</p>
                )}
                {/* A view option, not a filter: it hides nothing and splits each list
                    into Crew Mode / Normal / From Mates sections (./kindSections).
                    Not offered on the tag board, whose columns are already the
                    grouping. */}
                {!boardLaneActive && (
                  <DropdownMenuItem
                    data-testid="filter-group-by-kind"
                    role="menuitemcheckbox"
                    aria-checked={groupByKind}
                    title={i18nT('pages.chatSidebar.group_by_kind_hint')}
                    // Keep the menu open, like the filter rows above.
                    onSelect={e => { e.preventDefault(); toggleGroupByKind() }}
                  >
                    <Rows3 size={12} className={groupByKind ? 'text-accent' : 'text-muted'} aria-hidden="true" />
                    <span className="flex-1 truncate">{i18nT('pages.chatSidebar.group_by_kind')}</span>
                    {groupByKind && <Check size={14} className="text-accent shrink-0" aria-hidden="true" />}
                  </DropdownMenuItem>
                )}
                <DropdownMenuSeparator />
                {/* Names its object: this menu also carries "Folder order" two
                    sections down, and a bare "Sort by" over one list beside an
                    order over another read as sorting twice, with a guess about
                    which list each one changes. The members page keeps the bare
                    key -- it has no second list. */}
                <FilterMenuLabel>{i18nT('pages.chatSidebar.sort_sessions_by')}</FilterMenuLabel>
                {/* While a search ranks the list the rows are in the server's order,
                    best first, and this sort orders only the rows it did not rank. The
                    saved sort stays checked (still the setting, a pick still saves), so
                    the menu says what is in effect, as the stale collapse's paused hint
                    does below. Bounded and wrapping like the other notes (the menu sizes
                    to its widest child). Each row names it as its description while it
                    shows: a screen reader in menu mode reads only the focused row. */}
                {searchRanked && (
                  <div id={SEARCH_SORT_CAPTION_ID} className="px-2 pt-0.5 pb-1.5 text-[11px] text-muted italic whitespace-normal max-w-[300px]" data-testid="sidebar-search-sort-caption">
                    {i18nT('pages.chatSidebar.sort_search_ranked_caption')}
                  </div>
                )}
                {/* A switcher over mutually exclusive sorts, so each row is a
                    `menuitemradio` reporting `aria-checked` -- a screen reader
                    says WHICH sort is in effect, which a plain item's check icon
                    (kept, sighted-only) cannot convey. The write stays on each
                    row's `onSelect`, NOT the group's `onValueChange`: `sortKey`
                    is the OPTIMISTIC overlay value (a pick shows at once, before
                    its save lands), so the group's `value` already reflects an
                    in-flight pick -- and Radix fires `onValueChange` only on a
                    change against that value. `setSortKey` must run on every
                    pick regardless, because it also decides this load's
                    carry-over (`carryChecked`) and queues the pick against the
                    one in flight; routing through `onValueChange` would drop a
                    re-pick of the shown-but-not-yet-saved sort. */}
                <DropdownMenuRadioGroup value={sortKey}>
                  {SORT_OPTIONS.map(o => (
                    <DropdownMenuRadioItem key={o.value} value={o.value} onSelect={() => setSortKey(o.value)} aria-describedby={searchRanked ? SEARCH_SORT_CAPTION_ID : undefined}>
                      <span className="flex-1">{i18nT(SORT_LABEL_KEY[o.value])}</span>
                      {sortKey === o.value && <Check size={14} className="text-accent shrink-0" aria-hidden="true" />}
                    </DropdownMenuRadioItem>
                  ))}
                </DropdownMenuRadioGroup>
                {/* Folder order: the same row grammar as Sort by, one section down,
                    because it answers the same kind of question about this list.
                    Custom is the person's own arrangement (drag, or an agent's
                    chat_folder_move); Name and Created are views over it that
                    never rewrite a stored position. Offered in EVERY lane, unlike
                    the stale control below: the flat lane explodes chats out of
                    their folders and the conductor lane nests by lineage, but the
                    mode is not idle there -- every row menu's "Move to folder"
                    picker, the history search's folder groups, the Command Bar,
                    the job form and the MCP tree all list in it -- and this is the
                    only control that writes it. A mode a person cannot change from
                    the lane they are in is the trap. */}
                <DropdownMenuSeparator />
                <FilterMenuLabel>{i18nT('pages.chatSidebar.folder_order')}</FilterMenuLabel>
                {/* A switcher like Sort by, so the rows are `menuitemradio`s that
                    report `aria-checked` too. The group's `value` is the
                    COMMITTED mode (the cache), so the checked row tracks what is
                    actually in effect. The write stays on each row's `onSelect`,
                    NOT the group's `onValueChange`: a re-pick of a mode equal to
                    the group's committed value fires no change event, yet it must
                    still go out when a different pick is in flight (pick Name,
                    reopen, pick Custom while Name is still saving -- Custom must
                    be sent, not read as a no-op against the still-Custom cache). */}
                <DropdownMenuRadioGroup value={folderSortMode}>
                  {FOLDER_SORT_MODES.map(mode => (
                    <DropdownMenuRadioItem
                      key={mode}
                      value={mode}
                      data-testid={`folder-order-${mode}`}
                      // "Already the mode" is the value in flight while a save is
                      // pending (the newest pick, queued or on the wire), not the
                      // cache (which moves only when a save lands): pick Name,
                      // reopen, pick Custom -- Custom must go out, not be read as
                      // a no-op against the still-Custom cache. A pick that is a
                      // change goes into `folderSortMut`'s one-at-a-time queue.
                      onSelect={() => {
                        if (readsOffline() && !connected && !gatewayConnecting) return
                        const current = folderSortMut.isPending ? folderSortMut.variables : folderSortMode
                        if (mode !== current) folderSortMut.mutate(mode)
                      }}
                    >
                      <span className="flex-1">{i18nT(FOLDER_SORT_LABEL_KEY[mode])}</span>
                      {folderSortMode === mode && <Check size={14} className="text-accent shrink-0" aria-hidden="true" />}
                    </DropdownMenuRadioItem>
                  ))}
                </DropdownMenuRadioGroup>
                {/* Outside Custom a folder drag can re-parent but not reorder
                    (the rows' droppable side is off). Said here, where the mode
                    is chosen, the same caption grammar as the stale control's
                    paused hint below -- and as a FACT about the modes, not the
                    sidebar hint's "Switch to Custom" sentence: that one sits
                    beside a button that does the switching, and the same words
                    here, two rows under the Custom row itself, read as an action
                    that does nothing. The drop itself speaks again when a drag
                    ends with nothing moved (`folderReorderHint`). Only where a
                    folder row is drawn to drag (`folderRowsDrawn`) -- a note
                    promising a reorder the flat and conductor lanes cannot offer
                    would mislead. */}
                {folderSortMode !== 'custom' && folderRowsDrawn && (
                  <div className="px-2 pt-0.5 pb-1.5 text-[11px] text-muted italic whitespace-normal" data-testid="folder-order-reorder-note">
                    {i18nT('pages.chatSidebar.folder_order_reorder_note')}
                  </div>
                )}
                {/* A folder from before the `created_at` stamp existed has no date, so
                    the created comparator puts it after every stamped row, in the
                    stored order -- on an existing tree that is the order the person
                    already had, and picking the mode looks like nothing happened.
                    The same fact-line pattern as the drag note, shown only while the
                    mode is active and such a folder is in the list (a fresh install
                    never sees it); every folder creator has stamped since the mode
                    shipped, so the line retires as those folders go. */}
                {folderSortMode === 'created' && folders.some(f => !folderHasCreatedStamp(f)) && (
                  // Bounded: the menu sizes to its widest child, and a one-line
                  // sentence this long would widen every row to it. Wrapped at the
                  // width the rows already have, it reads as the caption it is.
                  <div className="px-2 pt-0.5 pb-1.5 text-[11px] text-muted italic whitespace-normal max-w-[300px]" data-testid="folder-order-unstamped-note">
                    {i18nT('pages.chatSidebar.folder_order_unstamped_note')}
                  </div>
                )}
                {/* A view over the mode, kept in this browser: folders with an
                    unread chat are drawn first. Only where folder rows are drawn,
                    since the flat and conductor lanes show no folder to move.
                    Below the mode notes and behind a separator, so it does not
                    read as a fourth mode; its note is its description, so a
                    screen reader hears why folder drag stopped. */}
                {folderRowsDrawn && (
                  <>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem
                      role="menuitemcheckbox"
                      aria-checked={foldersUnreadFirst}
                      aria-describedby={foldersUnreadFirst ? UNREAD_FIRST_NOTE_ID : undefined}
                      data-testid="folder-order-unread-first"
                      onSelect={e => { e.preventDefault(); toggleFoldersUnreadFirst() }}
                    >
                      <span className="flex-1">{i18nT('pages.chatSidebar.folder_order_unread_first')}</span>
                      {foldersUnreadFirst && <Check size={14} className="text-accent shrink-0" aria-hidden="true" />}
                    </DropdownMenuItem>
                    {foldersUnreadFirst && (
                      <div id={UNREAD_FIRST_NOTE_ID} className="px-2 pt-0.5 pb-1.5 text-[11px] text-muted italic whitespace-normal max-w-[300px]" data-testid="folder-order-unread-first-note">
                        {i18nT('pages.chatSidebar.folder_order_unread_first_note')}
                      </div>
                    )}
                  </>
                )}
                {/* Where the sessions filed in no folder sit relative to the folder
                    list (dashboard.unfiled_sessions_above_folders). Under Folder order
                    because it is one more fact about how the folder list reads.
                    The separator above the row sets this layout toggle apart from
                    the rows above. It renders only with the row. A lane that
                    hides the row then shows no doubled separator.
                    Offered in the lanes that draw a folder row (`folderRowsDrawn`,
                    a lane-mode gate). A tree with no folders yet, or a board whose
                    filter conceals every folder, still offers it. The setting takes
                    effect the moment a folder appears. The flat and conductor lanes
                    draw no folders, so there it would do nothing.
                    A checkbox row: it reports `aria-checked` and keeps the menu open
                    on a pick, as the tag and model rows do. The checked state and the
                    toggle both read the SHOWN value. A second click during an
                    in-flight save then sends the opposite of the first, not the same
                    value twice. */}
                {folderRowsDrawn && (
                  <>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem
                      onSelect={e => { e.preventDefault(); toggleUnfiledAboveFolders() }}
                      data-testid="folder-order-unfiled-above"
                      role="menuitemcheckbox"
                      aria-checked={unfiledAboveFolders}
                    >
                      <span className="flex-1">{i18nT('pages.chatSidebar.unfiled_sessions_above_folders')}</span>
                      {unfiledAboveFolders && <Check size={14} className="text-accent shrink-0" aria-hidden="true" />}
                    </DropdownMenuItem>
                  </>
                )}
                <DropdownMenuSeparator />
                {/* Stale-session collapse threshold. Lives beside Sort rather than
                    in Settings: it shapes how this list reads, exactly like the
                    sort order, and the Recent filter's window picker set the
                    precedent for a duration control in this menu. Hidden in the
                    flat lane and on the board — those views render rows through
                    paths the collapse does not touch, and a control that
                    displays an active setting while doing nothing is a lie. */}
                {!flatLaneActive && !boardLaneActive && (() => {
                  // The trigger must not advertise "· 2d" while the collapse
                  // is inert (narrowed list / non-date sort): a control that
                  // displays an active setting while doing nothing is a lie.
                  const stalePaused = staleCollapseMs > 0 && (listNarrowed || !staleCollapseApplies(sortKey))
                  const staleRowBody = (
                    <>
                      <Clock size={14} className="text-muted shrink-0" />
                      <span className="flex-1 truncate">
                        {i18nT('pages.chatSidebar.stale_collapse_menu')}
                        <span className="text-muted"> · {staleCollapseMs > 0
                          ? (stalePaused
                            ? i18nT('pages.chatSidebar.stale_collapse_paused')
                            : formatRecentWindow(staleCollapseMs))
                          : i18nT('pages.chatSidebar.stale_collapse_off')}</span>
                      </span>
                    </>
                  )
                  const staleLabel = (ms: number) => (ms > 0 ? formatRecentWindow(ms) : i18nT('pages.chatSidebar.stale_collapse_off'))
                  // Caption saying what the durations mean, mirroring the Recent
                  // submenu's "Within" caption above its presets. While paused the
                  // WHY must be readable without hover — the trigger's title
                  // tooltip is invisible to keyboard and touch users, so the hint
                  // renders in the picker too.
                  const staleCaption = (
                    <>
                      <div className="px-2 pt-1 pb-1 text-[11px] text-muted whitespace-normal">{i18nT('pages.chatSidebar.stale_collapse_caption')}</div>
                      {stalePaused && (
                        <div className="px-2 pb-1.5 text-[11px] text-muted italic whitespace-normal">{i18nT('pages.chatSidebar.stale_collapse_paused_hint')}</div>
                      )}
                    </>
                  )
                  if (isMobile) {
                    // Same reason as the Recent picker above: a flyout cannot fit
                    // beside a phone-width menu. The thresholds render inline as
                    // chips rather than as seven more menu rows, so the menu stays
                    // scannable and every option is one tap away.
                    return (
                      <>
                        {/* A section caption, NOT a menu row: inline, there is
                            nothing to tap here (the chips below carry the action),
                            so styling it like the tappable rows above would invite
                            a tap that does nothing. Matches FILTER / SORT BY. */}
                        <DropdownMenuLabel
                          className="text-[11px] uppercase tracking-[.04em] flex items-center gap-2"
                          data-testid="stale-collapse-menu"
                          id="stale-collapse-presets-label"
                        >
                          {staleRowBody}
                        </DropdownMenuLabel>
                        {staleCaption}
                        <RadioChipGroup selectOnArrow ariaLabelledBy="stale-collapse-presets-label" className="flex flex-wrap gap-1 px-2 pb-1.5">
                          {STALE_COLLAPSE_PRESETS_MS.map(ms => (
                            <DurationChip
                              key={ms}
                              label={staleLabel(ms)}
                              selected={staleCollapseMs === ms}
                              onSelect={() => setStaleCollapseMs(ms)}
                            />
                          ))}
                        </RadioChipGroup>
                      </>
                    )
                  }
                  return (
                <DropdownMenuSub>
                  <DropdownMenuSubTrigger data-testid="stale-collapse-menu"
                    title={stalePaused ? i18nT('pages.chatSidebar.stale_collapse_paused_hint') : undefined}>
                    {staleRowBody}
                    <ChevronRight size={13} className="text-muted shrink-0" />
                  </DropdownMenuSubTrigger>
                  <DropdownMenuSubContent className="min-w-[150px] max-w-[240px]">
                    {staleCaption}
                    {/* A switcher over mutually exclusive thresholds, so each row
                        is a `menuitemradio` reporting `aria-checked` — a screen
                        reader says WHICH threshold is in effect, which a plain
                        item's check icon (kept, sighted-only) cannot convey. The
                        write stays on each row's `onSelect`, not the group's
                        `onValueChange`, so a re-pick of the already-active
                        threshold still fires; the group's `value` is the ms
                        preset serialized to a string (Radix radio values are
                        strings). */}
                    <DropdownMenuRadioGroup value={String(staleCollapseMs)}>
                      {STALE_COLLAPSE_PRESETS_MS.map(ms => (
                        <DropdownMenuRadioItem
                          key={ms}
                          value={String(ms)}
                          onSelect={() => setStaleCollapseMs(ms)}
                        >
                          <span className="flex-1">{staleLabel(ms)}</span>
                          {staleCollapseMs === ms && <Check size={14} className="text-accent shrink-0" aria-hidden="true" />}
                        </DropdownMenuRadioItem>
                      ))}
                    </DropdownMenuRadioGroup>
                  </DropdownMenuSubContent>
                </DropdownMenuSub>
                  )
                })()}
                {/* Tags. Placed above Folders and NOT gated on the lane: tags are
                    a property of the session, so they mean the same thing in the
                    flat list, the folder tree and the board — and the board is
                    exactly where a phone user is most likely to want this, since
                    the columns scroll sideways there. Folders, by contrast, are a
                    list-view structure and stay hidden on the board. */}
                {tagFilterRows.length > 0 && (
                  <>
                    <DropdownMenuSeparator />
                    <FilterMenuLabel>
                      {i18nT('pages.chatSidebar.tags')}
                    </FilterMenuLabel>
                    {tagFilterRows.map(({ tag: t, count, selected }) => (
                      <DropdownMenuItem
                        key={t.id}
                        title={selected
                          ? i18nT('pages.chatSidebar.stop_filtering_by_tag', { name: t.name })
                          : i18nT('pages.chatSidebar.show_only_sessions_tagged', { name: t.name })}
                        // Keep the menu open so several tags can be selected.
                        onSelect={e => { e.preventDefault(); toggleTagFilter(t.id) }}
                        data-testid={`tag-filter-${t.id}`}
                        role="menuitemcheckbox"
                        aria-checked={selected}
                      >
                        <span
                          aria-hidden="true"
                          className="w-3.5 h-3.5 shrink-0 rounded-[3px] border flex items-center justify-center"
                          style={selected
                            ? { borderColor: t.color, background: t.color }
                            : { borderColor: 'var(--border)', background: 'transparent' }}
                        >
                          {selected && <Check size={10} strokeWidth={3} style={{ color: t.color === '#ffffff' ? '#000' : '#fff' }} />}
                        </span>
                        <span className="flex-1 truncate">{t.name}</span>
                        {/* 0 is rendered, not omitted: a zero-count tag is exactly
                            the one that blanks the list when selected. */}
                        <span className="text-muted text-[11px] shrink-0">{count}</span>
                      </DropdownMenuItem>
                    ))}
                  </>
                )}
                {/* Models. Lists only the models some session uses, most used
                    first, so the section is also the quickest read of what the
                    sessions run on. A session property like tags, so it is not
                    gated on the lane either. */}
                {modelFilterRows.length > 0 && (
                  <>
                    <DropdownMenuSeparator />
                    <FilterMenuLabel>
                      {i18nT('pages.chatSidebar.models')}
                    </FilterMenuLabel>
                    {/* The invert row sits FIRST, under the heading, so the mode
                        that changes what every tick below it means is read before
                        the ticks, not discovered at the bottom of a menu that may
                        be clipped on a short window. Always listed so the "every
                        session not on model X" option can be found before anything
                        is ticked, but disabled until a model is selected:
                        with nothing selected it would flip a flag that changes
                        nothing on screen. Enabled on the RESOLVED selection, so
                        a stored key no session uses cannot arm it either.
                        "Hide" names what the list does. */}
                    <>
                      <DropdownMenuItem
                        disabled={activeModelKeys.size === 0}
                        title={i18nT('pages.chatSidebar.hide_sessions_on_these_models_hint')}
                        onSelect={e => { e.preventDefault(); setModelFilterExcluded(!modelFilterInverted) }}
                        data-testid="model-filter-exclude"
                        role="menuitemcheckbox"
                        aria-checked={modelFilterInverted}
                      >
                        {/* The same checkbox square as the model rows: the on
                            state must be legible as a shape, not only as a
                            colour, and a reader who sees a tick knows a second
                            click clears it. */}
                        <span
                          aria-hidden="true"
                          className={`w-3.5 h-3.5 shrink-0 rounded-[3px] border flex items-center justify-center ${modelFilterInverted ? 'border-accent bg-accent text-accent-fg' : 'border-border bg-transparent'}`}
                        >
                          {modelFilterInverted && <Check size={10} strokeWidth={3} />}
                        </span>
                        <span className="flex-1 truncate">{i18nT('pages.chatSidebar.hide_sessions_on_these_models')}</span>
                        {/* A disabled row says why, in the row: a title tooltip is
                            not shown reliably on a disabled item. Once a model is
                            ticked the note is hidden, not removed: it is the widest
                            row in the menu, and dropping it would shrink the menu
                            and slide every row sideways under the pointer. */}
                        <span
                          className={`text-muted text-[11px] shrink-0 ${activeModelKeys.size === 0 ? '' : 'invisible'}`}
                          aria-hidden={activeModelKeys.size === 0 ? undefined : true}
                          data-testid="model-filter-exclude-note"
                        >{i18nT('pages.chatSidebar.tick_a_model_first')}</span>
                      </DropdownMenuItem>
                      {/* Set apart from the model rows: it is a mode, not another
                          model. */}
                      <DropdownMenuSeparator />
                    </>
                    {modelFilterRows.map(row => {
                      const name = modelFilterLabel(row)
                      // The tooltip names what the click DOES: with the selection
                      // inverted, ticking a row hides its sessions.
                      const unselectedTitle = modelFilterInverted
                        ? i18nT('pages.chatSidebar.hide_sessions_using_model', { name })
                        : i18nT('pages.chatSidebar.show_only_sessions_using_model', { name })
                      return (
                        <DropdownMenuItem
                          key={row.key}
                          title={row.selected ? i18nT('pages.chatSidebar.stop_filtering_by_model', { name }) : unselectedTitle}
                          // Keep the menu open so several models can be selected.
                          onSelect={e => { e.preventDefault(); toggleModelFilter(row.key, modelFilterRows.map(r => r.key)) }}
                          data-testid={`model-filter-row-${row.key}`}
                          role="menuitemcheckbox"
                          aria-checked={row.selected}
                        >
                          {/* The square always shows the tick for a selected row, so
                              a click's effect stays legible. Once the selection is
                              inverted the row reads as "hidden" through a muted name
                              and a trailing eye-off glyph (not a strike-through,
                              which reads as "deleted"). */}
                          <span
                            aria-hidden="true"
                            className={`w-3.5 h-3.5 shrink-0 rounded-[3px] border flex items-center justify-center ${row.selected ? 'border-accent bg-accent text-accent-fg' : 'border-border bg-transparent'}`}
                          >
                            {row.selected && <Check size={10} strokeWidth={3} />}
                          </span>
                          <span
                            className={`flex-1 truncate ${row.selected && modelFilterInverted ? 'text-muted' : ''}`}
                            data-excluded={row.selected && modelFilterInverted ? 'true' : undefined}
                          >{name}</span>
                          {row.selected && modelFilterInverted && <EyeOff size={12} className="text-muted shrink-0" aria-hidden="true" />}
                          <span className="text-muted text-[11px] shrink-0">{row.count}</span>
                        </DropdownMenuItem>
                      )
                    })}
                  </>
                )}
                {/* "Started by", on a Shared Crew only: a session property like the
                    model, so not gated on the lane either. */}
                <CreatorFilterSection view={creatorFilter} />
                {/* Folders sit LAST on purpose: the list grows with the user's
                    folder count, so anything below it would get pushed out of
                    easy reach. Being last, it can simply overflow into the
                    menu's own scroll (the DropdownMenuContent primitive caps to
                    the available viewport height and scrolls) with no inner
                    scroll region of its own. */}
                {/* Reachable in EVERY view, the board included. The folder hide applies
                    to the board's own population, so a person who hides a folder and
                    then switches to a board needs the control that reverses it where
                    they are standing: a board column has no folder header, so it carries
                    no reveal row either, and without this section the hide would have no
                    way back short of leaving board view. */}
                {folderFilterRows.length > 0 && (
                    <FoldersSection reveal={filterSortOpen === 'folders'}>
                    {/* The heading doubles as the shelve control: activating it
                        rolls the folder list up or down. It stays a menu item so
                        keyboard users reach it with the same arrow keys as every
                        other row, and preventDefault keeps the menu open. */}
                    <DropdownMenuItem
                      onSelect={e => { e.preventDefault(); toggleFoldersShelved() }}
                      data-testid="folder-filter-shelve"
                      aria-expanded={!foldersShelved}
                      title={foldersShelved ? i18nT('pages.chatSidebar.show_the_folder_list') : i18nT('pages.chatSidebar.roll_the_folder_list_up')}
                      className="text-[11px] uppercase tracking-[.04em] text-muted"
                    >
                      <DisclosureChevron open={!foldersShelved} size={12} />
                      <span className="flex-1">
                        {i18nT('pages.chatSidebar.folders')}
                        {hiddenFolderCount > 0 && (
                          <span className="normal-case tracking-normal"> &middot; {i18nT('pages.chatSidebar.hidden_folder_count', { count: hiddenFolderCount })}</span>
                        )}
                      </span>
                    </DropdownMenuItem>
                    {!foldersShelved && (
                      <>
                    {filterHiddenFolders.size > 0 && (
                      <DropdownMenuItem onSelect={e => { e.preventDefault(); showAllFolders() }} data-testid="folder-filter-show-all">
                        <RotateCcw size={12} className="text-muted shrink-0" />
                        <span className="flex-1">{i18nT('pages.chatSidebar.show_all_folders')}</span>
                      </DropdownMenuItem>
                    )}
                    {folderFilterRows.map(({ folder: f, depth, count, hidden, hiddenByAncestor, pinned, pinnedDescendant }) => {
                      // A folder under or above a pin reads checked and inert:
                      // the pin steps over this checkbox, so a tick here would
                      // change nothing on screen, and the row says why instead
                      // of offering it. The reason is drawn as a line under the
                      // row, not only as its title: a disabled item takes no
                      // pointer events, so a hover tooltip never shows on
                      // exactly the row that needs explaining.
                      const inert = pinned || pinnedDescendant !== null
                      const inertReason = pinned
                        ? i18nT('pages.chatSidebar.pinned_folder_always_shown', { name: f.name })
                        : pinnedDescendant !== null
                          ? i18nT('pages.chatSidebar.holds_pinned_folder', { name: f.name, pinned: pinnedDescendant.name })
                          : null
                      return (
                        <DropdownMenuItem
                          key={f.id}
                          style={{ paddingLeft: `${8 + depth * 14}px` }}
                          // The reason wraps onto its own line under the row; the
                          // first line keeps the one-row alignment of its neighbours.
                          className={inert ? 'flex-wrap' : undefined}
                          title={inertReason
                            ?? (hiddenByAncestor
                              ? i18nT('pages.chatSidebar.hidden_because_parent_hidden', { name: f.name })
                              : hidden ? i18nT('pages.chatSidebar.show_folder') : i18nT('pages.chatSidebar.hide_folder'))}
                          // Keep the menu open so several folders can be toggled.
                          onSelect={e => { e.preventDefault(); if (!inert) toggleFolderFilter(f.id) }}
                          disabled={inert}
                          data-testid={`folder-filter-${f.id}`}
                          role="menuitemcheckbox"
                          aria-checked={inert || (!hidden && !hiddenByAncestor)}
                        >
                          <span
                            aria-hidden="true"
                            className="w-3.5 h-3.5 shrink-0 rounded-[3px] border flex items-center justify-center"
                            style={!inert && (hidden || hiddenByAncestor)
                              ? { borderColor: 'var(--border)', background: 'transparent' }
                              : { borderColor: 'var(--accent)', background: 'var(--accent)' }}
                          >
                            {/* The pin, not a tick, for an inert row: a checked box that
                             *  cannot be unchecked would read as an ordinary checked row,
                             *  which in dark mode is exactly what it looks like, and the
                             *  pin is the mark the folder header already wears for this
                             *  state. A lock read as "private" instead. */}
                            {inert
                              ? <Pin size={11} className="text-accent-fg" strokeWidth={2.5} data-testid={`folder-filter-lock-${f.id}`} />
                              : (!hidden && !hiddenByAncestor) && <Check size={10} className="text-accent-fg" strokeWidth={3} />}
                          </span>
                          <FolderGlyph color={f.color} icon={f.icon} size={12} className="shrink-0 text-muted" />
                          <span className={`flex-1 truncate${hiddenByAncestor && !inert ? ' opacity-50' : ''}`}>{f.name}</span>
                          {count > 0 && <span className="text-muted text-[11px] shrink-0">{count}</span>}
                          {/* Indented past the checkbox and the glyph (14 + 8 + 12 + 8)
                              so the reason lines up under the folder name. */}
                          {inertReason && (
                            <span className="basis-full pl-[42px] text-[11px] text-muted" data-testid={`folder-filter-reason-${f.id}`}>
                              <span className="block w-0 min-w-[16rem] whitespace-normal">{inertReason}</span>
                            </span>
                          )}
                        </DropdownMenuItem>
                      )
                    })}
                      </>
                    )}
                    </FoldersSection>
                )}
                {/* Opt-in cross-session action: clear the chips for changes that
                    have merged, in one step, re-reading each change's provider
                    status rather than trusting the chip's own cached state.
                    Renders nothing (the component self-hides, its own separator
                    included) when no session carries an unlinkable change chip,
                    so the menu is unchanged for a list with none. */}
                <RemoveMergedCrChips />
                </>)} />
              </FilterMenuContent>
            </DropdownMenu>
          </>
        )}
      />
  )
  // The search pause wears the SAME look as a chip's own pause (one vocabulary for
  // "set but not narrowing"), plus the reason, since the person did not choose
  // this one. A chip the person already paused owes no explanation: the search is
  // not what lifted it, and clearing the search would not resume it.
  const searchPausedLabel = (key: SessionFilterKey): string | undefined => (slotSearchActive && !pausedFilters.has(key)
    ? i18nT('pages.chatSidebar.filter_paused_while_searching')
    : undefined)
  // The on-screen reason for the paused look: one line for the whole shelf, shown
  // while the search pauses at least one chip. The tooltip still names the click.
  const searchPausedCaption = slotSearchActive && (
    activeTagIds.size > 0 || SESSION_FILTERS.some(filterDef => activeFilters.has(filterDef.key) && !pausedFilters.has(filterDef.key))
  )
  const shelf = (
        <>
      {/* Resume every interrupted idle session. FIRST in the shelf: after a
          gateway restart this is the one list-level action the person came to
          the sidebar for, and the chips below describe a view, not a repair.
          Absent when nothing is interrupted (see renderResumeAllRow). */}
      {renderResumeAllRow(shell)}
      {/* One aggregate chip in its OWN row, never per-tag chips in the row below.
          AUTOSDE max-two-buttons-per-row grandfathers that row's existing filter
          chips but forbids growing it, and per-tag chips grow it without bound.
          Tag colours survive as spans inside this single control. */}
      {activeTagIds.size > 0 && (
        <div className="px-3 pb-1">
          <TagFilterChip
            tags={tagFilterRows.filter(({ tag: t }) => activeTagIds.has(t.id)).map(({ tag: t }) => t)}
            clearLabel={i18nT('pages.chatSidebar.clear_named_filter', { filter: fmtList(activeTagNames, { type: 'disjunction' }) })}
            pausedLabel={slotSearchActive ? i18nT('pages.chatSidebar.filter_paused_while_searching') : undefined}
            onClear={clearTagFilter}
          />
        </div>
      )}
      {/* The model filter's one chip, in its own row for the same AUTOSDE reason
          as the tag chip above. The label carries the direction: "Not Fable 5"
          when the selection is inverted, else the model names. */}
      {activeModelRows.length > 0 && (() => {
        const models = fmtList(activeModelRows.map(row => modelFilterLabel(row)), { type: 'disjunction' })
        const label = modelFilterInverted ? i18nT('pages.chatSidebar.not_models', { models }) : models
        return (
          <div className="px-3 pb-1">
            <FilterChip
              aggregate
              testId="model-filter-chip"
              label={label}
              clearLabel={i18nT('pages.chatSidebar.clear_named_filter', { filter: label })}
              onClear={clearModelFilter}
            />
          </div>
        )
      })()}
      {/* The "Started by" chip, in its own row for the same AUTOSDE reason. */}
      <CreatorFilterChip view={creatorFilter} />
      {/* The Crew Mode chip in its own row, above the status chips, for the same
          AUTOSDE reason as the tag, model and hides chips: the status-chip row
          below holds the base branch's four filter chips and must not grow
          (max-two-buttons-per-row), so the fifth filter never joins it. */}
      {activeFilters.has('crew') && (() => {
        const slotCount = filterCounts['crew'] ?? 0
        const filterLabel = i18nT(FILTER_LABEL_KEY['crew'])
        const pausedLabel = searchPausedLabel('crew')
        return (
          <div className="px-3 pb-1">
            <FilterChip
              testId="filter-chip-crew"
              label={`${filterLabel}${slotCount > 0 && !pausedLabel ? ` (${slotCount})` : ''}`}
              color="var(--accent)"
              gradient
              pause={chipPause('crew', filterLabel)}
              pausedLabel={pausedLabel}
              clearLabel={i18nT('pages.chatSidebar.clear_named_filter', { filter: filterLabel })}
              onClear={() => toggleFilter('crew')}
            />
          </div>
        )
      })()}
      {/* The Scheduled jobs chip in its own row too, for the same reason. */}
      {activeFilters.has('cron') && (() => {
        const slotCount = filterCounts['cron'] ?? 0
        const filterLabel = i18nT(FILTER_LABEL_KEY['cron'])
        const pausedLabel = searchPausedLabel('cron')
        return (
          <div className="px-3 pb-1">
            <FilterChip
              testId="filter-chip-cron"
              label={`${filterLabel}${slotCount > 0 && !pausedLabel ? ` (${slotCount})` : ''}`}
              color="var(--info)"
              pause={chipPause('cron', filterLabel)}
              pausedLabel={pausedLabel}
              clearLabel={i18nT('pages.chatSidebar.clear_named_filter', { filter: filterLabel })}
              onClear={() => toggleFilter('cron')}
            />
          </div>
        )
      })()}
      {SESSION_FILTERS.some(filterDef => !OWN_ROW_CHIPS.has(filterDef.key) && activeFilters.has(filterDef.key)) && (
        <div className={FILTER_CHIP_ROW_CLS}>
          {SESSION_FILTERS.filter(filterDef => !OWN_ROW_CHIPS.has(filterDef.key) && activeFilters.has(filterDef.key)).map(filterDef => {
            const slotCount = filterCounts[filterDef.key] ?? 0
            const filterLabel = i18nT(FILTER_LABEL_KEY[filterDef.key])
            // The label goes in as-is. It used to be `.toLowerCase()`d to read as
            // mid-sentence English, which does not survive translation: German
            // nouns are capitalised, CJK has no case, and Turkish lowercases `I`
            // to a dotless `ı`.
            const clearLabel = i18nT('pages.chatSidebar.clear_named_filter', { filter: filterLabel })
            const pausedLabel = searchPausedLabel(filterDef.key)
            return (
              <FilterChip
                key={filterDef.key}
                testId={`filter-chip-${filterDef.key}`}
                label={`${filterLabel}${filterDef.key === 'recent' ? ` · ${formatRecentWindow(recentWindowMs)}` : ''}${slotCount > 0 && !pausedLabel ? ` (${slotCount})` : ''}`}
                color={filterDef.color}
                pause={chipPause(filterDef.key, filterLabel)}
                pausedLabel={pausedLabel}
                clearLabel={clearLabel}
                onClear={() => toggleFilter(filterDef.key)}
              />
            )
          })}
        </div>
      )}
      {searchPausedCaption && (
        <p data-testid="filters-paused-caption" className="px-3 pb-1 text-[11px] text-muted">
          {i18nT('pages.chatSidebar.filter_paused_while_searching')}
        </p>
      )}
      {/* The hides, as ONE aggregate chip in their own row, for the same reason as
          the tag chip: the row above holds the base branch's filter chips and must
          not grow, and a chip per hidden status would add up to three more buttons
          to it. Neutral like every clear-several pill (`FilterChip` doc): the one
          click drops every hide at once. Counts ride inside the label the way the
          roster's chip carries its own, and the accessible name says what the
          click does. After the include chips so the strip reads what is kept,
          then what is dropped. */}
      {hiddenFilters.size > 0 && (
        <div className="px-3 pb-1">
          <FilterChip
            aggregate
            label={i18nT('pages.chatSidebar.hiding_named_filter', {
              filter: fmtList(
                SESSION_FILTERS.filter(filterDef => hiddenFilters.has(filterDef.key)).map(filterDef => {
                  const slotCount = filterCounts[filterDef.key] ?? 0
                  return `${i18nT(FILTER_LABEL_KEY[filterDef.key])}${slotCount > 0 ? ` (${slotCount})` : ''}`
                }),
                { type: 'unit', style: 'short' },
              ),
            })}
            clearLabel={i18nT('pages.chatSidebar.filter_unhide_named', {
              filter: fmtList(SESSION_FILTERS.filter(filterDef => hiddenFilters.has(filterDef.key)).map(filterDef => i18nT(FILTER_LABEL_KEY[filterDef.key]))),
            })}
            onClear={clearHiddenFilters}
            testId="hidden-filter-chip"
          />
        </div>
      )}
      {seedError && (
        /* Outside the layout branches on purpose. A TOTAL seed failure leaves
         * zero columns, so the board branch never renders — a banner inside it
         * would be invisible in exactly the case it exists for, while the
         * toggle has already flipped and the user is looking at a list.
         * askAgent: the seed writes derived lanes, no draft in the sidebar.
         * Retry is a separate button, not the notice itself. */
        <div className="mx-2 mt-2 flex flex-col gap-1 shrink-0">
          <ErrorNotice
            title={toggleSaveFailed ? undefined : i18nT('pages.chatSidebar.lane_seed_failed')}
            message={seedError}
            report={seedErrorReport?.message === seedError ? seedErrorReport.report : undefined}
            askAgent
            onDismiss={() => { setSeedError(''); setToggleSaveFailed(false) }}
            testId="lane-seed-error"
          />
          {/* The Retry button seeds state lanes — the recovery for a SEED
           * failure. It must not show under a toggle-SAVE failure: there its
           * "Try again" label would promise to retry the save but instead seed
           * lanes into a board the user never switched to (UX Review). The
           * save-failure copy already carries its own next step. It also stays
           * hidden until the columns read succeeds: seeding needs the loaded
           * list, and while that read has failed its own Retry is the way on. */}
          {!toggleSaveFailed && columnsReady && (
            <div>
              <Btn
                type="button"
                className="text-[12px] px-2 py-0.5"
                onClick={() => { setSeedError(''); seedStateLanesMutation.mutate() }}
              >
                {i18nT('pages.chatSidebar.lane_seed_retry')}
              </Btn>
            </div>
          )}
        </div>
      )}
      {/* Yields to the preview's instance-sessions banner, which already reports
       *  a failed ['instances'] read when the preview flag is on. */}
      {hasRemoteExecutedRow && !remoteSessionsError && <RemoteCrewNamesError />}
      {/* Read failures for the two lists this pane is built from. Same placement
       *  rationale as the seed banner: a failed folders query means no folder
       *  tree, a failed columns query means no board, so neither branch can host
       *  its own notice. Both are pure reads — askAgent on, Retry via refetch.
       *  A permission refusal (`owner_only`, or the relay's teammate refusal) is
       *  not a failed read: this caller is not given the list, a Retry cannot
       *  change that, and the chats still list unfiled, so no notice (#32031). */}
      {foldersFailed && !isPermissionRefusal(foldersError) && (
        <div className="mx-2 mt-2 flex flex-col gap-1 shrink-0 empty:hidden">
          <ErrorNotice
            title={i18nT('pages.chatSidebar.folders_load_failed')}
            message={foldersNotice}
            read
            askAgent
            testId="chat-folders-error"
          />
          <HiddenWhileWaiting message={foldersNotice} read>
            <div>
              <Btn type="button" className="text-[12px] px-2 py-0.5" onClick={() => void refetchFolders()}>
                {i18nT('pages.chatSidebar.retry')}
              </Btn>
            </div>
          </HiddenWhileWaiting>
        </div>
      )}
      {columnsFailed && !isPermissionRefusal(columnsError) && (
        <div className="mx-2 mt-2 flex flex-col gap-1 shrink-0 empty:hidden">
          <ErrorNotice
            title={i18nT('pages.chatSidebar.columns_load_failed')}
            message={columnsNotice}
            read
            askAgent
            testId="tag-columns-error"
          />
          <HiddenWhileWaiting message={columnsNotice} read>
            <div>
              <Btn type="button" className="text-[12px] px-2 py-0.5" onClick={() => void refetchColumns()}>
                {i18nT('pages.chatSidebar.retry')}
              </Btn>
            </div>
          </HiddenWhileWaiting>
        </div>
      )}
      {/* Folder writes (create / delete / update) and local "New chat" creates.
       *  Inputs are already persisted or were never typed (a create menu pick),
       *  so the hand-off loses nothing. Dismissable: the failure is a moment, not
       *  a state — the caches have already been re-synced. */}
      {/* A refused single-session close. Dismissable: the session is simply still
       *  open, and closing it again is the retry. A "still saving" refusal clears
       *  on its own, so it offers no agent hand-off; any other failure does. */}
      <ErrorNotice
        title={i18nT('pages.chatSidebar.close_refused_title')}
        message={closeRefused
          ? i18nT(closeRefused.reason === 'historyWrite' ? 'pages.chatSidebar.close_refused' : 'pages.chatSidebar.close_refused_other', { title: closeRefused.title ?? sessionDisplayTitle({ key: closeRefused.key, title: null }) })
          : null}
        askAgent={closeRefused?.reason === 'failed'}
        onDismiss={() => dispatch(setCloseRefused(null))}
        className="mx-2 mt-2 shrink-0"
        testId="close-refused"
      />
      {/* An offline refusal is not a failure: no request was sent, so the danger
        *  surface below would dress a non-event as one. Neutral, and
        *  `role="status"` so it is announced without an alert's interrupt. */}
      {folderOfflineNotice && (
        <div role="status" className="mx-2 mt-2 shrink-0 rounded-lg border border-border bg-bg-elevated px-3 py-2 flex items-start gap-2 text-[13px] text-muted" data-testid="folder-action-offline">
          {/* Refused while the first socket is still opening, it says what the
            *  top bar says; once that socket fails, the stored outage sentence. */}
          {gatewayConnecting
            ? <Loader2 size={14} className="mt-[2px] shrink-0 animate-spin motion-reduce:animate-none" aria-hidden="true" />
            : <WifiOff size={14} className="mt-[2px] shrink-0" aria-hidden="true" />}
          {/* Same wrapping row as the notice beside it: at sidebar width an
            *  inline dismiss squeezed the sentence to a word per line. */}
          <div className="min-w-0 flex-1 flex flex-wrap items-start gap-x-2 gap-y-1">
            <div className="min-w-0 grow basis-[12rem] whitespace-pre-wrap" style={{ overflowWrap: 'anywhere' }}>
              {gatewayConnecting ? i18nT('app.gateway_connecting') : folderOfflineNotice}
            </div>
          </div>
          <IconButton
            className="shrink-0"
            aria-label={i18nT('components.errorNotice.dismiss')}
            onClick={() => setFolderOfflineNotice('')}
          >
            <X size={14} aria-hidden="true" />
          </IconButton>
        </div>
      )}
      {/* The Ask-the-agent hand-off is withheld offline: its composer cannot send. */}
      <ErrorNotice
        title={i18nT('pages.chatSidebar.folder_update_failed')}
        message={folderActionError}
        askAgent={connected}
        onDismiss={() => setFolderActionError('')}
        className="mx-2 mt-2 shrink-0"
        testId="folder-action-error"
      />
      {/* A session sort pick the gateway refused. The list is already back on the
          stored order, so the footer names the refused sort and the order now
          drawn (`sortKey`); the server's text sits under the title as the detail. The
          hand-off is withheld offline and stacked below in this narrow column. */}
      <ErrorNotice
        title={i18nT('pages.chatSidebar.sort_update_failed')}
        message={sortError?.message ?? ''}
        messagePlacement="below"
        footer={sortError ? i18nT('pages.chatSidebar.sort_update_failed_detail', { sort: i18nT(SORT_LABEL_KEY[sortError.key]), restored: i18nT(SORT_LABEL_KEY[sortKey]) }) : null}
        askAgent={connected}
        actionPlacement="below"
        onDismiss={dismissSortError}
        className="mx-2 mt-2 shrink-0"
        testId="session-sort-error"
      />
      {/* An unfiled-sessions toggle the gateway refused. The lane already shows
          the stored layout again. The title tells the person that nothing
          changed. The server's text sits under the title as the detail. */}
      <ErrorNotice
        title={i18nT('pages.settings.displayPanel.keep_running_when_window_closed_save_failed')}
        message={unfiledAboveFoldersError}
        messagePlacement="below"
        askAgent={connected}
        actionPlacement="below"
        onDismiss={dismissUnfiledAboveFoldersError}
        className="mx-2 mt-2 shrink-0"
        testId="unfiled-above-folders-error"
      />
      {/* The folder order (dashboard.folder_sort) could not be read AND there is
       *  no body to fall back on: the tree is drawn in the stored order meanwhile
       *  and sibling drags are withdrawn, so the person is told why the order they
       *  chose is not the one they see -- and that nothing is asked of them (the
       *  read retries on its own). Not dismissable: it is a state, not a moment.
       *  Keyed on the LATCHED failure, not the query status, so a retry's pending
       *  phase does not unmount it; it clears when a body arrives. A failed
       *  background refetch with a body on hand says nothing here. */}
      {folderSortRead.error !== null && (
        <ErrorNotice
          title={i18nT('pages.chatSidebar.folder_order_unavailable')}
          message={folderSortRead.error}
          read
          // The server's own words ("config store", "gateway") stay the message --
          // they are the journal key the hand-off reads -- but under the title as
          // a smaller line, not as the lead: the title says what happened.
          messagePlacement="below"
          footer={i18nT('pages.chatSidebar.folder_order_unavailable_detail')}
          askAgent
          // Under the text, not beside it: a sibling column in this ~300px
          // panel left the title and server string one or two words a line.
          actionPlacement="below"
          className="mx-2 mt-2 shrink-0"
          testId="folder-order-unavailable"
        />
      )}
      {/* A folder drag just ended with nothing moved because the drawn order is
       *  not the stored one (see `folderReorderHint`). Status, not error: no
       *  request failed and nothing is broken -- the gesture is withdrawn in this
       *  mode, and this line says where it comes back and offers the way there:
       *  the action writes Custom through the same path the menu row does, so the
       *  person who just tried to reorder does not have to find the menu. It stays
       *  until the person does something else (no clock takes the action away).
       *  Announced live so a keyboard drag gets the same answer a pointer drag does. */}
      {folderReorderHint && (
        <div
          ref={folderReorderHintRef}
          role="status"
          className="mx-2 mt-2 shrink-0 rounded-lg border border-border bg-bg-elevated px-3 py-2 text-[12px] text-muted"
          data-testid="folder-reorder-hint"
        >
          <div className="flex items-center gap-2">
            <ArrowUpDown size={14} className="shrink-0" aria-hidden="true" />
            <span className="min-w-0 flex-1">{i18nT('pages.chatSidebar.folder_order_reorder_hint')}</span>
          </div>
          {/* On its own line, aligned with the sentence: beside it, the two fight
              for the sidebar's width and the sentence wraps to a word a line.
              The shared primitive, restyled to a link: its disabled state (the
              PATCH in flight) then reads disabled instead of keeping the accent
              and the pointer cursor. */}
          <Btn
            className="mt-1 ml-[22px] p-0 border-none bg-transparent rounded-none text-accent hover:bg-transparent hover:underline text-[12px] font-medium active:scale-100"
            data-testid="folder-reorder-hint-switch"
            disabled={folderSortMut.isPending}
            {...(sortHeld ? offlineProps(false, i18nT('utils.offline.move_folders')) : {})}
            onClick={() => { if (!sortHeld && folderSortMode !== 'custom') folderSortMut.mutate('custom') }}
          >
            {i18nT('pages.chatSidebar.folder_order_switch_custom')}
          </Btn>
        </div>
      )}
      <ErrorNotice
        title={i18nT('pages.chatSidebar.pinned_order_save_failed')}
        message={pinnedOrderError}
        // The message (what happened to the order) sits under the title and
        // the action under both, as on folder-order-unavailable: side by side
        // in this ~300px panel they wrapped to one or two words a line.
        messagePlacement="below"
        askAgent
        actionPlacement="below"
        onDismiss={() => setPinnedOrderError('')}
        className="mx-2 mt-2 shrink-0"
        testId="pinned-order-error"
      />
      {/* The manual order's twin of the notice above, laid out the same way. */}
      <ErrorNotice
        title={i18nT('pages.chatSidebar.manual_order_save_failed')}
        message={manualOrderError}
        messagePlacement="below"
        askAgent
        actionPlacement="below"
        onDismiss={() => setManualOrderError('')}
        className="mx-2 mt-2 shrink-0"
        testId="manual-order-error"
      />
      <ErrorNotice
        message={newChatError}
        askAgent
        onDismiss={() => setNewChatError('')}
        className="mx-2 mt-2 shrink-0"
        testId="new-chat-error"
      />
      <NewChatNoticeBanner notice={newChatNotice} onDismiss={() => setNewChatNotice(null)} />
      <ErrorNotice
        title={i18nT('pages.chatSidebar.refresh_pr_status_failed')}
        message={prStatusRefreshError}
        messagePlacement="below"
        askAgent
        actionPlacement="below"
        onDismiss={() => setPrStatusRefreshError('')}
        className="mx-2 mt-2 shrink-0"
        testId="pr-status-refresh-error"
      />
      {/* A refused rename: the editor is already closed, so there is no unsaved
       *  draft left to lose and the hand-off is safe. The lead names the refused
       *  title and nothing else: when the recovery re-read fails too, the row
       *  keeps that title, so "the previous title stays" would be false here.
       *  Dismissable: the failure is a moment, not a state. */}
      <ErrorNotice
        title={renameError ? i18nT('pages.chatPage.could_not_rename_session', { title: renameError.refused }) : undefined}
        message={renameError?.reason}
        askAgent
        // Below, not beside: the lead carries a title of any length.
        actionPlacement="below"
        onDismiss={() => setRenameError(null)}
        className="mx-2 mt-2 shrink-0"
        testId="rename-error"
      />
      <ErrorNotice
        title={i18nT('pages.chatPage.could_not_generate_title')}
        message={autoTitleError}
        askAgent
        // Below, not beside: at sidebar width a side link squeezes the
        // message into a one-word column.
        actionPlacement="below"
        onDismiss={() => setAutoTitleError('')}
        className="mx-2 mt-2 shrink-0"
        testId="auto-title-error"
      />
        {/* An instance that is CONNECTED but did not answer contributes no rows.
          *  Saying so is the difference between "that instance has nothing open" and
          *  "we could not ask": without this line the list silently claims a
          *  completeness it does not have, which is worse than showing fewer rows.
          *  Placed ABOVE the view branches so it appears in the flat lane, the board
          *  and the folder tree alike — an unreachable peer is not a property of one
          *  layout. Non-blocking by design: local rows are unaffected. */}
        {instanceSessions.loading && (
          /* The same honesty rule as the notice below, for the window BEFORE any
           *  peer has answered: remote rows land seconds after mount, so a list
           *  that stays silent until then reads as complete while it is not, and
           *  the arriving rows shift the list under a scan already in progress.
           *  Muted single line in the same slot, so the two states cannot stack
           *  into competing banners. */
          <div className="mx-2 mt-2 px-2 py-1.5 text-[11px] text-muted flex items-center gap-1.5">
            <Server size={11} aria-hidden="true" className="shrink-0" />
            <span className="min-w-0 truncate">
              {i18nT('pages.chatSidebar.checking_remote_instances')}
            </span>
          </div>
        )}
        {remoteSessionsError && (
          /* A peer read that failed, through the one shared error surface — see
           *  `remoteSessionsError` for how the two failing reads collapse into it.
           *  `askAgent` is ON: this is a LIST read, so the hand-off's navigation
           *  destroys no unsaved state, and a tunnel that stopped answering is
           *  exactly the class of failure the user cannot fix by hand but the
           *  agent often can. Not dismissible: the condition is live, so a
           *  dismissed banner would reappear on the next 15s refetch.
           *  `shrink-0` matches the new-chat notice above it — the rail is a
           *  flex column and a growable banner would eat the list's height. */
          <ErrorNotice
            title={remoteSessionsError.title}
            message={remoteSessionsError.message}
            report={remoteSessionsError.report}
            askAgent
            actionPlacement="below"
            className="mx-2 mt-2 shrink-0"
            testId="instance-sessions-error"
          />
        )}
        </>
  )
  return { field, shelf }
}

/** Runs `render` when React renders this element, which for a child of a closed
 *  Radix menu content is only once the menu opens. */
function RenderWhenOpen({ render }: { render: () => React.ReactNode }) {
  return <>{render()}</>
}
