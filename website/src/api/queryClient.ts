import { QueryCache, QueryClient, type Query } from '@tanstack/react-query'
import { isEdgeChallengeError, isPermissionRefusal } from './apiError'
import { edgeThrottleDelayMs } from './edgeThrottleRetry'
import { lateOutageFailure, sharedRetryDelayMs } from './transportHealth'
import { isInstancesDisabledError } from '../utils/instancesDisabled'
import { registerModuleStateReset } from '../lib/moduleStateReset'
import { paneReadsOffline } from '../lib/paneOffline'

/**
 * True when the error is an HTTP 429 (edge/proxy rate limit). When the
 * dashboard is served through a fronting proxy such as Builder Tunnels
 * (API Gateway), request bursts — e.g. opening the Settings→Usage page,
 * which fires several queries on top of the regular polling — can trip the
 * edge throttle and return 429 {"message":"Rate exceeded"} before the
 * request ever reaches the gateway. These are transient by definition, so
 * they get a longer, jittered retry ladder instead of surfacing an error
 * card after a single retry.
 *
 * Duck-typed on `.status` (set by api/client.ts ApiError) rather than an
 * `instanceof ApiError` check to avoid a queryClient ⇄ client import cycle
 * (client.ts imports this module for warm-path refresh recovery).
 */
export const isThrottleError = (error: unknown): boolean =>
  typeof error === 'object' && error !== null
  && (error as { status?: unknown }).status === 429

/** True when the failure is a deadline WE set (lib/withDeadline's reason). */
export const isDeadlineError = (error: unknown): boolean =>
  typeof error === 'object' && error !== null
  && (error as { name?: unknown }).name === 'TimeoutError'

/**
 * A deliberate cancellation rather than a failure: an unmount, a navigation, or
 * a react-query key that was superseded aborts the in-flight request on purpose.
 * `fetch` rejects such a request with an `AbortError` DOMException. Recording it
 * would evict a real report from the 20-deep ring for a request nobody was still
 * waiting on — so these are the one transport rejection the journal skips.
 *
 * A `withDeadline` expiry is NOT an abort in this sense: it aborts with a
 * `TimeoutError`-named reason (see lib/withDeadline), which `isDeadlineError`
 * recognises and which is a genuine failure worth keeping.
 */
export function isDeliberateAbort(error: unknown): boolean {
  if (isDeadlineError(error)) return false
  return typeof error === 'object' && error !== null
    && (error as { name?: unknown }).name === 'AbortError'
}

/**
 * Retry up to 4 times on 429 throttles; never retry a deadline we set ourselves;
 * keep the previous single retry otherwise.
 *
 * The deadline clause binds HERE rather than per query, for the same reason the
 * deadline itself binds inside `api.skills`: react-query dedupes on the key, so a
 * per-initiator rule is only as strong as the weakest initiator of a shared key.
 * Retrying a deadline also doubles the wait it exists to bound — a 15s bound
 * settles at ~31s once the single retry and its backoff are counted.
 */
export const retryPolicy = (failureCount: number, error: unknown): boolean =>
  // The gateway's session-expiry 403 is deliberately absent: there the one retry is
  // what makes a refreshed cookie recover invisibly. A permission refusal
  // (`owner_only`, `relay_apps_teammate`) is not that 403 and gives the same answer
  // on every ask, so it is never retried.
  isEdgeChallengeError(error) ? false
    : isPermissionRefusal(error) ? false
    : isDeadlineError(error) ? false
      : isThrottleError(error) ? failureCount < 4 : failureCount < 1

/**
 * What every observer of the `['instances']` key does while `/api/instances`
 * answers `instances_disabled`: no retry, and no re-read when the tab is shown
 * again. That 403 answers the same until the setting is written, and each ask
 * writes a denied row to the gateway's security event log. React Query treats
 * an errored read with no data as stale whatever `staleTime` says, so without
 * the focus rule its own `visibilitychange` listener re-asked on every return
 * to the tab. Set on the key prefix, not per `useQuery`: the key has many
 * observers, its sub-keys (`['instances', 'versions']` and the like) read the
 * same gated routes, and a rule only one observer carries is only as strong
 * as the weakest one. An observer's own option still wins over these.
 * The 60 s poll is the viewport's alone (`instancesPollInterval`), and a new
 * observer still asks on mount, so Settings opened after the feature was
 * turned on elsewhere reads the current answer.
 */
export const instancesQueryDefaults = {
  retry: (failureCount: number, error: unknown): boolean =>
    isInstancesDisabledError(error) ? false : retryPolicy(failureCount, error),
  refetchOnWindowFocus: (query: { state: { error?: unknown } }): boolean =>
    !isInstancesDisabledError(query.state.error),
}

/** A failure the gateway's own handler did not answer: a fetch rejection
 *  (`TypeError: Failed to fetch` -- a restart, a dropped forwarded link) or a
 *  fronting proxy's 502/504, plus the gateway's own "retry shortly" 503. */
export const isUnansweredRead = (error: unknown): boolean => {
  if (error instanceof TypeError) return true
  const status = typeof error === 'object' && error !== null ? (error as { status?: unknown }).status : undefined
  return status === 502 || status === 503 || status === 504
}

/**
 * `retryPolicy`, plus a short ladder for a read that never got the gateway's
 * answer (`isUnansweredRead`). One retry ~1s later still lands inside a
 * restart or a link blip; three (1s, 2s, 4s) ride it out before a read says it
 * failed. Opt-in per query, for page reads whose failure is a standing notice.
 */
export const retryThroughRestart = (failureCount: number, error: unknown): boolean =>
  isUnansweredRead(error) ? failureCount < 3 : retryPolicy(failureCount, error)

/** Retries for `readThroughRestart`: 1s, 2s, 4s, 8s, 16s, 30s, about a minute in
 *  all, which covers a boot whose session restore runs for tens of seconds. */
const READ_THROUGH_RESTART_RETRIES = 6

/**
 * Run a plain (non-react-query) read, retrying only while the gateway has not
 * answered it (`isUnansweredRead`): a restart, a dropped link, or the 503 a
 * route returns until its part of the gateway has finished booting. Any other
 * failure, and the last unanswered one, is thrown to the caller unchanged.
 */
export async function readThroughRestart<T>(read: () => Promise<T>): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    try {
      return await read()
    } catch (error) {
      if (attempt >= READ_THROUGH_RESTART_RETRIES || !isUnansweredRead(error)) throw error
      await new Promise(resolve => setTimeout(resolve, retryDelayPolicy(attempt, error)))
    }
  }
}

/**
 * `refetchInterval` for a read whose failure is a standing notice: re-read
 * every 30s while it is failed, never while it holds an answer. With the
 * socket still up no reconnect re-reads it, and an idle page fires nothing
 * else, so without this the notice outlived the blip that caused it.
 *
 * A permission refusal (`isPermissionRefusal`: a guest session asking for an
 * owner-only read) is never re-read. It gives the same answer every time, the
 * reader already shows it as "nothing here", and each ask writes another
 * denial row to the gateway's security event log.
 */
export const refetchWhileFailed = (query: { state: { status: string; error?: unknown } }): number | false =>
  query.state.status === 'error' && !isPermissionRefusal(query.state.error) ? 30_000 : false

/**
 * While the gateway is unreachable (api/transportHealth), a failure of that
 * outage waits for its one shared retry time, which honours `Retry-After`.
 * Otherwise: jittered exponential backoff for throttles (1s → 2s → 4s → 8s,
 * ±500ms so parallel queries don't re-burst in lockstep and re-trip the edge
 * limit); react-query's default curve for everything else.
 */
export const retryDelayPolicy = (attempt: number, error: unknown): number =>
  sharedRetryDelayMs(error)
    ?? (isThrottleError(error)
      ? edgeThrottleDelayMs(attempt)
      : Math.min(1_000 * 2 ** attempt, 30_000))

/**
 * A client carrying the dashboard's caching policy.
 *
 * A factory rather than a shared options object, because there is more than one
 * client: the dashboard's own singleton below, and one per external app, whose
 * cache is kept apart from this one. Both must run the same retry ladder and the
 * same staleness rule, and a factory is what makes that one decision in one
 * place instead of a literal to keep in sync. Fresh options per call, so no
 * client can reach another's through a mutated object.
 */
export function newQueryClient(): QueryClient {
  const readAgain = new WeakMap<Query<unknown, unknown, unknown>, number>()
  const client = new QueryClient({
    queryCache: new QueryCache({
      onError: (error, query) => {
        // Answered with the ended outage's refusal: read it again, once, and take
        // the error back first so nothing shows it meanwhile.
        const ended = lateOutageFailure(error)
        if (!ended || !query.isActive() || readAgain.get(query) === ended) return
        readAgain.set(query, ended)
        query.setState({ ...query.state, error: null, status: query.state.data === undefined ? 'pending' : 'success' })
        queueMicrotask(() => { query.fetch().catch(() => {}) })
      },
    }),
    defaultOptions: {
      queries: {
        retry: retryPolicy,
        retryDelay: retryDelayPolicy,
        // Infinity: queries never go stale on their own. Freshness is driven
        // exclusively by WebSocket push (invalidateQueries on server events).
        // This eliminates the focus-refetch storm (refetchOnWindowFocus only
        // fires on *stale* queries) without changing the safe default — the
        // option stays true, so any query that sets a finite staleTime will
        // still refetch on focus as React Query intends.
        staleTime: Infinity,
      },
      // An embedded pane offline refuses every write at the API client. With
      // the default 'online' mode a mutation would instead pause while the
      // browser is offline and run on reconnect with no new press.
      ...(paneReadsOffline() ? { mutations: { networkMode: 'always' as const } } : {}),
    },
  })
  client.setQueryDefaults(['instances'], instancesQueryDefaults)
  return client
}

/**
 * Single shared QueryClient instance. Exported so non-React modules (notably
 * api/client.ts's warm-path refresh recovery) can invalidate cached queries
 * such as ['auth-me'] without holding a React context handle. main.tsx passes
 * this same instance to QueryClientProvider, so useQueryClient() hits it too.
 *
 * Reachable from host code only. It is absent from the App Kit import map and
 * from every vendor stub, which is what `appQueryClient.ts` relies on: an
 * external app cannot import its way back to this cache.
 */
export const queryClient = newQueryClient()

/**
 * Clients the host's own recovery paths sweep besides the dashboard's.
 *
 * A session lapse breaks queries wherever they live, and an external app's
 * queries live on a client of that app's own (`app-sdk/appQueryClient.ts`). That
 * client is deliberately unreachable from an app bundle, and a module-level
 * export is how host code reaches it without the recovery path importing the app
 * layer: the app layer registers, the sweep iterates.
 *
 * A Set, so a client registered twice is swept once. Nothing unregisters: an app
 * client lives as long as the document, and so does this module.
 */
const registeredClients = new Set<QueryClient>()

/** Include this client in host-driven recovery sweeps. */
export function registerRecoverableQueryClient(client: QueryClient): void {
  registeredClients.add(client)
}

/** The dashboard's client, then every registered one, each listed once. */
export function recoverableQueryClients(): QueryClient[] {
  return [...new Set<QueryClient>([queryClient, ...registeredClients])]
}

/**
 * Apply one invalidation to every client in the document.
 *
 * For a host recovery rule that is about the state a query is IN rather than
 * about a key: which keys exist differs per client, so a predicate that names a
 * broken query has to run against each of them or it heals the dashboard and
 * leaves an app's panel in the error state the lapse put it in.
 *
 * Host to app only. An app still reaches nothing of the dashboard's: this is the
 * host refreshing an app's failed query, not an app touching a host key.
 */
export function invalidateAcrossQueryClients(
  filters: Parameters<QueryClient['invalidateQueries']>[0],
): void {
  for (const client of recoverableQueryClients()) void client.invalidateQueries(filters)
}

/**
 * After a sign-in recovers the session, refetch only the queries that failed and
 * never held data: the ones the lapse broke.
 *
 * `status === 'error'` alone is not enough. React Query KEEPS the last
 * successful `data` when a later refetch fails: measured against
 * `@tanstack/query-core`, a query that succeeds and then fails a refetch reports
 * `status: 'error'` with its `data` still defined and unchanged. Refetching one
 * of those re-delivers data to whatever watches it, and `McpOwnServerDialog`'s
 * effect refills its form from the saved setup on every change of that query's
 * data -- so an unsaved draft would be silently overwritten by the server's copy. A no-argument `invalidateQueries()` does that to every panel
 * at once, which is the wider version of the same bug. `data === undefined`
 * narrows it to queries that never carried a successful value, the only ones
 * with nothing to overwrite a draft with.
 */
export function refetchQueriesThatNeverLoaded(): void {
  invalidateAcrossQueryClients({
    // `meta.refetchAfterOutage` opts in a failed query whose data no draft is
    // built from (a sign-in poll stopped on a transport error mid-flow).
    predicate: (q) => q.state.status === 'error' && (q.state.data === undefined || q.meta?.refetchAfterOutage === true),
  })
}

type DefaultMemoryMode = 'persistent' | 'incognito' | 'temporary'
type DashboardConfigMemoryMode = { default_memory_mode?: unknown }

const DEFAULT_MEMORY_MODES: ReadonlySet<DefaultMemoryMode> = new Set([
  'persistent',
  'incognito',
  'temporary',
])
let pendingDefaultMemoryMode: { token: symbol; value: DefaultMemoryMode } | undefined
let defaultMemoryModeGeneration = 0
let defaultMemoryModeWriteTail: Promise<void> = Promise.resolve()

/** Test seam: no registered app client and no mode write in flight, as at load.
 *  The generation moves on rather than back to 0, so a read an earlier test left
 *  in flight still sees a change and retries. */
function __resetQueryClientStateForTests(): void {
  registeredClients.clear()
  pendingDefaultMemoryMode = undefined
  defaultMemoryModeGeneration += 1
  defaultMemoryModeWriteTail = Promise.resolve()
}
registerModuleStateReset(__resetQueryClientStateForTests)

function beginDefaultMemoryModeUpdate(value: DefaultMemoryMode): symbol {
  const token = Symbol('default-memory-mode-update')
  defaultMemoryModeGeneration += 1
  pendingDefaultMemoryMode = { token, value }
  return token
}

function finishDefaultMemoryModeUpdate(token: symbol): void {
  if (pendingDefaultMemoryMode?.token === token) pendingDefaultMemoryMode = undefined
}

/** Queue mode PUTs in selection order, even across Settings unmount/remount. */
export function serializeDefaultMemoryModeUpdate<T>(
  value: DefaultMemoryMode,
  write: () => Promise<T>,
): Promise<T> {
  const token = beginDefaultMemoryModeUpdate(value)
  const run = defaultMemoryModeWriteTail.then(write)
  defaultMemoryModeWriteTail = run.then(() => undefined, () => undefined)
  return run.finally(() => finishDefaultMemoryModeUpdate(token))
}

function currentPendingDefaultMemoryMode(): DefaultMemoryMode | undefined {
  return pendingDefaultMemoryMode?.value
}

function normalizeDefaultMemoryMode(value: unknown): DefaultMemoryMode {
  // Older backends omit the field and retain the historical Persistent default.
  if (value === undefined) return 'persistent'
  return DEFAULT_MEMORY_MODES.has(value as DefaultMemoryMode)
    ? value as DefaultMemoryMode
    : 'temporary'
}

/**
 * Resolve the mode for a new dashboard chat. A same-tab choice whose save is
 * still in flight wins. Otherwise verify the server: React Query caches are
 * process-local, so another tab or device can change this privacy boundary
 * without invalidating the cache in the process creating the next chat.
 * A response overlapping a mode write is stale by construction and is retried
 * once; repeated churn fails closed to Temporary.
 */
export async function resolveDefaultMemoryMode(
  load: () => Promise<DashboardConfigMemoryMode>,
): Promise<DefaultMemoryMode> {
  for (let attempt = 0; attempt < 2; attempt += 1) {
    const generation = defaultMemoryModeGeneration
    const pending = currentPendingDefaultMemoryMode()
    if (pending) return pending
    try {
      const loaded = await load()
      const latest = currentPendingDefaultMemoryMode()
      if (latest) return latest
      if (generation !== defaultMemoryModeGeneration) continue
      return normalizeDefaultMemoryMode(loaded.default_memory_mode)
    } catch {
      const latest = currentPendingDefaultMemoryMode()
      if (latest) return latest
      if (generation !== defaultMemoryModeGeneration) continue
      return 'temporary'
    }
  }
  return 'temporary'
}
