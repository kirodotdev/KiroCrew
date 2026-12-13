/**
 * The nodes the canvas has fetched, by tile. The layout is cut into one fixed
 * grid of square tiles (`gridStep`); each tile is read once, every page of it,
 * and kept, for a store of any size: every memory is drawn at every zoom.
 */
import type { GraphBbox, GraphNodeRow } from '../../../api/client/memory'
import type { Size, View } from './graphView'

/** Tiles across the layout's longer side. The grid is fixed per layout, so
 *  panning and zooming reuse what is cached and never read a tile twice. */
export const GRID = 4
/** Rows one box page returns (the server's `PAGE_CAP`); a store this small is one read. */
export const PAGE_ROWS = 2000

/** The fixed grid step for a layout spanning `bounds`. */
export function gridStep(bounds: GraphBbox): number {
  return Math.max(bounds[2] - bounds[0], bounds[3] - bounds[1], 1e-6) / GRID
}

/** Keys and boxes of the tiles that cover `box` at grid step `step`. */
export function tilesFor(box: GraphBbox, step: number): { key: string; box: GraphBbox }[] {
  const out: { key: string; box: GraphBbox }[] = []
  const x0 = Math.floor(box[0] / step), y0 = Math.floor(box[1] / step)
  const x1 = Math.floor(box[2] / step), y1 = Math.floor(box[3] / step)
  for (let i = x0; i <= x1; i++) for (let j = y0; j <= y1; j++) {
    out.push({ key: `${step}:${i}:${j}`, box: [i * step, j * step, (i + 1) * step, (j + 1) * step] })
  }
  return out
}

/** The full build a reply's `layout` names: the server sends `<built_at>.<placements>`
 *  (`LayoutSidecar.revision`), and placing a row moves only that row, so two layouts
 *  of one build agree on every other row's place. A layout with no placement part
 *  (`"changed"`, a test's `"L1"`) is its own build. */
export function layoutBuild(layout: string | undefined): string | undefined {
  const dot = layout?.lastIndexOf('.') ?? -1
  return layout !== undefined && dot > 0 ? layout.slice(0, dot) : layout
}
/** Whether two layouts are one build. */
export const sameBuild = (a: string | undefined, b: string | undefined) => layoutBuild(a) === layoutBuild(b)

export class NodeCache {
  private tiles = new Map<string, string[]>()
  private nodes = new Map<string, GraphNodeRow>()
  private refs = new Map<string, number>()
  /** Tiles read before the store last changed: still drawn, and read again. */
  private stale = new Set<string>()
  /** Forgotten memories, by the first epoch whose reads no longer carry them. */
  private forgotten = new Map<string, number>()
  /** Rows a re-read tile no longer holds, kept drawn at their last place while
   *  another tile is still to be read again: a row that moved tiles never blinks out. */
  private moving = new Set<string>()
  /** The epoch of the read each cached row came from: an older read never overwrites
   *  a newer one's row (a memory that moved tiles, read in its new tile first). */
  private readAt = new Map<string, number>()
  /** Bumped on every change, so a render can tell a new node set from the last. */
  version = 0
  /** Bumped when the store changes (`markStale`): a read started before keeps its tile stale. */
  epoch = 0

  /** The tile is cached and can be drawn, read before the last store change or not. */
  has(key: string) { return this.tiles.has(key) }
  /** The tile is cached and read since the last store change: it needs no read. */
  fresh(key: string) { return this.tiles.has(key) && !this.stale.has(key) }
  /** The store changed under one build: keep every tile drawn, and read each again. */
  markStale() { for (const key of this.tiles.keys()) this.stale.add(key); this.epoch++ }

  /** Store a tile read that started at `epoch`; a stale tile's rows are replaced. */
  add(key: string, rows: GraphNodeRow[], epoch = this.epoch) {
    if (this.fresh(key)) return
    const old = this.tiles.get(key)
    const left = old && this.stale.has(key) ? old.map(id => this.nodes.get(id)!) : []
    if (old) this.drop(old)
    this.tiles.delete(key)
    // A read that started before a forget may still carry the forgotten row.
    if (this.forgotten.size) rows = rows.filter(r => !this.forgottenSince(r.id, epoch))
    this.tiles.set(key, rows.map(r => r.id))
    if (epoch === this.epoch) this.stale.delete(key)
    else this.stale.add(key)
    for (const r of rows) {
      if (!this.nodes.has(r.id) || (this.readAt.get(r.id) ?? -Infinity) <= epoch) { this.nodes.set(r.id, r); this.readAt.set(r.id, epoch) }
      this.refs.set(r.id, (this.refs.get(r.id) || 0) + 1)
      this.moving.delete(r.id)
    }
    // A row that left this tile stays drawn until every needed tile, its new one
    // too, was read again (`retain`): a tile never read yet is not stale either.
    for (const row of left) if (row && !this.nodes.has(row.id)) { this.nodes.set(row.id, row); this.moving.add(row.id) }
    this.version++
  }

  private drop(ids: string[]) {
    for (const id of ids) {
      const left = (this.refs.get(id) || 1) - 1
      if (left <= 0) { this.refs.delete(id); this.nodes.delete(id) } else this.refs.set(id, left)
    }
  }

  /** The memory was forgotten after a read that started at `epoch` began: that
   *  read's answer may still carry it. Tile reads and search answers both ask. */
  forgottenSince(id: string, epoch: number) { return epoch < (this.forgotten.get(id) ?? -Infinity) }

  /** A memory forgotten on this page: gone from every tile now, and left out of
   *  any read that started before the next store change (`markStale`), which
   *  the server answers without it. */
  forget(id: string) { this.forgetAll([id]) }

  /** Memories forgotten on this page, as `forget`, in one pass over the tiles. */
  forgetAll(ids: readonly string[]) {
    for (const id of ids) this.forgotten.set(id, this.epoch + 1)
    const held = new Set(ids.filter(id => this.nodes.has(id)))
    if (!held.size) return
    for (const [key, tile] of this.tiles) if (tile.some(i => held.has(i))) this.tiles.set(key, tile.filter(i => !held.has(i)))
    for (const id of held) { this.nodes.delete(id); this.refs.delete(id); this.moving.delete(id) }
    this.version++
  }

  /** Every tile in `needed` was read since the last store change: drop every
   *  other tile read before that change (another kind filter, other bounds, a
   *  whole-store read), which no pass reads again, and every row no tile holds.
   *  True when anything went. Until then the old tiles stay drawn, so a change of
   *  filter or bounds never empties the picture. Another filter's tile read since
   *  the last change stays: going back to that filter reads nothing. */
  retain(needed: ReadonlySet<string>): boolean {
    if (!needed.size) return false
    for (const key of needed) if (!this.fresh(key)) return false
    let changed = false
    for (const [key, ids] of this.tiles) {
      if (needed.has(key) || !this.stale.has(key)) continue
      this.tiles.delete(key); this.stale.delete(key); this.drop(ids); changed = true
    }
    for (const id of this.moving) if (!this.refs.has(id)) { this.nodes.delete(id); changed = true }
    this.moving.clear()
    if (changed) this.version++
    return changed
  }

  get tileCount() { return this.tiles.size }
  all(): GraphNodeRow[] { return [...this.nodes.values()] }
  get(id: string) { return this.nodes.get(id) }
  get size() { return this.nodes.size }
  clear() { this.tiles.clear(); this.nodes.clear(); this.refs.clear(); this.stale.clear(); this.forgotten.clear(); this.moving.clear(); this.readAt.clear(); this.version++ }
}

export type Tile = { key: string; box: GraphBbox }

/**
 * The one "tile" the cache holds per kind filter: the whole stored picture. The
 * picture is in this page already (useGraphPicture), so it is taken whole, in the
 * server's order; the canvas still gets only the memories around the view
 * (drawnInBox). The other parameters stay for the callers' shape.
 */
export function neededTiles(_view: View, _size: Size, kinds: string[] | undefined, bounds: GraphBbox | undefined, _total: number, _inView: boolean) {
  const kindKey = kinds?.join(',') || 'all'
  if (!bounds) return { kindKey, tiles: [] as Tile[] }
  return { kindKey, tiles: [{ key: 'whole', box: bounds }] }
}
