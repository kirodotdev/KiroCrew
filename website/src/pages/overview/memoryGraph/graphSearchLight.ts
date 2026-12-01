/**
 * A search lights its hits the way activation spreads: the best match first,
 * then each next one by its rank, so the light travels across the topics while
 * everything else fades back in the same beat. The look runs in the patched
 * point shader (scripts/cosmos-graph-activity.mjs); this module only plans when
 * each mark lights and packs that into the two per-point buffers the shader reads.
 */
import type { GraphCluster, GraphNodeRow } from '../../../api/client/memory'
import { easeOut, type LitMatch } from './graphLight'

/** From the best match lighting to the last one starting to. */
export const SEARCH_SPREAD_MS = 900
/** One mark's rise to full light. */
export const SEARCH_RISE_MS = 220
/** The rest of the graph fades back over the spread, so both land together. */
export const SEARCH_DIM_MS = SEARCH_SPREAD_MS + SEARCH_RISE_MS
/** Clearing a search returns every mark over this long. */
export const SEARCH_EXIT_MS = 380
/** The best hits pulse once as they land. */
export const SEARCH_PULSE_TOP = 10
/** The pulse: a quick rise, then a slower fall, after the mark's own rise. */
export const SEARCH_PULSE_MS = 700
/** Below 1 the earliest ranks come fastest, so the best few read as the source. */
const RANK_CURVE = 0.7

/** One hit's plan: when it starts to light (ms on the runner's clock), how bright, and if it pulses. */
export type SearchHit = { at: number; glow: number; pulse: boolean }
/** A lit search on the runner's clock: when it began, how dim the graph already was, and its hits. */
export type SearchPlan = { start: number; dimFrom: number; hits: Map<string, SearchHit>; clusters: Map<number, SearchHit> }

const clamp01 = (t: number) => Math.min(1, Math.max(0, t))

/** When the hit of rank *rank* (0 best) of *n* starts to light, after the search began. */
export function rankDelay(rank: number, n: number): number {
  return n > 1 ? SEARCH_SPREAD_MS * (rank / (n - 1)) ** RANK_CURVE : 0
}

/**
 * The plan for the server's matches. Rank is by score (best first; ties keep the
 * server's order). Glow is relative to this set, so the best is always brightest.
 * With reduced motion everything has already landed: *start* is far in the past.
 */
export function planSearch(matches: readonly LitMatch[], start: number, dimFrom: number): SearchPlan {
  const ranked = matches.map((m, i) => ({ m, i })).sort((a, b) => b.m.score - a.m.score || a.i - b.i).map(r => r.m)
  let lo = Infinity, hi = -Infinity
  for (const m of ranked) { lo = Math.min(lo, m.score); hi = Math.max(hi, m.score) }
  const span = hi - lo, hits = new Map<string, SearchHit>(), clusters = new Map<number, SearchHit>()
  ranked.forEach((m, rank) => {
    const hit = { at: start + rankDelay(rank, ranked.length), glow: span > 1e-6 ? (m.score - lo) / span : 1, pulse: rank < SEARCH_PULSE_TOP }
    hits.set(m.id, hit)
    // A topic lights when its best hit does.
    if (!clusters.has(m.cluster)) clusters.set(m.cluster, { at: hit.at, glow: 1, pulse: hit.pulse })
  })
  return { start, dimFrom, hits, clusters }
}

/** How dim the rest of the graph is at *now* (0 none, 1 fully back): where a new search starts from. */
export function dimAt(plan: SearchPlan | null, now: number, exitAt: number | null): number {
  if (!plan) return 0
  const dim = plan.dimFrom + (1 - plan.dimFrom) * easeOut(clamp01((now - plan.start) / SEARCH_DIM_MS))
  return exitAt === null ? dim : dim * (1 - easeOut(clamp01((now - exitAt) / SEARCH_EXIT_MS)))
}

/**
 * The per-point buffers for the shown marks: arrival in ms on the shader's clock
 * (-1 for a mark that is not a hit), and the glow packed with the pulse flag
 * (glow 0..0.999, plus 1 when it pulses). *base* is the runner clock's zero.
 */
export function packSearch(plan: SearchPlan, shown: { mode: 'clusters' | 'nodes'; items: readonly (GraphCluster | GraphNodeRow)[] }, base: number) {
  const n = shown.items.length, at = new Float32Array(n).fill(-1), strength = new Float32Array(n)
  shown.items.forEach((item, i) => {
    const hit = shown.mode === 'clusters' ? plan.clusters.get((item as GraphCluster).id) : plan.hits.get((item as GraphNodeRow).id)
    if (!hit) return
    // A mark lit before the clock began (reduced motion) shows at once.
    at[i] = Math.max(0, hit.at - base)
    strength[i] = Math.min(0.999, hit.glow) + (hit.pulse ? 1 : 0)
  })
  return { at, strength }
}
