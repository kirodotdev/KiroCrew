/**
 * The memory graph's picture: every dot of a store, read whole in one pass of
 * dots pages (`fields=dots`), kept in the browser (`pictureStore.ts`) and swapped
 * in whole when a newer one is read (`useGraphPicture.ts`).
 *
 * A picture holds no memory text. Per dot: its graph id, kind, place, topic and
 * weight. Per topic: its id, place, radius and count; its name comes from the
 * overview each time and is never stored. A memory's title, links and record are
 * read from the network for the view that needs them (`readDetails`).
 *
 * Places are the server's, in the frame of the layout's last full build. Each
 * topic's disc is drawn shifted (`shifts`, worked out by `discShifts` once per
 * read, kept with the picture), so a disc that grew since its build never covers
 * a neighbour: a dot is drawn at its place plus its disc's shift. What starts from
 * a region on screen asks the server by disc, each disc's box moved back into
 * the build's frame (`discBoxes`); a tap and the read of one dot use its own place.
 */
import { api } from '../../../api/client'
import { i18nT } from '../../../i18n/t'
import type { GraphBbox, GraphCatchUp, GraphCluster, GraphDiscBox, GraphDotRow, GraphKind, GraphNodeRow, GraphOverview } from '../../../api/client/memory'
import { PAGE_ROWS, gridStep, layoutBuild, sameBuild, tilesFor } from './nodeCache'
import { discShifts, touching } from './discPack'

/** 5: each topic's shift is kept with the picture; 4: the overview's gone token
 *  is kept; 3: a record names no person (version 2 did); 2: ids are the server's
 *  opaque digests (a version-1 record held fact keys). An older record is dropped. */
export const PICTURE_VERSION = 5
/** The server's graph id (`memory_graph_layout_api._graph_id`): a keyed digest, no text. */
const OPAQUE_ID = /^m[0-9a-f]{16}$/
/** Most rows a stored record may hold: far past any store the graph draws. */
const MAX_ROWS = 1_000_000
const KINDS: GraphKind[] = ['episode', 'fact', 'lesson']
const RECORD_KIND = { episode: 'episode', fact: 'fact', lesson: 'directive' } as const
/** Tile reads in flight at once, as the tab read them. */
const LANES = 4
/** Seconds between two overview asks while the server builds the layout. */
const BUILD_POLL_MS = 1000
/** The longest a forced read (Refresh) waits for the server's
 *  catch-up pass that covers it, before it reads the layout as it is (and says
 *  so in the console). The one bound on Refresh's wait. */
export const REFRESH_WAIT_MS = 60_000

/** A topic as stored: no name. */
export type PictureTopic = { id: number; x: number; y: number; r: number; count: number }
export type Picture = {
  v: typeof PICTURE_VERSION
  store: string
  /** When the read that made it finished (ms since the epoch). */
  savedAt: number
  layout: string
  revision: string
  /** The overview's `gone_at` the picture is current to: the next check names
   *  every memory that left since (`gone_since`). Empty from an older gateway. */
  goneAt: string
  bounds: GraphBbox
  totals: Partial<Record<GraphKind, number>>
  topics: PictureTopic[]
  ids: string[]
  /** Index into `KINDS`. */
  kinds: Uint8Array
  xs: Float64Array
  ys: Float64Array
  clusters: Int32Array
  weights: Float64Array
  /** Each topic's shift from its build place, (dx, dy) in the order of `topics`. */
  shifts: Float64Array
}
/** One disc's box in the build's frame: disc id, x0, y0, x1, y1. */
export type DiscBox = GraphDiscBox

const finite = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v)

/** `raw` as the picture of `store`, or null when anything about it does not
 *  check: what the browser's store gives back is not trusted. */
export function checkPicture(raw: unknown, store: string): Picture | null {
  if (!raw || typeof raw !== 'object') return null
  const p = raw as Partial<Picture>
  if (p.v !== PICTURE_VERSION || p.store !== store) return null
  if (!finite(p.savedAt) || typeof p.layout !== 'string' || typeof p.revision !== 'string' || typeof p.goneAt !== 'string') return null
  if (!Array.isArray(p.bounds) || p.bounds.length !== 4 || !p.bounds.every(finite)) return null
  if (!p.totals || typeof p.totals !== 'object' || !Object.entries(p.totals).every(([k, v]) => KINDS.includes(k as GraphKind) && finite(v))) return null
  if (!Array.isArray(p.topics) || !p.topics.every(t => t && [t.id, t.count].every(finite))) return null
  if (p.bounds[0] > p.bounds[2] || p.bounds[1] > p.bounds[3]) return null
  const n = Array.isArray(p.ids) ? p.ids.length : -1
  // Only the server's opaque ids, each once, and no more rows than a record can hold.
  if (n < 0 || n > MAX_ROWS || !p.ids!.every(i => typeof i === 'string' && OPAQUE_ID.test(i)) || new Set(p.ids).size !== n) return null
  const typed = [[p.kinds, Uint8Array], [p.xs, Float64Array], [p.ys, Float64Array], [p.clusters, Int32Array], [p.weights, Float64Array]] as const
  if (!typed.every(([a, T]) => a instanceof T && a.length === n)) return null
  if (p.kinds!.some(k => k >= KINDS.length)) return null
  if (!p.weights!.every(Number.isFinite)) return null
  if (!(p.shifts instanceof Float64Array)) return null
  // The one rule that decides whether a picture may be drawn, as for a fresh read.
  return drawable(p as Picture) ? p as Picture : null
}

/** The one rule a picture must meet before it is drawn, fresh or stored: every
 *  place, radius and shift a finite number, no radius below zero, one shift per
 *  topic, and no two discs overlapping or meeting where they are drawn (each as
 *  wide as it reaches: `reach`). */
export function drawable(p: Picture): boolean {
  if (!p.topics.every(t => finite(t.x) && finite(t.y) && finite(t.r) && t.r >= 0)) return false
  if (p.shifts.length !== 2 * p.topics.length || !p.shifts.every(Number.isFinite)) return false
  if (!p.xs.every(Number.isFinite) || !p.ys.every(Number.isFinite)) return false
  return !drawnTouching(p)
}

/** Whether two of the picture's discs overlap or meet where they are drawn (each
 *  as wide as it reaches: `reach`). */
export function drawnTouching(p: Picture): boolean {
  const cp = Float64Array.from(p.topics.flatMap((t, i) => [t.x + p.shifts[2 * i], t.y + p.shifts[2 * i + 1]]))
  return touching(cp, reach(p))
}

const reaches = new WeakMap<Picture, Float64Array>()
/** Each topic's radius widened to the farthest of its dots, in the order of
 *  `topics`: the radii come from the overview and the dots from tiles read after
 *  it, so a row placed in between (on a grown slot) can lie past its disc. What
 *  is packed and what a box asks for by disc hold every dot drawn; names and ink
 *  keep the server's radius. */
export function reach(p: Picture): Float64Array {
  let out = reaches.get(p)
  if (!out) {
    const r = Float64Array.from(p.topics, t => t.r)
    const at = new Map(p.topics.map((t, i) => [t.id, i]))
    for (let i = 0; i < p.ids.length; i++) {
      const k = at.get(p.clusters[i])
      if (k !== undefined) r[k] = Math.max(r[k], Math.hypot(p.xs[i] - p.topics[k].x, p.ys[i] - p.topics[k].y))
    }
    out = r
    reaches.set(p, out)
  }
  return out
}

/** About how many bytes the picture takes in the browser's store. */
export const pictureBytes = (p: Picture) => p.ids.reduce((n, id) => n + 2 * id.length, 0) + p.ids.length * 29 + p.topics.length * 56 + 512

const shiftsOf = new WeakMap<Picture, Map<number, readonly [number, number]>>()
/** Each topic's shift by topic id; a dot of a topic the picture has none for is not shifted. */
function shiftOf(p: Picture): Map<number, readonly [number, number]> {
  let m = shiftsOf.get(p)
  if (!m) {
    m = new Map(p.topics.map((t, i) => [t.id, [p.shifts[2 * i], p.shifts[2 * i + 1]] as const]))
    shiftsOf.set(p, m)
  }
  return m
}
const NO_SHIFT = [0, 0] as const

/** Some disc a box names is drawn at another shift in `b` than in `a`: the box's
 *  dim, drawn over `a`, no longer lies over what it selects in `b`. */
export function discsMoved(a: Picture, b: Picture, boxes: readonly DiscBox[]): boolean {
  const from = shiftOf(a), to = shiftOf(b)
  return boxes.some(([cluster]) => {
    const [ax, ay] = from.get(cluster) ?? NO_SHIFT, [bx, by] = to.get(cluster) ?? NO_SHIFT
    return ax !== bx || ay !== by
  })
}

const indexes = new WeakMap<Picture, Map<string, number>>()
/** Each dot's index in the picture, by graph id. */
function indexOf(p: Picture): Map<string, number> {
  let m = indexes.get(p)
  if (!m) { m = new Map(p.ids.map((id, i) => [id, i])); indexes.set(p, m) }
  return m
}

/** A dot's own place, in the build's frame (what a tap and the read of one dot ask at). */
export function buildPlace(p: Picture, id: string): readonly [number, number] | null {
  const i = indexOf(p).get(id)
  return i === undefined ? null : [p.xs[i], p.ys[i]]
}

/** A box that holds every dot where it is drawn: the build's bounds widened by
 *  the smallest and largest shift, so with no disc shifted they are the build's. */
function drawnBounds(p: Picture): GraphBbox {
  let lx = 0, ly = 0, hx = 0, hy = 0
  for (let i = 0; i < p.topics.length; i++) {
    lx = Math.min(lx, p.shifts[2 * i]); hx = Math.max(hx, p.shifts[2 * i])
    ly = Math.min(ly, p.shifts[2 * i + 1]); hy = Math.max(hy, p.shifts[2 * i + 1])
  }
  const [x0, y0, x1, y1] = p.bounds
  return [x0 + lx, y0 + ly, x1 + hx, y1 + hy]
}

/** How far a dot's place in the picture can be from the server's: the dots route
 *  rounds places to 1/100 (`memory_graph_layout_api`), half of this at most. */
const PLACE_ROUNDING = 0.01

/** A region of the drawn picture as the server is asked for it: for each topic
 *  whose drawn disc meets `box`, the box moved back by that disc's shift and cut
 *  to that disc's own square, widened by the rounding of the places the radius
 *  was worked out from, so no dot drawn inside the box falls outside its cut. */
export function discBoxes(p: Picture, box: GraphBbox): DiscBox[] {
  const out: DiscBox[] = []
  const radii = reach(p)
  // Corners in either order, as the server takes them.
  const x0 = Math.min(box[0], box[2]), x1 = Math.max(box[0], box[2]), y0 = Math.min(box[1], box[3]), y1 = Math.max(box[1], box[3])
  p.topics.forEach((t, i) => {
    const dx = p.shifts[2 * i], dy = p.shifts[2 * i + 1], cx = t.x + dx, cy = t.y + dy, r = radii[i] + PLACE_ROUNDING
    if (cx + r < x0 || cx - r > x1 || cy + r < y0 || cy - r > y1) return
    out.push([t.id, Math.max(x0 - dx, t.x - r), Math.max(y0 - dy, t.y - r), Math.min(x1 - dx, t.x + r), Math.min(y1 - dy, t.y + r)])
  })
  return out
}

/** The picture's dots inside `boxes` (each disc's own box, in the build's frame),
 *  as the server's box select counts them. */
export function dotsInDiscBoxes(p: Picture, boxes: readonly DiscBox[]): string[] {
  const by = new Map(boxes.map(b => [b[0], b] as const))
  return p.ids.filter((_id, i) => {
    const b = by.get(p.clusters[i])
    return !!b && p.xs[i] >= Math.min(b[1], b[3]) && p.xs[i] <= Math.max(b[1], b[3]) && p.ys[i] >= Math.min(b[2], b[4]) && p.ys[i] <= Math.max(b[2], b[4])
  })
}

/** Search hits that are in the picture, each where the picture draws it; the
 *  others (placed since it was read, or of another build) are left out. */
export function picturedMatches<T extends { id: string; x: number; y: number }>(p: Picture, matches: readonly T[]): T[] {
  const rows = pictureRows(p), at = indexOf(p)
  return matches.flatMap(m => {
    const i = at.get(m.id)
    return i === undefined ? [] : [{ ...m, x: rows[i].x, y: rows[i].y }]
  })
}

/** The overview the tab draws from: the picture's, with the topics' names from
 *  the last overview of the same build when there is one (names are not stored). */
export function pictureOverview(p: Picture, names: ReadonlyMap<number, string> | null): GraphOverview {
  // Each topic where it is drawn, and bounds that hold every dot where it is drawn:
  // what names, links, fitting and zoom are placed from.
  const clusters: GraphCluster[] = p.topics.map((t, i) => ({ ...t, x: t.x + p.shifts[2 * i], y: t.y + p.shifts[2 * i + 1], label: names?.get(t.id) ?? null }))
  return { status: 'ready', clusters, totals: p.totals, bounds: drawnBounds(p), layout: p.layout, revision: p.revision }
}

/** The topics' names of an overview, when it is of the picture's build. */
export function namesFor(p: Picture, o: GraphOverview | null | undefined): Map<number, string> | null {
  const clusters = o?.status === 'ready' ? checkReply(p.layout, [o.layout], o.clusters ?? []).rows : null
  return clusters && new Map(clusters.flatMap(c => (c.label ? [[c.id, c.label] as const] : [])))
}

const rowsOf = new WeakMap<Picture, GraphNodeRow[]>()
/** The picture's dots as the tab's rows, each where it is drawn (its place plus
 *  its disc's shift): no title, link or record until `readDetails` adds them. */
export function pictureRows(p: Picture): GraphNodeRow[] {
  let rows = rowsOf.get(p)
  if (!rows) {
    const shift = shiftOf(p)
    rows = p.ids.map((id, i) => {
      const kind = KINDS[p.kinds[i]]
      const [dx, dy] = shift.get(p.clusters[i]) ?? NO_SHIFT
      return { id, kind, x: p.xs[i] + dx, y: p.ys[i] + dy, cluster: p.clusters[i], weight: p.weights[i], label: '', ref: '', record: { kind: RECORD_KIND[kind], id: '' } }
    })
    rowsOf.set(p, rows)
  }
  return rows
}

/** The topic the picture draws the memory `id` in, or undefined when it holds no such dot. */
export function clusterOf(p: Picture, id: string): number | undefined {
  const i = indexOf(p).get(id)
  return i === undefined ? undefined : p.clusters[i]
}

/** Where the picture `p` places the memory `id`, with the layout that placed it,
 *  or null when it holds no such dot. Every read at a dot's place asks this at
 *  the moment it reads, never a row kept from earlier (a press, a hover, a
 *  focus): a swap between them may have moved the dot. */
export function placeOf(p: Picture | null | undefined, id: string): { x: number; y: number; layout: string } | null {
  const i = p ? indexOf(p).get(id) : undefined
  return p && i !== undefined ? { x: p.xs[i], y: p.ys[i], layout: p.layout } : null
}

/** The picture's dots drawn inside `box` (edges included; all with none) of
 *  `kinds` (all when none), as the tab's rows (`pictureRows`). */
export function dotsInBox(p: Picture, box: GraphBbox | null, kinds?: string[]): GraphNodeRow[] {
  const rows = pictureRows(p)
  const out: GraphNodeRow[] = []
  for (let i = 0; i < rows.length; i++) {
    const x = rows[i].x, y = rows[i].y
    if (box && (x < box[0] || x > box[2] || y < box[1] || y > box[3])) continue
    const r = rows[i]
    if (kinds && !kinds.includes(r.kind)) continue
    out.push(r)
  }
  return out
}

/** Whether the picture draws a dot of `kinds` (all when none) inside `box` (edges
 *  included), among `among` only when given (the ids a search lit). A box that
 *  is not a number holds nothing. */
export function boxHoldsDot(p: Picture, box: GraphBbox, kinds?: string[], among?: { has(id: string): boolean }): boolean {
  // Where each dot is drawn, its disc's shift included, as the box was drawn over it.
  for (const r of pictureRows(p)) {
    if (!(r.x >= box[0] && r.x <= box[2] && r.y >= box[1] && r.y <= box[3])) continue
    if (kinds && !kinds.includes(r.kind)) continue
    if (!among || among.has(r.id)) return true
  }
  return false
}

const sameLinks = (a: [string, number][] | undefined, b: [string, number][] | undefined) =>
  (a?.length ?? 0) === (b?.length ?? 0) && (a ?? []).every(([id, sim], i) => b![i][0] === id && b![i][1] === sim)

/** Titles, links and records read for views join the picture's own rows, in
 *  place, so the canvas keeps its points and only names and links change. The
 *  picture's place, topic and weight stay: the picture is what is drawn. */
export function applyDetails(p: Picture, details: Iterable<GraphNodeRow>): boolean {
  const rows = pictureRows(p)
  const at = new Map(rows.map(r => [r.id, r]))
  let changed = false
  for (const d of details) {
    const r = at.get(d.id)
    if (!r || (r.label === d.label && r.ref === d.ref && sameLinks(r.links, d.links))) continue
    r.label = d.label; r.ref = d.ref; r.record = d.record; r.links = d.links
    changed = true
  }
  return changed
}

/** The picture without one memory (forgotten on this page, or found gone). */
export function withoutDot(p: Picture, id: string): Picture {
  return withoutDots(p, new Set([id]))
}

/** The picture without every memory in `ids`, in one pass (p itself when it holds none). */
export function withoutDots(p: Picture, ids: ReadonlySet<string>): Picture {
  if (!ids.size) return p
  const keepAt = p.ids.map(id => !ids.has(id))
  if (keepAt.every(Boolean)) return p
  const keep = <T extends Uint8Array | Float64Array | Int32Array>(a: T) => a.filter((_v, i) => keepAt[i]) as T
  const totals = { ...p.totals }
  const left = new Map<number, number>()
  keepAt.forEach((k, i) => {
    if (k) return
    const kind = KINDS[p.kinds[i]]
    totals[kind] = Math.max(0, (totals[kind] ?? 1) - 1)
    left.set(p.clusters[i], (left.get(p.clusters[i]) ?? 0) + 1)
  })
  const topics = p.topics.map(t => (left.has(t.id) ? { ...t, count: Math.max(0, t.count - left.get(t.id)!) } : t))
  return { ...p, totals, topics, ids: p.ids.filter((_v, i) => keepAt[i]), kinds: keep(p.kinds), xs: keep(p.xs), ys: keep(p.ys), clusters: keep(p.clusters), weights: keep(p.weights) }
}

/** How far a read has come, for the one bar: `build` while the server builds the
 *  layout (its own number when it sends one), then `pages` tiles read whole of
 *  `total` tiles (both known; no estimate of pages). `building`: the server's
 *  last `building` answer while the read waits for the build (its stages), none
 *  once the tiles are read. */
export type ReadProgress = {
  build: number | null; built: boolean; pages: number; total: number; building?: GraphOverview | null
  /** While a forced read waits for the server's catch-up: its counts. */
  catchup?: GraphCatchUp | null
  /** Memories read so far, of the overview's total: set once the tiles are read. */
  read?: number; of?: number
}

/** The layout moved under a read. `placement`: the same build placed anew (the
 *  server placing new vectors, as while a store is still embedding), which the
 *  read waits out; otherwise another build. */
export class LayoutMoved extends Error {
  /** `catching`: the read's overview reported the server's catch-up running. */
  constructor(readonly placement = false, readonly catching = false) { super() }
}
/** How long a read waits out a layout that keeps being placed anew before it fails. */
export const PLACEMENT_WAIT_MS = 60_000
/** A picture read whole whose discs could not be drawn apart: it is not published. */
export class NotDrawable extends Error {}
/** The server's catch-up of the layout failed: the read stops, the picture stays. */
export class CatchUpFailed extends Error {}

/** Whether an overview reports a catch-up still running. */
export const catchingUp = (o: GraphOverview | null | undefined): o is GraphOverview & { catchup: GraphCatchUp } =>
  !!o && o.status === 'ready' && !!o.catchup && !o.catchup.failed

type ReadOpts = {
  reconcile?: boolean; onProgress?: (p: ReadProgress) => void; signal?: AbortSignal; now?: () => number; wait?: (ms: number) => Promise<void>
  /** A read started again: it asks the server for no pass of its own (`poll`). */
  quiet?: boolean
}

const sleep = (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms))

/** The longest wait between two asks of a poll whose answer was lost. */
const POLL_RETRY_MAX_MS = 8000
/** HTTP answers that mean the poll's answer was lost on the way, not given. */
const LOST_STATUSES = new Set([500, 502, 504])

/** One poll of the overview. A lost answer (the network, a 500, 502 or 504) is
 *  asked again, each wait twice the last up to POLL_RETRY_MAX_MS, until
 *  REFRESH_WAIT_MS after the first loss; then that failure stands. A 503 (a
 *  gateway that cannot serve the graph), another refusal, and a pass the server
 *  reports failed are answers, not losses. */
async function poll(ask: () => Promise<GraphOverview>, opts: ReadOpts, wait: (ms: number) => Promise<void>): Promise<GraphOverview> {
  const now = opts.now ?? Date.now
  let lostAt: number | null = null
  for (let delay = BUILD_POLL_MS; ; delay = Math.min(delay * 2, POLL_RETRY_MAX_MS)) {
    try {
      return await ask()
    } catch (err) {
      const status = (err as { status?: unknown } | null)?.status
      if (typeof status === 'number' && !LOST_STATUSES.has(status)) throw err
      lostAt ??= now()
      if (opts.signal?.aborted || now() - lostAt >= REFRESH_WAIT_MS) throw err
      await wait(delay)
      if (opts.signal?.aborted) throw new DOMException('aborted', 'AbortError')
    }
  }
}

/** `gaveUp`: a forced read stopped waiting for the catch-up (REFRESH_WAIT_MS). */
export type PictureRead = { picture: Picture; overview: GraphOverview; details: GraphNodeRow[]; gaveUp: boolean }

/** Read the store's whole picture: the overview (asked again while the server
 *  builds), then every dot, in tiles read four at a time, every page of the
 *  overview's own layout, placement included. Also gives the overview it was read
 *  under (for the names) and, for a store of one page, its rows with their titles.
 *  A rebuild adopted during the read starts it again, at most twice. A page of the
 *  same build placed anew starts it again, asking the server for no pass of its own
 *  and no reconcile: while the server reports its catch-up running, the read stops
 *  reading pages and polls the overview until the catch-up ends (no budget spent,
 *  no error: the drawn picture stays meanwhile); with none running, after
 *  BUILD_POLL_MS, for up to PLACEMENT_WAIT_MS, and only then it fails
 *  (drafts: part3-catchup-read.md). */
export async function readPicture(store: string, opts: ReadOpts = {}): Promise<PictureRead> {
  const wait = opts.wait ?? sleep, now = opts.now ?? Date.now
  let rebuilds = 0, placedSince: number | null = null
  let attempt = opts
  for (;;) {
    try {
      return await readOnce(store, attempt)
    } catch (err) {
      if (!(err instanceof LayoutMoved)) throw err
      attempt = { ...opts, reconcile: false, quiet: true }
      if (!err.placement) {
        if (++rebuilds > 2) throw err
        continue
      }
      if (err.catching) {
        placedSince = null
        await waitOutCatchUp(store, opts, wait)
        continue
      }
      placedSince ??= now()
      if (now() - placedSince >= PLACEMENT_WAIT_MS) throw err
      await wait(BUILD_POLL_MS)
      if (opts.signal?.aborted) throw new DOMException('aborted', 'AbortError')
    }
  }
}

/** The server's catch-up, waited out by polls that ask for no pass (`poll`): its
 *  stage shows meanwhile. Ends when an overview reports none running (ended or
 *  failed), or is not ready. shortcut: no time cap, since the page itself asks for
 *  no pass while it waits and a pass is finite; cap it if a pass is ever seen to run
 *  without end. */
async function waitOutCatchUp(store: string, opts: ReadOpts, wait: (ms: number) => Promise<void>): Promise<void> {
  for (;;) {
    await wait(BUILD_POLL_MS)
    if (opts.signal?.aborted) throw new DOMException('aborted', 'AbortError')
    const o = await poll(() => api.memoryGraphOverview(store, { poll: true }), opts, wait)
    if (!catchingUp(o)) return
    const { done, total } = o.catchup
    opts.onProgress?.({ build: typeof done === 'number' && typeof total === 'number' && total > 0 ? Math.min(done / total, 1) : null, built: true, pages: 0, total: 0, catchup: o.catchup })
  }
}

async function readOnce(store: string, opts: ReadOpts): Promise<PictureRead> {
  const wait = opts.wait ?? sleep
  const progress: ReadProgress = { build: null, built: false, pages: 0, total: 0 }
  const tell = () => opts.onProgress?.({ ...progress })
  // A person's Refresh asks the server to reconcile first, whatever its stamps say.
  let o: GraphOverview = opts.reconcile ? await api.memoryGraphOverview(store, { reconcile: true })
    : opts.quiet ? await api.memoryGraphOverview(store, { poll: true }) : await api.memoryGraphOverview(store)
  const quiet = opts.quiet ? { poll: true } : {}
  while (o.status === 'building') {
    progress.built = true
    // The build's own share (memory_graph_progress.share), when its status file is usable.
    progress.build = finite(o.progress) ? Math.min(Math.max(o.progress, 0), 1) : null
    progress.building = o
    tell()
    await wait(BUILD_POLL_MS)
    if (opts.signal?.aborted) throw new DOMException('aborted', 'AbortError')
    o = await poll(() => api.memoryGraphOverview(store), opts, wait)
  }
  // The build failed and no new one runs: say so, rather than wait for it. Retry
  // (a forced read) starts the next build at once.
  if (o.status === 'failed') throw new Error(i18nT('pages.overview.memoryGraphTab.build_failed'))
  // A forced read (Refresh) takes the layout once the server's
  // pass that covers it has ended (`pass_done` >= `pass_asked`), whatever else
  // the store or other readers do, at most REFRESH_WAIT_MS; so the picture is
  // swapped once. Any other read takes the file as it is and never waits for it.
  // A gateway that numbers no passes: the wait is for no catch-up running.
  const asked = opts.reconcile && finite(o.pass_asked) ? o.pass_asked : null
  const waitFrom = (opts.now ?? Date.now)()
  const covered = (x: GraphOverview) => asked !== null ? (x.pass_done ?? 0) >= asked : !catchingUp(x)
  let gaveUp = false
  while (opts.reconcile && o.status === 'ready' && !covered(o)) {
    if ((opts.now ?? Date.now)() - waitFrom >= REFRESH_WAIT_MS) {
      gaveUp = true
      // eslint-disable-next-line no-console -- the brief's one log line when Refresh stops waiting
      console.warn('memory graph: Refresh stopped waiting for the catch-up pass and reads the layout as it is', { pass: asked, waitedMs: REFRESH_WAIT_MS })
      break
    }
    const { done, total } = o.catchup ?? {}
    progress.built = true
    progress.build = typeof done === 'number' && typeof total === 'number' && total > 0 ? Math.min(done / total, 1) : null
    progress.catchup = catchingUp(o) ? o.catchup : { done: 0, total: null }
    tell()
    await wait(BUILD_POLL_MS)
    if (opts.signal?.aborted) throw new DOMException('aborted', 'AbortError')
    // The poll asks for no pass of its own: on a store written all the time each
    // poll would otherwise queue another one and this wait would never end.
    o = await poll(() => api.memoryGraphOverview(store, { poll: true }), opts, wait)
  }
  progress.catchup = null
  if (opts.reconcile && o.status === 'ready' && covered(o) && o.catchup?.failed) throw new CatchUpFailed()
  const bounds = o.bounds ?? [0, 0, 0, 0]
  const totals = o.totals ?? {}
  const total = (totals.episode || 0) + (totals.fact || 0) + (totals.lesson || 0)
  const tiles = total <= PAGE_ROWS ? [{ key: 'whole', box: bounds }] : tilesFor(bounds, gridStep(bounds))
  // What is known: the tiles. The bar counts tiles read whole, never an estimate of pages.
  progress.total = tiles.length
  progress.building = null
  progress.read = 0
  progress.of = total
  tell()
  const build = layoutBuild(o.layout)
  const rows = new Map<string, GraphDotRow>()
  // A store of one page is read with its titles: its one view would read them next anyway.
  const whole = tiles.length === 1 && tiles[0].key === 'whole'
  const details: GraphNodeRow[] = []
  await inLanes(tiles, LANES, async tile => {
    let cursor: string | null = null
    do {
      // A read given up (the page reset it) asks for nothing more.
      if (opts.signal?.aborted) throw new DOMException('aborted', 'AbortError')
      const page: { status: string; nodes: GraphDotRow[]; cursor: string | null; layout?: string } = whole
        ? await api.memoryGraphNodes(store, tile.box, { cursor, ...quiet })
        : await api.memoryGraphDots(store, tile.box, { cursor, signal: opts.signal, ...quiet })
      if (whole) details.push(...(page.nodes as GraphNodeRow[]))
      if (page.status !== 'ready' || layoutBuild(page.layout) !== build) throw new LayoutMoved()
      // Pages of two placements can each miss a memory the newer one moved
      // between their tiles: every page is of the overview's own placement.
      if (page.layout !== o.layout) throw new LayoutMoved(true, catchingUp(o))
      for (const r of page.nodes) rows.set(r.id, r)
      cursor = page.cursor
      // The count is of memories read, never past the overview's total.
      progress.read = Math.min(rows.size, total)
      if (cursor) tell()
    } while (cursor)
    progress.pages++
    tell()
  })
  const list = [...rows.values()]
  // A topic whose place or radius is not a number has no disc to draw or push.
  const topics = (o.clusters ?? []).filter(c => finite(c.x) && finite(c.y) && finite(c.r) && c.r >= 0)
    .map(({ id, x, y, r, count }) => ({ id, x, y, r, count }))
  const picture: Picture = {
    v: PICTURE_VERSION, store, savedAt: (opts.now ?? Date.now)(),
    layout: o.layout ?? '', revision: o.revision ?? '', goneAt: o.gone_at ?? '', bounds, totals,
    topics,
    ids: list.map(r => r.id),
    kinds: Uint8Array.from(list, r => Math.max(0, KINDS.indexOf(r.kind))),
    xs: Float64Array.from(list, r => r.x), ys: Float64Array.from(list, r => r.y),
    clusters: Int32Array.from(list, r => r.cluster), weights: Float64Array.from(list, r => r.weight),
    shifts: new Float64Array(0),
  }
  // Where each disc is drawn: worked out here, once per read, from the radii just
  // read, each widened to hold every dot the read brought (`reach`).
  const radii = reach(picture)
  picture.shifts = discShifts(topics.map((t, i) => ({ ...t, r: radii[i] })))
  // Published only when it meets the rule a stored picture is checked by: a read
  // that does not fails, and the drawn picture stays.
  if (!drawable(picture)) throw new NotDrawable()
  return { picture, overview: o, details, gaveUp }
}

/** The `layout` of a reply read across a placement or an adoption
 *  (`memory_graph_layout_api.LAYOUT_CHANGED`): it names no layout for sure. */
export const LAYOUT_CHANGED = 'changed'

/** Run `work` over `items`, `lanes` at a time, as ONE unit: the first failure
 *  stops every lane taking another item, and is thrown only once every lane has
 *  ended, so no lane still reads when the caller hears of it. */
async function inLanes<T>(items: readonly T[], lanes: number, work: (item: T) => Promise<void>): Promise<void> {
  const queue = [...items]
  let failure: { error: unknown } | null = null
  const lane = async () => {
    for (let next = queue.shift(); next !== undefined && !failure; next = queue.shift()) {
      try { await work(next) } catch (error) { failure ??= { error } }
    }
  }
  await Promise.all(Array.from({ length: Math.min(lanes, queue.length) }, lane))
  if (failure) throw (failure as { error: unknown }).error
}

/** A reply of the graph's routes, checked against the layout of the picture it
 *  is used for (`pictured`), from the layout each page of one read named. The one
 *  check every reply the tab uses passes through (`readPicture` checks its own
 *  pages as it reads them, to start again). `rows`:
 *  what the read brought, only when every page is of the pictured build (another
 *  placement of it is fine: placing a row moves only that row); null when one is
 *  not (another build, or read across a change), as it says nothing about the
 *  picture's dots. `other`: a layout of another build a page named (never
 *  LAYOUT_CHANGED, which names none for sure), for `noteLayout`, the one place
 *  that marks Refresh due. `placed`: every page named `pictured` itself. */
export function checkReply<T>(pictured: string | undefined, layouts: readonly (string | undefined)[], rows: T): { rows: T | null; other?: string; placed: boolean } {
  const build = layoutBuild(pictured)
  const other = layouts.find(l => l !== undefined && l !== LAYOUT_CHANGED && layoutBuild(l) !== build)
  return { rows: layouts.every(l => layoutBuild(l) === build) ? rows : null, other, placed: layouts.every(l => l === pictured) }
}

/** The full rows (title, links, record) of every memory in `box`, all of one
 *  layout: pages of two placements (the layout placed anew between them) can
 *  miss a memory moved across them, so the box is read again from its first
 *  page, at most twice. The last read is given as it is, with the layout each
 *  of its pages named, for `checkReply`. */
export async function readDetails(store: string, box: GraphBbox, kinds?: string[]): Promise<{ rows: GraphNodeRow[]; layouts: (string | undefined)[] }> {
  for (let attempt = 0; ; attempt++) {
    const rows: GraphNodeRow[] = [], layouts: (string | undefined)[] = []
    let cursor: string | null = null
    do {
      const page = await api.memoryGraphNodes(store, box, { kinds, cursor })
      layouts.push(page.layout)
      rows.push(...page.nodes)
      cursor = page.cursor
    } while (cursor)
    if (layouts.every(l => l === layouts[0]) || attempt >= 2) return { rows, layouts }
  }
}

/** The full rows of the memories of `p` drawn in `box`: one read per disc it meets
 *  (`discBoxes`), LANES at a time, rows of a disc's box that are of another disc
 *  left out; one unit (`inLanes`), checked as one reply (`checkReply`). */
export async function readDrawnDetails(store: string, p: Picture, box: GraphBbox, kinds?: string[]): Promise<{ rows: GraphNodeRow[] | null; other?: string }> {
  const rows: GraphNodeRow[] = [], layouts: (string | undefined)[] = []
  await inLanes(discBoxes(p, box), LANES, async ([cluster, ...b]) => {
    const read = await readDetails(store, b as GraphBbox, kinds)
    layouts.push(...read.layouts)
    rows.push(...read.rows.filter(r => r.cluster === cluster))
  })
  return checkReply(p.layout, layouts, rows)
}

/** One share of the bar for a read's progress: with a build in this wait the
 *  build fills the first half and the pages the rest; with none the pages fill
 *  it all. Never full: the picture showing ends the wait. */
export function barValue(p: ReadProgress | null): number | null {
  // A build with no number yet: the bar sweeps.
  if (!p || (p.built && !p.total && p.build === null)) return null
  const pages = p.total ? Math.min(p.pages / p.total, 1) : 0
  const v = p.built ? (p.total ? 0.5 + 0.5 * pages : 0.5 * (p.build ?? 0)) : pages
  return Math.min(v, 0.99)
}

/** A memory open in the detail: its graph id and topic, its record (`ref`), and the
 *  layout it was opened under (`at`), whose graph ids it carries. */
export type OpenedMemory = { id: string; ref?: string; cluster: number; at?: string }

/** The opened memory as the drawn picture names it: its id under the build it was
 *  opened at; after a rebuild named every memory anew, the row with its record.
 *  Null: the picture holds no row of it with its record read. */
export function openedIn(p: Picture | null, details: ReadonlyMap<string, GraphNodeRow> | null | undefined, drawn: string | undefined, o: OpenedMemory): { id: string; cluster: number } | null {
  // Its topic as the picture draws it now: a same-build re-read may have placed it in another one.
  const now = p ? clusterOf(p, o.id) : undefined
  if (now !== undefined || sameBuild(o.at, drawn)) return { id: o.id, cluster: now ?? o.cluster }
  for (const row of details?.values() ?? []) if (o.ref && row.ref === o.ref) return { id: row.id, cluster: row.cluster }
  return null
}
