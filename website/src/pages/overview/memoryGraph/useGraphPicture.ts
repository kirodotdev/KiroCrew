/**
 * The Graph tab's picture of one store: painted at once from what was stored,
 * read again in the background every `REFRESH_EVERY_MS` or when the person asks,
 * and swapped in whole when that read is done. New memories do not start a read:
 * they show at the next one.
 *
 * Module state, so a return to the tab in the same page draws in its first frame:
 * per store, the last picture, the topics' names and the
 * titles read for views (memory only), and the one read in flight. The picture
 * itself is also kept in the browser's store (`pictureStore.ts`) for a reload.
 */
import { useCallback, useEffect, useReducer } from 'react'
import { api } from '../../../api/client'
import { ApiError } from '../../../api/apiError'
import type { GraphNodeRow, GraphOverview } from '../../../api/client/memory'
import type { GraphCatchUp } from '../../../api/client/memory'
import { fmtNumber } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import {
  CatchUpFailed, applyDetails, barValue, catchingUp, namesFor, pictureOverview, readPicture, withoutDot,
  type Picture, type ReadProgress,
} from './graphPicture'
import { graphBuildSteps } from './graphBuildSteps'
import type { GraphLoadSteps } from './GraphLoading'
import { layoutBuild } from './nodeCache'
import { dropPicture, loadPicture, savePicture } from './pictureStore'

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
/** Give up every read in flight (the tests). */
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
/** Per key, how many reads swapped in a new picture: a title read for the one
 *  before (it may be older than the new one's) is not taken. */
const swaps = new Map<string, number>()
const swapCount = (key: string) => swaps.get(key) ?? 0
const jobs = new Map<string, Job>()
/** The server's catch-up of a key's layout, while the last overview seen reports
 *  one running: shown beside the age, and asked again every `CATCH_UP_POLL_MS`.
 *  It never changes the picture: new places show at the next Refresh or open. */
const catchups = new Map<string, GraphCatchUp>()
const CATCH_UP_POLL_MS = 1000
/** What an overview says about the catch-up: running, done, or failed (the
 *  failure notice over the picture, with Retry). */
function noteCatchUp(key: string, o: Parameters<typeof catchingUp>[0]): void {
  if (catchingUp(o)) { catchups.set(key, { ...o.catchup }); return }
  catchups.delete(key)
  if (o?.status === 'ready' && o.catchup?.failed && pictures.has(key)) failures.set(key, new CatchUpFailed())
}

const countOf = (done: number, total: number) =>
  i18nT('pages.overview.memoryGraphTab.build_count', { done: fmtNumber(done), total: fmtNumber(total) })
/** The catch-up as one stage: `Laying out N memories` (the rows it places) and
 *  rows placed of them. None until the server has counted them, or with none. */
function catchUpSteps(c: GraphCatchUp | null | undefined): GraphLoadSteps | null {
  if (!c || typeof c.total !== 'number' || c.total <= 0 || typeof c.done !== 'number') return null
  const label = i18nT('pages.overview.memoryGraphTab.build_title', { count: c.total, formatted: fmtNumber(c.total) })
  return {
    title: i18nT('pages.overview.memoryGraphTab.loading_graph_data'), current: label,
    stages: [{ id: 'catchup', label, state: 'current', count: countOf(Math.min(c.done, c.total), c.total) }],
  }
}
/** The tiles' read as one stage: `Reading memories`, memories read of the store's total. */
function readingSteps(p: ReadProgress | null): GraphLoadSteps | null {
  if (!p || typeof p.read !== 'number' || !p.of) return null
  const label = i18nT('pages.overview.memoryGraphTab.build_phase_read')
  return {
    title: i18nT('pages.overview.memoryGraphTab.loading_graph_data'), current: label,
    stages: [{ id: 'read', label, state: 'current', count: countOf(p.read, p.of) }],
  }
}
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

/** Tests: forget every picture this page holds. */
export function __resetGraphPicturesForTests(): void {
  stopJobs(); pictures.clear(); failures.clear(); failedAt.clear(); looked.clear(); naming.clear(); lastOverview.clear(); forgets.clear(); swaps.clear(); catchups.clear()
}

/** The server refused this store's graph (its owner gate answered 403; not a lapsed
 *  sign-in, which a refresh recovers): what this browser kept for the store is not
 *  drawn again and goes, and the refusal shows as a first read's failure does. A
 *  later session the server lets in reads it anew. */
const refused = (error: unknown) => error instanceof ApiError && error.status === 403 && !error.authRequired && !error.edgeChallenge
function dropRefused(store: string, error: unknown): void {
  // A read of this store still in flight was answered before the refusal: it ends
  // here, so its late answer cannot draw or store the picture again.
  jobs.get(store)?.stop.abort()
  jobs.delete(store)
  pictures.delete(store)
  void dropPicture(store)
  failures.set(store, error)
  notify()
}

/** Tests: start the timed read of `store` now, as its timer would. */
export function __startTimedForTests(store: string): void {
  start(store, Date.now, false, true)
}

/** Start the read of `store`'s picture unless one runs; swapped in whole when done.
 *  A person's ask during a timed read makes that read show its bar, or, when
 *  they asked for a reconcile the timed read does not do, replaces it. */
function start(store: string, now: () => number, asked: boolean, reconcile = false): void {
  const key = store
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
  readPicture(store, {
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
    if (startedBeforeForget(key, job.stamp)) { jobs.delete(key); start(store, now, job.asked, job.reconcile); return }
    const picture = read
    const old = pictures.get(key)
    // Titles and links read for views stay only while nothing a node page shows
    // could differ (same build and revision) and nobody asked for a fresh read:
    // after a Refresh or a moved revision only the current view is read again.
    const same = old && !job.asked && layoutBuild(old.picture.layout) === layoutBuild(picture.layout) && old.picture.revision === picture.revision
    const kept = same ? old.details : new Map<string, GraphNodeRow>()
    for (const row of details) kept.set(row.id, row)
    applyDetails(picture, kept.values())
    // The names are the layout file's: an empty map is an answer, no topic has a name.
    pictures.set(key, { picture, names: namesFor(picture, overview), details: kept })
    swaps.set(key, swapCount(key) + 1)
    jobs.delete(key)
    failures.delete(key)
    failedAt.delete(key)
    looked.add(key)
    // A read that did not wait for the catch-up (a first open) shows it beside the age.
    noteCatchUp(key, overview)
    void savePicture(picture)
    notify()
  }, (error: unknown) => {
    if (jobs.get(key) !== job) return
    jobs.delete(key)
    if (refused(error)) { dropRefused(store, error); return }
    failures.set(key, error)
    failedAt.set(key, now())
    notify()
  })
}

/** The topics' names are never stored: one overview brings them for a kept
 *  picture. A picture of an older build has none to take, so it is read again. */
function askNames(store: string, now: () => number): void {
  const key = store
  const entry = pictures.get(key)
  if (!entry || entry.names || jobs.has(key) || naming.has(key)) return
  naming.add(key)
  const stamp = forgetCount(key)
  void api.memoryGraphOverview(store).finally(() => naming.delete(key)).then(o => {
    // Asked before a forget: these names may hold its words; ask again.
    if (startedBeforeForget(key, stamp)) { askNames(store, now); return }
    const e = pictures.get(key)
    // Module state, not a component's: a remount in between still takes the names.
    if (!e || e.picture !== entry.picture) return
    noteCatchUp(key, o)
    const names = namesFor(e.picture, o)
    if (names) { pictures.set(key, { ...e, names }); notify() } else if (o.status === 'ready') start(store, now, false)
  }, (error: unknown) => {
    if (refused(error)) { dropRefused(store, error); return }
    // Asked before a forget: dropped whole, as an answer would be; asked again.
    if (startedBeforeForget(key, stamp)) { askNames(store, now); return }
    // Asked for a picture since replaced: the new one brought its own names.
    if (pictures.get(key)?.picture !== entry.picture) return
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
  /** The stage under the bar: while a shown read waits for a layout build, the
   *  build's stages; while it waits for the server's catch-up, that one with its
   *  rows placed of rows to place; while it reads the tiles, `Reading memories`
   *  with memories read of the total. With no shown read, a catch-up the server
   *  runs over the drawn picture (the bar then is its share). */
  steps: GraphLoadSteps | null
  /** The browser's store was not looked at yet, or the first read runs. */
  waiting: boolean
  /** What the browser's store holds is not answered yet: nothing is known to be
   *  missing, so no loading card shows. */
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
   *  in place; true when any changed. `stamp` is `forgetStamp()` and `swap`
   *  `swapStamp()`, both from when the read started: an answer from before a forget,
   *  or for a picture since replaced, is not taken (null), and is asked again. */
  addDetails: (rows: GraphNodeRow[], stamp: number, swap: number) => boolean | null
  /** The store's forget count now: an answer started now carries it. */
  forgetStamp: () => number
  /** How many reads swapped in a new picture of the store, now. */
  swapStamp: () => number
  /** The same count as a value: everything on screen worked out from the picture
   *  keys on it, and is worked out again when it moves (`useForgetDerived`). */
  forgets: number
  /** Whether an answer started at `stamp` is from before a forget since (then it is dropped whole). */
  startedBeforeForget: (stamp: number) => boolean
}

export function useGraphPicture(store: string, opts: { now?: () => number; every?: number } = {}): GraphPicture {
  const now = opts.now ?? Date.now
  const every = opts.every ?? REFRESH_EVERY_MS
  const key = store
  const [, bump] = useReducer((n: number) => n + 1, 0)
  useEffect(() => { listeners.add(bump); return () => { listeners.delete(bump) } }, [])

  useEffect(() => {
    let live = true
    const afterLook = () => {
      if (!live) return
      const entry = pictures.get(key)
      // The first read: nobody pressed anything (its bar shows because nothing is drawn).
      if (!entry) { if (!failures.has(key)) start(store, now, false); return }
      askNames(store, now)
    }
    if (pictures.has(key) || looked.has(key)) { looked.add(key); afterLook() }
    else {
      const stamp = forgetCount(key)
      void loadPicture(store).then(p => {
        performance.mark('memory-graph:stored')
        looked.add(key)
        // Kept before a forget on this page: not drawn; a read brings the store as it is.
        if (p && !pictures.has(key) && !startedBeforeForget(key, stamp)) pictures.set(key, { picture: p, names: null, details: new Map() })
        notify()
        afterLook()
      }, () => { looked.add(key); afterLook() })
    }
    return () => { live = false }
  }, [key, store, now])

  const entry = pictures.get(key) ?? null
  const savedAt = entry?.picture.savedAt
  const failed = failedAt.get(key)
  // The timer: the next read is due `every` after the shown picture was read, or
  // after the last read failed (the picture stays; the timer keeps going). It asks
  // the server to reconcile, as Refresh does, so a write that bypassed the store's
  // stamps shows at the next timed read too.
  useEffect(() => {
    if (savedAt === undefined) return
    const from = Math.max(savedAt, failed ?? -Infinity)
    const timer = window.setTimeout(() => start(store, now, false, true), Math.max(0, from + every - now()))
    return () => window.clearTimeout(timer)
  }, [store, now, every, savedAt, failed])

  // While the server catches the layout up, its counts are asked for again each
  // second (a plain overview, which starts no read); the picture stays as drawn.
  const catching = catchups.get(key)
  useEffect(() => {
    if (!catching) return
    let live = true
    const timer = window.setTimeout(() => {
      const stamp = forgetCount(key)
      // A poll asks the server for no catch-up of its own (`poll`).
      void api.memoryGraphOverview(store, { poll: true }).then(o => {
        if (!live || catchups.get(key) !== catching) return
        // Asked before a forget: its names may hold the forgotten words; poll again.
        if (startedBeforeForget(key, stamp)) { catchups.set(key, { ...catching }); notify(); return }
        noteCatchUp(key, o)
        // The names come from the layout file; a poll brings the file's current ones.
        const e = pictures.get(key)
        const names = e ? namesFor(e.picture, o) : null
        if (e && names) pictures.set(key, { ...e, names })
        notify()
      }, (error: unknown) => {
        if (!live || catchups.get(key) !== catching) return
        // Refused for this session (the owner gate): no more polls, and what was kept goes.
        if (refused(error)) { catchups.delete(key); dropRefused(store, error); return }
        // The graph cannot be served here (503): no more polls; the failure
        // notice the page already has shows it.
        if (error instanceof ApiError && error.status === 503) {
          catchups.delete(key)
          if (pictures.has(key)) failures.set(key, error)
          notify()
          return
        }
        // Any other failed poll is asked again: a new object for the same counts
        // runs this effect once more, so the line never stays after the work ended.
        catchups.set(key, { ...catching })
        notify()
      })
    }, CATCH_UP_POLL_MS)
    return () => { live = false; window.clearTimeout(timer) }
  }, [key, store, catching])

  const refresh = useCallback((o: { reconcile?: boolean } = {}) => { start(store, now, true, o.reconcile) }, [store, now])
  const edited = useCallback(() => {
    forgets.set(key, forgetCount(key) + 1)
    notify()
  }, [key])
  const forget = useCallback((id: string) => {
    // Every answer started before now is from before this forget, and what the
    // browser kept for this store may hold the memory: it goes.
    forgets.set(key, forgetCount(key) + 1)
    notify()
    void dropPicture(store)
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
  }, [key, store])
  const addDetails = useCallback((rows: GraphNodeRow[], stamp: number, swap: number): boolean | null => {
    if (startedBeforeForget(key, stamp)) return null
    // Read for a picture since replaced (a Refresh): its titles may be older than the new one's.
    if (swapCount(key) !== swap) return null
    const e = pictures.get(key)
    if (!e) return false
    for (const row of rows) e.details.set(row.id, row)
    return applyDetails(e.picture, rows)
  }, [key])

  const job = jobs.get(key)
  // Only a read a person asked for, or the first one with nothing to draw, is seen.
  const shown = !!job && (job.asked || !entry)
  // A catch-up nobody waits on (over a drawn picture, or under an unseen timed
  // read) shows beside the age as its own bar and counts.
  const quiet = !shown && entry ? (job?.progress?.catchup ?? catching) : undefined
  const quietSteps = catchUpSteps(quiet)
  return {
    overview: entry ? overviewOf(key, entry) : undefined,
    picture: entry?.picture ?? null,
    details: entry?.details ?? null,
    refreshing: shown,
    bar: shown ? job.bar : quietSteps && quiet?.total ? Math.min((quiet.done ?? 0) / quiet.total, 1) : null,
    // A shown read's one stage at a time: the build's stages, the catch-up it
    // waits for, then the memories it reads.
    steps: shown
      ? graphBuildSteps(job.progress?.building ?? undefined) ?? catchUpSteps(job.progress?.catchup) ?? readingSteps(job.progress)
      : quietSteps,
    waiting: !entry && (!looked.has(key) || !!job),
    looking: !entry && !job && !looked.has(key),
    error: failures.get(key) ?? null,
    refresh, forget, edited, addDetails,
    forgetStamp: () => forgetCount(key),
    swapStamp: () => swapCount(key),
    forgets: forgetCount(key),
    startedBeforeForget: (stamp: number) => startedBeforeForget(key, stamp),
  }
}
