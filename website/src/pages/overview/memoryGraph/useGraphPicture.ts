/**
 * The Graph tab's picture of one store: painted at once from what was stored,
 * read again in the background every `REFRESH_EVERY_MS` or when the person asks,
 * and swapped in whole when that read is done. New memories do not start a read:
 * they show at the next one.
 *
 * Module state, so a return to the tab in the same page draws in its first frame:
 * per signed-in person and store, the last picture, the topics' names and the
 * titles read for views (memory only), and the one read in flight. The picture
 * itself is also kept in the browser's store (`pictureStore.ts`) for a reload.
 */
import { useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useReducer, useSyncExternalStore } from 'react'
import { api } from '../../../api/client'
import type { GraphNodeRow, GraphOverview } from '../../../api/client/memory'
import {
  applyDetails, barValue, namesFor, pictureOverview, readPicture, withoutDot,
  type Picture, type ReadProgress,
} from './graphPicture'
import { graphBuildSteps } from './graphBuildSteps'
import type { GraphLoadSteps } from './GraphLoading'
import { layoutBuild } from './nodeCache'
import { dropAllPictures, dropPicture, loadPicture, pictureKey, savePicture } from './pictureStore'

/** How often an open tab reads its store's picture again. A whole read of a
 *  25,000-memory store is about 1 MB and 2-3 s on a fast link, about 10 s at
 *  1 Mbit/s: every 10 minutes keeps a picture at most that old for about
 *  6 MB an hour of an open tab. */
export const REFRESH_EVERY_MS = 10 * 60_000

type Entry = { picture: Picture; names: Map<number, string> | null; details: Map<string, GraphNodeRow> }
/** `asked`: a person asked for this read (Refresh, Retry), so it shows its bar;
 *  a timed read over a drawn picture runs unseen. */
type Job = {
  progress: ReadProgress | null; bar: number | null; asked: boolean; reconcile: boolean; stop: AbortController
  /** The store's forget count when it started (`forgetCount`). */
  stamp: number
}
/** Give up every read in flight: what they would bring belongs to nobody now. */
const stopJobs = () => { for (const job of jobs.values()) job.stop.abort(); jobs.clear() }

const pictures = new Map<string, Entry>()
/** Per key, how many memories were forgotten on this page. Everything that can put
 *  a topic name, a title or a dot on the graph takes the count when it starts, and
 *  an answer that started under an older count is dropped whole and asked again
 *  (`startedBeforeForget`): it may still hold the forgotten memory or a name made
 *  of its words. */
const forgets = new Map<string, number>()
const forgetCount = (key: string) => forgets.get(key) ?? 0
/** The one check: an answer that started at `stamp` is from before a forget since. */
const startedBeforeForget = (key: string, stamp: number) => forgetCount(key) !== stamp
const jobs = new Map<string, Job>()
const failures = new Map<string, unknown>()
/** When a key's last read failed, on the hook's clock: the timer counts from it too. */
const failedAt = new Map<string, number>()
/** Keys whose browser store was looked at in this page. */
const looked = new Set<string>()
/** Keys whose topic names are being asked for: one overview at a time. */
const naming = new Set<string>()
/** One overview object per entry, so the tab's effects see a change only on a swap or new names. */
const overviews = new WeakMap<Entry, GraphOverview>()
/** The last overview handed out per key: a swap whose overview equals it keeps the
 *  same object (as React Query's structural sharing does), so nothing that keys on
 *  the topics redraws for a swap that moved no topic. */
const lastOverview = new Map<string, GraphOverview>()
const overviewOf = (key: string, e: Entry) => {
  let o = overviews.get(e)
  if (!o) {
    o = pictureOverview(e.picture, e.names)
    const last = lastOverview.get(key)
    if (last && JSON.stringify(last) === JSON.stringify(o)) o = last
    overviews.set(e, o)
    lastOverview.set(key, o)
  }
  return o
}
const listeners = new Set<() => void>()
const notify = () => { for (const l of listeners) l() }
/** The person the module state belongs to: another one clears it. */
let owner: string | null = null

/** Tests: forget every picture this page holds. */
export function __resetGraphPicturesForTests(): void {
  stopJobs(); pictures.clear(); failures.clear(); failedAt.clear(); looked.clear(); naming.clear(); lastOverview.clear(); forgets.clear(); owner = null
}

/** Tests: start the timed read of `store` now, as its timer would. */
export function __startTimedForTests(store: string, user: string): void {
  start(pictureKey(user, store), store, user, Date.now, false, true)
}

/** The signed-in person (`/api/auth/me`, read by the refresh scheduler), or
 *  undefined while that is not known: no answer yet, or one that names nobody
 *  (a 5xx, a refresh that failed). Not known is never "nobody": it drops
 *  nothing and starts no read. A sign-out for good drops the records in the
 *  scheduler (`dropAllPictures`), and a different person here (`forUser`). */
function useSignedInUser(): string | undefined {
  // Read from the query cache, with no observer of its own: an observer here would
  // set the shared ['auth-me'] query's options, and the refresh scheduler's
  // queryFn, which every invalidation reads, would be lost.
  const client = useQueryClient()
  const subscribe = useCallback((changed: () => void) => client.getQueryCache().subscribe(e => {
    if (e.query.queryKey[0] === 'auth-me') changed()
  }), [client])
  const read = () => client.getQueryData<{ user_id?: string } | null>(['auth-me'])?.user_id || undefined
  return useSyncExternalStore(subscribe, read, read)
}

function forUser(user: string): void {
  if (owner === user) return
  if (owner !== null) { stopJobs(); pictures.clear(); failures.clear(); failedAt.clear(); looked.clear(); naming.clear(); lastOverview.clear(); forgets.clear(); void dropAllPictures() }
  owner = user
}

/** Keep `picture` in the browser's store, unless another person signed in since it was read. */
const keep = (picture: Picture) => { if (picture.user === owner) void savePicture(picture) }

/** Start the read of `store`'s picture unless one runs; swapped in whole when done.
 *  A person's ask during a timed read makes that read show its bar, or, when
 *  they asked for a reconcile the timed read does not do, replaces it. */
function start(key: string, store: string, user: string, now: () => number, asked: boolean, reconcile = false): void {
  const running = jobs.get(key)
  if (running) {
    if (!asked || running.asked) return
    if (!reconcile || running.reconcile) { running.asked = true; notify(); return }
    running.stop.abort()
    jobs.delete(key)
  }
  const job: Job = { progress: null, bar: null, asked, reconcile, stop: new AbortController(), stamp: forgetCount(key) }
  jobs.set(key, job)
  // A failure stays until a read succeeds: the failed card keeps its Retry while it reads again.
  notify()
  readPicture(store, user, {
    now, reconcile, signal: job.stop.signal,
    onProgress: p => {
      job.progress = p
      const v = barValue(p)
      // One bar, never backwards.
      job.bar = v === null ? job.bar : Math.max(job.bar ?? 0, v)
      notify()
    },
  }).then(({ picture: read, overview, details }) => {
    if (jobs.get(key) !== job) return
    // A memory was forgotten while it ran: the whole answer goes, and the read starts again.
    if (startedBeforeForget(key, job.stamp)) { jobs.delete(key); start(key, store, user, now, job.asked, job.reconcile); return }
    const picture = read
    const old = pictures.get(key)
    // Titles and links read for views stay only while nothing a node page shows
    // could differ (same build and revision) and nobody asked for a fresh read:
    // after a Refresh or a moved revision only the current view is read again.
    const same = old && !job.asked && layoutBuild(old.picture.layout) === layoutBuild(picture.layout) && old.picture.revision === picture.revision
    const kept = same ? old.details : new Map<string, GraphNodeRow>()
    for (const row of details) kept.set(row.id, row)
    applyDetails(picture, kept.values())
    pictures.set(key, { picture, names: namesFor(picture, overview), details: kept })
    jobs.delete(key)
    failures.delete(key)
    failedAt.delete(key)
    looked.add(key)
    keep(picture)
    notify()
  }, (error: unknown) => {
    if (jobs.get(key) !== job) return
    jobs.delete(key)
    failures.set(key, error)
    failedAt.set(key, now())
    notify()
  })
}

/** The topics' names are never stored: one overview brings them for a kept
 *  picture. A picture of an older build has none to take, so it is read again. */
function askNames(key: string, store: string, user: string, now: () => number): void {
  const entry = pictures.get(key)
  if (!entry || entry.names || jobs.has(key) || naming.has(key)) return
  naming.add(key)
  const stamp = forgetCount(key)
  void api.memoryGraphOverview(store).finally(() => naming.delete(key)).then(o => {
    // Asked before a forget: these names may hold its words; ask again.
    if (startedBeforeForget(key, stamp)) { askNames(key, store, user, now); return }
    const e = pictures.get(key)
    // Module state, not a component's: a remount in between still takes the names.
    if (!e || e.picture !== entry.picture) return
    const names = namesFor(e.picture, o)
    if (names) { pictures.set(key, { ...e, names }); notify() } else if (o.status === 'ready') start(key, store, user, now, false)
  }, (error: unknown) => {
    // Asked before a forget: dropped whole, as an answer would be; asked again.
    if (startedBeforeForget(key, stamp)) { askNames(key, store, user, now); return }
    // The names stay missing, and the page says so with Retry (a read of the picture).
    failures.set(key, error)
    notify()
  })
}

export type GraphPicture = {
  /** The picture's overview (topic names from the network when they are in), or none yet. */
  overview: GraphOverview | undefined
  picture: Picture | null
  /** Titles, links and records read for views, by graph id (memory only). */
  details: Map<string, GraphNodeRow> | null
  /** A read a person asked for runs, or the first one with nothing to draw; a
   *  timed read over a drawn picture is not shown. */
  refreshing: boolean
  /** The one bar's value while a read runs (null: no number yet, the bar sweeps). */
  bar: number | null
  /** While a shown read waits for a layout build: the build's stages for under
   *  the bar. None while the tiles are read, and none for an unseen read. */
  steps: GraphLoadSteps | null
  /** The browser's store was not looked at yet, or the first read runs. */
  waiting: boolean
  /** Who is signed in, or what the browser's store holds, is not answered yet:
   *  nothing is known to be missing, so no loading card shows. */
  looking: boolean
  error: unknown
  /** Start a read now unless one runs; `reconcile` (a person's Refresh) asks the server to reconcile first. */
  refresh: (o?: { reconcile?: boolean }) => void
  /** A memory gone (forgotten here, or found gone): out of the picture at once. */
  forget: (id: string) => void
  /** A memory changed in the detail: every answer started before now may hold its
   *  old title, so it moves the same count as a forget (dropped and asked again). */
  edited: () => void
  /** Rows read for a view: their titles, links and records join the picture's dots,
   *  in place; true when any changed. `stamp` is `forgetStamp()` from when the read
   *  started: an answer from before a forget is not taken (null), and is asked again. */
  addDetails: (rows: GraphNodeRow[], stamp: number) => boolean | null
  /** The store's forget count now: an answer started now carries it. */
  forgetStamp: () => number
  /** The same count as a value: everything on screen worked out from the picture
   *  keys on it, and is worked out again when it moves (`useForgetDerived`). */
  forgets: number
  /** Whether an answer started at `stamp` is from before a forget since (then it is dropped whole). */
  startedBeforeForget: (stamp: number) => boolean
}

export function useGraphPicture(store: string, opts: { now?: () => number; every?: number } = {}): GraphPicture {
  const now = opts.now ?? Date.now
  const every = opts.every ?? REFRESH_EVERY_MS
  const signed = useSignedInUser()
  // Not known yet: nothing is looked at, read, stored or dropped until it is.
  const user = signed ?? ''
  if (signed !== undefined) forUser(signed)
  const key = pictureKey(user, store)
  const [, bump] = useReducer((n: number) => n + 1, 0)
  useEffect(() => { listeners.add(bump); return () => { listeners.delete(bump) } }, [])

  useEffect(() => {
    if (!user) return
    let live = true
    const afterLook = () => {
      if (!live) return
      const entry = pictures.get(key)
      // The first read: nobody pressed anything (its bar shows because nothing is drawn).
      if (!entry) { if (!failures.has(key)) start(key, store, user, now, false); return }
      askNames(key, store, user, now)
    }
    if (pictures.has(key) || looked.has(key)) { looked.add(key); afterLook() }
    else {
      const stamp = forgetCount(key)
      void loadPicture(user, store).then(p => {
        performance.mark('memory-graph:stored')
        looked.add(key)
        // Kept before a forget on this page: not drawn; a read brings the store as it is.
        if (p && !pictures.has(key) && !startedBeforeForget(key, stamp)) pictures.set(key, { picture: p, names: null, details: new Map() })
        notify()
        afterLook()
      }, () => { looked.add(key); afterLook() })
    }
    return () => { live = false }
  }, [key, store, user, now])

  const entry = pictures.get(key) ?? null
  const savedAt = entry?.picture.savedAt
  const failed = failedAt.get(key)
  // The timer: the next read is due `every` after the shown picture was read, or
  // after the last read failed (the picture stays; the timer keeps going). It asks
  // the server to reconcile, as Refresh does, so a write that bypassed the store's
  // stamps shows at the next timed read too.
  useEffect(() => {
    if (savedAt === undefined || !user) return
    const from = Math.max(savedAt, failed ?? -Infinity)
    const timer = window.setTimeout(() => start(key, store, user, now, false, true), Math.max(0, from + every - now()))
    return () => window.clearTimeout(timer)
  }, [key, store, user, now, every, savedAt, failed])

  const refresh = useCallback((o: { reconcile?: boolean } = {}) => { if (user) start(key, store, user, now, true, o.reconcile) }, [key, store, user, now])
  const edited = useCallback(() => {
    forgets.set(key, forgetCount(key) + 1)
    notify()
  }, [key])
  const forget = useCallback((id: string) => {
    // Every answer started before now is from before this forget, and what the
    // browser kept for this store may hold the memory: it goes.
    forgets.set(key, forgetCount(key) + 1)
    notify()
    if (user) void dropPicture(user, store)
    const e = pictures.get(key)
    if (!e) return
    const at = e.picture.ids.indexOf(id)
    const picture = withoutDot(e.picture, id)
    if (picture === e.picture) return
    e.details.delete(id)
    applyDetails(picture, e.details.values())
    // Its topic's name may carry its words: the topic goes unnamed until the next read,
    // as the server clears that name on a forget.
    let names = e.names
    if (names && names.has(e.picture.clusters[at])) { names = new Map(names); names.delete(e.picture.clusters[at]) }
    pictures.set(key, { ...e, picture, names })
    notify()
  }, [key, user, store])
  const addDetails = useCallback((rows: GraphNodeRow[], stamp: number): boolean | null => {
    if (startedBeforeForget(key, stamp)) return null
    const e = pictures.get(key)
    if (!e) return false
    for (const row of rows) e.details.set(row.id, row)
    return applyDetails(e.picture, rows)
  }, [key])

  const job = jobs.get(key)
  // Only a read a person asked for, or the first one with nothing to draw, is seen.
  const shown = !!job && (job.asked || !entry)
  return {
    overview: entry ? overviewOf(key, entry) : undefined,
    picture: entry?.picture ?? null,
    details: entry?.details ?? null,
    refreshing: shown,
    bar: shown ? job.bar : null,
    steps: shown ? graphBuildSteps(job.progress?.building ?? undefined) : null,
    waiting: !entry && (!looked.has(key) || !!job),
    looking: !entry && !job && !looked.has(key),
    error: failures.get(key) ?? null,
    refresh, forget, edited, addDetails,
    forgetStamp: () => forgetCount(key),
    forgets: forgetCount(key),
    startedBeforeForget: (stamp: number) => startedBeforeForget(key, stamp),
  }
}
