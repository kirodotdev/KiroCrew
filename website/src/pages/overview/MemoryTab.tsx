import { useState, useEffect, useCallback, useMemo, useRef, type ReactNode } from 'react'
import { Trans } from 'react-i18next'
import { useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { XCircle, CheckCircle, RefreshCw, Hourglass, Check, BookOpen, X } from 'lucide-react'
import { api } from '../../api/client'
import { requestRefresh } from '../../lib/pollRule'
import { Card, CardTitle, Btn, SendBtn, Input, Textarea, Badge, EmptyState, FilteredEmpty, SearchInput, Skeleton, IconButton, PanelSectionHeader, Toggle } from '../../components/ui'
import InfoTip from '../../components/InfoTip'
import SimpleSelect from '../../components/SimpleSelect'
import { findReport, parseErrorCode, parseErrorField } from '../../utils/errorReport'
import { sessionDisplayTitle } from '../../utils/sessionDisplayTitle'
import { useVectorMemoryState } from './useVectorMemoryState'
import EmbeddingModelCard from './EmbeddingModelCard'
import {
  MEMORY_QUERY_PREFIXES,
  MEMORY_STORES_KEY,
  MemoryScopeNotice,
  MemoryStoreNotices,
  MemoryStoreStats,
  MemoryStoreUsersRow,
  MemoryStoreSwitcher,
  useMemoryStores,
} from './MemoryStoreCard'
import { MemoryEmbeddedLine } from './memoryPage/MemoryEmbeddedLine'
import { MemoryUndecodableNotice } from './memoryPage/MemoryUndecodableNotice'
import { MemoryGraphPanel } from './memoryPage/MemoryGraphPanel'
import MemoryRetiredCard from './MemoryRetiredCard'
import MemoryBackupsCard from './MemoryBackupsCard'
import MemoryFailuresCard from './MemoryFailuresCard'
import MemoryCloudSyncSetting from './MemoryCloudSyncSetting'
import MemberMemoryPanel from './MemberMemoryPanel'
import MemoryPageShell, { type MemoryPageTab } from './memoryPage/MemoryPageShell'
import MemoryList from './memoryPage/MemoryList'
import { MemoryCopyView, MemoryStoreOpenContext } from './memoryPage/MemoryCopyTo'
import { MEMORY_PAGE_POLL_MS, useReturnCount } from './memoryPage/useReturnCount'
import MemoryDocCard from './MemoryDocCard'
import Modal from '../../components/Modal'
import { useConfirm } from '../../components/ConfirmDialog'
import ErrorNotice from '../../components/ErrorNotice'
import { useSidePanelLeaveGuard } from '../../components/SidePanelLayout'
import { useGuardedLeave } from '../../components/NavigationLeaveGuard'
import type { Lesson, SessionInfo } from '../../types'
import { useSortableTable } from '../../hooks/useSortableTable'
import SortableHeader from '../../components/SortableHeader'

import { i18nT } from '../../i18n/t'
import { uiLocation } from '../../uiLocations/uiLocation'
import { compareText, fmtDateTimeNumeric } from '../../i18n/format'
import { queryReadFailed } from '../../utils/queryReadFailed'

/** `POST /api/memory/consolidate`'s code for a target the memory modes promise
 *  leaves no durable trace (a Temporary or Incognito session). "Summarize now"
 *  posts every stem `api.sessions` lists, those sessions included, and a row's
 *  `memory_mode` cannot pre-filter them all: a channel thread flagged before its
 *  transcript header carried the mode holds the flag in the session map alone,
 *  which the list is not built from. So the tally sorts the refusals after the
 *  fact -- a skip the user asked for by choosing the mode, counted apart from a
 *  request that failed. */
const RESTRICTED_TARGET_CODE = 'restricted_target_session'

/** Memory Settings bounds: the inputs' min/max, and the clamp
 *  PUT /api/memory/settings applies (`handlers/memory.py`). */
const IDLE_HOURS_MIN = 0.5
const IDLE_HOURS_MAX = 24
const MAX_DAYS_MIN = 7
const MAX_DAYS_MAX = 365
const clampSetting = (value: number, min: number, max: number) =>
  Number.isFinite(value) ? Math.min(max, Math.max(min, value)) : min

/** Machine-readable fields of a rejected consolidate call's JSON body: the
 *  backend `code`, and for a refused target the `mode` it was in -- both read
 *  through the error journal's own body parser (`parseErrorCode` /
 *  `parseErrorField`), the one parse of a backend error envelope. Duck-typed
 *  on `body` rather than `instanceof ApiError` (the `MobileConnectModal`
 *  shape), so it keeps working under a mocked `api/client`. */
const consolidateRefusal = (reason: unknown): { code?: string; mode?: string } => {
  const body = typeof reason === 'object' && reason !== null && 'body' in reason && typeof reason.body === 'string'
    ? reason.body
    : undefined
  return { code: parseErrorCode(body), mode: parseErrorField(body, 'mode') }
}

/** The mode a skipped session was in, as the tally names it when every skipped
 *  session shares one ("1 skipped: incognito session"): the reader could not tell
 *  whether "temporary or incognito" was two kinds of private chat or one thing
 *  with two names. A literal map, indexed, so every key stays greppable. */
const SKIPPED_MODE_KEYS = {
  incognito: 'pages.overview.memoryTab.skipped_incognito_session',
  temporary: 'pages.overview.memoryTab.skipped_temporary_session',
} as const

/** The Scope cell. The three values are the three delete selectors the list
 *  reports, and each must read differently: a fragment is that scope's row;
 *  `""` is the global row, labelled rather than left blank so it does not read
 *  as missing data beside a scoped sibling; `null` is a row whose stored scope
 *  the store cannot use, labelled so the reader can see that its Delete is the
 *  one that reaches every scope. */
function scopeCell(lesson: Lesson) {
  const scope = lesson.repo_scope
  const repo = scope === null
    ? <span className="text-muted italic" title={i18nT('pages.overview.memoryTab.scope_unusable_hint')}>{i18nT('pages.overview.memoryTab.scope_unusable')}</span>
    : !scope
      ? <span className="text-muted">{i18nT('pages.overview.memoryTab.scope_global')}</span>
      : <span className="font-mono break-all">{scope}</span>
  // The JSONL tier is the other half of the row's identity: a same-text row in
  // the active workspace's file and one in the global file would otherwise read
  // alike, and their Deletes go to different files.
  if (lesson.scope !== 'workspace' || !lesson.workspace) return repo
  return <>{repo}<span className="block text-[12px] text-muted">{i18nT('pages.overview.memoryTab.scope_workspace', { name: lesson.workspace })}</span></>
}

/** The Source cell: the store's write origin in plain words. `user_explicit`
 *  covers every deliberate save (`learn_add`, the dashboard, the CLI), whoever
 *  made it, so its label names both the user and the agent. An origin with no
 *  label shows its stored code; a row with none reads "Unknown". */
function sourceCell(lesson: Lesson) {
  switch (lesson.source || '') {
    case '': return <span className="text-muted italic">{i18nT('pages.overview.memoryTab.source_unknown')}</span>
    case 'user_explicit': return i18nT('pages.overview.memoryTab.source_user_explicit')
    case 'consolidation': return i18nT('pages.overview.memoryTab.source_consolidation')
    case 'taskrunner': return i18nT('pages.overview.memoryTab.source_taskrunner')
    default: return <span className="font-mono">{lesson.source}</span>
  }
}

/** The edit route's own refusals, each with the sentence that names its next step. */
const EDIT_REFUSALS: Record<string, string> = {
  replace_collision: 'pages.overview.memoryTab.edit_collision',
  replace_ambiguous: 'pages.overview.memoryTab.edit_ambiguous',
  replace_source_missing: 'pages.overview.memoryTab.edit_missing',
  replace_vector_unsupported: 'pages.overview.memoryTab.edit_vector',
}

/** A lesson row's key. Scope is part of it: a scoped and a global row sharing
 *  rule text are two lessons, and can share a timestamp. String() keeps the null
 *  (unusable-scope) row distinct from the "" (global) one; the JSONL tier keeps a
 *  workspace row distinct from a global one. */
function lessonKey(lesson: Lesson) {
  return `${lesson.rule}-${String(lesson.repo_scope)}-${lesson.workspace ?? ''}-${lesson.ts}`
}

/** `?focus=` value that lands the global Memory view on its lessons. */
export const MEMORY_FOCUS_LESSONS = 'lessons'
/** `?focus=` value that lands the global Memory view on the Repeated failures
 *  card: the link of the weekly repeated-failures bell note. */
export const MEMORY_FOCUS_FAILURES = 'failures'
/** `?focus=` value that opens the memory page on its Graph tab. */
export const MEMORY_FOCUS_GRAPH = 'graph'
/** `?focus=` value that opens the global Memory view on its Settings tab: the
 *  link Settings > All settings gives the memory keys that tab saves, and the
 *  link of the Pinned memory switch's settings search entry. */
export const MEMORY_FOCUS_SETTINGS = 'settings'
/** The Lessons card, the landing spot for that focus when vector memory is off. */
export const LESSONS_CARD_ID = 'memory-lessons-card'

/** `requestRefresh`'s id for the turn-end store-list read, and its gap: the
 *  gateway sends at most one turn-end frame per 1.5 s. */
const MEMORY_STORES_POLL_ID = 'memory-stores'
const MEMORY_STORES_REFRESH_MS = 1_500

export default function MemoryTab({ refreshTrigger, liveRefreshTrigger = 0, selectedStore, onStoreNavigate, focus, focusLessonKey }: {
  /** Re-reads the whole view; at most once per window of turn ends. */
  refreshTrigger: number
  /** Moves on every turn end: re-reads the store list, and the whole view when it changed. */
  liveRefreshTrigger?: number
  selectedStore?: string; onStoreNavigate?: (store: string) => void; focus?: string | null
  /** `?lesson=`: the saved lesson a chat's "Review lessons" link opens. */
  focusLessonKey?: string | null
}) {
  const stores = useMemoryStores()
  const navigate = useNavigate()
  const leave = useGuardedLeave()
  const queryClient = useQueryClient()
  // Every turn end re-reads the store list alone, one request. Its counts move when
  // a turn wrote memory, and only then does the rest of the view re-read at once;
  // otherwise the rest waits for `refreshTrigger`, as the config caches do. Both
  // only rise, so their sum is a new value whenever either moves.
  const [storeChanges, setStoreChanges] = useState(0)
  // A store-list read the turn-end path asked for, that has not shown a change yet:
  // the `refreshTrigger` it was asked under, or null.
  const liveRead = useRef<number | null>(null)
  const refreshTriggerRef = useRef(refreshTrigger)
  useEffect(() => { refreshTriggerRef.current = refreshTrigger }, [refreshTrigger])
  const seenTriggers = useRef({ refreshTrigger, liveRefreshTrigger })
  useEffect(() => {
    const seen = seenTriggers.current
    seenTriggers.current = { refreshTrigger, liveRefreshTrigger }
    // A moved `refreshTrigger` re-reads everything in this commit already.
    if (liveRefreshTrigger === seen.liveRefreshTrigger || refreshTrigger !== seen.refreshTrigger) return
    liveRead.current = refreshTrigger
    // One read at a time and never cancelled, none while the tab is hidden and
    // one when it is shown again; frames during a read share one more read.
    requestRefresh(queryClient, MEMORY_STORES_POLL_ID, MEMORY_STORES_KEY, MEMORY_STORES_REFRESH_MS)
  }, [refreshTrigger, liveRefreshTrigger, queryClient])
  // Structural sharing keeps the same object for an unchanged list, so a new
  // one means memory was written. Only a read the turn-end path asked for counts:
  // a full re-read, or a card's own re-read after a restore, re-reads what it needs.
  // Keyed on each answer landing (`dataUpdatedAt`), not on the fetch ending: the
  // read a frame owes can start before React sees the answer before it.
  const seenStores = useRef({ data: stores.data, refreshTrigger })
  useEffect(() => {
    const seen = seenStores.current
    const now = refreshTriggerRef.current
    seenStores.current = { data: stores.data, refreshTrigger: now }
    if (seen.refreshTrigger !== now) {
      // A full re-read's answer covers a turn-end read asked before it, not one
      // asked after it: that one is still owed and still counts.
      if (liveRead.current !== now) liveRead.current = null
      return
    }
    if (liveRead.current === null || seen.data === undefined || stores.data === undefined || seen.data === stores.data) return
    liveRead.current = null
    setStoreChanges(n => n + 1)
  }, [stores.dataUpdatedAt, stores.data])
  // A change made from a terminal sends no event, and a store list whose counts
  // did not move can still hide a changed row: coming back to the page re-reads
  // it all, and so does a page left open, on a timer. Neither re-reads under an
  // open draft or a focused document editor (a pending read disables the editor
  // and drops its focus); the draft closing, or the next tick once the editor
  // has lost focus, catches up on what was held.
  const [dirty, setDirty] = useState(false)
  const returns = useReturnCount(MEMORY_PAGE_POLL_MS)
  const [cues, setCues] = useState(0)
  useEffect(() => {
    if (!dirty && !(document.activeElement instanceof HTMLTextAreaElement)) setCues(returns)
  }, [dirty, returns])
  const trigger = refreshTrigger + storeChanges + cues
  const [store, setStore] = useState(() => {
    const selected = new URLSearchParams(window.location.search).get('store') || ''
    return selected === 'default' ? '' : selected
  })
  const landingStore = useRef(store)
  const storeRef = useRef(store)
  useEffect(() => { storeRef.current = store }, [store])
  // The global view re-reads these on the same trigger itself, and a second
  // invalidation in the same commit cancels its read and sends another.
  useEffect(() => {
    if (trigger && storeRef.current) for (const prefix of MEMORY_QUERY_PREFIXES) void queryClient.invalidateQueries({ queryKey: prefix })
  }, [trigger, queryClient])
  useEffect(() => {
    if (selectedStore !== undefined) setStore(selectedStore === 'default' ? '' : selectedStore)
  }, [selectedStore])
  useSidePanelLeaveGuard(() => !dirty || window.confirm(i18nT('memoryV2.leave_discard_explanation')), dirty)
  useEffect(() => {
    if (!dirty) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
  const [pendingStore, setPendingStore] = useState<string | null>(null)
  // The tab on screen, kept above the keyed panels so another store opens on it.
  // Null until a tab shows; any link that lands from outside resets it, so the
  // link's tab wins: a new `focus`, a new lesson, or a store this page did not
  // pick (its own pick sets `store` before the URL follows). The linked store is
  // taken in this same render, so the outgoing store's frame never renders
  // with the reset and reports its own tab back.
  const [keptTab, setKeptTab] = useState<MemoryPageTab | null>(null)
  const [linked, setLinked] = useState({ focus, focusLessonKey, selectedStore })
  if (linked.focus !== focus || linked.focusLessonKey !== focusLessonKey || linked.selectedStore !== selectedStore) {
    setLinked({ focus, focusLessonKey, selectedStore })
    const linkedStore = selectedStore === undefined || selectedStore === linked.selectedStore ? store : selectedStore === 'default' ? '' : selectedStore
    if (linked.focus !== focus || (focusLessonKey && focusLessonKey !== linked.focusLessonKey) || linkedStore !== store) setKeptTab(null)
    if (linkedStore !== store) setStore(linkedStore)
  }
  const selected = stores.data?.stores.find(s => s.name === store)
  // Content may already be cached while its catalog is still loading. Never
  // turn a private directory name into a member identity, or expose actions
  // until the authoritative owner row arrives. React Query retains settled
  // catalog data during refresh, so existing editors keep their drafts mounted.
  const identityReady = !!selected && (
    selected.is_default
    || (!selected.owner_member && (selected.memory_version === 1 || (selected.memory_version == null && selected.lineage === 'v1')))
    || (selected.memory_version === 2 && !!selected.owner_member)
  )
  const applyStore = (next: string) => {
    setStore(next)
    if (onStoreNavigate) { onStoreNavigate(next); return }
    const url = new URL(window.location.href)
    if (next) url.searchParams.set('store', next)
    else url.searchParams.delete('store')
    url.searchParams.delete('lesson')
    window.history.replaceState(window.history.state, '', url)
  }
  const choose = (next: string) => {
    if (next === store) return
    if (dirty) setPendingStore(next)
    else applyStore(next)
  }
  const switcher = <MemoryStoreSwitcher store={store} onStoreChange={choose} />
  const notices = <MemoryStoreNotices store={store} />
  const switcherLine = <MemoryStoreUsersRow store={store} />
  // One view of this store's copies for both its tabs; another store starts a new one.
  return <MemoryStoreOpenContext.Provider value={choose}><MemoryCopyView key={store}>
    {store ? identityReady ? <MemberMemoryPanel key={store} store={store} summary={selected!} switcher={switcher} switcherLine={switcherLine} notices={notices} onDirtyChange={setDirty} keptTab={keptTab} onTabChange={setKeptTab} focusFailures={focus === MEMORY_FOCUS_FAILURES} focusGraph={focus === MEMORY_FOCUS_GRAPH} focusLessonKey={store === landingStore.current && focus === MEMORY_FOCUS_LESSONS ? focusLessonKey ?? undefined : undefined} /> : <div className="space-y-4">{/* No switcher until the owner loads: it would name the store by its directory. */}<Card>
      {stores.isPending && !queryReadFailed(stores) ? <div role="status" aria-busy="true" className="flex min-w-0 items-center gap-3">
        <Skeleton className="h-12 w-12 shrink-0 motion-reduce:animate-none" />
        <div className="min-w-0 flex-1 space-y-2">
          <p className="text-[13px] text-muted">{i18nT('pages.overview.memoryTab.loading')}</p>
          <Skeleton className="h-4 w-48 max-w-full motion-reduce:animate-none" />
          <Skeleton className="h-3 w-32 max-w-full motion-reduce:animate-none" />
        </div>
      </div> : <>
        <CardTitle>{i18nT('memoryV2.identity_unavailable')}</CardTitle>
        <MemoryScopeNotice error={stores.error} />
        <div className="flex flex-wrap gap-2">
          <Btn className="min-h-11 aria-disabled:opacity-30 aria-disabled:cursor-default" aria-disabled={stores.isFetching || undefined} onClick={() => { if (!stores.isFetching) void stores.refetch() }}>{i18nT('memoryV2.retry_identity')}</Btn>
          <Btn className="min-h-11" onClick={() => {
            const destination = selected?.owner_member
              ? `/capabilities?tab=crews&crew=${encodeURIComponent(selected.owner_member)}`
              : '/capabilities?tab=crews'
            leave(() => navigate(destination), destination)
          }}>{i18nT('pages.kiroCrewAgentsPage.open_crew_manager')}</Btn>
        </div>
      </>}
    </Card></div> : <GlobalMemoryTab switcher={switcher} switcherLine={switcherLine} notices={notices} refreshTrigger={trigger} onDirtyChange={setDirty} keptTab={keptTab} onTabChange={setKeptTab} focusLessons={focus === MEMORY_FOCUS_LESSONS} focusLessonKey={store === landingStore.current ? focusLessonKey ?? undefined : undefined} focusFailures={focus === MEMORY_FOCUS_FAILURES} focusGraph={focus === MEMORY_FOCUS_GRAPH} focusSettings={focus === MEMORY_FOCUS_SETTINGS} />}
    {pendingStore !== null && <Modal open title={i18nT('memoryV2.discard_title')} onClose={() => setPendingStore(null)}><div className="flex flex-col gap-3">
      <p className="text-[13px]">{i18nT('memoryV2.discard_explanation')}</p>
      <div className="flex flex-wrap gap-2">
        <Btn onClick={() => setPendingStore(null)}>{i18nT('pages.kiroCrewAgentsPage.keep_editing')}</Btn>
        <Btn danger onClick={() => { applyStore(pendingStore); setPendingStore(null); setDirty(false) }}>{i18nT('memoryV2.discard_title')}</Btn>
      </div>
    </div></Modal>}
  </MemoryCopyView></MemoryStoreOpenContext.Provider>
}

function GlobalMemoryTab({ switcher, switcherLine, notices, refreshTrigger, onDirtyChange, keptTab = null, onTabChange, focusLessons = false, focusLessonKey, focusFailures = false, focusGraph = false, focusSettings = false }: { switcher: ReactNode; switcherLine: ReactNode; notices: ReactNode; refreshTrigger: number; onDirtyChange?: (dirty: boolean) => void; keptTab?: MemoryPageTab | null; onTabChange?: (tab: MemoryPageTab) => void; focusLessons?: boolean; focusLessonKey?: string; focusFailures?: boolean; focusGraph?: boolean; focusSettings?: boolean }) {
  const queryClient = useQueryClient()
  // The failed-session link leaves this tab; through the same guard as the
  // outer tab's exits, since the drafts held here are what the guard protects.
  const navigate = useNavigate()
  const leave = useGuardedLeave()
  const [recordDirty, setRecordDirty] = useState(false)
  const [embedDirty, setEmbedDirty] = useState(false)
  const [docDirty, setDocDirty] = useState<Record<string, boolean>>({})
  const onNewDraft = useCallback((d: boolean) => setDocDirty(old => old.newDraft === d ? old : { ...old, newDraft: d }), [])
  /** The memory store every store-aware card on this page reads, ON THE WIRE.
   *
   *  `''` means no store is NAMED, which the gateway resolves to the global store —
   *  what every one of these routes served before the picker existed. It is
   *  deliberately not spelled `'default'`: the parameter's PRESENCE is what takes
   *  the owner gate, so naming the store the page already reads would gate a read
   *  that needs no gate and refuse the whole page on an install with no configured
   *  owner. `MemoryStoreCard` displays the active store while this stays `''`. */
  const store = ''
  const stores = useMemoryStores()
  /** Look the row up under the store being SHOWN, not the wire value: `''` matches
   *  no row, so keying on it would make every "is this store readable" answer
   *  default to yes for the store the page is actually displaying. */
  const shownStore = store || stores.data?.active || ''
  const selectedStore = stores.data?.stores.find(s => s.name === shownStore)
  /** A store whose file could not be read has nothing to list. Backups are the
   *  exception and stay visible: a missing database is exactly when a restore is
   *  the thing the operator came for. */
  const storeReadable = selectedStore?.exists !== false

  const [lessons, setLessons] = useState<Lesson[]>([]); const [rule, setRule] = useState(''); const [cat, setCat] = useState('knowledge')
  const [lessonQuery, setLessonQuery] = useState('')
  // The one row being edited (by `lessonKey`), its draft, and whether its Save is in flight.
  // `row` is the lesson as it was when Edit opened, kept with the draft so a
  // refresh that no longer lists the row cannot take the draft with it.
  const [editing, setEditing] = useState<{ key: string; row: Lesson; text: string; saving?: boolean } | null>(null)
  const [editError, setEditError] = useState<{ step: 'save' | 'refresh'; message: string } | null>(null)
  const [lessonFeedback, setLessonFeedback] = useState<{
    tone: 'info' | 'warning' | 'error'
    text: string
  } | null>(null)
  const [idleHours, setIdleHours] = useState(3); const [maxDays, setMaxDays] = useState(90); const [settingsSaved, setSettingsSaved] = useState(false)
  const [settingsError, setSettingsError] = useState<string | null>(null)
  // A failed first read, apart from a failed save: the boxes then hold defaults.
  const [settingsLoadError, setSettingsLoadError] = useState<string | null>(null)
  // `memory.pinned_memory`, saved on its own the moment the switch moves;
  // null until the settings read answers.
  const [pinnedMemory, setPinnedMemory] = useState<boolean | null>(null)
  const [remindersSaving, setRemindersSaving] = useState(false)
  // Which fields were edited since the last load or save. Save sends only those,
  // so a retention value set outside this tab (above the input's max) is never
  // clamped down by a Save that only changed the idle hours.
  const settingsTouched = useRef({ idle: false, days: false })
  // Edited at all since mount: the first load must not overwrite such a box,
  // even after a Save has consumed `settingsTouched`.
  const settingsEdited = useRef({ idle: false, days: false })
  const [settingsSaving, setSettingsSaving] = useState(false)
  // `settingsTouched` as render state: an edited box not yet saved.
  const [settingsUnsaved, setSettingsUnsaved] = useState(false)
  // Typed but not yet added or saved: leaving drops these too, and so does an
  // open lesson edit.
  const dirty = recordDirty || embedDirty || Object.values(docDirty).some(Boolean) || rule.trim() !== '' || settingsUnsaved || editing !== null
  useEffect(() => { onDirtyChange?.(dirty); return () => onDirtyChange?.(false) }, [dirty, onDirtyChange])
  const [lessonRequestError, setLessonRequestError] = useState<string | null>(null)
  // The lessons list itself could not be read: on open and refresh (`load`),
  // or right after an Add that was stored (`add`). Without it a failed read
  // left the table on "No lessons yet" with nothing saying why.
  const [lessonsLoadError, setLessonsLoadError] = useState<{ step: 'load' | 'add'; message: string } | null>(null)
  // `vectorActive` reads false until both status reads answer, so the lessons
  // landing spot is chosen only once they have: before that the Lessons card
  // can render and then vanish under a store that keeps lessons as `lesson.*`
  // records in the Memories list instead.
  const vector = useVectorMemoryState()
  const { active: vectorActive, settled: vectorSettled } = vector
  // Either read may say so first: the memory settings or the store's own stats.
  const [settingsMigrated, setMigrated] = useState(false)
  const migrated = settingsMigrated || vector.migrated
  const lessonsFocused = useRef(false)
  useEffect(() => {
    if (!focusLessons || !vectorSettled || lessonsFocused.current) return
    // With vector memory on, the Memories list lands on the lesson itself.
    if (vectorActive) { lessonsFocused.current = true; return }
    const target = document.getElementById(LESSONS_CARD_ID)
    if (!target) return
    lessonsFocused.current = true
    target.scrollIntoView({ block: 'start' })
  }, [focusLessons, vectorSettled, vectorActive])
  const [consolidating, setConsolidating] = useState(false)
  const [consolidateMsg, setConsolidateMsg] = useState<ReactNode>('')
  const [consolidateOk, setConsolidateOk] = useState(false)
  // A tally with skips (and no failure) is not on the clear timer, so it gets
  // its own dismiss control; this says whether the shown tally is that one.
  const [consolidateStanding, setConsolidateStanding] = useState(false)
  // A failed press, apart from the status message: it reports rejected
  // requests, so it renders through ErrorNotice like every other failure.
  // `session` is the first failed request's session key, `count` how many failed.
  // One failure notice for the press's two request kinds: the session LIST
  // (no session, no tally -- `session` absent) and a per-session request (the
  // first failed one named, `count` failed in all). `summary` is the plain-words
  // line for that kind; `raw` is the server's own reply, kept verbatim.
  const [consolidateFailure, setConsolidateFailure] = useState<{ title: string; summary: string; raw: string; session?: { key: string; title?: string }; count: number } | null>(null)
  // Track all "Saved" / "consolidate-msg-clear" timeout ids so they can be
  // cleared on unmount — otherwise a pending setTimeout fires after the
  // component is gone and (in vitest) shows up as an unhandled error from
  // "tasks running past test environment teardown".
  const timeoutsRef = useRef<ReturnType<typeof setTimeout>[]>([])
  useEffect(() => () => {
    timeoutsRef.current.forEach(clearTimeout)
    timeoutsRef.current = []
  }, [])
  const scheduleClear = useCallback((fn: () => void, ms: number) => {
    const id = setTimeout(() => {
      timeoutsRef.current = timeoutsRef.current.filter(t => t !== id)
      fn()
    }, ms)
    timeoutsRef.current.push(id)
    return id
  }, [])
  // The tally's own clear timer, so a press that lands within four seconds of
  // the previous one cancels that one's clear instead of losing its tally to it.
  const consolidateClearRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  // Reads of the lessons list can overlap (a refresh during an Add). Only the
  // newest one may set the list or its notice, so a slow older failure cannot
  // land over a newer read that worked.
  const lessonsReadSeq = useRef(0)
  const loadLessons = useCallback(async () => {
    const seq = ++lessonsReadSeq.current
    const d = await api.lessons()
    if (seq !== lessonsReadSeq.current) return
    setLessons(d.lessons || [])
    setLessonsLoadError(null)
  }, [])
  // A lesson saved from the Repeated failures card: with vector memory on, the
  // list the page shows is the vector card's semantic browser, not `lessons`.
  const reloadSavedLesson = useCallback(async () => {
    await Promise.all([loadLessons(), ...MEMORY_QUERY_PREFIXES.map(queryKey => queryClient.invalidateQueries({ queryKey }))])
  }, [loadLessons, queryClient])
  const showLessons = useCallback((step: 'load' | 'add') => {
    const seq = lessonsReadSeq.current + 1
    return loadLessons().catch((e: unknown) => {
      if (seq === lessonsReadSeq.current) setLessonsLoadError({ step, message: (e instanceof Error && e.message) || String(e) })
    })
  }, [loadLessons])
  const { confirm, confirmDialog } = useConfirm()
  // Which step of a delete failed decides the banner's title: the request
  // itself (the row is still stored) or the list refresh after it succeeded
  // (the row is gone but may still be shown).
  const [deleteError, setDeleteError] = useState<{ step: 'delete' | 'refresh' | 'nothing'; message?: string } | null>(null)
  // A `null` scope is the one row whose Delete cannot be limited to itself: the
  // route refuses the stored value as a selector, so the client sends none and
  // the unselective delete removes every same-rule row in every scope. That is
  // the collateral this tab otherwise exists to prevent, so it asks first --
  // through the shared themed dialog, whose confirm button restates the act.
  const deleteLesson = async (l: Lesson) => {
    if (l.repo_scope === null && !(await confirm({
      title: i18nT('pages.overview.memoryTab.delete_unusable_scope_title'),
      body: i18nT('pages.overview.memoryTab.delete_unusable_scope_confirm'),
      confirmLabel: i18nT('pages.overview.memoryTab.delete_unusable_scope_button'),
    }))) return
    setDeleteError(null)
    // Both steps are awaited and reported where the row is, rather than letting
    // the click end in silence: a rejected delete leaves the row stored, and a
    // rejected refresh leaves a deleted row on screen.
    // `exact`: this row holds the whole rule, so it names exactly one row; the
    // route's default substring match would also take every longer rule that
    // contains it.
    let result: { ok: boolean }
    try {
      result = await api.deleteLesson(l.rule, l.repo_scope, { scope: l.scope, workspace: l.workspace, exact: true })
    } catch (e) {
      setDeleteError({ step: 'delete', message: e instanceof Error ? e.message : String(e) })
      return
    }
    if (!result?.ok) {
      // The store found no row matching these selectors: the list is stale, or
      // the displayed (redacted) text differs from the stored one.
      setDeleteError({ step: 'nothing' })
    }
    try {
      await reloadSavedLesson()
    } catch (e) {
      setDeleteError({ step: 'refresh', message: e instanceof Error ? e.message : String(e) })
    }
  }
  const lessonComparators = useMemo(() => ({
    rule: (a: Lesson, b: Lesson) => compareText(a.rule, b.rule),
    category: (a: Lesson, b: Lesson) => compareText(a.category, b.category),
    repo_scope: (a: Lesson, b: Lesson) => compareText(a.repo_scope ?? '', b.repo_scope ?? ''),
    source: (a: Lesson, b: Lesson) => compareText(a.source ?? '', b.source ?? ''),
    ts: (a: Lesson, b: Lesson) => new Date(a.ts).getTime() - new Date(b.ts).getTime(),
  }), [])
  // A search reads every lesson the list returned (its newest 50), not only
  // the newest 20 shown without one.
  // The row being edited stays shown whatever the search, the window or a
  // refresh leaves out, so its draft and its Save and Cancel are never out of
  // reach. A row a refresh no longer lists is shown as it was when Edit opened;
  // if it is really gone, Save is refused with "changed or removed".
  const editingRow = editing?.row ?? null
  const recentLessons = useMemo(() => {
    const query = lessonQuery.trim().toLowerCase()
    const shown = query ? lessons.filter(l => l.rule.toLowerCase().includes(query)) : lessons.slice(-20)
    if (editingRow === null) return shown
    const key = lessonKey(editingRow)
    if (shown.some(l => lessonKey(l) === key)) return shown
    return [...shown, lessons.find(l => lessonKey(l) === key) ?? editingRow]
  }, [lessons, lessonQuery, editingRow])
  const { sorted: sortedLessons, sort: lessonSort, toggle: toggleLessonSort } = useSortableTable(recentLessons, 'memory-lessons', lessonComparators, { key: 'ts', dir: 'desc' })
  useEffect(() => {
    api.memorySettings().then(d => {
      // A box already edited keeps the edit: overwriting it would leave it marked
      // edited and send the loaded value, clamped, on the next Save.
      if (!settingsEdited.current.idle) setIdleHours(d.history_idle_hours ?? 3)
      if (!settingsEdited.current.days) setMaxDays(d.history_max_days ?? 90)
      setMigrated(d.migrated ?? false)
      setPinnedMemory((d.pinned_memory ?? 'off') !== 'off')
    }, (e: unknown) => setSettingsLoadError(e instanceof Error ? e.message : String(e)))
  }, [])
  // The page's own refresh signal, which also runs on mount and does the
  // first lessons read. Invalidated by query-key PREFIX rather than
  // for the selected store only, so the rows cached for a store the user looked
  // at earlier cannot outlive the refresh and reappear on the next switch.
  useEffect(() => {
    void showLessons('load')
    for (const prefix of MEMORY_QUERY_PREFIXES) {
      queryClient.invalidateQueries({ queryKey: prefix })
    }
  }, [refreshTrigger, showLessons, queryClient])
  const runConsolidate = async () => {
    if (consolidateClearRef.current !== null) {
      clearTimeout(consolidateClearRef.current)
      timeoutsRef.current = timeoutsRef.current.filter(t => t !== consolidateClearRef.current)
      consolidateClearRef.current = null
    }
    setConsolidating(true); setConsolidateMsg(''); setConsolidateOk(false); setConsolidateFailure(null); setConsolidateStanding(false)
    // The list is the press's first request. A gateway that is down or answers
    // 500 is a FAILURE of the press, not an empty list: it renders through the
    // same notice as a failed per-session request, with the server's reply as
    // the detail -- swallowed into `sessions: []`, it read as "start a chat
    // first" with no error surface at all. That message is for a list that
    // succeeded with nothing in it.
    let sessions: { sessions?: SessionInfo[] } | undefined
    try {
      sessions = await api.sessions(200)
    } catch (err) {
      setConsolidateFailure({
        title: i18nT('pages.overview.memoryTab.consolidate_list_failed'),
        summary: i18nT('pages.overview.memoryTab.consolidate_list_failed_summary'),
        raw: err instanceof Error ? err.message : String(err),
        count: 0,
      })
      setConsolidating(false)
      return
    }
    const listed = sessions?.sessions?.filter((s: SessionInfo) => Boolean(s.key)) || []
    const keys = listed.map((s: SessionInfo) => s.key)
    if (keys.length === 0) { setConsolidateMsg(<><XCircle className="lucide-inline" /> {i18nT('pages.overview.memoryTab.no_sessions_to_consolidate_start_a_chat_first')}</>); setConsolidating(false); return }
    const results = await Promise.allSettled(keys.map((k: string) => api.consolidateMemory(k, true)))
    for (const prefix of MEMORY_QUERY_PREFIXES) void queryClient.invalidateQueries({ queryKey: prefix })
    const succeeded = results.filter(r => r.status === 'fulfilled').length
    // Sort every rejection: a refusal the route names by its code is a skip the
    // user asked for by choosing the mode, counted apart from a request that
    // failed -- and BY MODE, so the tally can name the one mode every skip
    // shares, or count each mode when they differ.
    const byMode = { temporary: 0, incognito: 0 }
    let unnamed = 0
    let skipped = 0
    let failed = 0
    results.forEach(r => {
      if (r.status !== 'rejected') return
      const refusal = consolidateRefusal(r.reason)
      if (refusal.code !== RESTRICTED_TARGET_CODE) { failed += 1; return }
      skipped += 1
      if (refusal.mode === 'temporary' || refusal.mode === 'incognito') byMode[refusal.mode] += 1
      else unnamed += 1
    })
    // The one mode every skipped session was in, or nothing.
    const onlyMode = skipped > 0 && byMode.temporary === skipped ? 'temporary'
      : skipped > 0 && byMode.incognito === skipped ? 'incognito'
        : undefined
    const mode = onlyMode ? i18nT(SKIPPED_MODE_KEYS[onlyMode], { count: skipped }) : undefined
    // The parenthetical of the mixed tally: the count of each mode ("1
    // temporary, 1 incognito" -- the reader could not tell what made a session
    // one or the other, or which of theirs were which; the counts at least say
    // how many of each), or the either/or wording when a body named no mode.
    const modes = unnamed === 0
      ? i18nT('pages.overview.memoryTab.skipped_modes_breakdown', {
        temporary: i18nT('pages.overview.memoryTab.skipped_temporary_count', { count: byMode.temporary }),
        incognito: i18nT('pages.overview.memoryTab.skipped_incognito_count', { count: byMode.incognito }),
      })
      : i18nT('pages.overview.memoryTab.skipped_modes_unknown')
    // `count` drives the mixed keys' plural ("1 private session skipped").
    const tally = { succeeded, total: keys.length, failed, skipped, mode, modes, count: skipped }
    // The skip fragment as it reads on its own: the mode when every skip shares
    // one, "N private sessions skipped (1 temporary, 1 incognito)" otherwise --
    // the category leads and the per-mode counts are the parenthetical.
    const skippedFragment = skipped > 0
      ? (mode
        ? i18nT('pages.overview.memoryTab.skipped_sessions_mode', tally)
        : i18nT('pages.overview.memoryTab.skipped_sessions', tally))
      : undefined
    // The two mode names the tally uses are defined nowhere else on this panel
    // (the lane's reader: "I cannot tell what makes them different from each
    // other"), so the skip fragment carries an InfoTip: one line per mode, in
    // the words the Default Memory Mode setting already uses for them. The
    // inline-flex wrapper keeps the tip's flex button on the tally's line, and
    // the bubble opens ABOVE that line (below it when there is no room above)
    // rather than beside the button, where it lay over the tally it explains
    // (the lane's reader: "I can't read both at once").
    const skipTip = skipped > 0
      ? <span className="inline-flex align-middle ml-1" data-testid="consolidate-skipped-help"><InfoTip text={i18nT('pages.overview.memoryTab.skipped_modes_help')} placement="top" /></span>
      : null
    if (failed > 0) {
      // A failed request is an error, so it renders through ErrorNotice: the
      // tally is the lead, a plain-words line says what happened and what to
      // do (press the button again), and the footer names the FIRST failed
      // request's session key beside that request's own string -- kept raw
      // rather than localized, as the rule asks (the string is the journal key,
      // should the hand-off ever be turned on here); with several failures the
      // count is in the lead and this is the first of them. The skip fragment
      // is NOT part of the notice: it is the other, successful half of the
      // press, so it renders as the success-tone tally BESIDE the notice --
      // inside the danger box, even in its own colour, the reader could not
      // tell whether the skip was part of the problem. Both persist until the
      // notice is dismissed: a failure the user has to act on must not vanish
      // on the success tally's timer, and the skip belongs to the same press.
      const firstIndex = results.findIndex(r => r.status === 'rejected' && consolidateRefusal(r.reason).code !== RESTRICTED_TARGET_CODE)
      const first = results[firstIndex]
      const reason = first && first.status === 'rejected' ? first.reason : undefined
      setConsolidateFailure({
        title: i18nT('pages.overview.memoryTab.consolidated_sessions_failed', tally),
        summary: i18nT('pages.overview.memoryTab.consolidate_failed_summary'),
        raw: reason instanceof Error ? reason.message : String(reason),
        session: { key: keys[firstIndex] ?? '', title: listed[firstIndex]?.title },
        count: failed,
      })
      if (skippedFragment) { setConsolidateMsg(<><CheckCircle className="lucide-inline" /> {skippedFragment}{skipTip}</>); setConsolidateOk(true) }
    } else if (skipped > 0) {
      setConsolidateMsg(<><CheckCircle className="lucide-inline" /> {mode
        ? i18nT('pages.overview.memoryTab.consolidated_sessions_skipped_mode', tally)
        : i18nT('pages.overview.memoryTab.consolidated_sessions_skipped', tally)}{skipTip}</>); setConsolidateOk(true)
    } else {
      setConsolidateMsg(<><CheckCircle className="lucide-inline" /> {i18nT('pages.overview.memoryTab.consolidated_count', { count: succeeded })}</>); setConsolidateOk(true)
    }
    setConsolidating(false)
    // Only the plain all-success tally clears itself. A tally with skips is a
    // ~12-word line plus a "?" tip the reader opens, which four seconds does not
    // cover, so it stands until the next press or its own dismiss control; a
    // failure stands until the notice is dismissed.
    setConsolidateStanding(failed === 0 && skipped > 0)
    if (failed === 0 && skipped === 0) consolidateClearRef.current = scheduleClear(() => { consolidateClearRef.current = null; setConsolidateMsg('') }, 4000)
  }
  // An unexpected throw (a list of the wrong shape) must not leave the button on "Running".
  const consolidate = async () => {
    try {
      await runConsolidate()
    } catch (err) {
      setConsolidateFailure({
        title: i18nT('pages.overview.memoryTab.consolidate_list_failed'),
        summary: i18nT('pages.overview.memoryTab.consolidate_list_failed_summary'),
        raw: err instanceof Error ? err.message : String(err),
        count: 0,
      })
    } finally {
      setConsolidating(false)
    }
  }
  // Clamped to the inputs' own min/max (the server clamps to the same bounds),
  // so an emptied box saves and shows the minimum rather than sending 0.
  const savePinnedMemory = async (on: boolean) => {
    setSettingsError(null)
    setRemindersSaving(true)
    try {
      await api.saveMemorySettings({ pinned_memory: on ? 'enforce' : 'off' })
      // The switch shows what the runtime applies, read back from the server: off
      // on a half-read config even after an on was saved. The saved value stands
      // in when that read fails.
      const read = await api.memorySettings().catch(() => null)
      setPinnedMemory(read ? (read.pinned_memory ?? 'off') !== 'off' : on)
      // Each chat's Pinned memory item and pin lines follow the switch at once.
      void queryClient.invalidateQueries({ queryKey: ['chat-pinned-memory'] })
    } catch (e: unknown) {
      setSettingsError(e instanceof Error ? e.message : String(e))
    } finally {
      setRemindersSaving(false)
    }
  }
  const saveSettings = async () => {
    // Fresh flags before the request, so an edit made while it is in flight
    // stays marked for the next Save; the sent ones come back if it fails.
    const touched = settingsTouched.current
    settingsTouched.current = { idle: false, days: false }
    const changes: { history_idle_hours?: number; history_max_days?: number } = {}
    if (touched.idle) {
      changes.history_idle_hours = clampSetting(idleHours, IDLE_HOURS_MIN, IDLE_HOURS_MAX)
      setIdleHours(changes.history_idle_hours)
    }
    if (touched.days) {
      // Whole days, cut like the server's int().
      changes.history_max_days = clampSetting(Math.trunc(maxDays), MAX_DAYS_MIN, MAX_DAYS_MAX)
      setMaxDays(changes.history_max_days)
    }
    setSettingsError(null)
    setSettingsSaved(false)
    // One save at a time (the button is disabled), so "Saved" always answers
    // the request that carried the edit.
    setSettingsSaving(true)
    try {
      await api.saveMemorySettings(changes)
    } catch (e) {
      setSettingsSaving(false)
      settingsTouched.current = {
        idle: settingsTouched.current.idle || touched.idle,
        days: settingsTouched.current.days || touched.days,
      }
      setSettingsError(e instanceof Error ? e.message : String(e))
      return
    }
    setSettingsSaving(false)
    // An edit made while the request was in flight is still unsaved.
    setSettingsUnsaved(settingsTouched.current.idle || settingsTouched.current.days)
    setSettingsSaved(true); scheduleClear(() => setSettingsSaved(false), 2000)
  }
  // The server rewrites the old row in place; on any other outcome the old row
  // and the draft stay.
  const saveEdit = async (l: Lesson) => {
    const key = lessonKey(l)
    const text = editing?.text.trim() ?? ''
    if (text === l.rule.trim()) { setEditing(null); return }
    setEditError(null)
    setEditing({ key, row: l, text, saving: true })
    let result: Awaited<ReturnType<typeof api.createLesson>>
    try {
      // `replaces` makes it one server-side rewrite of this row: the row count
      // never changes, so a full store evicts nothing, and an outcome other than
      // `replaced` leaves the old row as it was.
      result = await api.createLesson(text, l.category, {
        scope: l.scope, workspace: l.workspace, repo_scope: l.repo_scope ?? undefined,
        replaces: { rule: l.rule, repo_scope: l.repo_scope ?? '' },
      })
    } catch (e) {
      setEditing(old => old?.key === key ? { key, row: l, text } : old)
      setEditError({ step: 'save', message: e instanceof Error ? e.message : String(e) })
      return
    }
    if (result.outcome !== 'replaced') {
      setEditing(old => old?.key === key ? { key, row: l, text } : old)
      // An edit refusal names its own next step; rewording fixes none of these.
      const editReason = EDIT_REFUSALS[result.reason]
      setEditError({ step: 'save', message: editReason
        ? i18nT(editReason)
        : result.outcome === 'refused'
        ? i18nT('pages.overview.memoryTab.lesson_not_saved', { reason: result.reason })
        : result.outcome === 'deduped'
          ? i18nT('pages.overview.memoryTab.lesson_already_covered', { reason: result.reason })
          : i18nT('pages.overview.memoryTab.lesson_already_stored') })
      return
    }
    setEditing(old => old?.key === key ? null : old)
    // The edit is stored, so the editor stays closed. A failed re-read gets the
    // edit's own notice, titled as saved-but-not-reloaded, so the old wording
    // still in the table does not read as a lost edit.
    try {
      await reloadSavedLesson()
    } catch (e) {
      setEditError({ step: 'refresh', message: e instanceof Error ? e.message : String(e) })
    }
  }
  const addLesson = async () => {
    const text = rule.trim()
    if (!text) return
    setLessonFeedback(null)
    setLessonRequestError(null)
    let result: Awaited<ReturnType<typeof api.createLesson>>
    try {
      result = await api.createLesson(text, cat)
    } catch (e) {
      // A refused request (403 owner gate, 400 body): the draft stays for a retry.
      setLessonRequestError(e instanceof Error ? e.message : String(e))
      return
    }
    if (result.outcome === 'inserted' || result.outcome === 'enriched') {
      setRule('')
      await Promise.all([showLessons('add'), ...MEMORY_QUERY_PREFIXES.map(queryKey => queryClient.invalidateQueries({ queryKey }))])
      return
    }
    if (result.outcome === 'unchanged') {
      setRule('')
      setLessonFeedback({
        tone: 'info',
        text: i18nT('pages.overview.memoryTab.lesson_already_stored'),
      })
      return
    }
    if (result.outcome === 'deduped') {
      setLessonFeedback({
        tone: 'warning',
        text: i18nT('pages.overview.memoryTab.lesson_already_covered', {
          reason: result.reason,
        }),
      })
      return
    }
    setLessonFeedback({
      tone: 'error',
      text: i18nT('pages.overview.memoryTab.lesson_not_saved', {
        reason: result.reason,
      }),
    })
  }
  const globalLabel = i18nT('memoryPage.global_memory')
  return (<>
    <MemoryPageShell id="default" label={globalLabel} onDraftChange={onNewDraft} switcher={switcher} switcherLine={switcherLine} notices={<>{notices}<MemoryUndecodableNotice gate={leave} /></>} embedded={<MemoryEmbeddedLine store="" />} mountAll initialTab={keptTab ?? (focusFailures ? 'failures' : focusGraph ? 'graph' : focusSettings ? 'settings' : 'memories')} onTabChange={onTabChange} canCreate canRecall onCreated={() => { void showLessons('load') }}
      memories={controls => <>
        {/* With vector memory off the store has no records to list; its lessons are the card below. */}
        {!(vectorSettled && !vectorActive) && <MemoryList jump={controls.jump} store="default" storeName={globalLabel} privateMemory={false} focusKey={focusLessons ? focusLessonKey : undefined} focusLessons={focusLessons}
          selecting={controls.selecting} onSelectingChange={controls.setSelecting}
          onDirtyChange={setRecordDirty} onRecovery={() => controls.openTab('recovery')} onSaveAsLesson={controls.newLesson} />}
        {!vectorActive && (
          <Card id={LESSONS_CARD_ID}><CardTitle>{i18nT('pages.overview.memoryTab.lessons')} <InfoTip text={i18nT('pages.overview.memoryTab.persistent_lessons_injected_into_every_session_a')} /></CardTitle>
          <div className="flex gap-2 items-center flex-wrap mb-3">
            <Input aria-label={i18nT('pages.overview.memoryTab.rule')} placeholder={i18nT('pages.overview.memoryTab.rule_e_g_always_use_tabs_not_spaces')} style={{ flex: 2 }} value={rule} onChange={e => setRule(e.target.value)} />
            <SimpleSelect
              aria-label={i18nT('pages.overview.memoryTab.category')}
              style={{ flex: '0 0 140px' }}
              options={['knowledge', 'tool', 'preference']}
              optionLabels={[i18nT('pages.overview.memoryTab.knowledge'), i18nT('pages.overview.memoryTab.tool'), i18nT('pages.overview.memoryTab.preference')]}
              value={cat}
              onChange={setCat}
            />
            <SendBtn onClick={addLesson}>{i18nT('pages.overview.memoryTab.add')}</SendBtn>
            {/* No hand-off: it would discard the unsaved rule draft in this row. */}
            <ErrorNotice
              className="basis-full"
              title={i18nT('pages.overview.memoryTab.lesson_request_failed')}
              message={lessonRequestError}
              onDismiss={() => setLessonRequestError(null)}
              askAgent={false}
            />
            {lessonFeedback && (
              <span
                role={lessonFeedback.tone === 'error' ? 'alert' : 'status'}
                className={`text-[13px] ${
                  lessonFeedback.tone === 'error'
                    ? 'text-danger'
                    : lessonFeedback.tone === 'warning'
                      ? 'text-warn'
                      : 'text-muted'
                }`}
              >
                {lessonFeedback.text}
              </span>
            )}
          </div>
          <SearchInput
            className="mb-3 max-w-sm"
            aria-label={i18nT('pages.overview.memoryTab.search_lessons')}
            placeholder={i18nT('pages.overview.memoryTab.search_lessons')}
            value={lessonQuery}
            onChange={e => setLessonQuery(e.target.value)}
          />
          {/* No agent hand-off: it navigates away, and the Add row above may hold
              an unsaved rule draft. */}
          <ErrorNotice
            title={i18nT(lessonsLoadError?.step === 'add' ? 'pages.overview.memoryTab.lesson_added_refresh_failed' : 'pages.overview.memoryTab.lessons_load_failed')}
            message={lessonsLoadError?.message}
            /* Not dismissible: clearing it would let the empty state claim a list
               the read never returned. A later successful read clears it. */
            askAgent={false}
          />
          <ErrorNotice
            title={i18nT(deleteError?.step === 'refresh' ? 'pages.overview.memoryTab.lessons_refresh_failed' : 'pages.overview.memoryTab.delete_failed')}
            message={deleteError?.step === 'nothing' ? i18nT('pages.overview.memoryTab.delete_matched_nothing') : deleteError?.message}
            onDismiss={() => setDeleteError(null)}
            askAgent={false}
            className="mb-2"
          />
          {/* No hand-off: the row being edited holds an unsaved draft. */}
          <ErrorNotice
            title={i18nT(editError?.step === 'refresh' ? 'pages.overview.memoryTab.edit_saved_refresh_failed' : 'pages.overview.memoryTab.edit_failed')}
            message={editError?.message}
            onDismiss={() => setEditError(null)}
            askAgent={false}
            className="mb-2"
          />
          {/* Scrolls sideways rather than clipping: five columns plus a long path
              fragment overrun a narrow viewport, and the card hides overflow. */}
          <div className="overflow-x-auto"><table className="w-full border-collapse table-striped"><thead><tr><SortableHeader label={i18nT('pages.overview.memoryTab.rule')} sortKey="rule" sort={lessonSort} onToggle={toggleLessonSort} /><SortableHeader label={i18nT('pages.overview.memoryTab.category')} sortKey="category" sort={lessonSort} onToggle={toggleLessonSort} /><SortableHeader label={i18nT('pages.overview.memoryTab.scope')} sortKey="repo_scope" sort={lessonSort} onToggle={toggleLessonSort} /><SortableHeader label={i18nT('pages.overview.memoryTab.source')} sortKey="source" sort={lessonSort} onToggle={toggleLessonSort} /><SortableHeader label={i18nT('pages.overview.memoryTab.when')} sortKey="ts" sort={lessonSort} onToggle={toggleLessonSort} /><th aria-label={i18nT('pages.overview.memoryTab.actions')} className="text-left text-muted text-[12px] uppercase tracking-[.04em] px-2.5 py-2 border-b border-border font-medium"></th></tr></thead>
            <tbody>{lessonsLoadError && lessons.length === 0 && editing === null ? null : lessons.length === 0 && editing === null ? <tr><td colSpan={6}><EmptyState icon={<BookOpen className="lucide-inline" />} title={i18nT('pages.overview.memoryTab.no_lessons_yet')} subtitle={i18nT('pages.overview.memoryTab.lessons_empty_subtitle')} /></td></tr> : sortedLessons.length === 0 ? <tr><td colSpan={6}><FilteredEmpty query={lessonQuery} onClear={() => setLessonQuery('')} /></td></tr> : sortedLessons.map((l) => {
              const key = lessonKey(l)
              // The rule cell holds the same text as a box while editing.
              const draft = editing?.key === key ? editing.text : null
              return <tr key={key} className="hover:bg-bg-hover transition-colors"><td className="px-2.5 py-2 border-b border-border text-sm whitespace-pre-wrap">{draft === null ? l.rule : <Textarea className="w-full" aria-label={i18nT('pages.overview.memoryTab.edit_rule')} autoFocus disabled={editing?.saving} value={draft} onChange={e => setEditing(old => old && { ...old, text: e.target.value })} />}</td><td className="px-2.5 py-2 border-b border-border text-sm"><Badge variant="ok">{l.category}</Badge></td><td className="px-2.5 py-2 border-b border-border text-sm">{scopeCell(l)}</td><td className="px-2.5 py-2 border-b border-border text-sm">{sourceCell(l)}</td><td className="px-2.5 py-2 border-b border-border text-sm whitespace-nowrap">{fmtDateTimeNumeric(l.ts)}</td>
                <td className="px-2.5 py-2 border-b border-border text-sm"><div className="flex gap-1.5">{draft === null ? <>
                  {/* Edit only on a JSONL row (one that names its file tier); vector lessons
                      are edited in the Semantic browser. No Edit where the scope cannot be
                      sent back as stored, or the rule is listed redacted. */}
                  {l.scope !== undefined && l.repo_scope !== null && l.rule_editable !== false && <Btn disabled={editing !== null} onClick={() => { setEditError(null); setEditing({ key, row: l, text: l.rule }) }}>{i18nT('pages.overview.memoryTab.edit')}</Btn>}
                  <Btn danger onClick={() => deleteLesson(l)}>{i18nT('pages.overview.memoryTab.delete')}</Btn>
                </> : <>
                  <Btn primary disabled={!draft.trim() || editing?.saving} onClick={() => saveEdit(l)}>{i18nT('pages.overview.memoryTab.save')}</Btn>
                  <Btn disabled={editing?.saving} onClick={() => { setEditError(null); setEditing(null) }}>{i18nT('pages.overview.memoryTab.cancel')}</Btn>
                </>}</div></td></tr>
            })}</tbody></table></div></Card>
        )}
      </>}
      panels={{
        graph: <MemoryGraphPanel store="" />,
        // With semantic memory on, the three text documents are gone and Global has no profile.
        profile: vectorActive ? null : <>
        {/* The graph is its own tab. This user-facing V1 browser keeps its
            preferences, projects, history, semantic/episodic records, recovery,
            settings and lessons in the normal page flow. */}
        {/* `vectorActive` comes from the vector card, which reads the global store,
            independently of the picked one — so these three text documents are hidden whenever THAT
            store has migrated to semantic memory, whichever store the picker names.
            Pre-existing coupling, kept rather than widened: making the gate per-store
            needs the vector card to take the picker too, and that card is where the
            migration state is actually known. */}
        {!vectorActive && (<>
          {/* `key={store}`: a remount is what drops an unsaved draft when the scope
              changes, so a body typed against one store can never be saved into
              another. */}
          <MemoryDocCard
            key={`preferences-${store}`}
            docKey="preferences"
            onDirtyChange={dirty => setDocDirty(old => old.preferences === dirty ? old : { ...old, preferences: dirty })}
            store={store}
            title={i18nT('pages.overview.memoryTab.preferences')}
            info={i18nT('pages.overview.memoryTab.learned_user_preferences_coding_style_tools_work')}
            rows={8}
            placeholder={i18nT('pages.overview.memoryTab.loading')}
            read={s => api.memoryPreferences(s)}
            write={(c, s) => api.saveMemoryPreferences(c, s)}
          />
          <MemoryDocCard
            key={`projects-${store}`}
            docKey="projects"
            onDirtyChange={dirty => setDocDirty(old => old.projects === dirty ? old : { ...old, projects: dirty })}
            store={store}
            title={i18nT('pages.overview.memoryTab.projects')}
            rows={8}
            placeholder={i18nT('pages.overview.memoryTab.loading')}
            read={s => api.memoryProjects(s)}
            write={(c, s) => api.saveMemoryProjects(c, s)}
          />
          <MemoryDocCard
            key={`history-${store}`}
            docKey="history"
            onDirtyChange={dirty => setDocDirty(old => old.history === dirty ? old : { ...old, history: dirty })}
            store={store}
            title={i18nT('pages.overview.memoryTab.daily_history')}
            rows={10}
            mono
            placeholder={i18nT('pages.overview.memoryTab.no_history_yet')}
            read={s => api.memoryHistory(s)}
            write={(c, s) => api.saveMemoryHistory(c, s)}
          />
        </>)}
        </>,
        recovery: <>
        {/* Store-specific keys REMOUNT each card on a store switch, which discards
            its per-store local state. Without it, MemoryBackupsCard keeps an ARMED
            restore across the switch — and a backup's name is not unique across stores
            (one sweep stamps every store's copy identically, and every store's file
            stem is `memory`), so the same-named row of the newly picked store renders
            already-confirmed and one click restores a store the operator never armed.
            Its "Back up now" and "Restored" status lines have the same problem in a
            milder form: they would report a mutation that landed on the store the card
            no longer shows. */}
        {storeReadable && <MemoryRetiredCard key={`retired-${store}`} store={store} />}
        <MemoryBackupsCard key={`backups-${store}`} store={store} />
        </>,
        failures: <>
        {/* Its open draft joins the page's leave guards through `docDirty`. */}
        <MemoryFailuresCard
          refreshTrigger={refreshTrigger}
          onLessonSaved={reloadSavedLesson}
          focus={focusFailures}
          onDirtyChange={d => setDocDirty(old => old.failures === d ? old : { ...old, failures: d })}
        />
        </>,
        settings: <>
        {/* The format, counts and backups the store picker card showed above the page. */}
        {selectedStore && <Card><PanelSectionHeader label={i18nT('memoryPage.store_title')} /><div className="mt-3"><MemoryStoreStats selected={selectedStore} /></div></Card>}
        <Card><CardTitle>{i18nT('pages.overview.memoryTab.memory_settings')} <InfoTip text={i18nT('pages.overview.memoryTab.controls_how_conversation_history_is_consolidate')} /></CardTitle>
          <div className="flex gap-3 items-end flex-wrap">
            <label htmlFor="memory-idle-hours" className="flex flex-col gap-1 text-[13px] text-muted">
              <span>{i18nT('pages.overview.memoryTab.consolidation_idle_hours')}</span>
              <input id="memory-idle-hours" aria-label={i18nT('pages.overview.memoryTab.consolidation_idle_hours')} type="number" min={IDLE_HOURS_MIN} max={IDLE_HOURS_MAX} step={0.5} className="w-24 bg-bg-elevated border border-border rounded-md px-3 py-2 text-text text-sm font-body outline-hidden transition-colors focus-ring" value={idleHours} onChange={e => { settingsTouched.current.idle = true; settingsEdited.current.idle = true; setSettingsUnsaved(true); setIdleHours(Number(e.target.value)) }} />
            </label>
            {!migrated && (
              <label htmlFor="memory-max-days" className="flex flex-col gap-1 text-[13px] text-muted">
                <span>{i18nT('pages.overview.memoryTab.history_retention_days')}</span>
                <input id="memory-max-days" aria-label={i18nT('pages.overview.memoryTab.history_retention_days')} type="number" min={MAX_DAYS_MIN} max={MAX_DAYS_MAX} step={1} className="w-24 bg-bg-elevated border border-border rounded-md px-3 py-2 text-text text-sm font-body outline-hidden transition-colors focus-ring" value={maxDays} onChange={e => { settingsTouched.current.days = true; settingsEdited.current.days = true; setSettingsUnsaved(true); setMaxDays(Number(e.target.value)) }} />
              </label>
            )}
            <Btn onClick={saveSettings} disabled={settingsSaving}>{settingsSaved ? <><Check className="lucide-inline" /> {i18nT('pages.overview.memoryTab.saved')}</> : i18nT('pages.overview.memoryTab.save')}</Btn>
            <Btn {...uiLocation('memory.summarize-now')} className="whitespace-nowrap" onClick={consolidate} disabled={consolidating}>{consolidating ? <><Hourglass className="lucide-inline" /> {i18nT('pages.overview.memoryTab.running')}</> : <><RefreshCw className="lucide-inline" /> {i18nT('pages.overview.memoryTab.summarize_now')}</>}</Btn>
            {/* What Summarize now does, in one line under the row: the blind reader
                hesitated over "summarize WHAT" without it, and an info button would
                be a third control beside Save and Summarize now. */}
            <p className="basis-full m-0 text-[12px] text-muted" data-testid="summarize-now-help">{i18nT('pages.overview.memoryTab.summarize_now_help')}</p>
            {pinnedMemory !== null && (
              <div className="basis-full flex items-start gap-3 mt-2" data-setting-label={i18nT('pages.overview.memoryTab.pinned_memory')} data-setting-key="memory.pinned_memory">
                <Toggle
                  id="memory-pinned-memory"
                  checked={pinnedMemory}
                  onChange={v => void savePinnedMemory(v)}
                  busy={remindersSaving}
                  label={i18nT('pages.overview.memoryTab.pinned_memory')}
                />
                <div className="flex flex-col gap-0.5">
                  <span className="flex items-center gap-1.5">
                    <label htmlFor="memory-pinned-memory" className="text-[13px] text-text">{i18nT('pages.overview.memoryTab.pinned_memory')}</label>
                    <Badge variant="aim" className="text-[11px] font-sans px-1.5 py-0 flex-none">{i18nT('pages.overview.memoryTab.pinned_memory_preview')}</Badge>
                    <InfoTip text={i18nT('pages.overview.memoryTab.pinned_memory_help')} />
                  </span>
                </div>
              </div>
            )}
            {/* Global memory only: account sync is one setting of this Crew, not of a bot's store. */}
            <MemoryCloudSyncSetting />
            {/* No hand-off, for the same unsaved drafts as the notice below. */}
            <ErrorNotice
              className="basis-full"
              title={i18nT('pages.overview.memoryTab.settings_load_failed')}
              message={settingsLoadError}
              onDismiss={() => setSettingsLoadError(null)}
              askAgent={false}
            />
            <ErrorNotice
              className="basis-full"
              title={i18nT('pages.overview.memoryTab.settings_save_failed')}
              message={settingsError}
              onDismiss={() => setSettingsError(null)}
              askAgent={false}
            />
            {/* No hand-off: the tab holds unsaved drafts -- the lesson rule being
                typed below and the store text in the editors -- that the hand-off's
                navigation would discard. The block variant on its own flex line
                (`basis-full`) so the button row stays a row. */}
            {consolidateFailure && (
              <ErrorNotice
                className="basis-full"
                title={consolidateFailure.title}
                /* Plain words a person can act on -- what happened, and that pressing
                   the button again retries it; the server's raw string is the journal
                   key the structured report is looked up by, so it rides as `report`
                   and, verbatim, as the footer's secondary detail under the failed
                   session's key. The detail carries a visible label ("Server's
                   reply:") so the message's "shown below" unambiguously points at it
                   and marks it as foreign text -- the backend still says
                   "consolidat*" where every label here says "Summarize", and unlabelled
                   the reader doubted it concerned the button they pressed. */
                message={consolidateFailure.summary}
                report={findReport(consolidateFailure.raw)}
                footer={<>
                  {consolidateFailure.session !== undefined && (
                    /* The session by its TITLE, as the sidebar names it ("Untitled session"
                       when it has none), and a way to act on it: the same guarded navigation as
                       the tab's other exits, since a click leaves the drafts this tab holds.
                       The title and the reply are each their slot's child, never a value:
                       <Trans> parses its string as markup, so a value would be parsed with it. */
                    <span className="block text-[12px]" data-testid="consolidate-failed-session">
                      <Trans
                        i18nKey="pages.overview.memoryTab.consolidate_failed_session"
                        count={consolidateFailure.count}
                        components={{ session: <button
                          type="button"
                          className="p-0 border-none bg-transparent font-body text-[12px] text-inherit underline underline-offset-2 cursor-pointer hover:text-accent"
                          data-testid="consolidate-failed-session-link"
                          onClick={() => {
                            const destination = `/chat?sid=${encodeURIComponent(consolidateFailure.session?.key ?? '')}`
                            leave(() => navigate(destination), destination)
                          }}
                        >{sessionDisplayTitle(consolidateFailure.session)}</button> }}
                      />
                    </span>
                  )}
                  <span className="block text-[12px] text-muted" data-testid="consolidate-failed-reply">
                    <Trans
                      i18nKey="pages.overview.memoryTab.consolidate_failed_reply"
                      components={{ reply: <span className="font-mono" data-testid="consolidate-failed-detail">{consolidateFailure.raw}</span> }}
                    />
                  </span>
                </>}
                onDismiss={() => { setConsolidateFailure(null); setConsolidateMsg('') }}
                askAgent={false}
                testId="consolidate-failed"
              />
            )}
            {consolidateMsg && <span className={`text-[13px] ${consolidateOk ? 'text-ok' : 'text-danger'}`} data-testid="consolidate-msg">{consolidateMsg}</span>}
            {consolidateMsg && consolidateStanding && (
              <IconButton
                aria-label={i18nT('pages.overview.memoryTab.dismiss_summary_result')}
                title={i18nT('pages.overview.memoryTab.dismiss_summary_result')}
                onClick={() => { setConsolidateMsg(''); setConsolidateStanding(false) }}
              >
                <X size={13} aria-hidden="true" />
              </IconButton>
            )}

            {migrated && <span className="text-[12px] text-muted">{i18nT('pages.overview.memoryTab.semantic_memory_active_text_files_are_read_only')}</span>}
          </div>
        </Card>
        <EmbeddingModelCard onDirtyChange={setEmbedDirty} />
        </>,
      }} />
    {confirmDialog}
  </>)
}
