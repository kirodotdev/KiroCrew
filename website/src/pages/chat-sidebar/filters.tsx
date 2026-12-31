/** The session filter chips: the `SESSION_FILTERS` table, the persisted chip, folder
 *  and tag filter state, the Recent window, the status sets the chips count, and the
 *  unread auto-drain. */
import { Circle, Zap, Pin, Clock, CalendarClock } from 'lucide-react'
import { useState, useCallback, useMemo, useEffect, useRef } from 'react'
import { shallowEqual } from 'react-redux'
import type { SessionFilterKey, Slot } from './types'
import { safeGetItem, safeSetItem } from '../../utils/safeStorage'
import { readStoredHiddenFolders, HIDDEN_FOLDERS_LS_KEY, readStoredTagFilter, TAG_FILTER_LS_KEY, FOLDERS_SHELVED_LS_KEY, FOLDERS_UNREAD_FIRST_LS_KEY, GROUP_BY_KIND_LS_KEY, readStoredRecentWindow, RECENT_WINDOW_LS_KEY, UNREAD_HIDDEN_LS_KEY, RUNNING_HIDDEN_LS_KEY, PINNED_HIDDEN_LS_KEY, CRON_ONLY_LS_KEY, CRON_HIDDEN_LS_KEY, CREW_HIDDEN_LS_KEY, readStoredModelFilter, writeStoredModelFilter, type StoredModelFilter } from './persistence'
import { useAppSelector } from '../../store'
import { useCrewMode } from '../../hooks/usePreviewFlag'
import { previewFlagsLocked } from '../../utils/previewFlags'
import { selectSidebarWorkflowActiveKeys, selectSidebarAutomationRunningKeys, selectSidebarStartedSubagentCounts, selectSidebarSubagentCounts, selectSidebarApprovalCounts } from '../../store/chatSlice'
import { decomposeRecentWindow, type RecentUnit, clampRecentAmount, customRecentWindowMs, recentTickIntervalMs, isWithinRecentWindow } from '../recentWindow'
import { normalizeRunSessionKey } from '../../components/workflows/runModel'
import { slotActivityTs } from '../chat/sessionOrder'
import { decideUnreadDrain } from '../unreadDrain'
import { selectUnread, useRowStatusSelect } from './rowStatus'
import type { ChatFolder } from '../../types'
import { RECENT_FILTER_EVENT, type RecentFilterRequest } from '../../lib/panelToggleShortcuts'

interface SessionFilterDef {
  key: SessionFilterKey
  storageKey: string
  /** Persisted flag for the chip's HIDE state (drop matching rows). Absent on a
   *  chip that cannot hide: Recent's row is already a flyout for its window, and
   *  "hide recent" would only mean "older than the window", which nobody asked for. */
  hideStorageKey?: string
  color: string
  icon: (active: boolean) => React.ReactNode
}

export const SESSION_FILTERS: SessionFilterDef[] = [
  {
    key: 'unread', storageKey: 'mc-session-unread-only', hideStorageKey: UNREAD_HIDDEN_LS_KEY,
    // Status token, not brand accent: this chip is the legend/toggle for the
    // same unread state whose row dot reads `var(--ok)` in SessionRow (#10479).
    color: 'var(--ok)',
    icon: (active) => <Circle size={12} className={active ? 'text-[var(--ok)]' : 'text-muted'} {...(active ? { strokeWidth: 0, fill: 'var(--ok)' } : {})} />,
  },
  {
    key: 'running', storageKey: 'mc-session-running-only', hideStorageKey: RUNNING_HIDDEN_LS_KEY,
    color: 'var(--warn)',
    icon: (active) => <Zap size={12} className={active ? 'text-[var(--warn)]' : 'text-muted'} {...(active ? { fill: 'var(--warn)', stroke: 'none' } : {})} />,
  },
  {
    key: 'pinned', storageKey: 'mc-session-pinned-only', hideStorageKey: PINNED_HIDDEN_LS_KEY,
    color: 'var(--accent)',
    icon: (active) => <Pin size={12} className={active ? 'text-accent' : 'text-muted'} {...(active ? { fill: 'var(--accent)', stroke: 'none' } : {})} />,
  },
  {
    key: 'recent', storageKey: 'mc-session-recent-only',
    color: 'var(--ok)',
    icon: (active) => <Clock size={12} className={active ? 'text-[var(--ok)]' : 'text-muted'} />,
  },
  {
    // A scheduled job's own chats: its tab ("Cron: <job>") and any chat it opens.
    // A job that keeps one tab per job moves it to the top on every run, so the
    // hide is the main use: one click takes every job's tab out of the list.
    key: 'cron', storageKey: CRON_ONLY_LS_KEY, hideStorageKey: CRON_HIDDEN_LS_KEY,
    color: 'var(--info)',
    icon: (active) => <CalendarClock size={12} className={active ? 'text-[var(--info)]' : 'text-muted'} />,
  },
  {
    // Crew Mode chats only: the roots the server stamps `crew_mode_root`. Their
    // workers are never rows here; the hide drops the root chats themselves.
    key: 'crew', storageKey: 'mc-session-crew-only', hideStorageKey: CREW_HIDDEN_LS_KEY,
    color: 'var(--accent)',
    // The conductor mode lightning bolt on the gradient, the mark the root rows wear.
    icon: (active) => <span className={`w-3 h-3 rounded-full grid place-items-center ${active ? 'crew-grad' : 'bg-aim-subtle text-aim'}`}><Zap size={8} aria-hidden="true" className="inline-block shrink-0" /></span>,
  },
]

/** Values a filter's `storageKey` can hold. `'0'` and `'1'` predate the paused
 *  state; `'2'` was added rather than a key of its own so one read answers both
 *  "is this filter on" and "is it paused", and the two cannot disagree. */
const FILTER_STORED_OFF = '0'
const FILTER_STORED_ON = '1'
const FILTER_STORED_PAUSED = '2'

/** The status filters that are on, and which of them are paused: kept in the
 *  chip row, not narrowing the list. `paused` is always a subset of `active`.
 *  ONE state object, so every mutation below is a single updater: the unread
 *  auto-drain removing a filter cannot race a pause and leave a paused key
 *  behind with no chip to carry it. */
interface StatusFilterState {
  active: Set<SessionFilterKey>
  paused: Set<SessionFilterKey>
}

function writeFilterStored(key: SessionFilterKey, value: string) {
  safeSetItem(SESSION_FILTERS.find(sf => sf.key === key)!.storageKey, value)
}

/** Every active filter is paused. A filter turned on in that state joins the
 *  pause, so one "Resume all filters" still brings the whole set back together
 *  instead of leaving the new one narrowing beside lifted ones. */
function allPaused(state: StatusFilterState): boolean {
  return state.active.size > 0 && state.paused.size === state.active.size
}

/** Turn `key` on, persisted, joining the pause when every filter already on is
 *  paused (see `allPaused`). */
function turnFilterOn(prev: StatusFilterState, key: SessionFilterKey): StatusFilterState {
  const joinPause = allPaused(prev)
  writeFilterStored(key, joinPause ? FILTER_STORED_PAUSED : FILTER_STORED_ON)
  return { active: new Set(prev.active).add(key), paused: joinPause ? new Set(prev.paused).add(key) : prev.paused }
}

/** Turn `key` off, persisted, its pause with it. */
function turnFilterOff(prev: StatusFilterState, key: SessionFilterKey): StatusFilterState {
  const active = new Set(prev.active)
  active.delete(key)
  let paused = prev.paused
  if (paused.has(key)) { paused = new Set(paused); paused.delete(key) }
  writeFilterStored(key, FILTER_STORED_OFF)
  return { active, paused }
}

/** Read the stored values into one state. A filter stored '2' is on and paused,
 *  each filter on its own. While conductor mode is off a stored conductor mode filter
 *  is not added, so it neither narrows the list nor takes part in a pause; in an LTS
 *  build its key is also rewritten to '0'. Before the edition lock is known it is
 *  left as stored, so a standard build's saved filter comes back once the lock arrives. */
function readStoredStatusFilters(crewMode: boolean): StatusFilterState {
  const active = new Set<SessionFilterKey>()
  const paused = new Set<SessionFilterKey>()
  for (const filterDef of SESSION_FILTERS) {
    const stored = safeGetItem(filterDef.storageKey)
    if (filterDef.key === 'crew' && !crewMode) {
      if (previewFlagsLocked() && (stored === FILTER_STORED_ON || stored === FILTER_STORED_PAUSED)) writeFilterStored('crew', FILTER_STORED_OFF)
      continue
    }
    if (stored === FILTER_STORED_ON) active.add(filterDef.key)
    else if (stored === FILTER_STORED_PAUSED) { active.add(filterDef.key); paused.add(filterDef.key) }
  }
  return { active, paused }
}

/** The status chips, folder hides, tag selection and shelved flag, each persisted. */
export function useSessionFilterState() {
  // In a build without conductor mode (LTS) a stored conductor mode filter is turned
  // off (see readStoredStatusFilters); the edition lock arriving re-reads the stored state.
  const crewMode = useCrewMode()
  const [statusFilters, setStatusFilters] = useState<StatusFilterState>(() => readStoredStatusFilters(crewMode))
  const readCrewModeRef = useRef(crewMode)
  useEffect(() => {
    if (readCrewModeRef.current === crewMode) return
    readCrewModeRef.current = crewMode
    setStatusFilters(readStoredStatusFilters(crewMode))
  }, [crewMode])
  const activeFilters = statusFilters.active
  const pausedFilters = statusFilters.paused
  const filtersPaused = allPaused(statusFilters)
  // Which folders are excluded from the flat lane, chosen from the filter
  // menu's folder checkboxes. We persist the HIDDEN ids (not the visible ones)
  // so a folder created later defaults to visible instead of silently
  // vanishing. Purely a view preference — folder membership and the folder
  // tree's own collapse state are untouched.
  const [filterHiddenFolders, setFilterHiddenFolders] = useState<Set<string>>(() => readStoredHiddenFolders())
  const toggleFolderFilter = useCallback((id: string) => {
    setFilterHiddenFolders(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id); else next.add(id)
      safeSetItem(HIDDEN_FOLDERS_LS_KEY, JSON.stringify([...next]))
      return next
    })
  }, [])
  const showAllFolders = useCallback(() => {
    setFilterHiddenFolders(new Set())
    safeSetItem(HIDDEN_FOLDERS_LS_KEY, '[]')
  }, [])
  /** The reveal's folder clear: un-hide `folderId` and its whole ancestor chain,
   *  persisted like `toggleFolderFilter`. Cycle-guarded like the hidden subtree: a
   *  hand-edited folders.json can hold a parent_id loop. */
  const unhideFolderChain = useCallback((folderId: string | undefined, folders: readonly ChatFolder[]) => {
    setFilterHiddenFolders(prev => {
      const next = new Set(prev)
      const visited = new Set<string>()
      let curId = folderId
      while (curId && !visited.has(curId)) {
        visited.add(curId)
        next.delete(curId)
        const cid = curId
        curId = folders.find(f => f.id === cid)?.parent_id
      }
      safeSetItem(HIDDEN_FOLDERS_LS_KEY, JSON.stringify([...next]))
      return next
    })
  }, [])
  /** Tag ids the list is narrowed to. Selecting several is a UNION ("Blocked or
   *  Waiting"), matching how a board column with several tags already behaves, so
   *  the two surfaces cannot disagree about what a multi-tag selection means. */
  const [filterTagIds, setFilterTagIds] = useState<Set<string>>(() => readStoredTagFilter())
  const toggleTagFilter = useCallback((id: string) => {
    setFilterTagIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id); else next.add(id)
      safeSetItem(TAG_FILTER_LS_KEY, JSON.stringify([...next]))
      return next
    })
  }, [])
  const clearTagFilter = useCallback(() => {
    setFilterTagIds(new Set())
    safeSetItem(TAG_FILTER_LS_KEY, '[]')
  }, [])
  /** Model keys the list is narrowed to (a union, like tags), and whether the
   *  selection is inverted. One state object so the direction can never outlive
   *  the selection it applies to: clearing the keys drops the exclude flag too,
   *  and the next model selected narrows the list, as it would after a reload.
   *
   *  A toggle also drops every stored key no session uses any more (`present`
   *  is the menu's own row set, so the clicked row is always in it). The filter
   *  ignores a stale key but, left stored, it would keep `exclude` alive with
   *  nothing ticked on screen: tick X and X disappears, under a "Not X" chip. */
  const [modelFilter, setModelFilter] = useState<StoredModelFilter>(readStoredModelFilter)
  const filterModelKeys = modelFilter.keys
  const filterModelsExcluded = modelFilter.exclude
  const toggleModelFilter = useCallback((key: string, present: Iterable<string>) => {
    setModelFilter(prev => {
      const presentSet = new Set(present)
      const keys = new Set([...prev.keys].filter(stored => presentSet.has(stored)))
      // The direction survives only if it applied to something on screen
      // BEFORE this tick; a direction carried by stale keys alone is dropped.
      const hadSelection = keys.size > 0
      if (keys.has(key)) keys.delete(key); else keys.add(key)
      const next = { keys, exclude: prev.exclude && hadSelection && keys.size > 0 }
      writeStoredModelFilter(next)
      return next
    })
  }, [])
  const setModelFilterExcluded = useCallback((exclude: boolean) => {
    setModelFilter(prev => {
      if (prev.exclude === exclude || prev.keys.size === 0) return prev
      const next = { keys: prev.keys, exclude }
      writeStoredModelFilter(next)
      return next
    })
  }, [])
  const clearModelFilter = useCallback(() => {
    setModelFilter(prev => {
      if (prev.keys.size === 0) return prev
      const next = { keys: new Set<string>(), exclude: false }
      writeStoredModelFilter(next)
      return next
    })
  }, [])
  // Shelved = the Folders section is rolled up to its heading, so a long folder
  // list stops crowding the Filter and Sort rows. Purely cosmetic: shelving
  // changes nothing about which folders are hidden, and the heading keeps
  // showing the hidden count so the state stays visible while rolled up.
  const [foldersShelved, setFoldersShelved] = useState(() => {
    try { return localStorage.getItem(FOLDERS_SHELVED_LS_KEY) === '1' } catch { return false }
  })
  const toggleFoldersShelved = useCallback(() => {
    setFoldersShelved(v => { const next = !v; safeSetItem(FOLDERS_SHELVED_LS_KEY, next ? '1' : '0'); return next })
  }, [])
  // "Group by kind": split each list into Crew Mode / Normal / From Mates
  // sections (./kindSections). A view option, not a filter: it hides nothing.
  const [groupByKind, setGroupByKind] = useState(() => {
    try { return localStorage.getItem(GROUP_BY_KIND_LS_KEY) === '1' } catch { return false }
  })
  const toggleGroupByKind = useCallback(() => {
    setGroupByKind(v => { const next = !v; safeSetItem(GROUP_BY_KIND_LS_KEY, next ? '1' : '0'); return next })
  }, [])
  // Off by default: folders keep the folder-order mode's sequence. On, folders
  // holding an unread chat are drawn first (`./unreadFolderFloat`). This browser only.
  const [foldersUnreadFirst, setFoldersUnreadFirst] = useState(() => {
    try { return localStorage.getItem(FOLDERS_UNREAD_FIRST_LS_KEY) === '1' } catch { return false }
  })
  const toggleFoldersUnreadFirst = useCallback(() => {
    setFoldersUnreadFirst(v => { const next = !v; safeSetItem(FOLDERS_UNREAD_FIRST_LS_KEY, next ? '1' : '0'); return next })
  }, [])
  // Chips whose HIDE state is on: their matching rows are dropped from the list.
  // Include chips OR together ("unread or pinned"), but a hide is an AND over
  // the result, so "Unread + hide In progress" reads as unread sessions that are
  // not running. A chip is either showing-only or hiding, never both: the two
  // togglers below each clear the other state for their key. "Pause all
  // filters" lifts the show-only chips only; a hide keeps hiding while paused,
  // the same as the folder and tag filters, which the pause also leaves alone.
  const [hiddenFilters, setHiddenFilters] = useState<Set<SessionFilterKey>>(() => {
    const initialHidden = new Set<SessionFilterKey>()
    for (const filterDef of SESSION_FILTERS) {
      if (!filterDef.hideStorageKey) continue
      const storedHidden = safeGetItem(filterDef.hideStorageKey) === '1'
      if (safeGetItem(filterDef.storageKey) === '1') {
        // A stored pair of '1's (hand-edited storage) resolves to show-only, and
        // the losing flag is written back too: `clearHideFor` persists nothing
        // for a key that is not in the set, so a stale '1' left here would come
        // back as a hide on the next mount once show-only is turned off.
        if (storedHidden) safeSetItem(filterDef.hideStorageKey, '0')
        continue
      }
      if (storedHidden) initialHidden.add(filterDef.key)
    }
    return initialHidden
  })
  /** Drop `key`'s hide, persisted. A no-op when it is not hidden. */
  const clearHideFor = useCallback((key: SessionFilterKey) => {
    setHiddenFilters(prev => {
      if (!prev.has(key)) return prev
      const next = new Set(prev)
      next.delete(key)
      const filterDef = SESSION_FILTERS.find(sf => sf.key === key)!
      if (filterDef.hideStorageKey) safeSetItem(filterDef.hideStorageKey, '0')
      return next
    })
  }, [])
  /** The menu row and the chip's X: off -> on, on -> off. */
  const toggleFilter = useCallback((key: SessionFilterKey) => {
    setStatusFilters(prev => (prev.active.has(key) ? turnFilterOff(prev, key) : turnFilterOn(prev, key)))
    // If the chip was hiding, show-only was off, so this toggle turned it ON and
    // the hide must go. If the chip was not hiding, clearing is a no-op.
    clearHideFor(key)
  }, [clearHideFor])
  const disableFilter = useCallback((key: SessionFilterKey) => {
    setStatusFilters(prev => (prev.active.has(key) ? turnFilterOff(prev, key) : prev))
  }, [])
  const enableFilter = useCallback((key: SessionFilterKey) => {
    setStatusFilters(prev => (prev.active.has(key) ? prev : turnFilterOn(prev, key)))
    clearHideFor(key)
  }, [clearHideFor])
  /** The chip body: pause or resume this one filter. It stays set either way, so
   *  a reload comes back the same. A no-op for a filter that is not on. */
  const toggleFilterPaused = useCallback((key: SessionFilterKey) => {
    setStatusFilters(prev => {
      if (!prev.active.has(key)) return prev
      const paused = new Set(prev.paused)
      if (paused.has(key)) { paused.delete(key); writeFilterStored(key, FILTER_STORED_ON) }
      else { paused.add(key); writeFilterStored(key, FILTER_STORED_PAUSED) }
      return { active: prev.active, paused }
    })
  }, [])
  /** The menu's "Pause all filters" / "Resume all filters" row. Every active
   *  filter moves together and its stored value moves with it. The `active` Set
   *  is reused, so the memos that only read which filters are on do not
   *  re-derive. */
  const setAllFiltersPaused = useCallback((pause: boolean) => {
    setStatusFilters(prev => {
      if (prev.active.size === 0) return prev
      if (pause ? allPaused(prev) : prev.paused.size === 0) return prev
      for (const key of prev.active) writeFilterStored(key, pause ? FILTER_STORED_PAUSED : FILTER_STORED_ON)
      return { active: prev.active, paused: pause ? new Set(prev.active) : new Set() }
    })
  }, [])
  /** Drop every status filter, its pause with it. The reveal registry's clear:
   *  a filter left stored would come back on the next mount and re-hide the row
   *  the person just asked to see. */
  const clearAllFilters = useCallback(() => {
    setStatusFilters(prev => {
      if (prev.active.size === 0) return prev
      for (const key of prev.active) writeFilterStored(key, FILTER_STORED_OFF)
      return { active: new Set(), paused: new Set() }
    })
  }, [])
  const toggleHideFilter = useCallback((key: SessionFilterKey) => {
    const filterDef = SESSION_FILTERS.find(sf => sf.key === key)!
    const hideStorageKey = filterDef.hideStorageKey
    if (!hideStorageKey) return
    setHiddenFilters(prev => {
      const next = new Set(prev)
      if (next.has(key)) { next.delete(key); safeSetItem(hideStorageKey, '0') }
      else { next.add(key); safeSetItem(hideStorageKey, '1') }
      return next
    })
    // Mirror of toggleFilter: turning the hide on must drop show-only; turning
    // it off finds show-only already off, so this is a no-op then.
    disableFilter(key)
  }, [disableFilter])
  const clearHiddenFilters = useCallback(() => {
    setHiddenFilters(prev => {
      if (prev.size === 0) return prev
      for (const filterDef of SESSION_FILTERS) {
        if (filterDef.hideStorageKey && prev.has(filterDef.key)) safeSetItem(filterDef.hideStorageKey, '0')
      }
      return new Set()
    })
  }, [])
  // Without conductor mode the Conductor mode row is not offered, so its stored
  // hide does not apply: it would drop rows behind a chip the menu cannot undo.
  // It stays stored and applies again once conductor mode is on.
  const effectiveHiddenFilters = useMemo(() => {
    if (crewMode || !hiddenFilters.has('crew')) return hiddenFilters
    const next = new Set(hiddenFilters)
    next.delete('crew')
    return next
  }, [crewMode, hiddenFilters])
  return {
    activeFilters, pausedFilters, filtersPaused, setAllFiltersPaused, toggleFilterPaused, clearAllFilters,
    filterHiddenFolders, setFilterHiddenFolders, toggleFolderFilter, unhideFolderChain,
    showAllFolders, filterTagIds, toggleTagFilter, clearTagFilter, foldersShelved, setFoldersShelved,
    toggleFoldersShelved, foldersUnreadFirst, toggleFoldersUnreadFirst, toggleFilter, disableFilter, enableFilter, groupByKind, toggleGroupByKind,
    hiddenFilters: effectiveHiddenFilters, toggleHideFilter, clearHiddenFilters,
    filterModelKeys, filterModelsExcluded, toggleModelFilter, setModelFilterExcluded, clearModelFilter,
  }
}

/** Which local rows are running, recent or unread, the Recent window and the unread auto-drain. */
export function useSessionStatusFilters({ activeFilters, pausedFilters, enableFilter, localSlots, disableFilter }: {
  activeFilters: Set<SessionFilterKey>
  /** The active status filters that are lifted, so they do not narrow the list. */
  pausedFilters: ReadonlySet<SessionFilterKey>
  enableFilter: (key: SessionFilterKey) => void
  localSlots: Slot[]
  disableFilter: (key: SessionFilterKey) => void
}) {
  // Signal from the SSE/data-fetch layer indicating the initial slot list
  // has arrived. Used by the auto-drain effect to distinguish "data not yet
  // loaded" from "data loaded and genuinely empty".
  const slotsLoaded = useAppSelector(s => s.dashboard.slotsLoaded)
  // ── Per-slot live signals live in the rows, not here ─────────────────────
  // Each SessionRow subscribes slot-scoped to its own status line, goal loop,
  // queued sub-agents and workflow runs. The shell needs only PRESENCE — which
  // sessions have background work — for the In-progress filter and the board's
  // state lanes, so it subscribes at key granularity (shallowEqual on key
  // arrays): a mid-loop cycle-count bump or a workflow phase update re-renders
  // one row, never the whole sidebar.
  // Keys are NORMALIZED session keys (normalizeRunSessionKey) — membership
  // tests must normalize the slot key the same way.
  const workflowActiveKeys = useAppSelector(selectSidebarWorkflowActiveKeys, shallowEqual)
  const workflowActiveSet = useMemo(() => new Set(workflowActiveKeys), [workflowActiveKeys])
  // As above, the shell needs only active automation membership. A probe count
  // or terminal detail update re-renders its row without repainting the list.
  const automationRunningKeys = useAppSelector(selectSidebarAutomationRunningKeys, shallowEqual)
  const automationRunningSet = useMemo(
    () => new Set(automationRunningKeys),
    [automationRunningKeys],
  )
  const subagentCounts = useAppSelector(selectSidebarSubagentCounts, shallowEqual)
  // Started children only: what the board's Working lane reads.
  const subagentStartedCounts = useAppSelector(selectSidebarStartedSubagentCounts, shallowEqual)
  // Spawn approvals (pending + approval_id) — surfaced here since background chats have no inline prompt.
  const subagentApprovalCounts = useAppSelector(selectSidebarApprovalCounts, shallowEqual)
  // The unread keys, read from the row-status store (./rowStatus). The set keeps
  // its identity while its members hold, so a chat switch that reads nothing
  // does not re-render the sidebar through it.
  const unreadSet = useRowStatusSelect(selectUnread)
  // Heartbeat that re-evaluates recency even when nothing else re-renders.
  // Sidebar interactions (new messages, status changes, opening the menu) all
  // recompute the recency lookup for free, so this only matters when the sidebar
  // sits idle with the Recent filter on — without it a stale session would
  // never age out of the list. Gated on the filter NARROWING (on and not
  // paused) so we don't wake an idle tab needlessly, mirroring the `staleTick`
  // pattern in shell/topbar/metricsReadout.tsx: while paused the filter hides
  // nothing, so no row can age out of view.
  const recentFilterActive = activeFilters.has('recent') && !pausedFilters.has('recent')
  // User-selectable recency window (ms), persisted. Presets + custom value live
  // in the filter submenu; the chip and menu row show the current window.
  const [recentWindowMs, setRecentWindowMs] = useState(readStoredRecentWindow)
  const setRecentWindow = useCallback((ms: number) => {
    setRecentWindowMs(ms)
    safeSetItem(RECENT_WINDOW_LS_KEY, String(ms))
  }, [])
  /**
   * Commit a window the user explicitly PICKED, which also turns the filter on.
   *
   * Intent is decided here rather than by comparing the new window to the stored
   * one, because an identical value does not mean the user did nothing: the
   * default window IS the first preset (`DEFAULT_RECENT_WINDOW_MS` === the
   * `1 hour` chip), so the chip a fresh user is most likely to click is exactly
   * the one a value-equality gate would swallow — leaving the "chip goes green,
   * list does not change" defect alive for the most common pick.
   */
  const chooseRecentWindow = useCallback((ms: number) => {
    setRecentWindow(ms)
    enableFilter('recent')
  }, [setRecentWindow, enableFilter])
  // Custom-picker draft state. The amount is a raw string (not derived from the
  // committed window) so the field can be cleared / partially edited without
  // snapping to 1 on every keystroke, and the unit stays exactly as the user
  // picked it rather than being re-derived (24 "hours" must not flip to 1 "day").
  // We commit + clamp to `recentWindowMs` only on blur / Enter / unit change; a
  // preset click re-seeds both drafts so the boxes track the chosen preset.
  const [recentAmountDraft, setRecentAmountDraft] = useState(() => String(decomposeRecentWindow(recentWindowMs).value))
  const [recentUnitDraft, setRecentUnitDraft] = useState<RecentUnit>(() => decomposeRecentWindow(recentWindowMs).unit)
  const selectRecentPreset = useCallback((ms: number) => {
    chooseRecentWindow(ms)
    const { value, unit } = decomposeRecentWindow(ms)
    setRecentAmountDraft(String(value))
    setRecentUnitDraft(unit)
  }, [chooseRecentWindow])
  // The Recent filter shortcuts (Settings > Shortcuts, #49980) ask through a
  // window event; answering it is the same as picking the preset in the filter
  // menu, or turning the chip off. `preventDefault` tells the keydown handler a
  // list took it, so the chord is claimed only while a session list is mounted.
  useEffect(() => {
    const onRequest = (e: Event) => {
      const { windowMs } = (e as CustomEvent<RecentFilterRequest>).detail
      e.preventDefault()
      if (windowMs === null) disableFilter('recent')
      else selectRecentPreset(windowMs)
    }
    window.addEventListener(RECENT_FILTER_EVENT, onRequest)
    return () => window.removeEventListener(RECENT_FILTER_EVENT, onRequest)
  }, [disableFilter, selectRecentPreset])
  const commitRecentAmount = useCallback(() => {
    const clamped = clampRecentAmount(recentAmountDraft)
    setRecentAmountDraft(String(clamped))
    const next = customRecentWindowMs(clamped, recentUnitDraft)
    setRecentWindow(next)
    // The amount field commits on BLUR as well as Enter, so leaving the field
    // untouched re-commits the window it already held. A changed amount is the
    // intent signal here; a bare blur must not toggle the filter behind the
    // user's back. The picked paths above need no such test — a click on a chip
    // or a unit is unambiguous even when the value repeats.
    if (next !== recentWindowMs) enableFilter('recent')
  }, [recentAmountDraft, recentUnitDraft, recentWindowMs, setRecentWindow, enableFilter])
  const changeRecentUnit = useCallback((unit: RecentUnit) => {
    setRecentUnitDraft(unit)
    chooseRecentWindow(customRecentWindowMs(recentAmountDraft, unit))
  }, [recentAmountDraft, chooseRecentWindow])
  const [recentTick, setRecentTick] = useState(0)
  useEffect(() => {
    if (!recentFilterActive) return
    // Tick often enough that a slot ages out promptly relative to its window
    // (~1/10th the window), but never faster than every 30s and never slower
    // than RECENT_TICK_MS — a short custom window shouldn't wake the tab every
    // few seconds, and a long one shouldn't lag by more than ~10 minutes.
    const id = setInterval(() => setRecentTick(t => t + 1), recentTickIntervalMs(recentWindowMs))
    return () => clearInterval(id)
  }, [recentFilterActive, recentWindowMs])
  // Wider than the payload's `s.running`: a live workflow, an active loop, or a started
  // sub-agent not blocked on approval counts, matching the row's "N agents running".
  const runningSet = useMemo<Set<string>>(() => {
    const out = new Set<string>()
    for (const s of localSlots) {
      // Set membership over selector-produced keys is own-property by
      // construction (Object.keys), so no safeKey guard is needed here.
      const automationRunning = automationRunningSet.has(s.key)
      const subagentsWorking = (subagentStartedCounts[s.key] || 0) - (subagentApprovalCounts[s.key] || 0) > 0
      if (s.running
        || workflowActiveSet.has(normalizeRunSessionKey(s.key))
        || automationRunning
        || subagentsWorking) out.add(s.key)
    }
    return out
  }, [localSlots, workflowActiveSet, automationRunningSet, subagentStartedCounts, subagentApprovalCounts])
  // A running turn is recent BY DEFINITION: the ordering key stops advancing
  // mid-turn, so a long turn would age out while it is the busiest row on screen.
  const recentSet = useMemo<Set<string>>(() => {
    // One `now` per recompute, so every slot is measured against the same instant.
    // The last-activity timestamp mirrors the date-sort comparator.
    const now = Date.now()
    const out = new Set<string>()
    for (const s of localSlots) {
      if (runningSet.has(s.key) || isWithinRecentWindow(slotActivityTs(s), now, recentWindowMs)) out.add(s.key)
    }
    return out
    // `recentTick` is an intentional dep: it forces recency to re-evaluate on
    // the heartbeat above so idle sessions age out of the Recent filter.
  }, [localSlots, runningSet, recentWindowMs, recentTick]) // eslint-disable-line react-hooks/exhaustive-deps
  // The chip predicates and their badge counts are the row model's (`./rows`), which
  // reads these sets only for local rows.
  // Ref mirror of `activeFilters` so the auto-drain effect can read the
  // current toggle state without depending on it. Keeps the effect from
  // re-firing on its own setState output.
  const activeFiltersRef = useRef(activeFilters)
  activeFiltersRef.current = activeFilters
  // Auto-disable the unread filter when the inbox drains, so the user doesn't
  // end up staring at an empty list. Decision logic lives in the pure helper
  // `decideUnreadDrain` so it can be unit-tested in isolation — see
  // `src/test/unreadDrain.test.ts`. The null-sentinel on `prevUnreadCount`
  // distinguishes "data not yet loaded" from "data loaded and genuinely empty"
  // so the persisted=true + loads-empty case fires on the first post-load
  // tick. See the helper's docstring for the known accepted batched-update
  // edge case.
  const prevUnreadCount = useRef<number | null>(null)
  // A paused filter still counts: pausing one must never let the drain take a different chip away.
  const otherFiltersOn = useMemo(() => [...activeFilters].some(key => key !== 'unread'), [activeFilters])
  const unreadPaused = pausedFilters.has('unread')
  const prevOtherFiltersOn = useRef<boolean | null>(null)
  useEffect(() => {
    // Guard the ENTIRE body on slotsLoaded: without this, the unconditional
    // `prevUnreadCount.current = unreadSet.size` assignment below would
    // destroy the null sentinel on the pre-load effect run, breaking the
    // case-2 "loadedEmpty" branch in `decideUnreadDrain`. The helper's own
    // !slotsLoaded check stays as defense-in-depth.
    if (!slotsLoaded) return
    // A PAUSED unread filter hides nothing, so there is no empty list to rescue
    // the person from and the drain must not take the chip away. It must not
    // record the count either: an inbox that drains WHILE paused would leave
    // `prevUnreadCount` at 0, and `decideUnreadDrain` reads 0 -> 0 as "nothing
    // changed" forever, so resuming would narrow to an empty list with no drain
    // left to rescue it. Returning early freezes the pre-pause count instead,
    // and `unreadPaused` is a dependency so RESUMING re-runs this with that
    // frozen count and drains then.
    if (unreadPaused) return
    const action = decideUnreadDrain({
      prev: prevUnreadCount.current,
      current: unreadSet.size,
      slotsLoaded,
      showUnreadOnly: activeFiltersRef.current.has('unread'),
      otherFiltersOn,
      prevOtherFiltersOn: prevOtherFiltersOn.current,
    })
    if (action === 'disable') disableFilter('unread')
    prevUnreadCount.current = unreadSet.size
    prevOtherFiltersOn.current = otherFiltersOn
  }, [unreadSet.size, slotsLoaded, disableFilter, unreadPaused, otherFiltersOn])
  return {
    slotsLoaded, workflowActiveSet, automationRunningSet, subagentCounts, subagentStartedCounts, subagentApprovalCounts, unreadSet,
    recentWindowMs, recentAmountDraft, setRecentAmountDraft, recentUnitDraft, selectRecentPreset,
    commitRecentAmount, changeRecentUnit, runningSet, recentSet,
  }
}
