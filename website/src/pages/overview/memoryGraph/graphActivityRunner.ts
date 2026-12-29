/** Mark activation lives entirely in the point shader, without another canvas. */
import type { Graph as CosmosGraph } from '@cosmos.gl/graph'
import type { GraphNodeRow } from '../../../api/client/memory'
import { byCluster, lightEnd, spread, RISE_MS, FADE_MS, type Light } from './graphActivity'
import type { LitMatch } from './graphLight'
import { PHI } from './graphView'
import { SEARCH_DIM_MS, SEARCH_EXIT_MS, SEARCH_PULSE_MS, SEARCH_RISE_MS, SEARCH_SPREAD_MS, dimAt, packSearch, planSearch, sameMatches, type SearchPlan } from './graphSearchLight'
export const LIT_GROWTH = 0.12
/** How far a link bows, as a share of its length (cosmos.gl `curvedLinkControlPointDistance`): PHI to the minus fourth, 0.146. */
export const LINK_BOW = PHI ** -4
export const MEMORY_ACTIVITY_EVENT = 'mc:memory-activity'
/** Read by the patched point shader each draw (scripts/cosmos-graph-activity.mjs);
 *  `ink` is the dots' opacity for the zoom, which the tab sets with the camera. */
export type ActivityUniforms = { clock: number[]; centre: number[]; light: number[]; search: number[]; ink: number }
export type ActivityFrame = { store: string; kind: string; ids: string[]; ts: number }
export type RunnerDeps = {
  graph: () => CosmosGraph | null
  shown: () => { items: readonly GraphNodeRow[] }
  dark: () => boolean; movedAt: () => number; now?: () => number
  /** Draws what was staged; the tab's own never ends a running motion. */
  draw?: () => void
}
/** Marks one step starts at most: lighting costs about a microsecond a mark, so a read
 *  that touches every cluster of a large store starts over a few frames, never in one
 *  long frame. The clusters left wait for the next step; none is dropped. */
export const STEP_MARKS = 6000
/** How many frames a refused activity upload is sent again (the new marks land on the next draw). */
const UPLOAD_TRIES = 3

export class ActivityRunner {
  readonly uniforms: ActivityUniforms = { clock: [0, 0, 0, 0], centre: [0, 0, LIT_GROWTH, 0], light: [0, 0, 0, 0], search: [0, 0, 0, -1], ink: 1 }
  /** The lit search, and when clearing it began (null while it holds). */
  private search: SearchPlan | null = null
  private searchExit: number | null = null
  /** The matches the search plan was made from. */
  private searchMatches: readonly LitMatch[] | null = null
  private searchEnd = 0
  /** A clicked memory and those it links to: a lit search leaves them undimmed (packSearch). */
  private kept: ReadonlySet<string> | null = null
  /** One waiting origin per cluster, by memory id: a read lights every cluster it touches. */
  private readonly queue = new Map<number, string>()
  private lights = new Map<number, Light>()
  private end = 0
  private frame: number | null = null
  private lastDraw = -Infinity
  private on = false
  private uploaded = false
  private items: readonly unknown[] | null = null
  private index = new Map<string, number>()
  private members = new Map<number, number[]>()
  private readonly base: number
  private readonly now: () => number
  constructor(private readonly deps: RunnerDeps) {
    this.now = deps.now ?? (() => performance.now())
    // shortcut: float32 milliseconds lose precision after 4.6 hours; rebase
    // while idle if long-lived tabs need sub-millisecond activation clocks.
    this.base = this.now()
  }
  setRunning(on: boolean) {
    if (on === this.on) return
    this.on = on
    this.uniforms.light[0] = RISE_MS
    this.uniforms.light[2] = on ? FADE_MS : 0
    // Nothing moves until a read or a search lights marks: an idle graph asks for no frame.
    if (on) return
    this.cancel()
    this.queue.clear(); this.clearLights()
    // Without motion a lit search shows its end state; one already leaving ends.
    if (this.search) { if (this.searchExit !== null) this.endSearch(); else this.settleSearch() }
    const g = this.deps.graph(); if (g) queueDraw(g)
  }
  /**
   * Light a search's matches (null clears it). The light spreads by rank while
   * the runner moves; stopped (reduced motion, a hidden tab) it lands at once.
   * A new search starts from how dim the graph already is, so it never flashes back.
   */
  setSearch(matches: readonly LitMatch[] | null) {
    const now = this.now()
    this.uniforms.clock[0] = now - this.base
    this.uniforms.light[3] = this.deps.dark() ? 1 : 0
    if (!matches) {
      if (!this.search) return
      if (!this.on) { this.endSearch(); return }
      if (this.searchExit === null) this.searchExit = now
      this.uniforms.search[3] = this.searchExit - this.base
      this.searchEnd = this.searchExit + SEARCH_EXIT_MS
      this.schedule()
      return
    }
    // The same answer again (a re-run after a placement): the lit hits stay as they are.
    if (this.search && this.searchExit === null && sameMatches(this.searchMatches, matches)) { this.upload(this.deps.shown().items.length); return }
    const dimFrom = dimAt(this.search, now, this.searchExit)
    this.search = planSearch(matches, now, dimFrom)
    this.searchMatches = matches
    this.searchExit = null
    // Recall's lights and the search share the per-point buffers: the search wins.
    this.lights.clear(); this.queue.clear()
    this.uniforms.search = [now - this.base, 1, dimFrom, -1]
    // The last hit's pulse starts half a rise after it arrives (SEARCH_GLSL's pAge).
    this.searchEnd = now + Math.max(SEARCH_DIM_MS, SEARCH_SPREAD_MS + SEARCH_RISE_MS / 2 + SEARCH_PULSE_MS)
    if (!this.on) this.settleSearch()
    this.upload(this.deps.shown().items.length)
    if (this.on) this.schedule()
  }
  get searching() { return this.search !== null }
  /** The marks a clicked memory keeps (null: none); a lit search is sent again with them. */
  setKept(kept: ReadonlySet<string> | null) {
    if (kept === this.kept) return
    this.kept = kept
    if (this.search) this.upload(this.deps.shown().items.length)
  }
  /** Follow a light/dark switch; a stopped runner has no tick to read the theme. */
  retheme() { this.uniforms.light[3] = this.deps.dark() ? 1 : 0 }
  private settleSearch() { if (this.search) this.search.dimFrom = 1; this.uniforms.search[1] = 2; this.uniforms.search[2] = 0; this.uniforms.search[3] = -1; this.searchExit = null }
  private endSearch() {
    this.search = null; this.searchExit = null; this.searchEnd = 0; this.searchMatches = null
    this.uniforms.search = [0, 0, 0, -1]
    this.upload(this.deps.shown().items.length)
  }
  get running() { return this.on }
  private cancel() {
    if (this.frame !== null) cancelAnimationFrame(this.frame)
    this.frame = null
  }
  push(frame: ActivityFrame) {
    // A lit search is the focus: recall lights nothing while it holds.
    if (!this.on || this.search || !Array.isArray(frame.ids)) return
    // Ids are salted per layout file, the same across placements, so a frame
    // lights its memories by id whatever placement it was read at. Each cluster
    // keeps its first origin; an id the drawn picture lacks lights nothing.
    const shown = this.indexed()
    for (const id of frame.ids) {
      const hit = typeof id === 'string' ? this.index.get(id) : undefined
      if (hit === undefined) continue
      const cluster = shown.items[hit].cluster
      if (!this.queue.has(cluster)) this.queue.set(cluster, id)
    }
    if (this.queue.size) this.schedule()
  }
  reset() { this.items = null; this.queue.clear(); this.clearLights() }
  /** Upload what is lit again once the canvas holds the shown marks' positions:
   *  buffers sent before the new points were in place did not match their count. */
  refit() { if (this.uploaded || this.search) this.upload(this.deps.shown().items.length) }
  /** A camera pick changes indices, not the retained memories' activation clocks. */
  remap(before: readonly GraphNodeRow[]) {
    const shown = this.indexed(), lights = new Map<number, Light>()
    for (const [i, light] of this.lights) {
      const id = before[i]?.id
      const next = id === undefined ? undefined : this.index.get(id)
      if (next !== undefined) lights.set(next, light)
    }
    this.lights = lights
    if (!lights.size) this.end = 0
    // A search is packed by id, so the new indices need its buffers again too.
    if (this.uploaded || this.search) this.upload(shown.items.length)
  }
  dispose() { this.cancel(); this.on = false }
  private clearLights() {
    this.lights.clear(); this.end = 0
    if (this.uploaded || this.search) this.upload(this.deps.shown().items.length)
  }
  /** The next step, on the next animation frame. */
  private schedule() {
    if (!this.on || this.frame !== null) return
    this.frame = requestAnimationFrame(() => { this.frame = null; this.tick() })
  }
  private indexed() {
    const shown = this.deps.shown()
    if (this.items !== shown.items) {
      this.items = shown.items; this.index = new Map()
      shown.items.forEach((n, i) => this.index.set(n.id, i))
      this.members = byCluster(shown.items as GraphNodeRow[])
    }
    return shown
  }
  private lightHits(now: number) {
    if (!this.queue.size) return false
    const shown = this.indexed()
    for (const [i, l] of this.lights) if (lightEnd(l) <= now) this.lights.delete(i)
    // Waiting clusters light in arrival order, whatever kind of read named them.
    let marks = 0
    for (const [cluster, id] of this.queue) {
      if (marks >= STEP_MARKS) break
      this.queue.delete(cluster)
      const hit = this.index.get(id)
      if (hit === undefined) continue
      const s = spread({ hit, now, items: shown.items as GraphNodeRow[], members: this.members })
      marks += s.lights.size
      for (const [i, l] of s.lights) this.lights.set(i, l)
      this.end = Math.max(this.end, s.end)
    }
    this.upload(shown.items.length)
    return true
  }
  /** Upload distance-derived arrivals and holds once; all holds end together. */
  private upload(n: number, tries = 0) {
    const g = this.deps.graph(); if (!g) return
    const packed = this.search ? packSearch(this.search, this.deps.shown(), this.base, this.kept) : null
    const at = packed?.at ?? new Float32Array(n).fill(-1), hold = packed?.strength ?? new Float32Array(n)
    if (!packed) for (const [i, l] of this.lights) {
      if (i >= n) continue
      at[i] = Math.max(0, l.at - this.base)
      hold[i] = (l.hold + l.s) * (l.instant ? -1 : 1)
    }
    const upload = (g as unknown as { setPointActivity?: (at: Float32Array, strength: Float32Array) => boolean | undefined }).setPointActivity
    if (upload) {
      // cosmos.gl takes the new point count only at its next draw, so buffers sent
      // right after the marks changed are refused; they are sent again a frame later.
      if (upload.call(g, at, hold) === false && tries < UPLOAD_TRIES) requestAnimationFrame(() => { if (this.deps.shown().items.length === n) this.upload(n, tries + 1) })
    } else { g.setPointImageIndices(at); g.setPointImageSizes(hold); if (this.deps.draw) this.deps.draw(); else g.render(0, 0) }
    this.uploaded = this.lights.size > 0 || !!packed
  }
  private tick() {
    if (!this.on) return
    const now = this.now(), lit = this.lightHits(now)
    this.uniforms.light[3] = this.deps.dark() ? 1 : 0
    this.uniforms.clock[0] = now - this.base
    if (this.search && this.searchExit !== null && now >= this.searchEnd) this.endSearch()
    // One point draw lands at or past the deadline, so no hit keeps a mid-pulse frame.
    const searchMoving = !!this.search && (now < this.searchEnd || this.lastDraw < this.searchEnd)
    const active = lit || now < this.end || searchMoving, g = this.deps.graph()
    // Lit marks change every frame: cosmos.gl draws them, unless the camera already does.
    if (g && (active || this.lights.size) && now - this.deps.movedAt() >= 150) { this.lastDraw = now; queueDraw(g) }
    if (!active) this.lights.clear()
    // Once the last light and the search's last pulse are done and nothing is queued, no frame is asked for.
    if (active || this.queue.size) this.schedule()
  }
}
/** Queue a draw without forcing cosmos.gl to collect GPU picking synchronously. */
export function queueDraw(g: CosmosGraph) {
  const own = (g as unknown as { requestRender?: () => void }).requestRender
  if (own) own.call(g); else g.renderOneFrame()
}
