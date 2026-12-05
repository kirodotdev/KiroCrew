/**
 * Copy to…: copy the records selected on the memory page (the list's selection
 * or the graph's box) into another bot's memory, as one copy job.
 *
 * The gateway copies (`memory_copy_job`, `dashboard/memory_copy_scheduler`):
 * the job goes on after this page closes, and a restart picks it up. The page
 * copies and undoes to the end; the page sends only Copy and Undo and shows
 * what the server's view says: each row's text from its `state`, `reason`,
 * `blocked` and `pair_busy`, its one button (Undo) from its `actions` (what
 * the server would accept now), its counts and bar as committed. It never adds
 * counts up and never decides what can work. Every press sends the target's
 * `store_epoch` it read, so one from before a restore or a bot delete is
 * refused with the current view.
 *
 * Both memory pages show the same row: a bot's page lists the copies into it,
 * and every page lists the copies it sent (`/api/memory/copy-jobs/outgoing`).
 * A page view shows only the jobs it saw copying or undoing, or started; an
 * ended one stays until the person closes it or leaves (`MemoryCopyView`).
 * The lists are read again every two seconds only while a row is copying or
 * undoing and the tab is visible, and after every press; the row's counts and
 * bar move only when a read brings a new number.
 */
import { createContext, useCallback, useContext, useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react'
import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'
import { ChevronDown, X } from 'lucide-react'
import { api } from '../../../api/client'
import { Btn } from '../../../components/ui'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuTrigger } from '../../../components/ui/dropdown-menu'
import { Progress } from '../../../components/ui/progress'
import ErrorNotice, { ErrorNoticeMenuItem } from '../../../components/ErrorNotice'
import { fmtDateTime, fmtNumber } from '../../../i18n/format'
import type { MemoryStoreSummary } from '../../../types'
import type { MemoryCopyJob, MemoryCopyJobReply, MemoryCopyReason, MemoryRecordQuery, MemoryRecordSelection } from '../../../types/memoryEditing'
import type { GraphBoxPick } from './memoryJump'
import { MEMORY_QUERY_PREFIXES, MEMORY_STORES_KEY, MemoryStoreAvatar, useMemoryStores } from '../MemoryStoreCard'
import { errorText } from '../memoryRecordParts'
import type { SeedItem } from '../memorySeedBatches'
import { crewDisplayName } from '../../../components/AgentSelector'

/** The reasons a copy ended because something failed, as opposed to a person's
 *  own action (a bot deleted, a memory restored): only these are errors. */
const FAILED_REASONS: ReadonlySet<string> = new Set<MemoryCopyReason>(['source_gone', 'source_unavailable', 'target_unavailable', 'disk_full', 'repeated_error'])

/** Opens another store on the memory page; absent where the page cannot switch stores. */
export const MemoryStoreOpenContext = createContext<((store: string) => void) | null>(null)

type QuerySelection = Extract<MemoryRecordSelection, { query: MemoryRecordQuery }>
/** What to copy: hand-picked records (at most 500), or every record a list query selects. */
export type CopyWhat = { items: SeedItem[] } | { selection: QuerySelection; count: number }

/** A graph box as the list query its hand-off produces (`MemoryList`'s box filter),
 *  so the server copies exactly the rows "Show in Memories" would list. */
export const boxSelection = (pick: GraphBoxPick): QuerySelection => ({
  query: { q: pick.q ?? '', kind: 'all', filters: { box: pick.bbox, box_layout: pick.layout, ...(pick.kinds ? { box_kinds: pick.kinds } : {}) } },
  exclude: [],
})

/** States the gateway is working on, so the lists are read again while one is shown. */
const ACTIVE = new Set<MemoryCopyJob['state']>(['copying', 'undoing'])
/** How often the lists are read again while a row is active and the tab is visible. */
export const WATCH_MS = 2000
/** How often an idle list is read again, so a copy started from another browser, or an
 *  Undo that comes back once a check passes, shows up without a reload. */
export const IDLE_MS = 20000
/** How many times a press with no reply is sent again, with the same id, before the page says so. */
const RESENDS = 2

/** The stores a copy may go to: every bot's own memory but the one being read. Global is never one. */
export const copyTargets = (stores: MemoryStoreSummary[], current: string) =>
  stores.filter(s => !s.is_default && s.memory_version === 2 && !!s.owner_member && s.name !== current)

type Refusal = { status?: number; code?: string; store?: string; reason?: string; job?: MemoryCopyJob; epoch?: string }
/** A refusal's status, `code`, `store`, the job it names and the store's epoch, read from the reply body.
 *  Duck-typed, so a mocked client's `Object.assign(new Error(), { status, body })` reads the same. */
function refusal(error: unknown): Refusal {
  const { status, body } = (error ?? {}) as { status?: number; body?: unknown }
  try {
    const parsed = typeof body === 'string' ? JSON.parse(body) as Refusal : {}
    return { status, code: parsed.code, store: parsed.store, reason: parsed.reason, job: parsed.job, epoch: parsed.epoch }
  } catch {
    return { status }
  }
}
/** The server answered this request: its reply names a code. No code means no reply reached the page. */
const answered = (error: unknown) => !!refusal(error).code

/** Send *send* again, as is, while no reply reaches the page: the server keys it on its id or run. */
async function resend<T>(send: () => Promise<T>): Promise<T> {
  for (let tries = 0; ; tries++) {
    try {
      return await send()
    } catch (error) {
      if (answered(error) || tries >= RESENDS) throw error
    }
  }
}

/** A new id for one press of Copy; the server keys the job on it. */
const newActionId = () => typeof crypto !== 'undefined' && crypto.randomUUID ? crypto.randomUUID() : `a${Date.now().toString(36)}${Math.random().toString(36).slice(2, 12)}`

/** A store as a person reads it: "Global memory", or its bot's display name
 *  (`owner_display_name`, else the bot's name `owner_member`, the way every roster
 *  surface names a bot through `crewDisplayName`). Never the store id. */
function useStoreName(): (summary: MemoryStoreSummary) => string {
  const { t } = useTranslation()
  return summary => summary.is_default
    ? t('memoryPage.global_memory')
    : crewDisplayName({ name: summary.owner_member ?? '', display_name: summary.owner_display_name })
}

/** A store key as a person reads it, or "The source memory" when the stores list no longer has it. */
function useNamed(): (key?: string) => string {
  const { t } = useTranslation()
  const stores = useMemoryStores()
  const storeName = useStoreName()
  return key => {
    const summary = stores.data?.stores.find(row => row.name === key || (key === 'default' && row.is_default))
    return summary ? storeName(summary) : t('memoryPage.copy_source_memory')
  }
}

/** A copy failure as a person reads it: a line per code, a store named only by its
 *  bot (or "the source memory" when it no longer resolves), never the server's text. */
function useCopyError(): (error: unknown) => string {
  const { t } = useTranslation()
  const named = useNamed()
  return error => {
    if (!error) return ''
    const { status, code, store, reason, job } = refusal(error)
    switch (code) {
      // The scheduler's own check refused it (`copy_allowed`). A provider is named,
      // since waiting will not end it; an unbound store is a moment's config gap.
      case 'copy_not_allowed': return reason === 'provider_active' ? t('memoryPage.copy_provider_busy') : t('memoryPage.copy_err_try_later')
      case 'stale_memory_box': return t('memoryPage.graph_changed')
      case 'memory_provider_active': return t('memoryPage.copy_provider_busy')
      case 'copy_job_action_pruned': return t('memoryPage.copy_err_reload')
      case 'copy_nothing_matched': return t('memoryPage.copy_err_nothing')
      case 'copy_epoch_changed': return t('memoryPage.copy_err_reload')
      // An Undo refused because another copy of the pair runs.
      case 'copy_job_unfinished': return t('memoryPage.copy_busy', { store: named(job?.target_store ?? store) })
      case 'copy_job_not_found': return t('memoryPage.copy_err_reload')
    }
    return !code || !status || status >= 500 ? t('memoryPage.copy_err_try_later') : t('memoryPage.copy_err_reload')
  }
}

/** The **Copy to…** button and its store picker. Picking a store starts the copy. */
export function CopyToMenu({ store, count, disabled, onPick, className = 'min-h-11' }: { store: string; count: number; disabled?: boolean; onPick: (target: MemoryStoreSummary) => void; className?: string }) {
  const { t } = useTranslation()
  const stores = useMemoryStores()
  const storeName = useStoreName()
  const targets = copyTargets(stores.data?.stores ?? [], store)
  const storesErrorId = useId()
  return <DropdownMenu>
    <DropdownMenuTrigger asChild disabled={disabled || !count}><Btn className={className} disabled={disabled || !count}>{t('memoryPage.copy_to')}<ChevronDown className="lucide-inline text-muted" aria-hidden="true" /></Btn></DropdownMenuTrigger>
    <DropdownMenuContent align="end" className="w-72 max-w-[calc(100vw-2rem)]">
      <DropdownMenuLabel>{t('memoryPage.copy_to_title', { count, formatted: fmtNumber(count) })}</DropdownMenuLabel>
      {targets.map(target => {
        const size = (target.semantic_count ?? 0) + (target.episodic_count ?? 0)
        const known = target.semantic_count != null || target.episodic_count != null
        return <DropdownMenuItem key={target.name} disabled={!!target.provider_replaces} onSelect={() => onPick(target)} className="items-start">
          <MemoryStoreAvatar summary={target} />
          <span className="min-w-0 flex-1">
            <span className="block truncate">{storeName(target)}</span>
            {target.provider_replaces && <span className="block text-[12px] text-muted">{t('memoryPage.copy_provider_busy')}</span>}
          </span>
          {known && <span className="shrink-0 text-[12px] tabular-nums text-muted">{t('memoryPage.copy_target_size', { count: size, formatted: fmtNumber(size) })}</span>}
        </DropdownMenuItem>
      })}
      {/* A failed stores read is not "no bots": it says so and offers to read again. */}
      {/* The hand-off is its own menu item, so the menu's keyboard focus reaches it. */}
      {/* The inline notice renders no actions: Retry is a menu item beside the hand-off. */}
      {stores.error ? <>
        <div className="p-1"><ErrorNotice id={storesErrorId} variant="inline" message={errorText(stores.error)} /></div>
        <DropdownMenuItem disabled={stores.isFetching} aria-describedby={storesErrorId}
          onSelect={event => { event.preventDefault(); void stores.refetch() }}>{t('memoryV2.retry_read')}</DropdownMenuItem>
        <ErrorNoticeMenuItem Item={DropdownMenuItem} message={errorText(stores.error)} describedBy={storesErrorId} />
      </>
        : !targets.length && <DropdownMenuItem disabled>{t(stores.isPending ? 'pages.overview.memoryTab.loading' : 'memoryPage.copy_no_targets')}</DropdownMenuItem>}
    </DropdownMenuContent>
  </DropdownMenu>
}

/** A press of Copy whose Start has not returned a job yet. `uncertain` means no
 *  reply came after the resends, so the job may exist: the line points at the
 *  target's page. `epoch` is the target's copy epoch read for this press, sent
 *  with every resend, so a press retried after a restore is refused. */
type Starting = { target: MemoryStoreSummary; what: CopyWhat; actionId: string; epoch?: string; error?: unknown; uncertain?: boolean }

const COPY_JOBS_KEY = 'memory-copy-jobs'
const OUTGOING_KEY = 'memory-copy-jobs-out'
type Outgoing = { store: string; targets: { store: string; jobs: MemoryCopyJob[]; error?: string; name?: string }[] }
/** Why a copy or an undo ended before its end, as the row says it. Each line that a new
 *  copy can get past says so: that copy finds what this one copied already there. */
const REASON_KEYS: Record<MemoryCopyReason, string> = {
  source_gone: 'memoryPage.copy_reason_unreadable',
  source_unavailable: 'memoryPage.copy_reason_unreadable',
  source_restored: 'memoryPage.copy_reason_restored',
  target_unavailable: 'memoryPage.copy_reason_unreadable',
  provider_active: 'memoryPage.copy_reason_provider_active',
  bot_deleted: 'memoryPage.copy_reason_bot_deleted',
  restored: 'memoryPage.copy_reason_restored',
  disk_full: 'memoryPage.copy_reason_disk_full',
  repeated_error: 'memoryPage.copy_reason_repeated_error',
}
/** Why Undo is missing now from a finished row that still holds copies. */
const BLOCKED_KEYS: Partial<Record<MemoryCopyReason, string>> = {
  bot_deleted: 'memoryPage.copy_reason_bot_deleted',
}

/** The shown share of a bar: the real count, never full until the server says done. */
export const barValue = (done: number, total: number) => total > 0 ? Math.min(99, Math.floor(done / total * 100)) : 0

const active = (jobs: (MemoryCopyJob | undefined)[]) => jobs.some(job => !!job && ACTIVE.has(job.state))

/** Put a reply's job into both lists that may hold it, unless they already hold a newer read. */
function keep(client: QueryClient, from: string, job: MemoryCopyJob) {
  const newer = (old: MemoryCopyJob) => old.job_id === job.job_id && (job.revision ?? 0) >= (old.revision ?? 0) ? job : old
  client.setQueryData<{ jobs: MemoryCopyJob[] }>([COPY_JOBS_KEY, job.target_store], old => old && { ...old, jobs: old.jobs.map(newer) })
  client.setQueryData<Outgoing>([OUTGOING_KEY, from], old => {
    if (!old) return old
    const known = old.targets.some(row => row.jobs.some(other => other.job_id === job.job_id))
    if (known) return { ...old, targets: old.targets.map(row => ({ ...row, jobs: row.jobs.map(newer) })) }
    if (job.source_store !== from) return old
    const rest = old.targets.filter(row => row.store !== job.target_store)
    const mine = old.targets.find(row => row.store === job.target_store)
    return { ...old, targets: [{ store: job.target_store, jobs: [job, ...(mine?.jobs ?? [])] }, ...rest] }
  })
}

/** A stale reply to this tab's own Undo, whose first send went through but whose
 *  reply was lost: the job is now in the run that press began. */
const ownPress = (shown: MemoryCopyJob, reply: MemoryCopyJobReply) =>
  reply.stale && reply.job.run === shown.run + 1 && (reply.job.phase === 'undoing' || reply.job.phase === 'undone')

/** What one view of a memory page remembers about its copies, in memory only:
 *  the jobs it saw copying or undoing, or started (only those show once they end),
 *  the ended rows the person closed, and the notices they closed with the count
 *  each showed (a larger count shows it again). Leaving the Memory page, a reload
 *  or another store starts a new view, so an ended copy is not shown again; the
 *  Memories and Graph tabs of one store share one view. */
type CopyView = { seen: Set<string>; closedRows: Set<string>; closedNotices: Map<string, number>; changed: () => void }

function useCopyViewState(saw: Iterable<string> = []): CopyView {
  const [kept] = useState(() => ({ seen: new Set<string>(saw), closedRows: new Set<string>(), closedNotices: new Map<string, number>() }))
  const [tick, setTick] = useState(0)
  const changed = useCallback(() => setTick(value => value + 1), [])
  // A new object each change, so every row that reads it renders again.
  // eslint-disable-next-line react-hooks/exhaustive-deps -- tick is the change
  return useMemo(() => ({ ...kept, changed }), [kept, changed, tick])
}

const CopyViewContext = createContext<CopyView | null>(null)

/** One view of a memory page for its copies: wrap a store's page in it, keyed by
 *  the store, so its tabs share what they saw and another store starts afresh.
 *  *saw* names jobs the view counts as already seen (tests start mid-view with it). */
export function MemoryCopyView({ children, saw }: { children: ReactNode; saw?: Iterable<string> }) {
  return <CopyViewContext.Provider value={useCopyViewState(saw)}>{children}</CopyViewContext.Provider>
}

/** One copy's row: who to whom and which copy, what is happening, and what can be done now. */
function JobRow({ job, from, readFailed, targetName, onReply, view }: { job: MemoryCopyJob; from: string; readFailed: boolean; targetName?: string; onReply: (reply: MemoryCopyJobReply) => void; view: CopyView }) {
  const { t } = useTranslation()
  const openStore = useContext(MemoryStoreOpenContext)
  const named = useNamed()
  const copyError = useCopyError()
  const isClosed = (key: string, count: number) => (view.closedNotices.get(key) ?? -1) >= count
  const close = (key: string, count: number) => { view.closedNotices.set(key, count); view.changed() }
  // An ended row can be closed; one still copying or undoing cannot.
  const closable = job.state === 'done' || job.state === 'undone' || job.state === 'ended'
  const closeName = t('components.errorNotice.dismiss')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  // How far the undo had got when this tab's Undo came back stale, or null.
  const [staleAt, setStaleAt] = useState<number | null>(null)
  const source = named(job.source_store)
  // A deleted bot's kept memory is named by the name that bot last showed.
  const target = targetName || named(job.target_store)
  const undo = job.phase === 'undoing' || job.phase === 'undo_ended'
  const reached = job.undo.forgot + job.undo.kept + job.undo.absent + job.undo.unchecked
  // Recomputed from every read: the stale line goes once any undo is under way or
  // has reached a copy since the press, and when the server says why Undo is off,
  // so it never sits beside "Removed N" or blames a change that did not happen.
  const staleUndo = staleAt !== null && reached === staleAt && !job.blocked
    && job.phase !== 'undoing' && job.phase !== 'undone' && job.phase !== 'undo_ended'

  const press = async (send: () => Promise<MemoryCopyJobReply>) => {
    if (busy) return
    setBusy(true); setError(null); setStaleAt(null)
    try {
      const reply = await resend(send)
      const mine = ownPress(job, reply)
      onReply(mine ? { ...reply, stale: false } : reply)
      if (reply.stale && !mine) setStaleAt(reply.job.undo.forgot + reply.job.undo.kept + reply.job.undo.absent + reply.job.undo.unchecked)
    } catch (cause) {
      // A refusal that carries the job (another copy runs, the memory changed): the
      // row re-renders from it with the buttons that apply now, and says why.
      const { job: current } = refusal(cause)
      if (current) onReply({ store: current.target_store, job: current, stale: false, epoch: current.store_epoch })
      setError(cause)
    } finally {
      setBusy(false)
    }
  }
  const undoCopies = () => press(() => api.memoryCopyJobUndo(job))

  // Started time tells two copies of one pair apart, so the title names the pair only.
  const title = t('memoryPage.copy_job_title', { source, target })
  const removable = job.undo.left + (job.phase === 'undone' || job.phase === 'undo_ended' ? job.undo.unchecked : 0)
  const undoTotal = reached + job.undo.left
  const undoPct = undoTotal > 0 ? barValue(reached, undoTotal) : 0
  // A copy's line: how far it read (not a count of memories, so no total), then
  // each count that is not zero. An undo's line: how far it got, then its counts.
  const n = (value: number) => ({ n: fmtNumber(value) })
  // A copy's counts, then an undo's: each count shows when it is not zero, apart
  // from Copied and Undone. The bar carries how far along it is.
  const copyLine = [
    t('memoryPage.copy_copied', n(job.copied)),
    job.existing > 0 ? t('memoryPage.copy_existing', n(job.existing)) : '',
    job.kept_own > 0 ? t('memoryPage.copy_kept_own', { store: target, ...n(job.kept_own) }) : '',
    job.deleted > 0 ? t('memoryPage.copy_deleted_source', n(job.deleted)) : '',
  ].filter(Boolean)
  const undoLine = reached > 0 || job.state === 'undoing' ? [
    t('memoryPage.copy_undone', n(job.undo.forgot + job.undo.absent)),
    job.undo.kept > 0 ? t('memoryPage.copy_kept_changed', { store: target, ...n(job.undo.kept) }) : '',
  ].filter(Boolean) : []
  const bar = job.state === 'copying' ? barValue(job.percent, 100) : job.state === 'undoing' ? undoPct : null
  const barLabel = (job.state === 'undoing' ? undoLine : copyLine).join(', ')
  // Why the copy ended early. Once an Undo has begun, the row shows the undo only.
  const reasonLine = (reason: MemoryCopyReason | null | undefined) => reason
    ? t(REASON_KEYS[reason], { target, store: reason.startsWith('source_') ? source : target })
    : ''
  const why = job.state === 'ended' ? reasonLine(job.reason) : ''
  // What a closed notice is remembered under in this page view: the job, the
  // run for an undo's notice (a new Undo is a new run), and which notice.
  const whyKey = `${job.job_id}:${job.run}:reason:${job.reason ?? ''}`
  const failedKey = `${job.job_id}:failed`
  const uncheckedKey = `${job.job_id}:${job.run}:unchecked`
  const undoShown = undo || job.phase === 'undone'
  const actions = new Set(readFailed ? [] : job.actions)
  const undoOffered = actions.has('undo')
  // Why Undo is missing now, when the row still holds copies to undo: the
  // server's live check, a deleted bot, or another copy of the pair running.
  const offOnly = !readFailed && !job.actions.length && removable > 0 && (job.phase === 'done' || job.phase === 'undone' || job.phase === 'ended' || job.phase === 'undo_ended')
  const offLine = offOnly && job.blocked
    ? t(BLOCKED_KEYS[job.blocked] ?? 'memoryPage.copy_undo_off', { target, store: target })
    : offOnly && job.pair_busy ? t('memoryPage.copy_busy', { store: target }) : ''
  // A deleted bot's end and its Undo-off line are one sentence: said once.
  const blockedLine = offLine && offLine !== why ? offLine : ''
  const segments = (parts: string[]) => parts.map((part, index) => <span key={index} className="contents">
    {index > 0 && <span aria-hidden="true" className="px-1 text-muted">·</span>}<span>{part}</span></span>)

  // A disabled button keeps its place while a press is in flight; a failed read hides them.
  const held = busy || undefined
  const btn = (label: string, onClick: () => void) => <Btn key={label} className="min-h-11" aria-disabled={held} onClick={() => { if (!busy) void onClick() }}>{label}</Btn>
  // Not a live region: the counts change at every poll and would be read out each
  // time. The progress bar carries the progress for assistive technology.
  return <div role="group" aria-label={title} data-copy-job={job.job_id} className="space-y-2 rounded-xl border border-border bg-card px-3 py-2 text-[13px]">
    <div className="flex items-start gap-2">
      <p className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2"><span className="font-medium">{title}</span>
        {job.started_at && <span className="text-[12px] text-muted">{t('memoryPage.copy_started_at', { time: fmtDateTime(job.started_at) })}</span>}</p>
      {/* The same close control as a notice: the row leaves this page view, the job is untouched. */}
      {closable && <button type="button" className="-mr-1 -my-1.5 inline-flex min-h-8 min-w-8 shrink-0 items-center justify-center rounded-md border-none bg-transparent p-0 text-muted transition-colors hover:text-text-strong"
        aria-label={closeName} title={closeName} onClick={() => { view.closedRows.add(job.job_id); view.changed() }}><X size={14} aria-hidden="true" /></button>}
    </div>
    {/* A failure (unreadable store, full disk, repeated errors) is a notice. The other
        ends are states the owner caused (a deleted bot, a restore, a provider): a line. */}
    {why && (FAILED_REASONS.has(job.reason ?? '')
      ? !isClosed(whyKey, 1) && <ErrorNotice message={why} askAgent onDismiss={() => close(whyKey, 1)} />
      : <p>{why}</p>)}
    {!undoShown && <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
      <p className="min-w-0 tabular-nums">{segments(copyLine)}</p>
      {bar !== null && job.state === 'copying' && <Progress className="min-w-24 flex-1" value={bar} getValueLabel={() => barLabel} aria-label={title} />}
    </div>}
    {/* Rows that failed (not the ones forgotten at the source), once the copy has stopped reading. */}
    {job.failed > 0 && job.state !== 'copying' && !undoShown && !isClosed(failedKey, job.failed)
      && <ErrorNotice message={t('memoryPage.copy_failed_rows', { count: job.failed, formatted: fmtNumber(job.failed) })} askAgent onDismiss={() => close(failedKey, job.failed)} />}
    {undoLine.length > 0 && <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
      <p className="min-w-0 tabular-nums">{segments(undoLine)}</p>
      {bar !== null && job.state === 'undoing' && <Progress className="min-w-24 flex-1" value={bar} getValueLabel={() => barLabel} aria-label={title} />}
    </div>}
    {/* Copies the undo could not check (not the ones kept because they changed), once it has
        ended, while the row offers the Undo the notice asks for. */}
    {job.undo.unchecked > 0 && (job.phase === 'undone' || job.phase === 'undo_ended') && undoOffered && !isClosed(uncheckedKey, job.undo.unchecked)
      && <ErrorNotice message={t('memoryPage.copy_unchecked_rows', { count: job.undo.unchecked, formatted: fmtNumber(job.undo.unchecked) })} askAgent onDismiss={() => close(uncheckedKey, job.undo.unchecked)} />}
    {/* Why Undo is off now (a deleted bot, a store that can't change): a state, not a failure. */}
    {blockedLine && <p>{blockedLine}</p>}
    {/* A pressed Undo that did not start: a failed request. */}
    {staleUndo && <ErrorNotice message={t('memoryPage.copy_err_reload')} askAgent onDismiss={() => setStaleAt(null)} />}
    {error ? <ErrorNotice message={copyError(error)} askAgent onDismiss={() => setError(null)} /> : null}
    {(actions.size > 0 || (openStore && job.target_store !== from && !targetName)) && <div className="flex flex-wrap gap-2">
      {actions.has('undo') && btn(t('memoryPage.copy_undo'), undoCopies)}
      {/* Open goes to the target's memory page, never the page already shown; a
          deleted bot's kept memory has no page of its own. */}
      {openStore && job.target_store !== from && !targetName
        && <Btn className="min-h-11" onClick={() => openStore(job.target_store)}>{t('memoryPage.copy_open', { store: target })}</Btn>}
    </div>}
  </div>
}

/** A copy from `source` (`''` or `'default'` is Global memory): `start` sends one press,
 *  `status` holds the press in flight and a row per copy, into this memory and from it. */
export function useMemoryCopy(source: string, onCopied?: () => void) {
  const { t } = useTranslation()
  const openStore = useContext(MemoryStoreOpenContext)
  const copyError = useCopyError()
  const named = useNamed()
  const [starting, setStarting] = useState<Starting | null>(null)
  const ownView = useCopyViewState()
  const view = useContext(CopyViewContext) ?? ownView
  const [unfinished, setUnfinished] = useState<string | null>(null)
  // A closed read failure stays closed until a read of that list works again.
  const [readClosed, setReadClosed] = useState<{ in?: boolean; out?: boolean }>({})
  const client = useQueryClient()
  const from = source || 'default'
  const stores = useMemoryStores()
  const storeName = useStoreName()
  const here = stores.data?.stores.find(summary => summary.name === from)
  // While a copy is being worked on, read fast; otherwise read slowly, so a copy
  // another browser starts shows up. refetchIntervalInBackground stays off (default),
  // so neither poll runs while the tab is hidden.
  const poll = (jobs: (MemoryCopyJob | undefined)[]) => active(jobs) ? WATCH_MS : IDLE_MS
  // Global memory is never a copy's target, so it keeps no jobs. A store the listing
  // marks missing is not read: the page already says it cannot be opened.
  const incoming = useQuery({
    queryKey: [COPY_JOBS_KEY, from],
    queryFn: () => api.memoryCopyJobs(from),
    enabled: from !== 'default' && !!here && here.exists !== false && here.memory_version === 2,
    retry: false,
    refetchOnWindowFocus: true,
    refetchInterval: query => poll(query.state.data?.jobs ?? []),
  })
  const outgoing = useQuery({
    queryKey: [OUTGOING_KEY, from],
    queryFn: () => api.memoryCopyJobsOutgoing(from),
    enabled: !!stores.data && (here ? here.exists !== false : from === 'default'),
    retry: false,
    refetchOnWindowFocus: true,
    refetchInterval: query => poll((query.state.data?.targets ?? []).flatMap(row => row.jobs)),
  })

  /** The destination's list, counts and graph read again: a copy or an undo changed them. */
  const refreshTarget = useCallback((store: string) => {
    for (const key of ['memory-records', 'member-memory', 'memory-record-history', 'memory-graph']) void client.invalidateQueries({ queryKey: [key, store] })
    void client.invalidateQueries({ queryKey: MEMORY_STORES_KEY })
    for (const prefix of MEMORY_QUERY_PREFIXES) void client.invalidateQueries({ queryKey: prefix })
    onCopied?.()
  }, [client, onCopied])
  const reread = useCallback(() => {
    void client.invalidateQueries({ queryKey: [COPY_JOBS_KEY] })
    void client.invalidateQueries({ queryKey: [OUTGOING_KEY] })
  }, [client])

  const rows: { job: MemoryCopyJob; readFailed: boolean; targetName?: string }[] = []
  for (const job of incoming.data?.jobs ?? []) rows.push({ job, readFailed: !!incoming.error })
  for (const row of outgoing.data?.targets ?? []) {
    for (const job of row.jobs) if (!rows.some(seen => seen.job.job_id === job.job_id)) rows.push({ job, readFailed: !!outgoing.error, targetName: row.name })
  }
  // Newest first by ISO start time, compared as bytes (machine-parsed, never localized).
  const order = (a: string, b: string) => a < b ? -1 : a > b ? 1 : 0
  rows.sort((a, b) => order(b.job.started_at ?? '', a.job.started_at ?? '') || order(a.job.job_id, b.job.job_id))

  // A row that stops being worked on changed its target's memory: read that again.
  const was = useRef(new Map<string, string>())
  const shown = rows.map(row => `${row.job.job_id}:${row.job.state}`).join(',')
  useEffect(() => {
    const now = new Map(rows.map(row => [row.job.job_id, row.job.state] as const))
    for (const [id, state] of now) {
      const before = was.current.get(id)
      if (before && before !== state && ACTIVE.has(before as MemoryCopyJob['state'])) {
        refreshTarget(rows.find(row => row.job.job_id === id)!.job.target_store)
      }
    }
    was.current = now
    // eslint-disable-next-line react-hooks/exhaustive-deps -- keyed on the rows' states
  }, [shown])

  const onReply = useCallback((reply: MemoryCopyJobReply) => {
    keep(client, from, reply.job)
    reread()
  }, [client, from, reread])

  const begin = async (press: Starting) => {
    setStarting(press); setUnfinished(null)
    let reply
    let epoch = press.epoch
    try {
      // The epoch is read once per press and sent with every resend of it.
      epoch ??= (await resend(() => api.memoryCopyJobs(press.target.name))).epoch
    } catch (error) {
      // Nothing was sent yet, so the copy cannot have started: a failed read, never
      // "may have started". Try again repeats the same press.
      setStarting({ ...press, error })
      return
    }
    try {
      press = { ...press, epoch }
      const what = 'items' in press.what ? { items: press.what.items } : { selection: press.what.selection }
      // The same press sent again is the same job, so a lost reply is resent at once.
      reply = await resend(() => api.memoryCopyJobStart(from, press.target.name, press.actionId, epoch, what))
    } catch (error) {
      const { code, job } = refusal(error)
      if (code === 'copy_job_unfinished' && job) {
        setStarting(null)
        setUnfinished(job.job_id)
        view.seen.add(job.job_id)
        keep(client, from, job)
        reread()
        return
      }
      if (code === 'copy_epoch_changed') reread()
      setStarting({ ...press, error, uncertain: !answered(error) })
      return
    }
    setStarting(null)
    view.seen.add(reply.job.job_id)
    keep(client, from, reply.job)
    reread()
  }
  const start = (target: MemoryStoreSummary, what: CopyWhat) => begin({ target, what, actionId: newActionId() })

  // A failed read is not "no copies": it says so and reads again. A read that
  // comes back with a target it could not read failed too, though it answered.
  const incomingFailed = !!incoming.error
  const outgoingFailed = !!outgoing.error || (outgoing.data?.targets ?? []).some(row => row.error)
  // A closed notice comes back only after a read of that list has worked.
  useEffect(() => {
    if (!incomingFailed && readClosed.in) setReadClosed(old => ({ ...old, in: false }))
    if (!outgoingFailed && readClosed.out) setReadClosed(old => ({ ...old, out: false }))
  }, [incomingFailed, outgoingFailed, readClosed.in, readClosed.out])
  const readLines = [
    from !== 'default' && incomingFailed && !readClosed.in ? <ErrorNotice key="in" impact="partial" askAgent message={t('memoryPage.copy_err_try_later')}
      onDismiss={() => setReadClosed(old => ({ ...old, in: true }))}
      actions={<button type="button" aria-disabled={incoming.isFetching || undefined} onClick={() => { if (!incoming.isFetching) void incoming.refetch() }}>{t('memoryV2.retry_read')}</button>} /> : null,
    // One line for the copies out of this memory, however many targets failed to read.
    outgoingFailed && !readClosed.out ? <ErrorNotice key="out" impact="partial" askAgent message={t('memoryPage.copy_err_try_later')}
      onDismiss={() => setReadClosed(old => ({ ...old, out: true }))}
      actions={<button type="button" aria-disabled={outgoing.isFetching || undefined} onClick={() => { if (!outgoing.isFetching) void outgoing.refetch() }}>{t('memoryV2.retry_read')}</button>} /> : null,
  ].filter(Boolean)

  // A press with no reply whose job a poll now lists did start: its row says so,
  // so the "may have started" line goes.
  const landedRow = starting?.uncertain ? rows.find(row => row.job.action_id === starting.actionId) : undefined
  const landed = !!landedRow
  // This view shows a job it saw copying or undoing, or started; an ended job
  // stays until the person closes it or leaves. Marking is idempotent, so a
  // render that runs twice marks the same jobs.
  if (landedRow) view.seen.add(landedRow.job.job_id)
  for (const row of rows) if (ACTIVE.has(row.job.state)) view.seen.add(row.job.job_id)
  const visible = rows.filter(row => view.seen.has(row.job.job_id) && !view.closedRows.has(row.job.job_id))
  let pressLine = null
  if (starting && !landed) {
    const name = storeName(starting.target)
    const { status, code } = refusal(starting.error)
    // A press the server never answered may be resent as is (same id, same epoch);
    // one refused for a changed memory is a new press after the page reads again.
    const again = starting.uncertain || !answered(starting.error) || (status ?? 0) >= 500
      ? () => { void begin({ ...starting, error: undefined, uncertain: false }) }
      : code === 'copy_epoch_changed' ? () => { void begin({ target: starting.target, what: starting.what, actionId: newActionId() }) } : null
    const open = openStore ? <Btn type="button" className="min-h-9" onClick={() => openStore(starting.target.name)}>{t('memoryPage.copy_open', { store: name })}</Btn> : null
    // Two buttons at most in the action row: with Try again there, Open takes its own
    // line under the message, inside the notice. Closing the notice drops the press: Copy to… is
    // offered again, and a new press finds what this one may have copied already there.
    pressLine = starting.error ? <ErrorNotice askAgent
      message={starting.uncertain ? t('memoryPage.copy_uncertain') : copyError(starting.error)}
      onDismiss={() => setStarting(null)}
      footer={again && open ? <div className="mt-1.5">{open}</div> : undefined}
      actions={again
        ? <button type="button" onClick={again}>{t('memoryPage.copy_retry')}</button>
        : open && <button type="button" onClick={() => openStore?.(starting.target.name)}>{t('memoryPage.copy_open', { store: name })}</button>} /> : <div role="status" aria-live="polite" className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-border bg-card px-3 py-2 text-[13px]">
      {/* No job yet: Start has not answered. */}
      <Progress className="min-w-24 flex-1" value={null} aria-label={t('memoryPage.copy_job_title', { source: named(from), target: name })} />
    </div>
  }
  // The refusal's line holds only while that copy is still running, as the polls show it.
  const blocked = unfinished ? rows.find(row => row.job.job_id === unfinished && ACTIVE.has(row.job.state))?.job : undefined
  const status = pressLine || readLines.length || visible.length ? <div className="space-y-2">
    {readLines}
    {pressLine}
    {/* A press refused because a copy of the pair is running: a failed request, said once. */}
    {blocked && <ErrorNotice message={t('memoryPage.copy_busy', { store: named(blocked.target_store) })} askAgent onDismiss={() => setUnfinished(null)} />}
    {visible.map(row => <JobRow key={row.job.job_id} job={row.job} from={from} readFailed={row.readFailed} targetName={row.targetName} onReply={onReply} view={view} />)}
  </div> : null
  // A press whose Start has not answered holds Copy to…, so one press makes one job.
  return { start, running: !!starting && !starting.error, status }
}
