/**
 * A chat's background tasks as the page reads them: the list query, its parse,
 * and the live patch the WebSocket applies to it.
 *
 * The list comes from `GET /api/chat/slots/{slot}/background-tasks` and is kept
 * by React Query under {@link backgroundTasksKey}. `background_task_update` replaces
 * one record in that cache by id, `background_tasks_reset` drops it and refetches,
 * and `background_wake_state` sets when the gateway resumes starting turns for
 * finished tasks. Nothing is polled.
 *
 * Every surface renders only when the list answers `enabled: true`; off, the
 * chat is drawn as it is without the feature.
 */
import { useCallback, useContext, useMemo, useSyncExternalStore } from 'react'
import { QueryClientContext, keepPreviousData, useQuery, type QueryClient } from '@tanstack/react-query'
import { queryClient as appQueryClient } from '../../../api/queryClient'
import { api } from '../../../api/client'
import { ApiError } from '../../../api/apiError'
import type {
  BackgroundTask, BackgroundTaskActions, BackgroundTaskList, BackgroundTaskOutput, BackgroundTaskStatus, BackgroundTaskStopReason,
} from '../../../api/client/backgroundTasks'
import { registerModuleStateReset } from '../../../lib/moduleStateReset'
import type { ChatMessage } from '../../../types'
import type { LiveWake, WakeOrigin } from './wakeRows'


/** The most records kept per chat, as the gateway keeps: a running KAS job's record
 *  is never dropped (its Stop is there), and every other record shares what is left.
 *  The gateway's rule (`agent_sdk/background_tasks._trim`) reads each record's own
 *  backend, so this does too. */
const MAX_TASKS = 100

const STATUSES: ReadonlySet<string> = new Set<BackgroundTaskStatus>([
  'running', 'completed', 'failed', 'cancelled', 'timed_out', 'outcome_unknown', 'detached', 'stopped',
])
const STOP_REASONS: ReadonlySet<string> = new Set<BackgroundTaskStopReason>([
  'user', 'model', 'session_close', 'shutdown', 'memory_watchdog', 'trust_expired', 'time_limit', 'run_deadline',
])
const KINDS: ReadonlySet<string> = new Set(['shell', 'subagent', 'tool'])

const NO_ACTIONS: BackgroundTaskActions = { cancel: false, move: false, output: false }

export function backgroundTasksKey(slot: string) {
  return ['backgroundTasks', slot] as const
}

function str(v: unknown): string | null {
  return typeof v === 'string' && v ? v : null
}

function int(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? Math.trunc(v) : null
}

/** One record off the wire, or null when it is not one. */
export function parseBackgroundTask(raw: unknown): BackgroundTask | null {
  if (!raw || typeof raw !== 'object') return null
  const r = raw as Record<string, unknown>
  const id = str(r.id)
  const status = typeof r.status === 'string' && STATUSES.has(r.status) ? r.status as BackgroundTaskStatus : null
  if (!id || !status) return null
  const kind = typeof r.kind === 'string' && KINDS.has(r.kind) ? r.kind as BackgroundTask['kind'] : 'tool'
  const stop = typeof r.stop_reason === 'string' && STOP_REASONS.has(r.stop_reason) ? r.stop_reason as BackgroundTaskStopReason : null
  return {
    id,
    slot: str(r.slot) ?? '',
    backend: str(r.backend) ?? '',
    kind,
    description: typeof r.description === 'string' ? r.description.slice(0, 200) : '',
    status,
    stop_reason: stop,
    started_at: str(r.started_at),
    ended_at: str(r.ended_at),
    duration_ms: int(r.duration_ms),
    exit_code: int(r.exit_code),
    tool_call_id: str(r.tool_call_id),
    // An action is offered only when the record says so in so many words.
    can_cancel: r.can_cancel === true && status === 'running',
    can_read_output: r.can_read_output === true,
    updated_at: str(r.updated_at) ?? '',
  }
}

/** Newest first for ISO-8601 UTC stamps. These are machine strings, so a byte
 *  compare orders them by time; `localeCompare` would apply locale collation. */
function newestFirst(a: string | null | undefined, b: string | null | undefined): number {
  const x = b ?? ''
  const y = a ?? ''
  return x < y ? -1 : x > y ? 1 : 0
}

function sortTasks(tasks: BackgroundTask[]): BackgroundTask[] {
  // Newest start first; a task with no start time sorts last.
  return [...tasks].sort((a, b) => newestFirst(a.started_at, b.started_at))
}

const isRunningKasJob = (t: BackgroundTask) => t.status === 'running' && t.backend === 'kas'

/** Newest first: every running KAS job, and the newest other records up to what is
 *  left of {@link MAX_TASKS}. */
function keptTasks(tasks: BackgroundTask[]): BackgroundTask[] {
  let room = Math.max(0, MAX_TASKS - tasks.filter(isRunningKasJob).length)
  return sortTasks(tasks).filter(t => isRunningKasJob(t) || room-- > 0)
}

/** The list response, or a disabled list when the body is not one. */
export function parseBackgroundTaskList(raw: unknown, slot: string): BackgroundTaskList {
  const r = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>
  const enabled = r.enabled === true
  const a = (r.actions && typeof r.actions === 'object' ? r.actions : {}) as Record<string, unknown>
  const tasks = enabled && Array.isArray(r.tasks)
    ? r.tasks.map(parseBackgroundTask).filter((t): t is BackgroundTask => t !== null)
    : []
  return {
    slot,
    enabled,
    backend: str(r.backend),
    actions: enabled ? { cancel: a.cancel === true, move: a.move === true, output: a.output === true } : NO_ACTIONS,
    tasks: keptTasks(tasks),
    wake_paused_until: enabled ? str(r.wake_paused_until) : null,
  }
}

/** Replace (or add) one record in a cached list. A list that is not there yet
 *  stays absent: the read that fills it brings the record too. */
export function withTaskUpdate(list: BackgroundTaskList | undefined, task: BackgroundTask): BackgroundTaskList | undefined {
  if (!list || !list.enabled) return list
  const rest = list.tasks.filter(t => t.id !== task.id)
  return { ...list, tasks: keptTasks([task, ...rest]) }
}

/** Read the list again once no read of it is in flight. A read already on its
 *  way may have been answered before the change a message reports, and a
 *  query with no data yet reuses that read instead of starting another, so
 *  the fresh read waits for it to settle. */
function rereadAfterInFlight(queryClient: QueryClient, key: readonly unknown[]): void {
  const cache = queryClient.getQueryCache()
  const hash = cache.find({ queryKey: key, exact: true })?.queryHash
  if (!hash || queryClient.getQueryState(key)?.fetchStatus !== 'fetching') {
    void queryClient.invalidateQueries({ queryKey: key })
    return
  }
  // One waiting re-read per list: any number of messages during a read ask for
  // the same one read after it.
  const waiting = pendingRereads.get(cache) ?? new Set<string>()
  pendingRereads.set(cache, waiting)
  if (waiting.has(hash)) return
  waiting.add(hash)
  const unsubscribe = cache.subscribe(event => {
    if (event.query.queryHash !== hash || event.query.state.fetchStatus === 'fetching') return
    unsubscribe()
    waiting.delete(hash)
    void queryClient.invalidateQueries({ queryKey: key })
  })
}

/** The lists that already have a re-read waiting for their read in flight. */
const pendingRereads = new WeakMap<object, Set<string>>()

const MESSAGE_TYPES: ReadonlySet<string> = new Set(['background_task_update', 'background_tasks_reset', 'background_wake_state', 'background_wake_turn', 'background_wake_turn_end'])

/** The turn the agent started for a background task, per chat, while it runs:
 *  `background_wake_turn` sets it before the turn's first row, and
 *  `background_wake_turn_end` or the chat's `chat_done` clears it. The reply segments carry the same
 *  origin once they exist; this is the sign before that. In memory, not in
 *  the query cache, which drops an entry nothing reads after five minutes. */
const wakeTurns = new Map<string, LiveWake>()
const wakeTurnListeners = new Set<() => void>()

function setWakeTurn(slot: string, wake: LiveWake | null): void {
  if (wake) wakeTurns.set(slot, wake)
  else if (!wakeTurns.delete(slot)) return
  for (const l of wakeTurnListeners) l()
}

/** The chat's turn ended: it is no longer an agent-started turn that runs. */
export function clearWakeTurn(slot: unknown): void {
  if (typeof slot === 'string' && slot) setWakeTurn(slot, null)
}

function subscribeWakeTurns(l: () => void) {
  wakeTurnListeners.add(l)
  return () => { wakeTurnListeners.delete(l) }
}

/** The wake turn announced for *slot* and not yet ended. */
export function useLiveWakeTurn(slot: string | null | undefined): LiveWake | null {
  const wake = useSyncExternalStore(subscribeWakeTurns, () => (slot ? wakeTurns.get(slot) ?? null : null))
  // The reason is read now, not when the message came: the chat's task list
  // may load after it, and then says whether the task still runs.
  const list = useCachedBackgroundTasks(slot)
  const reason = wake?.stated ? wake.origin.reason : liveWakeOrigin(list ?? undefined, wake?.origin.taskId ?? null).reason
  return useMemo(
    () => (wake ? (wake.origin.reason === reason ? wake : { ...wake, origin: { ...wake.origin, reason } }) : null),
    [wake, reason],
  )
}

registerModuleStateReset(() => { wakeTurns.clear(); for (const l of wakeTurnListeners) l() })

/** The wake turn `background_wake_turn` announced. A check-in's payload says
 *  so (`reason`); an older gateway's names only the task: a task still running
 *  means a check-in, else the task ended. The reply's own origin takes over
 *  once it arrives. */
function liveWakeOrigin(list: BackgroundTaskList | undefined, taskId: string | null): WakeOrigin {
  const task = taskId && list?.enabled ? list.tasks.find(t => t.id === taskId) : undefined
  return { reason: task && task.status === 'running' ? 'check_in' : 'job_end', taskId, credits: null }
}

/** Fold one live WebSocket message into the cache. Returns whether *type* is one
 *  of this feature's messages. */
export function applyBackgroundTaskMessage(queryClient: QueryClient, type: string, data: unknown, rows: readonly ChatMessage[] = []): boolean {
  if (!MESSAGE_TYPES.has(type)) return false
  const d = (data && typeof data === 'object' ? data : {}) as Record<string, unknown>
  const slot = str(d.slot)
  if (!slot) return true
  const key = backgroundTasksKey(slot)
  if (type === 'background_wake_turn_end') {
    // The announced turn ended, on every path (also a queue hand-off that
    // sends no `chat_done`): the next turn is not the agent's.
    setWakeTurn(slot, null)
    return true
  }
  if (type === 'background_wake_turn') {
    // *rows*: the chat's transcript as the dashboard holds it now. The turn's
    // rows are the ones that come after, so no earlier row's state decides it.
    const stated = d.reason === 'check_in'
    setWakeTurn(slot, {
      origin: stated
        ? { reason: 'check_in', taskId: str(d.task_id), credits: null }
        : liveWakeOrigin(queryClient.getQueryData<BackgroundTaskList>(key), str(d.task_id)),
      stated,
      afterTs: rows.length ? rows[rows.length - 1].ts ?? null : null,
    })
    return true
  }
  const state = queryClient.getQueryState<BackgroundTaskList>(key)
  // No list yet, or a read in flight: a patch would be lost or overwritten,
  // so read again once that read settles. The read brings the change.
  // A cached list that says disabled is stale too: a new chat is read before
  // its session exists, and the gateway answers `enabled: false` until then.
  // A frame for the chat means its session now has background tasks.
  const unsettled = !state?.data || !state.data.enabled || state.fetchStatus === 'fetching'
  if (type === 'background_task_update') {
    const task = parseBackgroundTask(d.task)
    if (!task) return true
    if (unsettled) rereadAfterInFlight(queryClient, key)
    else queryClient.setQueryData<BackgroundTaskList>(key, old => withTaskUpdate(old, task))
  } else if (type === 'background_tasks_reset') {
    rereadAfterInFlight(queryClient, key)
  } else {
    const until = str(d.wake_paused_until)
    if (unsettled) rereadAfterInFlight(queryClient, key)
    else queryClient.setQueryData<BackgroundTaskList>(key, old => (old && old.enabled ? { ...old, wake_paused_until: until } : old))
  }
  return true
}

/** Refetch every open chat's list: live messages missed while the socket was
 *  down are not replayed. */
export function refetchAllBackgroundTasks(queryClient: QueryClient): void {
  // An announced wake turn may have ended while the socket was down, its
  // `background_wake_turn_end` lost with it. Drop every announcement: a wake
  // turn still running counts again once it replies, as on main.
  if (wakeTurns.size) { wakeTurns.clear(); for (const l of wakeTurnListeners) l() }
  // Each list waits out a read already on its way: that read may predate the
  // gap, and a refresh merged into it would bring nothing newer.
  for (const q of queryClient.getQueryCache().findAll({ queryKey: ['backgroundTasks'] })) {
    rereadAfterInFlight(queryClient, q.queryKey)
  }
}

/** The provider's client, else the app's own: every surface of this feature
 *  also renders in hosts and tests that mount no `QueryClientProvider`. */
export function useBgQueryClient(): QueryClient {
  return useContext(QueryClientContext) ?? appQueryClient
}


/** The chat's list while the feature is on for it, else null. */
export function useBackgroundTasks(slot: string | null | undefined): BackgroundTaskList | null {
  return useBackgroundTasksRead(slot).list
}

/** The list, and whether its read failed: a failed read is not a feature
 *  that is off, and the side panel says which it is. */
export function useBackgroundTasksRead(slot: string | null | undefined): { list: BackgroundTaskList | null; failed: boolean; refetch: () => void } {
  const client = useBgQueryClient()
  const { data, isError, refetch } = useQuery({
    queryKey: backgroundTasksKey(slot ?? ''),
    queryFn: async ({ signal }) => {
      try {
        return parseBackgroundTaskList(await api.backgroundTasks(slot as string, signal), slot as string)
      } catch (e) {
        // 404: a gateway without the route, or a chat it does not know yet.
        // Both mean off, not failed; a live frame for the chat reads again.
        if (e instanceof ApiError && e.status === 404) return parseBackgroundTaskList(null, slot as string)
        throw e
      }
    },
    enabled: !!slot,
    staleTime: Infinity,
    retry: false,
  }, client)
  return {
    list: data?.enabled ? data : null,
    failed: !!slot && isError,
    refetch: () => { void refetch() },
  }
}

/** The chat's list as the cache holds it, read without starting a read and
 *  without a `QueryClientProvider`: a tool row renders in hosts that mount
 *  none, where `useQuery` would throw. The dock beside the transcript, or
 *  the Bot page's header, is what reads the list. */
function useCachedBackgroundTasks(slot: string | null | undefined): BackgroundTaskList | null {
  const client = useBgQueryClient()
  const key = slot ?? ''
  const subscribe = useCallback((cb: () => void) => client.getQueryCache().subscribe(cb), [client])
  const data = useSyncExternalStore(subscribe, () => (key ? client.getQueryData<BackgroundTaskList>(backgroundTasksKey(key)) : undefined))
  return data?.enabled ? data : null
}

/** The task a tool row started, when the feature is on for its chat. */
export function useBackgroundTaskForToolCall(slot: string | null | undefined, toolCallId: string | null | undefined): { task: BackgroundTask | null; list: BackgroundTaskList | null } {
  const list = useCachedBackgroundTasks(slot)
  const task = list && toolCallId ? list.tasks.find(t => t.tool_call_id === toolCallId) ?? null : null
  return { task, list }
}

/** The output view's read: once a second while the view is mounted, and never
 *  after it unmounts (React Query drops the interval with the observer). */
export function useBackgroundTaskOutput(slot: string, task: BackgroundTask, open: boolean) {
  const client = useBgQueryClient()
  return useQuery({
    // The status is in the key, so the read after the task ends is a fresh one
    // and brings its last lines before the polling stops.
    queryKey: ['backgroundTaskOutput', slot, task.id, task.status],
    queryFn: async ({ signal }) => parseOutput(await api.backgroundTaskOutput(slot, task.id, 200, signal), task.id),
    enabled: open && task.can_read_output,
    refetchInterval: open && task.status === 'running' ? 1000 : false,
    refetchIntervalInBackground: false,
    gcTime: 0,
    retry: false,
    // Keep the lines on screen while the read after the task ends runs.
    placeholderData: keepPreviousData,
  }, client)
}

function parseOutput(raw: unknown, taskId: string): BackgroundTaskOutput {
  const r = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>
  const lines = Array.isArray(r.lines) ? r.lines.filter((l): l is string => typeof l === 'string') : []
  const gapAt = r.gap && typeof r.gap === 'object' ? int((r.gap as Record<string, unknown>).at) : null
  return {
    task_id: taskId,
    status: typeof r.status === 'string' && STATUSES.has(r.status) ? r.status as BackgroundTaskStatus : 'outcome_unknown',
    lines,
    gap: gapAt === null ? null : { at: gapAt },
  }
}

export const isTaskRunning = (t: BackgroundTask) => t.status === 'running'

/** A Claude Code task reports its start, and its end only sometimes: a running
 *  one is shown as launched, with no clock that claims it still runs. */
export const isEndUnknown = (t: BackgroundTask) => t.status === 'running' && t.backend === 'claude'
