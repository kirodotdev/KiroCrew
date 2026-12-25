/**
 * The memories a search found: each hit's glow by how well it matched, and the
 * hits per topic, for the names and the links between hits. The marks themselves
 * light in the point shader (graphSearchLight). Pure helpers.
 */
import type { Rgb } from './graphColors'
import { LINK_DIM_SHARE, LINK_LIT_ALPHA } from './graphView'

/** One memory the server lit: its cluster and its score (1 for a word match). */
export type LitMatch = { id: string; cluster: number; score: number }

/** A lit set: each hit's glow (0 weakest to 1 best of this set) and the hits per cluster. */
export type Lit = { glow: Map<string, number>; clusters: Map<number, number> }

/** A drawn mark: colour, opacity and size in CSS px. */
export type Mark = { rgb: Rgb; alpha: number; px: number }

/**
 * The lit set for the server's matches. Glow is relative to the set's own range,
 * so the best match of any search is the brightest and the weakest still shows.
 */
export function litFrom(matches: LitMatch[]): Lit {
  let lo = Infinity, hi = -Infinity
  for (const m of matches) { lo = Math.min(lo, m.score); hi = Math.max(hi, m.score) }
  const span = hi - lo
  const glow = new Map<string, number>(), clusters = new Map<number, number>()
  for (const m of matches) {
    glow.set(m.id, span > 1e-6 ? (m.score - lo) / span : 1)
    clusters.set(m.cluster, (clusters.get(m.cluster) ?? 0) + 1)
  }
  return { glow, clusters }
}

export const lerp = (a: number, b: number, t: number) => a + (b - a) * t

/** How much stronger a link between two hits is drawn than unlit. */
export const LIT_LINK_GAIN = 3

/** A link's opacity under a lit set, from its unlit *alpha*: stronger when it
 *  joins two hits, so related hits read as one firing, and dimmed otherwise. */
export function litLinkAlpha(alpha: number, lit: Lit | null, a: string, b: string): number {
  if (!lit) return alpha
  return lit.glow.has(a) && lit.glow.has(b) ? Math.min(LINK_LIT_ALPHA, alpha * LIT_LINK_GAIN) : alpha * LINK_DIM_SHARE
}

/** A topic's name while a set is lit: its hits counted after it. */
export const litTopic = (label: string, hits: string) => `${label} · ${hits}`

/** A fade between two lit sets (or none): where it started, where it goes, how far it is. */
export type Fade = { from: Lit | null; to: Lit | null; t: number }

/** The ease every fade uses: the dashboard's ease-out, as the camera moves. */
export const easeOut = (t: number) => 1 - (1 - t) ** 3
