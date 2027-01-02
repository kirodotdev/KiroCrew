import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { isPermissionRefusal } from '../../../api/apiError'
import { crewBoardQueryKey } from '../../../api/crewBoard'
import { refreshDashboardReads } from '../../../api/dashboardRefresh'
import type { ChatSlot, CrewWorker } from '../../../types'
import ErrorNotice from '../../../components/ErrorNotice'
import { Btn, ContentSkeleton } from '../../../components/ui'
import { SearchFilterBar } from '../../../components/SearchFilterBar'
import { RadioChipGroup, radioChip } from '../../../components/RadioChipGroup'
import { usePersistedString } from '../../../hooks/usePersistedString'
import { safeGetSessionItem, safeSetSessionItem } from '../../../utils/safeStorage'
import { useAppDispatch, useAppSelector, type RootState } from '../../../store'
import { closeActivityPanel, openActivityPanel, resumeFromHistory, selectSidebarAutomationRunningKeys, selectSidebarWorkflowActiveKeys, switchSlot } from '../../../store/chatSlice'
import { normalizeRunSessionKey } from '../../../components/workflows/runModel'
import { openPanelView } from '../../../hooks/usePanelTabs'
import { ChevronLeft } from 'lucide-react'
import { useCrewBack } from '../../../components/crew/useCrewBack'
import { crewRouteNotServed, isWakeOf, liveCrewWorkerRows, liveCrewWorkers, mergeCrewWorkers, workerAsks } from '../../../lib/crewWorkers'
import { shallowEqual } from 'react-redux'
import { CREW_CLOSED_PAGE, crewWorkersGapMs, readCrewWorkers, showOlderCrewWorkers } from '../../../lib/crewWorkersPoll'
import { crewModeRoot, crewRootOf, runsCrewMode } from '../../../lib/crewMode'
import { creatorParent } from '../../../lib/creatorParent'
import { lazyRetry } from '../../../components/lazyRetry'
import { freshChunkImport } from '../../../lib/freshChunkImport'
import { i18nT } from '../../../i18n/t'
import { registerModuleStateReset } from '../../../lib/moduleStateReset'

/** The status labels, keyed by the wire value `GET .../crew-workers` sends. */
export const CREW_WORKER_STATUS_KEY: Record<CrewWorker['status'], string> = {
  working: 'commandCenter.worker_status_working',
  idle: 'commandCenter.worker_status_idle',
  needs_approval: 'commandCenter.worker_status_needs_approval',
  asking: 'commandCenter.worker_status_asking',
  closed: 'commandCenter.worker_status_closed',
}

/** The query key of one root's worker list, for anything that must re-read it. */
export const crewWorkersQueryKey = (root: string) => ['crew-workers', root] as const

/** Where the Done group's open/closed choice is kept (closed by default). */
export const CREW_FINISHED_OPEN_KEY = 'mc-crew-workers-finished-open'

/** Where the Board's worker sort is kept: one choice for every crew, per browser. */
export const CREW_WORKER_SORT_KEY = 'mc-crew-workers-sort'

/** How the Board orders workers that share a lead: `default` keeps the list's own
 *  order (unfinished members above the finished ones folded under Finished), then
 *  newest created first, or oldest created first. `default` is also the stored
 *  value, kept so an earlier choice still reads. */
export type CrewWorkerSort = 'default' | 'newest' | 'oldest'

const CREW_WORKER_SORTS: readonly CrewWorkerSort[] = ['default', 'newest', 'oldest']

const CREW_WORKER_SORT_LABEL: Record<CrewWorkerSort, string> = {
  default: 'commandCenter.workers_sort_default',
  newest: 'commandCenter.workers_sort_newest',
  oldest: 'commandCenter.workers_sort_oldest',
}

/** The stored sort; a missing or unknown value is `default`. */
export function useCrewWorkerSort(): [CrewWorkerSort, (sort: CrewWorkerSort) => void] {
  const [stored, setStored] = usePersistedString(CREW_WORKER_SORT_KEY, 'default')
  const sort = CREW_WORKER_SORTS.find(s => s === stored) ?? 'default'
  return [sort, setStored]
}

/** The Board's Unfinished first / Newest / Oldest choice. Shown with the search
 *  box (`CREW_WORKER_SEARCH_MIN` members up), as a shorter list is read at a glance. */
export function CrewWorkerSortSwitch({ sort, onChange }: { sort: CrewWorkerSort; onChange: (sort: CrewWorkerSort) => void }) {
  const { t } = useTranslation()
  return <RadioChipGroup ariaLabel={t('commandCenter.workers_sort_label')} className="flex gap-1 rounded-lg border border-border bg-bg-hover/40 p-0.5" data-testid="crew-worker-sort">
    {CREW_WORKER_SORTS.map(s => (
      <Btn key={s} type="button" {...radioChip(sort === s)} data-testid={`crew-worker-sort-${s}`} onClick={() => onChange(s)}
        className={`rounded-md border-0 px-2 py-1 text-[12px] font-medium transition-colors active:scale-100 ${sort === s ? 'bg-bg-elevated text-text shadow-sm hover:bg-bg-elevated' : 'text-muted hover:bg-transparent hover:text-text'}`}>
        {t(CREW_WORKER_SORT_LABEL[s])}
      </Btn>
    ))}
  </RadioChipGroup>
}

/** The search box shows from this many workers up: a shorter list is read at a glance. */
export const CREW_WORKER_SEARCH_MIN = 6

/** Where a root's search query is kept for this tab: opening a match switches
 *  the slot and remounts the list, and the person keeps their search. */
export const crewWorkerQueryKey = (root: string) => `mc-crew-workers-search:${root}`

/** A root's search query, kept for this tab under `keyOf(root)` (the Workers
 *  list's key by default; the Milestones list passes its own). */
export function useCrewWorkerQuery(root: string, keyOf: (root: string) => string = crewWorkerQueryKey): [string, (query: string) => void] {
  const [query, setState] = useState(() => safeGetSessionItem(keyOf(root)) || '')
  const set = useCallback((next: string) => {
    setState(next)
    // Storage off: the query lives as long as the list.
    safeSetSessionItem(keyOf(root), next)
  }, [root, keyOf])
  return [query, set]
}

/** `crewRouteNotServed`, for the worker list route. */
const routeNotServed = crewRouteNotServed

/** The list is re-read when the store says the crew moved (`useCrewWorkersPush`);
 *  this slow timer only catches what no push carries, such as a write to a closed
 *  sub-conductor's ledger. */
export const CREW_WORKERS_FALLBACK_POLL_MS = 60_000

/** A failed read is asked again this soon, so its notice goes when the gateway
 *  answers instead of a minute later. A permission refusal answers the same
 *  every time and keeps the slow timer. */
export const CREW_WORKERS_FAILED_POLL_MS = 10_000

/** The wait before the next timed re-read of *root*'s list. */
export function crewWorkersPollMs(root: string, state: { status: string; error?: unknown }): number {
  const failed = state.status === 'error' && !isPermissionRefusal(state.error)
  return crewWorkersGapMs(root, failed ? CREW_WORKERS_FAILED_POLL_MS : CREW_WORKERS_FALLBACK_POLL_MS)
}

/** A burst of pushes (a lead opening six workers) is one re-read after this long. */
export const CREW_WORKERS_PUSH_COALESCE_MS = 250

/** What the slot store says about *root*'s crew that the worker list also answers:
 *  each crew row's key, state, title and parent, and the `crew_work` of the root and
 *  of each sub-conductor (a ledger's open items, pushed when they move: a
 *  grandchild's report lands on its sub-conductor's ledger). A changed value means
 *  a re-read. */
export function crewWorkersPushKey(slots: readonly ChatSlot[], root: string): string {
  if (!root) return ''
  const parts: string[] = []
  // A Bot thread's list also holds the turns apps woke the Bot in, so their start
  // and end re-read it (the end leaves only the server's record).
  const bot = slots.find(s => s.key === root && s.mode === 'member')?.agent || ''
  for (const s of slots) {
    if (s.key === root) {
      parts.push(JSON.stringify([
        s.crew_work ?? null, s.running ? 1 : 0, s.subagents_running ? 1 : 0,
        s.subagents_queued || 0, s.preparing ? 1 : 0, s.compacting ? 1 : 0,
      ]))
    } else if (s.crew_root === root || s.mate_root === root || isWakeOf(s, bot)) {
      parts.push([
        s.key, s.running ? 1 : 0, s.subagents_running ? 1 : 0, s.subagents_queued || 0,
        s.preparing ? 1 : 0, s.compacting ? 1 : 0, s.queue_depth || 0, s.queue_held_depth || 0,
        s.pending_approval ? 1 : 0, s.pending_approval_info?.request_id || '',
        workerAsks(s) ? 1 : 0, s.title || '', s.last_turn_ts || '', s.parent?.slot || '', s.created_by || '',
        s.crew_work ? JSON.stringify(s.crew_work) : '',
      ].join('|'))
    }
  }
  return parts.join('\n')
}

function crewKeysOf(slots: readonly ChatSlot[], root: string): Set<string> {
  const crewKeys = new Set([root])
  for (const slot of slots) {
    if (slot.crew_root === root || slot.mate_root === root) crewKeys.add(slot.key)
  }
  return crewKeys
}

/** The full key that wakes the worker and board reads: slot activity plus the
 * workflow and automation stores, whose events do not change a slot row, how
 * many remote workers are still inside their running bound, and the earliest of
 * those bounds (`due`, 0 for none). */
export function crewWorkersRuntimePushKey(state: RootState, root: string): string {
  if (!root) return ''
  const slots = state.dashboard.slots
  const crewKeys = crewKeysOf(slots, root)
  const normalized = new Set([...crewKeys].map(normalizeRunSessionKey))
  const workflows = selectSidebarWorkflowActiveKeys(state)
    .filter(key => normalized.has(key))
    .sort()
  const automations = selectSidebarAutomationRunningKeys(state)
    .filter(key => crewKeys.has(key))
    .sort()
  const now = Date.now()
  let remoteRunning = 0
  let due = 0
  for (const slot of slots) {
    if (!crewKeys.has(slot.key) || !Array.isArray(slot.crew_work?.items)) continue
    for (const item of slot.crew_work.items) {
      const until = item?.remote_running_until_ms
      if (typeof until !== 'number' || until <= now) continue
      remoteRunning += 1
      if (!due || until < due) due = until
    }
  }
  return JSON.stringify({
    slots: crewWorkersPushKey(slots, root),
    workflows,
    automations,
    remoteRunning,
    due,
  })
}

const pendingRefresh = new Map<string, ReturnType<typeof setTimeout>>()
/** Test seam: no re-read waiting to run, as at load. */
function __resetPendingRefreshForTests(): void {
  for (const timer of pendingRefresh.values()) clearTimeout(timer)
  pendingRefresh.clear()
}
registerModuleStateReset(__resetPendingRefreshForTests)

/** Re-read *root*'s worker list and work board whenever its crew moves in the slot
 *  store: the session tree's lineage push, a conductor's `crew_work` push, a worker's
 *  state. Every hook mounted for one root shares one coalesced re-read. */
export function useCrewWorkersPush(root: string, enabled: boolean): void {
  const queryClient = useQueryClient()
  const key = useAppSelector(s => (enabled ? crewWorkersRuntimePushKey(s, root) : ''))
  const due = useMemo(() => (key ? Number((JSON.parse(key) as { due?: number }).due) || 0 : 0), [key])
  const [tick, setTick] = useState(0)
  useEffect(() => {
    if (!due) return
    const id = setTimeout(() => setTick(n => n + 1), Math.min(Math.max(0, due - Date.now()) + 50, 2_000_000_000))
    return () => clearTimeout(id)
  }, [due, tick])
  // `null` until the first enabled run: a list cached by an earlier mount may predate
  // pushes that landed while nothing was mounted (queries never go stale on their own).
  const seen = useRef<string | null>(null)
  // A re-read never cancels one in flight (no overlap): a push that lands during a read
  // owes exactly one more read once it settles (`refreshDashboardReads`). Waits while the
  // page is hidden.
  const reread = useCallback(() => {
    if (document.visibilityState === 'hidden') return
    refreshDashboardReads(queryClient, crewWorkersQueryKey(root))
    // The Status view's milestones read the board's `alive`, the same slot facts:
    // re-read it on the same push, so Status and the List move together.
    refreshDashboardReads(queryClient, crewBoardQueryKey(root))
  }, [queryClient, root])
  useEffect(() => {
    if (!enabled || !root) return
    // Showing the page again reads once, then the pushes it missed are in.
    document.addEventListener('visibilitychange', reread)
    return () => document.removeEventListener('visibilitychange', reread)
  }, [enabled, root, reread])
  useEffect(() => {
    if (!enabled || !root) return
    const first = seen.current === null
    if (seen.current === key) return
    seen.current = key
    if (first && queryClient.getQueryData(crewWorkersQueryKey(root)) === undefined) return
    if (pendingRefresh.has(root)) return
    pendingRefresh.set(root, setTimeout(() => {
      pendingRefresh.delete(root)
      reread()
    }, crewWorkersGapMs(root, CREW_WORKERS_PUSH_COALESCE_MS)))
  }, [key, enabled, root, queryClient, reread])
}

/** One root's worker list while shown, re-read on every push for its crew. Shared by
 *  the side panel and the worker view's breadcrumb, so both name a worker the same way. */
export function useCrewWorkers(root: string, active: boolean) {
  useCrewWorkersPush(root, active)
  return useQuery({
    queryKey: crewWorkersQueryKey(root),
    queryFn: ({ signal }) => readCrewWorkers(root, signal),
    enabled: active && !!root,
    refetchInterval: query => (active && !routeNotServed(query.state.error) ? crewWorkersPollMs(root, query.state) : false),
  })
}

/** A root's OPEN workers from the slot store, shaped as worker-list rows
 *  (`liveCrewWorkers`): the part of the list that needs no route. */
export function useLiveCrewWorkers(root: string): CrewWorker[] {
  const rows = useAppSelector(s => liveCrewWorkerRows(s.dashboard.slots, root), shallowEqual)
  return useMemo(() => liveCrewWorkers(rows, root), [rows, root])
}

/** One root's workers for its session-list summary and the breadcrumb: the same
 *  query (and cache) the panel reads, re-read on every push for its crew.
 *  `failed` is true while the latest read failed: the caller says so rather than
 *  showing counts from an older read, or nothing at all. */
export function useCrewWorkerSummary(root: string): {
  workers: CrewWorker[] | undefined; failed: boolean; savedTitle: string
  /** Pause all stands on this crew (the latest read said so). */
  paused: boolean
  /** The root's own pause stands: `paused`, less a root a Resume released. */
  rootPaused: boolean
  /** When the pause record began, while `rootPaused`; '' otherwise. */
  pausedAt: string
  /** The last list a read gave, kept through a failed poll (the cache's data),
   *  with the open live rows the store carries on its own. */
  lastWorkers: CrewWorker[] | undefined
  /** Closed workers the latest read left out (older than every closed one in it). */
  closedOmitted: number
} {
  useCrewWorkersPush(root, true)
  const query = useQuery({
    queryKey: crewWorkersQueryKey(root),
    queryFn: ({ signal }) => readCrewWorkers(root, signal),
    enabled: !!root,
    refetchInterval: query => (routeNotServed(query.state.error) ? false : crewWorkersPollMs(root, query.state)),
  })
  const live = useLiveCrewWorkers(root)
  // A closed root's list is read from saved data and names the root's saved title.
  const savedTitle = query.data?.root_closed ? query.data.root_title || '' : ''
  // The live rows are this gateway's own and need no read: they are always in.
  const lastWorkers = query.data?.workers || live.length ? mergeCrewWorkers(query.data?.workers, live) : undefined
  // A route the gateway does not serve is no data, not a failed read: the row
  // shows what the live rows say and raises no notice.
  const failed = query.isError && !routeNotServed(query.error)
  const rootPaused = !!query.data?.paused && !query.data.paused.root_released
  return { workers: failed ? (live.length ? live : undefined) : lastWorkers, failed, savedTitle, lastWorkers, paused: !!query.data?.paused, rootPaused, pausedAt: rootPaused ? query.data?.paused?.paused_at || '' : '', closedOmitted: query.data?.closed_omitted ?? 0 }
}

/** Open one of a root's sessions -- a worker, or the root itself -- in the main
 *  pane, with the Workers tab in front in its side panel so switching is one click.
 *  A plain `switchSlot`, like a tab click: the composer keeps each session's draft,
 *  so leaving one needs no guard.
 *
 *  Each session remembers its own panel open state, so on its own the switch would
 *  restore the target's (usually closed) panel. With `keepPanel` -- every desktop
 *  open -- the panel is opened on the target too, so the Workers list stays beside
 *  the worker. A phone passes false: there the panel is a sheet over the chat. */
export function openCrewSession(dispatch: ReturnType<typeof useAppDispatch>, key: string, keepPanel = false) {
  // Held: the target's history loads after the switch, and a PR link in it
  // must not move the panel off Workers, where the way back lives.
  openPanelView(key, 'workers', { hold: true })
  dispatch(switchSlot({ key, announceOnMissing: true, gesture: true }))
  // `switchSlot.pending` has already made `key` the active slot and restored ITS
  // remembered panel state. Desktop keeps the panel beside the chat; a phone
  // always lands on the chat, even when the target last had its sheet open.
  dispatch(keepPanel ? openActivityPanel() : closeActivityPanel())
}

/** Reopen a CLOSED worker from its saved transcript and open it like a live one.
 *
 *  History leaves workers out, so the conductor's panel is their way back: the
 *  reopened tab keeps its root (its saved metadata names its creator), so it is
 *  listed under this root again and can be steered. Resolves false when the
 *  transcript could not be reopened. */
export async function reopenCrewWorker(
  dispatch: ReturnType<typeof useAppDispatch>, getState: () => RootState, key: string, title: string, keepPanel = false,
): Promise<boolean> {
  return (await reopenCrewSession(dispatch, getState, key, title, keepPanel)).ok
}

/** `reopenCrewWorker`, saying also whether the reopened session took the view
 *  (`activated`) and under which key. A caller that moves the person somewhere
 *  after the reopen moves them only when `activated` is true: false means they
 *  picked another session while it was pending, and that newer pick wins. */
export async function reopenCrewSession(
  dispatch: ReturnType<typeof useAppDispatch>, getState: () => RootState, key: string, title: string, keepPanel = false,
): Promise<{ ok: boolean; activated: boolean; key: string }> {
  try {
    const resuming = dispatch(resumeFromHistory({ key: `dashboard_${key}`, title }))
    const resumed = await resuming.unwrap()
    if (!resumed.ok) return { ok: false, activated: false, key }
    const opened = resumed.key || key
    // The resume thunk decides whether its answer may take the view: a newer
    // resume, or a session the person opened while this one was pending, wins
    // (`resumeFromHistory.fulfilled`). When it declined, the worker is reopened
    // as a tab but the person stays where they went; switching here anyway
    // would undo their newer pick.
    if (getState().chat.lastResumeActivation?.requestId !== resuming.requestId) return { ok: true, activated: false, key: opened }
    openCrewSession(dispatch, opened, keepPanel)
    return { ok: true, activated: true, key: opened }
  } catch {
    return { ok: false, activated: false, key }
  }
}

/** "Show N more" under a Done group the list answer cut short (`closed_omitted`):
 *  every later read of the root's list carries one more page of older closed workers. */
export function CrewShowOlder({ root, omitted }: { root: string; omitted: number }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  if (omitted <= 0) return null
  const more = () => {
    const answer = queryClient.getQueryData<{ workers?: CrewWorker[] }>(crewWorkersQueryKey(root))
    showOlderCrewWorkers(root, (answer?.workers ?? []).filter(w => w.status === 'closed').length)
    refreshDashboardReads(queryClient, crewWorkersQueryKey(root))
  }
  return <Btn type="button" data-testid="crew-show-older" className="mt-1 text-[12px]" onClick={more}>
    {t('pages.settings.releases.show_more', { count: Math.min(CREW_CLOSED_PAGE, omitted) })}
  </Btn>
}

/** The List's search box (from `CREW_WORKER_SEARCH_MIN` crew members up). */
export function CrewWorkerSearch({ query, onChange, trailing, placeholder, label, testId = 'crew-search', className = 'px-3 pt-3' }: {
  query: string; onChange: (query: string) => void; trailing?: ReactNode
  /** The Milestones list reuses the box with its own words, test id and spacing. */
  placeholder?: string; label?: string; testId?: string; className?: string
}) {
  const { t } = useTranslation()
  return <div className="shrink-0 flex flex-wrap items-end">
    <div className="min-w-[10rem] flex-1" role="search">
    <SearchFilterBar
      value={query}
      onChange={onChange}
      placeholder={placeholder ?? t('commandCenter.workers_search_placeholder')}
      clearLabel={t('commandCenter.workers_search_clear')}
      aria-label={label ?? t('commandCenter.workers_search_label')}
      inputTestId={testId}
      className={className}
      onKeyDown={e => {
        // Esc clears a typed query; on an empty box it is left to the panel.
        if (e.key === 'Escape' && query) {
          e.preventDefault()
          e.stopPropagation()
          onChange('')
        }
      }}
    />
    </div>
    {trailing && <div className="shrink-0 px-3 pb-px pt-3">{trailing}</div>}
  </div>
}

/** The one way back to the root while one of its workers is on screen: "Back"
 *  (its tooltip says "Back to main chat"), or "Open main chat" while the root is closed. The worker view's
 *  breadcrumb names the sessions and has no control of its own. Desktop keeps
 *  the panel open on the root. */
export function CrewPanelBack({ root }: { root: string }) {
  const { t } = useTranslation()
  const { back, label, rootClosed, reopenFailed } = useCrewBack(root)
  return <div className="shrink-0 px-3 pt-3">
    <button type="button" onClick={back} data-testid="crew-panel-back" data-root-closed={rootClosed ? 'true' : undefined} title={rootClosed ? undefined : label}
      className="w-full min-h-11 flex items-center gap-2 rounded-lg border border-border bg-bg-elevated px-2.5 py-2 text-left text-[13px] text-text hover:bg-bg-hover cursor-pointer">
      <ChevronLeft size={14} aria-hidden="true" className="shrink-0 text-muted" />
      <span className="font-medium truncate">{rootClosed ? label : t('app.nav_back')}</span>
    </button>
    {reopenFailed && <div className="pt-2"><ErrorNotice variant="inline" message={t('commandCenter.worker_reopen_failed')} askAgent /></div>}
  </div>
}

// Drawn only in a conductor chat's Crew tab, so it loads when that tab first
// shows. A failed load shows its notice in the tab, with Try Again.
// No hand-off: the chat composer beside the panel can hold an unsent draft.
const ConductorModeCrewPanel = lazyRetry(freshChunkImport(() => import('./ConductorModeCrewPanel')), {
  layout: 'block',
  title: () => i18nT('commandCenter.crew_panel_load_failed'),
  scope: 'conductor-mode-crew-panel',
  askAgent: false,
})
const crewPanelLoading = <div aria-busy="true"><ContentSkeleton rows={6} /></div>

/** The side panel's Crew tab for `slot`: its root's conductor mode panel when the slot
 *  is a conductor mode root or one of its crew members, and one line saying so otherwise. */
export function CrewWorkersTab({ slot, active, onAct, onOpenSteering }: { slot: string | null; active: boolean; onAct?: (text: string) => void; onOpenSteering?: () => void }) {
  const { t } = useTranslation()
  const row = useAppSelector(s => (slot ? s.dashboard.slots.find(item => item.key === slot) : undefined))
  const root = crewModeRoot(row) && row ? row.key : crewRootOf(row)
  // A brand-new chat whose conductor mode switch is landing has no root
  // stamp yet; show its (empty) conductor mode panel instead of "not a conductor mode chat".
  // A chat with messages that was just switched on is in the same gap: it already
  // runs conductor mode while the root stamp has not reached the row.
  if (!root && row && !row.crew_root && (!row.messages
    || (!row.created_by && !creatorParent(row.parent) && runsCrewMode(row.agent, row.agent_kind, row.crew_mode_agent)))) return <ConductorModeCrewPanel root={row.key} viewing={slot} active={active} onAct={onAct} onOpenSteering={onOpenSteering} loading={crewPanelLoading} />
  if (!root) return <p className="p-3 text-sm text-muted" data-testid="crew-workers-none">{t('commandCenter.workers_not_crew')}</p>
  return <ConductorModeCrewPanel root={root} viewing={slot} active={active} onAct={onAct} onOpenSteering={onOpenSteering} loading={crewPanelLoading} />
}
