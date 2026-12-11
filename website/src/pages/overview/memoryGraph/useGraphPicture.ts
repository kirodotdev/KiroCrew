/**
 * The Graph tab's picture of one store: painted at once from what was stored,
 * read again once, in the background, when the tab is entered with a picture the
 * page has not read yet or one older than `REFRESH_EVERY_MS` (coming back to the
 * tab, which the page keeps mounted while hidden, is an entry: `shown`), and
 * whenever the person asks (Refresh); swapped in whole when that read is done.
 * Nothing else reads it again: while the tab stays shown, new memories, a newer
 * build, a search or a box count that names another build show at the next Refresh.
 *
 * Module state, so a return to the tab in the same page draws in its first frame:
 * per store, the last picture, the topics' names and the
 * titles read for views (memory only), and the one read in flight. The picture
 * itself is also kept in the browser's store (`pictureStore.ts`) for a reload.
 */
import { useCallback, useEffect, useReducer, useRef } from 'react'
import { api } from '../../../api/client'
import { ApiError } from '../../../api/apiError'
import type { GraphNodeRow, GraphOverview } from '../../../api/client/memory'
import type { GraphCatchUp } from '../../../api/client/memory'
import { fmtNumber } from '../../../i18n/format'
import { i18nT } from '../../../i18n/t'
import { registerModuleStateReset } from '../../../lib/moduleStateReset'
import {
  applyDetails, barValue, catchingUp, checkReply, namesFor, pictureOverview, readPicture, withoutDots,
  type Picture, type ReadProgress,
} from './graphPicture'
import { graphBuildSteps } from './graphBuildSteps'
import type { GraphLoadSteps } from './GraphLoading'
import { layoutBuild } from './nodeCache'
import { dropPicture, loadPicture, savePicture } from './pictureStore'

/** What is drawn for a store. Never changed in place: `commit` sets a new one.
 *  `token` is the gone check's `gone_at` the picture is current to (it moves on
 *  with each check, while the picture object stays). */
type Entry = Readonly<{ picture: Readonly<Picture>; names: ReadonlyMap<number, string> | null; details: ReadonlyMap<string, GraphNodeRow>; token: string }>
/** `asked`: a person asked for this read (Refresh, Retry), so it shows its bar;
 *  the read a page starts over a stored picture runs unseen. */
type Job = {
  progress: ReadProgress | null; bar: number | null; asked: boolean; reconcile: boolean; stop: AbortController
  /** The store's generation when it started (`generationOf`). */
  gen: number
  /** Its place among the reads started on this page (`readsStarted`): a gone mark
   *  made before it began is settled by its answer (`settleGone`). */
  seq: number
  /** The fresh read a drop started (`untrusted`): a failed check on its picture ends with the load error. */
  afterDrop?: boolean
}
/** Give up every read in flight (the tests). */
const stopJobs = () => { for (const job of jobs.values()) job.stop.abort(); jobs.clear() }

/** How old a kept picture may be when the tab is entered before it is read once
 *  again; while the tab stays open nothing reads it by itself. */
export const REFRESH_EVERY_MS = 10 * 60_000

const pictures = new Map<string, Entry>()
/** Per key, moved by everything after which an answer begun before may hold a
 *  memory that must not be drawn: a forget or an edit here, a memory a gone check
 *  names, a check that cannot answer, a refusal. Every writer takes it when it
 *  starts, and `commit` drops an answer begun under an older one. */
const generations = new Map<string, number>()
const generationOf = (key: string) => generations.get(key) ?? 0
const bumpGeneration = (key: string) => { generations.set(key, generationOf(key) + 1) }
/** How many reads were started on this page: a read's `seq`, and the mark a gone id carries. */
let readsStarted = 0
/** Per key, every memory known gone on this page (forgotten here, or named by a
 *  gone check, held by the picture or not), with how many reads had started when
 *  it was marked: no committed picture holds one. A read started after the mark
 *  settles it (`settleGone`): the server forgot the memory before that read began
 *  and answers only live memories, so an id it still returns was written again
 *  under the same key, and is drawn. */
const goneIds = new Map<string, Map<string, number>>()
const goneOf = (key: string) => { let g = goneIds.get(key); if (!g) { g = new Map(); goneIds.set(key, g) } return g }
const markGone = (key: string, ids: Iterable<string>) => { const g = goneOf(key); for (const id of ids) g.set(id, readsStarted) }
/** A read's answer settles every mark made before it began. */
const settleGone = (key: string, seq: number) => { const g = goneIds.get(key); if (g) for (const [id, at] of g) if (at < seq) g.delete(id) }
/** Keys whose picture came from the browser's store and has no answered check yet:
 *  drawn only, it answers no input (`answers`). */
const unchecked = new Set<string>()
/** Keys whose picture is the fresh read a drop started: a check on it that cannot
 *  answer ends with the load error and its Retry, not another read. */
const afterDrop = new Set<string>()
/** Keys whose fresh read after a failed check failed: no read starts until Retry. */
const heldFailed = new Set<string>()
/** Per key, how many times a drawn picture was kept as unchecked (`stopUntrusted`):
 *  the tab then keeps an opened detail only if the fresh picture holds its memory. */
const untrusts = new Map<string, number>()
const untrustCount = (key: string) => untrusts.get(key) ?? 0

/** The one writer of what is drawn. Drops an answer begun under an older
 *  generation (false), takes every memory known gone out of the picture, and sets it. */
function commit(key: string, gen: number, next: Entry): boolean {
  if (gen !== generationOf(key)) return false
  const gone = goneOf(key)
  let picture = next.picture as Picture
  let details = next.details
  if (gone.size) {
    const held = picture.ids.filter(id => gone.has(id))
    if (held.length) {
      picture = withoutDots(picture, new Set(held))
      const kept = new Map(details)
      for (const id of held) kept.delete(id)
      details = kept
    }
  }
  pictures.set(key, picture === next.picture && details === next.details ? next : { ...next, picture, details })
  return true
}

/** The one place a picture is dropped: what is drawn and stored goes, every read in
 *  flight stops, and every answer begun before is not taken (a new generation). */
function invalidate(key: string): void {
  bumpGeneration(key)
  drops.set(key, dropCount(key) + 1)
  jobs.get(key)?.stop.abort()
  jobs.delete(key)
  pictures.delete(key)
  unchecked.delete(key)
  afterDrop.delete(key)
  void dropPicture(key)
}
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
 *  While it runs the picture stays as drawn; when it ends at a new placement of
 *  the same build, one unseen read moves the picture to it (`noteCatchUp`). */
const catchups = new Map<string, GraphCatchUp>()
/** Stores whose catch-up ended while a read ran: read once more when it ends. */
const finalDue = new Set<string>()
/** The clock each store's hook reads by, for a read the hook did not start. */
const clocks = new Map<string, () => number>()
function followFinal(key: string): void {
  if (jobs.has(key)) { finalDue.add(key); return }
  start(key, clocks.get(key) ?? Date.now, false)
}
/** A read ended, either way: one the catch-up's end waited for runs now. */
function afterRead(key: string): void {
  if (finalDue.delete(key)) followFinal(key)
}
const CATCH_UP_POLL_MS = 1000
/** A catch-up nobody waits on that failed is the system's own work: the picture
 *  stays as drawn, with its age, and no notice shows. The page asks the overview
 *  again, quietly, at most CATCH_UP_TRIES times, CATCH_UP_RETRY_MS apart (the
 *  server runs a failed pass again on a request a minute or more later). */
const CATCH_UP_TRIES = 3
const CATCH_UP_RETRY_MS = 60_000
const catchUpRetries = new Map<string, { tries: number; timer: ReturnType<typeof setTimeout> | null }>()
function retryCatchUp(key: string): void {
  const r = catchUpRetries.get(key) ?? { tries: 0, timer: null }
  catchUpRetries.set(key, r)
  if (r.timer !== null || r.tries >= CATCH_UP_TRIES) return
  r.tries++
  r.timer = setTimeout(() => {
    r.timer = null
    if (!pictures.has(key)) return
    const gen = generationOf(key)
    void api.memoryGraphOverview(key).then(o => { if (gen === generationOf(key)) { noteCatchUp(key, o); notify() } }, () => {})
  }, CATCH_UP_RETRY_MS)
}
/** What an overview says about the catch-up: running, done, or failed (asked
 *  again quietly, `retryCatchUp`). */
function noteCatchUp(key: string, o: Parameters<typeof catchingUp>[0]): void {
  if (catchingUp(o)) { catchups.set(key, { ...o.catchup }); return }
  const ended = catchups.delete(key)
  // A catch-up the page saw running has ended: the drawn picture moves to the final
  // placement of its build by itself, with an unseen read (a newer build stays a
  // Refresh that is due). One read per store: if one runs, it is read after it ends.
  // The revision too: a read whose overview took its revision before the last batch
  // and its bounds after it drew that batch's placement without the dot it added,
  // so a final overview of the same placement at a later revision is read once more.
  const e = pictures.get(key)
  const reply = e && o?.status === 'ready' ? checkReply(e.picture.layout, [o.layout], o) : null
  const moved = !!reply && (!reply.placed || (typeof o?.revision === 'string' && o.revision !== e!.picture.revision))
  if (ended && moved && reply?.rows) followFinal(key)
  if (o?.status === 'ready' && o.catchup?.failed && pictures.has(key)) { retryCatchUp(key); return }
  const r = catchUpRetries.get(key)
  if (r?.timer) clearTimeout(r.timer)
  catchUpRetries.delete(key)
}

const countOf = (done: number, total: number) =>
  i18nT('pages.overview.memoryGraphTab.build_count', { done: fmtNumber(done), total: fmtNumber(total) })
/** The catch-up as one stage, `Placing N new memories` (N, the rows it places: "new"
 *  keeps it apart from the store's total on the same screen), or `Placing new
 *  memories` while the server has not counted them, never a wrong or zero number.
 *  `counted`: a read a person waits on (Refresh, a first open) also shows rows
 *  placed of N; the catch-up nobody asked for shows its words alone. */
function catchUpSteps(c: GraphCatchUp | null | undefined, counted: boolean): GraphLoadSteps | null {
  if (!c || c.failed) return null
  const known = typeof c.total === 'number' && c.total > 0
  // A waited read with nothing counted yet (Refresh waiting for its pass) shows its other stages.
  if (counted && !known) return null
  const label = known
    ? i18nT('pages.overview.memoryGraphTab.catch_up_placing', { count: c.total as number, formatted: fmtNumber(c.total as number) })
    : i18nT('pages.overview.memoryGraphTab.catch_up_placing_unknown')
  const count = counted && known && typeof c.done === 'number' ? countOf(Math.min(c.done, c.total as number), c.total as number) : undefined
  return {
    title: i18nT('pages.overview.memoryGraphTab.loading_graph_data'), current: label,
    stages: [{ id: 'catchup', label, state: 'current', ...(count ? { count } : {}) }],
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
/** Keys whose browser store was looked at in this page. */
const looked = new Set<string>()
/** Keys drawn from the browser's store and not read yet in this page: read once, unseen. */
const stale = new Set<string>()
/** Keys whose drawn picture is of an older build than a reply named: Refresh is
 *  shown as the primary action until a read lands. Kept per store, so a forget or
 *  a return to the tab keeps it. */
const due = new Set<string>()
/** A reply of `key`'s store named `layout`: when that is another build than the
 *  drawn picture's, Refresh is due. The one way every reply marks it. */
function noteLayout(key: string, layout: string | undefined): void {
  const e = pictures.get(key)
  if (e && !due.has(key) && checkReply(e.picture.layout, [layout], null).other !== undefined) { due.add(key); notify() }
}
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
  stopJobs(); checking.clear(); pictures.clear(); generations.clear(); goneIds.clear(); unchecked.clear(); afterDrop.clear(); heldFailed.clear(); untrusts.clear(); failures.clear(); namesFailures.clear(); looked.clear(); stale.clear(); due.clear(); naming.clear(); lastOverview.clear(); forgets.clear(); swaps.clear(); drops.clear(); catchups.clear(); finalDue.clear(); clocks.clear(); for (const r of catchUpRetries.values()) if (r.timer) clearTimeout(r.timer); catchUpRetries.clear()
}
registerModuleStateReset(__resetGraphPicturesForTests)

/** The server refused this store's graph (its owner gate answered 403; not a lapsed
 *  sign-in, which a refresh recovers): what this browser kept for the store is not
 *  drawn again and goes, and the refusal shows as a first read's failure does. A
 *  later session the server lets in reads it anew. */
const refused = (error: unknown) => error instanceof ApiError && error.status === 403 && !error.authRequired && !error.edgeChallenge
/** Per key, how many times the picture was dropped (a gone check that could not
 *  answer, a refusal): the tab's new-picture path runs on each, even when the next
 *  picture is swapped in before anything was drawn without one. */
const drops = new Map<string, number>()
const dropCount = (key: string) => drops.get(key) ?? 0
function dropRefused(store: string, error: unknown): void {
  // A read of this store still in flight was answered before the refusal: it ends
  // here, so its late answer cannot draw or store the picture again.
  invalidate(store)
  failures.set(store, error)
  notify()
}

/** Start the read of `store`'s picture unless one runs; swapped in whole when done.
 *  A person's ask during an unseen read makes that read show its bar, or, when
 *  they asked for a reconcile it does not do, replaces it. */
function start(store: string, now: () => number, asked: boolean, reconcile = false, fresh = false): void {
  const key = store
  const running = jobs.get(key)
  if (running) {
    if (!asked || running.asked) return
    if (!reconcile || running.reconcile) { running.asked = true; notify(); return }
    running.stop.abort()
    jobs.delete(key)
  }
  // A person's Retry or Refresh lifts the hold a failed fresh read left.
  if (asked) heldFailed.delete(key)
  const job: Job = { progress: null, bar: null, asked, reconcile, stop: new AbortController(), gen: generationOf(key), seq: ++readsStarted, afterDrop: fresh }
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
  }).then(({ picture: read, overview, details, gaveUp }) => {
    if (jobs.get(key) !== job) return
    // A memory was forgotten while it ran: the whole answer goes, and the read starts again.
    if (job.gen !== generationOf(key)) { jobs.delete(key); start(store, now, job.asked, job.reconcile, job.afterDrop); return }
    let picture = read
    const old = pictures.get(key)
    // A Refresh that stopped waiting for the server's catch-up read a layout that may
    // still lack what it asked for: the age stays the drawn picture's.
    if (gaveUp && old) picture = { ...picture, savedAt: old.picture.savedAt }
    // Titles and links read for views stay only while nothing a node page shows
    // could differ (same build and revision) and nobody asked for a fresh read:
    // after a Refresh or a moved revision only the current view is read again.
    const same = old && !job.asked && layoutBuild(old.picture.layout) === layoutBuild(picture.layout) && old.picture.revision === picture.revision
    const kept = new Map<string, GraphNodeRow>(same ? old.details : [])
    for (const row of details) kept.set(row.id, row)
    if (job.gen === generationOf(key)) settleGone(key, job.seq)
    // The names are the layout file's: an empty map is an answer, no topic has a name.
    commit(key, job.gen, { picture, names: namesFor(picture, overview), details: kept, token: picture.goneAt })
    const took = pictures.get(key)!
    applyDetails(took.picture as Picture, took.details.values())
    swaps.set(key, swapCount(key) + 1)
    unchecked.delete(key)
    if (job.afterDrop) afterDrop.add(key); else afterDrop.delete(key)
    jobs.delete(key)
    failures.delete(key)
    heldFailed.delete(key)
    namesFailures.delete(key)
    due.delete(key)
    looked.add(key)
    // A read that did not wait for the catch-up (a first open) shows it beside the age.
    noteCatchUp(key, overview)
    void savePicture(took.picture as Picture)
    notify()
    afterRead(key)
  }, (error: unknown) => {
    if (jobs.get(key) !== job) return
    jobs.delete(key)
    if (refused(error)) { finalDue.delete(key); dropRefused(store, error); return }
    if (job.afterDrop && pictures.has(key)) heldFailed.add(key)
    failures.set(key, error)
    notify()
    afterRead(key)
  })
}

/** The topics' names are never stored: one overview brings them for a kept
 *  picture. A picture of an older build has none to take, so it is read again. */
/** The failure a names read left on a store: a later names read that succeeds
 *  clears it, and only it (a failed picture read keeps its notice). */
const namesFailures = new Map<string, unknown>()

function askNames(store: string, now: () => number): void {
  const key = store
  const entry = pictures.get(key)
  if (!entry || entry.names || jobs.has(key) || naming.has(key)) return
  naming.add(key)
  const gen = generationOf(key)
  void api.memoryGraphOverview(store).finally(() => naming.delete(key)).then(o => {
    // Asked before a forget: these names may hold its words; ask again.
    if (gen !== generationOf(key)) { askNames(store, now); return }
    const e = pictures.get(key)
    // Module state, not a component's: a remount in between still takes the names.
    if (!e || e.picture !== entry.picture) return
    noteCatchUp(key, o)
    const names = namesFor(e.picture, o)
    if (names) {
      if (namesFailures.has(key) && failures.get(key) === namesFailures.get(key)) failures.delete(key)
      namesFailures.delete(key)
      commit(key, gen, { ...e, names }); notify()
    // A picture of an older build has none to take: it shows no names, and Refresh is due.
    } else if (o.status === 'ready') noteLayout(key, o.layout)
  }, (error: unknown) => {
    if (refused(error)) { dropRefused(store, error); return }
    // Asked before a forget: dropped whole, as an answer would be; asked again.
    if (gen !== generationOf(key)) { askNames(store, now); return }
    // Asked for a picture since replaced: the new one brought its own names.
    if (pictures.get(key)?.picture !== entry.picture) return
    // The names stay missing, and the page says so with Retry (a read of the picture).
    failures.set(key, error)
    namesFailures.set(key, error)
    notify()
  })
}

/** Memories gone (forgotten here or anywhere): out of the picture at once, in one
 *  pass however many, and every answer started before now is dropped whole and asked again. */
function forgetIn(store: string, ids: readonly string[]): void {
  if (!ids.length) return
  const key = store
  // What the browser kept for this store may hold them: it goes.
  forgets.set(key, forgetCount(key) + 1)
  bumpGeneration(key)
  markGone(key, ids)
  notify()
  void dropPicture(store)
  const e = pictures.get(key)
  if (!e) return
  const out = new Set(ids)
  const picture = withoutDots(e.picture as Picture, out)
  if (picture === e.picture) return
  const details = new Map(e.details)
  for (const id of out) details.delete(id)
  applyDetails(picture, details.values())
  // A topic's name may carry their words: each topic that held one goes unnamed
  // until the next read, as the server clears that name on a forget.
  let names = e.names
  if (names) {
    const topics = new Set<number>()
    e.picture.ids.forEach((id, i) => { if (out.has(id)) topics.add(e.picture.clusters[i]) })
    if ([...topics].some(t => names!.has(t))) { const n = new Map(names); for (const t of topics) n.delete(t); names = n }
  }
  commit(key, generationOf(key), { ...e, picture, names, details })
  notify()
}

/** Keys whose gone check is in flight: one at a time. */
const checking = new Set<string>()

/** The picture can no longer be trusted to hold no forgotten memory: it goes, here
 *  and in the browser's store, and a fresh read starts (its bar shows, since
 *  nothing is drawn). Only when that read fails too does the load error show,
 *  with its Retry. */
function untrusted(store: string, now: () => number, error: unknown): null {
  const running = jobs.get(store)
  const again = afterDrop.has(store)
  // The fresh read a failed check started began after that check: it is the read to
  // trust, so a later check that cannot answer (the poll) lets it run on.
  if (running?.afterDrop) return null
  // That fresh read failed: the load error and its Retry stand, and no read starts until Retry.
  if (heldFailed.has(store)) return null
  // The fresh read a drop started failed its own check: it goes, with the load error and Retry, no more reads.
  if (again) { invalidate(store); failures.set(store, error); notify(); return null }
  // A read begun before the check is not trusted either: it stops, and a fresh one starts,
  // as asked as the stopped one was.
  stopUntrusted(store)
  notify()
  start(store, now, running?.asked ?? false, running?.reconcile ?? false, true)
  return null
}

/** A drawn picture the server could not check: it stays drawn while a fresh read
 *  runs, and that read swaps in place. It goes back to what a stored copy is
 *  (`unchecked`): dots only, no titles, no topic names, no input, so a memory
 *  forgotten since shows no text and opens nothing. The stored copy goes; every
 *  answer begun before is not taken (a new generation), and the forget count
 *  moves, so everything worked out from the old titles is worked out again. */
function stopUntrusted(key: string): void {
  untrusts.set(key, untrustCount(key) + 1)
  forgets.set(key, forgetCount(key) + 1)
  bumpGeneration(key)
  jobs.get(key)?.stop.abort()
  jobs.delete(key)
  void dropPicture(key)
  const e = pictures.get(key)
  if (!e) return
  commit(key, generationOf(key), { ...e, names: null, details: new Map() })
  unchecked.add(key)
}

/** Ask which memories left the store's layout since the picture's token, wherever
 *  they were forgotten, and take each out at once. Gives the ids taken out, or
 *  null when the server could not say what left and the picture was dropped to
 *  read again: an answer that is not a ready overview with a gone list, or a token
 *  the server cannot answer (`gone: null`). A failed request is no answer: the
 *  picture stays as drawn and the next check asks again (undefined). A refusal
 *  ends as any refused read does. An answer for a picture since replaced is
 *  checked again for the new one at once. Undefined when nothing was asked: no
 *  picture, a check of it already in flight, or a picture from a gateway that
 *  sends no token (none ships with this page). */
async function checkGone(store: string, now: () => number): Promise<string[] | null | undefined> {
  const key = store
  const entry = pictures.get(key)
  if (!entry?.token || checking.has(key)) return undefined
  checking.add(key)
  const asked = entry.picture
  let o: GraphOverview
  try {
    o = await api.memoryGraphOverview(store, { goneSince: entry.token })
  } catch (error) {
    checking.delete(key)
    // Refused for this session: what was kept goes, as for any refused read.
    if (refused(error)) { dropRefused(store, error); return null }
    const e = pictures.get(key)
    // A failed request is not an answer: the picture stays as drawn, with no notice,
    // and the page's next check (`useGoneCheck`'s poll, or the next picture) asks again.
    return e && e.picture === asked ? undefined : checkGone(store, now)
  }
  checking.delete(key)
  const e = pictures.get(key)
  if (!e) return undefined
  // Another picture meanwhile (a read swapped one in, or a forget took a dot out):
  // check that one from its own token.
  if (e.picture !== asked) return checkGone(store, now)
  if (o?.status !== 'ready' || !Array.isArray(o.gone) || !o.gone.every(id => typeof id === 'string')) return untrusted(store, now, new Error(''))
  // Every id named joins the gone list, so neither a read begun before the check
  // nor the stored copy draws it. Only a memory the picture holds leaves it now: a
  // gone list also names memories the store forgot that the layout file still
  // holds, every check until the catch-up removes them.
  markGone(key, o.gone)
  const held = new Set(e.picture.ids)
  const out = o.gone.filter(id => held.has(id))
  forgetIn(store, out)
  const cur = pictures.get(key)
  if (cur && typeof o.gone_at === 'string' && o.gone_at) commit(key, generationOf(key), { ...cur, token: o.gone_at })
  // Answered: a stored copy now takes input, and a later failed check reads again.
  if (unchecked.delete(key)) performance.mark('memory-graph:answering')
  afterDrop.delete(key)
  notify()
  return out
}

export type GraphPicture = {
  /** The picture's overview (topic names from the network when they are in), or none yet. */
  overview: GraphOverview | undefined
  picture: Picture | null
  /** Titles, links and records read for views, by graph id (memory only), as committed
   *  now: `addDetails` swaps the map without a render, so a render's copy can be stale. */
  liveDetails: () => ReadonlyMap<string, GraphNodeRow> | null
  /** One memory's row read for a view, from what is committed now (not this render's). */
  detail: (id: string) => GraphNodeRow | undefined
  /** A read a person asked for runs, or the first one with nothing to draw; the
   *  read a page starts over a stored picture is not shown. */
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
  /** How many times the picture was dropped: the tab's new-picture path runs on each. */
  drops: number
  /** How many times a drawn picture was kept, unchecked, for a fresh read (a check that
   *  could not answer): an opened detail then stays only if the fresh picture holds it. */
  untrusts: number
  /** Moves with each picture a read swapped in or a drop: the gone check runs at once on each. */
  checks: number
  /** The picture to answer input from (hover, tap, keys): none while a stored copy
   *  waits for its first answered gone check, when it is drawn only. */
  answering: Picture | null
  /** Ask which memories left the store anywhere since the picture was read, and take
   *  them out (`checkGone`): their ids, null when the picture was dropped to read again. */
  checkGone: () => Promise<string[] | null | undefined>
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
  /** A reply named a newer build than the drawn picture: Refresh is due until a read lands. */
  due: boolean
  /** A reply named `layout`: Refresh is due when that is another build than the drawn one. */
  noteLayout: (layout: string | undefined) => void
}

/** The open rule's age bound: no read of this store runs, and the drawn picture is
 *  REFRESH_EVERY_MS old or more. Entering the tab and coming back to it both use it. */
function pastAge(key: string, entry: Entry, now: () => number): boolean {
  return !jobs.has(key) && now() - entry.picture.savedAt >= REFRESH_EVERY_MS
}

export function useGraphPicture(store: string, opts: { now?: () => number; shown?: boolean } = {}): GraphPicture {
  const now = opts.now ?? Date.now
  const tabShown = opts.shown ?? true
  const key = store
  clocks.set(key, now)
  const [, bump] = useReducer((n: number) => n + 1, 0)
  useEffect(() => { listeners.add(bump); return () => { listeners.delete(bump) } }, [])

  useEffect(() => {
    let live = true
    const afterLook = () => {
      if (!live) return
      const entry = pictures.get(key)
      // The first read: nobody pressed anything (its bar shows because nothing is drawn).
      if (!entry) { if (!failures.has(key)) start(store, now, false); return }
      // Entering the tab: a picture drawn from the browser's store and not read in
      // this page yet, or one older than REFRESH_EVERY_MS, is read once, unseen:
      // the one swap an open makes. After it, only Refresh reads.
      const first = stale.has(key) && !jobs.has(key)
      const old = !first && pastAge(key, entry, now)
      askNames(store, now)
      // Once, whatever it brings: a failed one leaves the picture and its error, as any read does.
      if (first) { stale.delete(key); start(store, now, false) }
      // As Refresh does, and as the tab's timer did on entering it: reconciled first.
      else if (old) start(store, now, false, true)
    }
    if (pictures.has(key) || looked.has(key)) { looked.add(key); afterLook() }
    else {
      const gen = generationOf(key)
      void loadPicture(store).then(p => {
        performance.mark('memory-graph:stored')
        looked.add(key)
        // Kept before a forget on this page: not drawn; a read brings the store as it is.
        if (p && !pictures.has(key) && commit(key, gen, { picture: p, names: null, details: new Map(), token: p.goneAt })) { unchecked.add(key); stale.add(key) }
        notify()
        afterLook()
      }, () => { looked.add(key); afterLook() })
    }
    return () => { live = false }
  }, [key, store, now])

  // Coming back to the tab (the page kept it mounted, hidden) is an open: the same
  // age bound, the same one read, reconciled first. Nothing runs while it is hidden,
  // and a return within the bound reads nothing.
  const wasShown = useRef(tabShown)
  useEffect(() => {
    const back = tabShown && !wasShown.current
    wasShown.current = tabShown
    const e = pictures.get(key)
    if (back && e && pastAge(key, e, now)) start(store, now, false, true)
  }, [tabShown, key, store, now])

  const entry = pictures.get(key) ?? null

  // While the server catches the layout up, its counts are asked for again each
  // second (a plain overview, which starts no read); the picture stays as drawn.
  const catching = catchups.get(key)
  useEffect(() => {
    if (!catching) return
    let live = true
    const timer = window.setTimeout(() => {
      const gen = generationOf(key)
      // A poll asks the server for no catch-up of its own (`poll`).
      void api.memoryGraphOverview(store, { poll: true }).then(o => {
        if (!live || catchups.get(key) !== catching) return
        // Asked before a forget: its names may hold the forgotten words; poll again.
        if (gen !== generationOf(key)) { catchups.set(key, { ...catching }); notify(); return }
        noteCatchUp(key, o)
        // The names come from the layout file; a poll brings the file's current ones.
        const e = pictures.get(key)
        const names = e ? namesFor(e.picture, o) : null
        if (e && names) commit(key, gen, { ...e, names })
        else if (o.status === 'ready') noteLayout(key, o.layout)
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
    bumpGeneration(key)
    notify()
  }, [key])
  const forget = useCallback((id: string) => { forgetIn(store, [id]) }, [store])
  const gone = useCallback(() => checkGone(store, now), [store, now])
  const noteReply = useCallback((layout: string | undefined) => noteLayout(key, layout), [key])
  const addDetails = useCallback((rows: GraphNodeRow[], stamp: number, swap: number): boolean | null => {
    if (startedBeforeForget(key, stamp)) return null
    // Read for a picture since replaced (a Refresh): its titles may be older than the new one's.
    if (swapCount(key) !== swap) return null
    const e = pictures.get(key)
    if (!e) return false
    const details = new Map(e.details)
    for (const row of rows) details.set(row.id, row)
    commit(key, generationOf(key), { ...e, details })
    return applyDetails(e.picture as Picture, rows)
  }, [key])

  const job = jobs.get(key)
  // Only a read a person asked for, or the first one with nothing to draw, is seen.
  const shown = !!job && (job.asked || !entry)
  // A catch-up nobody waits on (over a drawn picture, or under an unseen read)
  // shows its words beside the age, with no bar and no count.
  const quiet = !shown && entry ? (job?.progress?.catchup ?? catching) : undefined
  const quietSteps = catchUpSteps(quiet, false)
  return {
    overview: entry ? overviewOf(key, entry) : undefined,
    picture: entry?.picture ?? null,
    liveDetails: () => pictures.get(key)?.details ?? null,
    detail: (id: string) => pictures.get(key)?.details.get(id),
    refreshing: shown,
    // A catch-up nobody asked for has no bar: its passes are not a progress the person waits on.
    bar: shown ? job.bar : null,
    // A shown read's one stage at a time: the build's stages, the catch-up it
    // waits for, then the memories it reads.
    steps: shown
      ? graphBuildSteps(job.progress?.building ?? undefined) ?? catchUpSteps(job.progress?.catchup, true) ?? readingSteps(job.progress)
      : quietSteps,
    waiting: !entry && (!looked.has(key) || !!job),
    looking: !entry && !job && !looked.has(key),
    error: failures.get(key) ?? null,
    refresh, forget, checkGone: gone, edited, addDetails, drops: dropCount(key), untrusts: untrustCount(key),
    checks: swapCount(key) + dropCount(key),
    answering: entry && !unchecked.has(key) ? entry.picture as Picture : null,
    forgetStamp: () => forgetCount(key),
    swapStamp: () => swapCount(key),
    forgets: forgetCount(key),
    startedBeforeForget: (stamp: number) => startedBeforeForget(key, stamp),
    due: due.has(key), noteLayout: noteReply,
  }
}
