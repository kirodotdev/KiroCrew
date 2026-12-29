/**
 * A clicked memory's focus on the graph: it and the memories it has a link to
 * keep their colour, everything else is painted toward the canvas's colour by
 * the box selection's own share (SELECTION_DIM_SHARE), and the clicked
 * memory's own links are drawn brighter and wider than a resting link. Pure
 * helpers; the tab paints with them.
 */
import type { GraphNodeRow } from '../../../api/client/memory'
import type { Rgb } from './graphColors'
import { PHI, type DrawnLink, type Point, type View } from './graphView'
import { SELECTION_DIM_SHARE } from './SelectionDim'

/** One memory the clicked one has a link to, and the link's cosine. */
export type Connected = { id: string; sim: number }

/** What the canvas paints for a clicked memory: its id, the memories that keep
 *  their colour (it and those it links to), and whether the rest dims. */
export type ClickFocus = { id: string; connected: readonly Connected[]; kept: ReadonlySet<string>; dim: boolean
  /** The kept set is a standing Select all, which holds whether or not its memory is open or drawn. */
  pick?: boolean }

/** The clicked memory's links, strongest first (ties by id, so the order never moves). */
export function connectedOf(row: Pick<GraphNodeRow, 'id' | 'links'> | undefined): Connected[] {
  if (!row?.links) return []
  const seen = new Set<string>(), out: Connected[] = []
  for (const [id, sim] of row.links) {
    if (id === row.id || seen.has(id)) continue
    seen.add(id)
    out.push({ id, sim })
  }
  return out.sort((a, b) => b.sim - a.sim || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
}

/** The memories that keep their colour: the clicked one and those it links to. */
export const keptIds = (id: string, connected: readonly Connected[]): ReadonlySet<string> => new Set([id, ...connected.map(c => c.id)])

/**
 * The look of a clicked memory's own links: fully opaque, `width` CSS px at
 * every zoom (links do not scale with it), and their topic colour taken
 * `toward` the page's text colour, so they read brighter on dark and deeper on light.
 */
export const CLICKED_LINK = { alpha: 1, width: 1, toward: 0.3 }
/** Every other link's width in CSS px while a memory is clicked: the golden ratio below the clicked memory's own. */
export const REST_LINK_WIDTH = 1 / PHI

/** Write `rgb` taken `share` of the way to `to` into `out` at `at`, with no array made per call. */
export function mixInto(out: Float32Array, at: number, rgb: Rgb, to: Rgb, share: number) {
  out[at] = rgb[0] + (to[0] - rgb[0]) * share
  out[at + 1] = rgb[1] + (to[1] - rgb[1]) * share
  out[at + 2] = rgb[2] + (to[2] - rgb[2]) * share
}

/**
 * The links to draw with the clicked memory at index `at` of the shown
 * `items`: the view's own links that do not touch it, plus one line to each
 * of its `connected` memories that is drawn. Its lines come from the same
 * list as the card and the kept set, so a lit line always ends on a memory
 * that keeps its colour, and every connected memory drawn has its line, at
 * every zoom (the overview draws no memory's links of its own).
 */
export function withClickedLinks(links: DrawnLink[], items: readonly { id: string; cluster: number }[], at: number, connected: readonly Connected[]): DrawnLink[] {
  if (at < 0) return links
  const index = new Map<string, number>()
  for (const c of connected) index.set(c.id, -1)
  items.forEach((n, i) => { if (index.has(n.id)) index.set(n.id, i) })
  const own: DrawnLink[] = []
  for (const c of connected) {
    const j = index.get(c.id)!
    // The clicked memory is each line's `a`: cosmos.gl bows a link to the left of a -> b, so
    // every one of its lines turns the same way around it instead of two ways by index order.
    if (j >= 0 && j !== at) own.push({ a: at, b: j, sim: c.sim, cluster: items[at].cluster })
  }
  return [...links.filter(l => l.hub || (l.a !== at && l.b !== at)), ...own]
}

/**
 * Where the view goes for a memory picked from the card's list, at the zoom it
 * has: onto the memory as it is drawn, or, when the view does not draw it
 * (another topic, far off), where the picture places it. A card `panel` px wide
 * over the canvas's right edge (0 on a phone, whose card is a sheet) moves the
 * memory to the middle of what is left. Null when the picture places it nowhere.
 */
export function connectedView(drawn: Point | undefined, placed: Point | null | undefined, view: View, width: number, panel: number): View | null {
  const at = drawn ?? placed
  if (!at) return null
  const shift = Math.min(panel, width / 2) / 2 / view.k
  return { ...view, cx: at.x + shift, cy: at.y }
}

/** What a lit search leaves undimmed for a clicked memory (ActivityRunner.setKept): it and
 *  those it links to, so its lit lines end on bright dots. A standing Select all keeps its own colour. */
export const searchKept = (click: ClickFocus | null) => (click && !click.pick && click.id ? click.kept : null)

/** A press on empty canvas that travelled less than this (CSS px) is a click, not the end of a pan or a box drag. */
export const STILL_PRESS_PX = 4

/** True for a line of the clicked memory at index `at` (withClickedLinks draws only those touching it). */
export const isClickedLink = (l: DrawnLink, at: number) => at >= 0 && !l.hub && (l.a === at || l.b === at)

/** Where the clicked memory's own lines start in `drawn` (withClickedLinks puts them last): a topic
 *  link it is the hub of comes before, so a growth from that index on leaves the topic link still. */
export const ownLinesFrom = (drawn: readonly DrawnLink[], at: number) => drawn.length - drawn.filter(l => isClickedLink(l, at)).length

/** A name's opacity under the click's dim: the veil's share taken off, as the box selection's veil does to a name under it. */
export const DIMMED_NAME_OPACITY = 1 - SELECTION_DIM_SHARE

/** A connected memory's line in the card: a fact's value (its title reads
 *  `key = value`), else the first line of its text. Null while unread. */
export function rowTitle(row: Pick<GraphNodeRow, 'kind' | 'label'> | undefined): string | null {
  const label = row?.label?.trim()
  if (!label) return null
  const text = row!.kind === 'fact' && label.includes(' = ') ? label.slice(label.indexOf(' = ') + 3) : label
  return text.split('\n').find(line => line.trim())?.trim() ?? text
}
