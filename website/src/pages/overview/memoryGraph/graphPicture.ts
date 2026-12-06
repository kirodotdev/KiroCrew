/**
 * The memory graph's picture: every dot of a store, read whole in one pass of
 * dots pages (`fields=dots`), kept in the browser (`pictureStore.ts`) and swapped
 * in whole when a newer one is read (`useGraphPicture.ts`).
 *
 * A picture holds no memory text. Per dot: its graph id, kind, place, topic and
 * weight. Per topic: its id, place, radius and count; its name comes from the
 * overview each time and is never stored. A memory's title, links and record are
 * read from the network for the view that needs them (`readDetails`).
 */
import { api } from '../../../api/client'
import type { GraphBbox, GraphCatchUp, GraphCluster, GraphDotRow, GraphKind, GraphNodeRow, GraphOverview } from '../../../api/client/memory'
import { PAGE_ROWS, gridStep, layoutBuild, tilesFor } from './nodeCache'

/** 3: a record names no person (version 2 did); 2: ids are the server's opaque
 *  digests (a version-1 record held fact keys). */
export const PICTURE_VERSION = 4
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
/** The longest a forced read (Refresh, the timed read) waits for the server's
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
}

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
  if (!Array.isArray(p.topics) || !p.topics.every(t => t && [t.id, t.x, t.y, t.r, t.count].every(finite))) return null
  if (p.bounds[0] > p.bounds[2] || p.bounds[1] > p.bounds[3]) return null
  const n = Array.isArray(p.ids) ? p.ids.length : -1
  // Only the server's opaque ids, each once, and no more rows than a record can hold.
  if (n < 0 || n > MAX_ROWS || !p.ids!.every(i => typeof i === 'string' && OPAQUE_ID.test(i)) || new Set(p.ids).size !== n) return null
  const typed = [[p.kinds, Uint8Array], [p.xs, Float64Array], [p.ys, Float64Array], [p.clusters, Int32Array], [p.weights, Float64Array]] as const
  if (!typed.every(([a, T]) => a instanceof T && a.length === n)) return null
  if (p.kinds!.some(k => k >= KINDS.length)) return null
  if (![p.xs!, p.ys!, p.weights!].every(a => a.every(Number.isFinite))) return null
  return p as Picture
}

/** About how many bytes the picture takes in the browser's store. */
export const pictureBytes = (p: Picture) => p.ids.reduce((n, id) => n + 2 * id.length, 0) + p.ids.length * 29 + p.topics.length * 40 + 512

/** The overview the tab draws from: the picture's, with the topics' names from
 *  the last overview of the same build when there is one (names are not stored). */
export function pictureOverview(p: Picture, names: ReadonlyMap<number, string> | null): GraphOverview {
  const clusters: GraphCluster[] = p.topics.map(t => ({ ...t, label: names?.get(t.id) ?? null }))
  return { status: 'ready', clusters, totals: p.totals, bounds: p.bounds, layout: p.layout, revision: p.revision }
}

/** The topics' names of an overview, when it is of the picture's build. */
export function namesFor(p: Picture, o: GraphOverview | null | undefined): Map<number, string> | null {
  if (!o || o.status !== 'ready' || layoutBuild(o.layout) !== layoutBuild(p.layout)) return null
  return new Map((o.clusters ?? []).flatMap(c => (c.label ? [[c.id, c.label] as const] : [])))
}

const rowsOf = new WeakMap<Picture, GraphNodeRow[]>()
/** The picture's dots as the tab's rows: no title, link or record until `readDetails` adds them. */
export function pictureRows(p: Picture): GraphNodeRow[] {
  let rows = rowsOf.get(p)
  if (!rows) {
    rows = p.ids.map((id, i) => {
      const kind = KINDS[p.kinds[i]]
      return { id, kind, x: p.xs[i], y: p.ys[i], cluster: p.clusters[i], weight: p.weights[i], label: '', ref: '', record: { kind: RECORD_KIND[kind], id: '' } }
    })
    rowsOf.set(p, rows)
  }
  return rows
}

/** The picture's dots inside `box` (edges included; all with none) of `kinds`
 *  (all when none), as the tab's rows (`pictureRows`). */
export function dotsInBox(p: Picture, box: GraphBbox | null, kinds?: string[]): GraphNodeRow[] {
  const rows = pictureRows(p)
  const out: GraphNodeRow[] = []
  for (let i = 0; i < rows.length; i++) {
    const x = p.xs[i], y = p.ys[i]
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
  for (let i = 0; i < p.ids.length; i++) {
    const x = p.xs[i], y = p.ys[i]
    if (!(x >= box[0] && x <= box[2] && y >= box[1] && y <= box[3])) continue
    if (kinds && !kinds.includes(KINDS[p.kinds[i]])) continue
    if (!among || among.has(p.ids[i])) return true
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

export class LayoutMoved extends Error {}
/** The server's catch-up of the layout failed: the read stops, the picture stays. */
export class CatchUpFailed extends Error {}

/** Whether an overview reports a catch-up still running. */
export const catchingUp = (o: GraphOverview | null | undefined): o is GraphOverview & { catchup: GraphCatchUp } =>
  !!o && o.status === 'ready' && !!o.catchup && !o.catchup.failed

type ReadOpts = { reconcile?: boolean; onProgress?: (p: ReadProgress) => void; signal?: AbortSignal; now?: () => number; wait?: (ms: number) => Promise<void> }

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

export type PictureRead = { picture: Picture; overview: GraphOverview; details: GraphNodeRow[] }

/** Read the store's whole picture: the overview (asked again while the server
 *  builds), then every dot, in tiles read four at a time. Also gives the
 *  overview it was read under (for the names) and, for a store of one page, its
 *  rows with their titles. A rebuild adopted during the read starts it again,
 *  at most twice. */
export async function readPicture(store: string, opts: ReadOpts = {}): Promise<PictureRead> {
  for (let attempt = 0; ; attempt++) {
    try {
      return await readOnce(store, opts)
    } catch (err) {
      if (!(err instanceof LayoutMoved) || attempt >= 2) throw err
    }
  }
}

async function readOnce(store: string, opts: ReadOpts): Promise<PictureRead> {
  const wait = opts.wait ?? sleep
  const progress: ReadProgress = { build: null, built: false, pages: 0, total: 0 }
  const tell = () => opts.onProgress?.({ ...progress })
  // A person's Refresh asks the server to reconcile first, whatever its stamps say.
  let o: GraphOverview = opts.reconcile ? await api.memoryGraphOverview(store, { reconcile: true }) : await api.memoryGraphOverview(store)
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
  // A forced read (Refresh, the timed read) takes the layout once the server's
  // pass that covers it has ended (`pass_done` >= `pass_asked`), whatever else
  // the store or other readers do, at most REFRESH_WAIT_MS; so the picture is
  // swapped once. Any other read takes the file as it is and never waits for it.
  // A gateway that numbers no passes: the wait is for no catch-up running.
  const asked = opts.reconcile && finite(o.pass_asked) ? o.pass_asked : null
  const waitFrom = (opts.now ?? Date.now)()
  const covered = (x: GraphOverview) => asked !== null ? (x.pass_done ?? 0) >= asked : !catchingUp(x)
  while (opts.reconcile && o.status === 'ready' && !covered(o)) {
    if ((opts.now ?? Date.now)() - waitFrom >= REFRESH_WAIT_MS) {
      // eslint-disable-next-line no-console -- the brief's one log line when Refresh stops waiting
      console.warn(`memory graph: the catch-up pass ${asked ?? ''} did not end in ${REFRESH_WAIT_MS} ms; reading the layout as it is`)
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
  const queue = [...tiles]
  const lane = async () => {
    for (let tile = queue.shift(); tile; tile = queue.shift()) {
      let cursor: string | null = null
      do {
        // A read given up (the page reset it) asks for nothing more.
        if (opts.signal?.aborted) throw new DOMException('aborted', 'AbortError')
        const page: { status: string; nodes: GraphDotRow[]; cursor: string | null; layout?: string } = whole
          ? await api.memoryGraphNodes(store, tile.box, { cursor })
          : await api.memoryGraphDots(store, tile.box, { cursor, signal: opts.signal })
        if (whole) details.push(...(page.nodes as GraphNodeRow[]))
        if (page.status !== 'ready' || layoutBuild(page.layout) !== build) throw new LayoutMoved()
        for (const r of page.nodes) rows.set(r.id, r)
        cursor = page.cursor
        // The count is of memories read, never past the overview's total.
        progress.read = Math.min(rows.size, total)
        if (cursor) tell()
      } while (cursor)
      progress.pages++
      tell()
    }
  }
  await Promise.all(Array.from({ length: Math.min(LANES, tiles.length) }, lane))
  const list = [...rows.values()]
  const picture: Picture = {
    v: PICTURE_VERSION, store, savedAt: (opts.now ?? Date.now)(),
    layout: o.layout ?? '', revision: o.revision ?? '', goneAt: o.gone_at ?? '', bounds, totals,
    topics: (o.clusters ?? []).map(({ id, x, y, r, count }) => ({ id, x, y, r, count })),
    ids: list.map(r => r.id),
    kinds: Uint8Array.from(list, r => Math.max(0, KINDS.indexOf(r.kind))),
    xs: Float64Array.from(list, r => r.x), ys: Float64Array.from(list, r => r.y),
    clusters: Int32Array.from(list, r => r.cluster), weights: Float64Array.from(list, r => r.weight),
  }
  return { picture, overview: o, details }
}

/** The full rows (title, links, record) of every memory in `box`. */
export async function readDetails(store: string, box: GraphBbox, kinds?: string[]): Promise<{ rows: GraphNodeRow[]; layout?: string }> {
  const rows: GraphNodeRow[] = []
  let cursor: string | null = null
  let layout: string | undefined
  do {
    const page = await api.memoryGraphNodes(store, box, { kinds, cursor })
    layout = page.layout
    rows.push(...page.nodes)
    cursor = page.cursor
  } while (cursor)
  return { rows, layout }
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
