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
import type { GraphBbox, GraphCluster, GraphDotRow, GraphKind, GraphNodeRow, GraphOverview } from '../../../api/client/memory'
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

const indexById = new WeakMap<Picture, Map<string, number>>()
const indexOf = (p: Picture, id: string): number | undefined => {
  let m = indexById.get(p)
  if (!m) {
    m = new Map(p.ids.map((d, i) => [d, i]))
    indexById.set(p, m)
  }
  return m.get(id)
}
/** The topic the picture draws the memory `id` in, or undefined when it holds no such dot. */
export function clusterOf(p: Picture, id: string): number | undefined {
  const i = indexOf(p, id)
  return i === undefined ? undefined : p.clusters[i]
}

/** Where the picture `p` places the memory `id`, with the layout that placed it,
 *  or null when it holds no such dot. Every read at a dot's place asks this at
 *  the moment it reads, never a row kept from earlier (a press, a hover, a
 *  focus): a swap between them may have moved the dot. */
export function placeOf(p: Picture | null | undefined, id: string): { x: number; y: number; layout: string } | null {
  const i = p ? indexOf(p, id) : undefined
  return p && i !== undefined ? { x: p.xs[i], y: p.ys[i], layout: p.layout } : null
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
  /** Memories read so far, of the overview's total: set once the tiles are read. */
  read?: number; of?: number
}

/** The layout moved under a read. `placement`: the same build placed anew (the
 *  server placing new vectors, as while a store is still embedding), which the
 *  read waits out; otherwise another build. */
export class LayoutMoved extends Error {
  constructor(readonly placement = false) { super('layout moved') }
}
/** How long a read waits out a layout that keeps being placed anew before it fails. */
export const PLACEMENT_WAIT_MS = 60_000

type ReadOpts = { reconcile?: boolean; onProgress?: (p: ReadProgress) => void; signal?: AbortSignal; now?: () => number; wait?: (ms: number) => Promise<void> }

const sleep = (ms: number) => new Promise<void>(resolve => setTimeout(resolve, ms))

export type PictureRead = { picture: Picture; overview: GraphOverview; details: GraphNodeRow[] }

/** Read the store's whole picture: the overview (asked again while the server
 *  builds), then every dot, in tiles read four at a time, every page at the
 *  overview's own layout. Also gives the overview it was read under (for the
 *  names) and, for a store of one page, its rows with their titles. A rebuild
 *  adopted during the read starts it again, at most twice. A page of the same
 *  build placed anew starts it again after BUILD_POLL_MS, for up to
 *  PLACEMENT_WAIT_MS: a store still being embedded is placed anew as it goes,
 *  and its picture is read once the placement holds for one whole read. */
export async function readPicture(store: string, opts: ReadOpts = {}): Promise<PictureRead> {
  const wait = opts.wait ?? sleep, now = opts.now ?? Date.now
  let rebuilds = 0, placedSince: number | null = null
  for (;;) {
    try {
      return await readOnce(store, opts)
    } catch (err) {
      if (!(err instanceof LayoutMoved)) throw err
      if (!err.placement) {
        if (++rebuilds > 2) throw err
        continue
      }
      placedSince ??= now()
      if (now() - placedSince >= PLACEMENT_WAIT_MS) throw err
      await wait(BUILD_POLL_MS)
      if (opts.signal?.aborted) throw new DOMException('aborted', 'AbortError')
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
    o = await api.memoryGraphOverview(store)
  }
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
        // Pages of two placements can each miss a memory the newer one moved
        // between their tiles: every page is of the overview's own placement.
        if (page.layout !== o.layout) throw new LayoutMoved(true)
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

/** The full rows (title, links, record) of every memory in `box`, all of one
 *  layout: pages of two placements (the layout placed anew between them) can
 *  miss a memory moved across them, so the box is read again from its first
 *  page, at most twice; the last read is given as it is. */
export async function readDetails(store: string, box: GraphBbox, kinds?: string[]): Promise<{ rows: GraphNodeRow[]; layout?: string }> {
  for (let attempt = 0; ; attempt++) {
    const rows: GraphNodeRow[] = []
    let cursor: string | null = null
    let layout: string | undefined, mixed = false
    let first = true
    do {
      const page = await api.memoryGraphNodes(store, box, { kinds, cursor })
      if (!first && page.layout !== layout) mixed = true
      first = false
      layout = page.layout
      rows.push(...page.nodes)
      cursor = page.cursor
    } while (cursor)
    if (!mixed || attempt >= 2) return { rows, layout }
  }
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
