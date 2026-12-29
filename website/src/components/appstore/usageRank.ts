/**
 * usageRank — the App Store's "Recommended" order for the All apps list.
 *
 * ## Order
 *
 * The first `top` rows are split. About 80% are SCORE slots: scored apps drawn
 * without repeats, each with weight `score ** SCORE_WEIGHT_POWER`, so a better
 * app shows up more often and higher, but the same few apps do not hold every
 * slot for everyone. A fixed best-8 would give those eight apps all the
 * first-screen exposure, and so most new installs and data, whether or not
 * they are really better than the ninth (see
 * docs/request-for-change/rfc-app-store-recommended-score-slots.md). The
 * rest are EXPLORE picks, drawn at random from every app not already drawn
 * (lower-scored apps and apps with no score yet). Without the explore slots a
 * new app has no usage, so it never reaches the first screen, so it never gets
 * usage. After the first `top` rows the list continues in score order, then the
 * apps with no score, by name. A list of `top` rows or fewer has nothing
 * beyond its first screen to explore from, so it keeps plain score order.
 * When no row has a score (the document is not
 * published, or could not be read) the list is plain name order, explore
 * included: random picks with nothing to rank against would only shuffle it.
 *
 * ## Scores
 *
 * One aggregate number per app (how many of the people who turn an app on open
 * it, and how few uninstall it), published as `usage-scores.json` beside the
 * official catalog and delivered on the registry listing as `usageScores`, so a
 * ranking change is a catalog publish, not a client release. Nothing about this
 * user is sent anywhere to rank the list. Only first-party rows are scored: a
 * row from an added registry may reuse an official app's name, and must not
 * inherit that app's standing.
 *
 * ## Randomness
 *
 * The score-slot draw and the explore picks come from a seed of the UTC day and a random id kept in
 * this browser, so the list holds still across refreshes for a day and differs
 * between people. The id never leaves the browser.
 */
import { safeGetItem, safeSetItem } from '../../utils/safeStorage'

/** Rows on the store's first screen: five lines of two on a desktop. */
export const RECOMMENDED_TOP = 10
/** Share of those rows given to explore picks. */
export const EXPLORE_SHARE = 0.2
/**
 * How strongly a higher score wins a score slot: an app with a 10% higher
 * score is drawn about 2.1 times as often (1.1 ** 8). With the scores published
 * for 2026-12-01..07 the best app is on the first screen about 94% of days and
 * the 9th about 32%, against 100% and 6% for a fixed best-8.
 */
export const SCORE_WEIGHT_POWER = 8

const SEED_KEY = 'kc.appStore.exploreSeed.v1'

const NO_SCORES: Readonly<Record<string, number>> = Object.freeze({})

type Rankable = { name: string; displayName: string; _registry?: string }

/** The app's usage score, or undefined when it has none (new, or not first-party). */
export function usageScore(app: Rankable, scores: Readonly<Record<string, number>>): number | undefined {
  if (app._registry) return undefined
  const s = scores[app.name]
  return typeof s === 'number' && Number.isFinite(s) ? s : undefined
}

/** 32-bit FNV-1a: turns the seed string into a PRNG state. */
function hashSeed(seed: string): number {
  let h = 0x811c9dc5
  for (let i = 0; i < seed.length; i++) {
    h ^= seed.charCodeAt(i)
    h = Math.imul(h, 0x01000193)
  }
  return h >>> 0
}

/** mulberry32: small, fast, and the same sequence for the same seed. */
function rng(seed: string): () => number {
  let a = hashSeed(seed)
  return () => {
    a = (a + 0x6d2b79f5) >>> 0
    let t = a
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

/** Today's seed for this browser: UTC day plus a random id stored locally. */
export function exploreSeed(now: Date = new Date()): string {
  let id = safeGetItem(SEED_KEY)
  if (!id) {
    id = Math.random().toString(36).slice(2, 12)
    safeSetItem(SEED_KEY, id)
  }
  return `${now.toISOString().slice(0, 10)}:${id}`
}

export type RankOptions = {
  seed: string
  /** Published scores by app name; missing means none, which keeps name order. */
  scores?: Readonly<Record<string, number>>
  top?: number
  exploreShare?: number
  compare?: (a: string, b: string) => number
}

/**
 * Apps in Recommended order, as a NEW array (the input is a React Query cache
 * value other readers share).
 */
export function rankByUsage<T extends Rankable>(apps: readonly T[], opts: RankOptions): T[] {
  const scores = opts.scores ?? NO_SCORES
  const top = opts.top ?? RECOMMENDED_TOP
  const compare = opts.compare ?? ((a, b) => (a < b ? -1 : a > b ? 1 : 0))
  const ranked = [...apps].sort((a, b) => {
    const sa = usageScore(a, scores)
    const sb = usageScore(b, scores)
    if (sa !== undefined && sb !== undefined && sa !== sb) return sb - sa
    if ((sa === undefined) !== (sb === undefined)) return sa === undefined ? 1 : -1
    return compare(a.displayName, b.displayName) || compare(a.name, b.name)
  })
  if (!ranked.some(app => usageScore(app, scores) !== undefined)) return ranked
  // Explore slots need rows beyond the first screen to draw from. On a list of
  // `top` rows or fewer (a narrow category, say) the only candidates would be
  // the lowest-ranked rows, so the same bottom row would jump up every day for
  // every user; such a list keeps plain score order instead.
  if (ranked.length <= top) return ranked
  const slots = top
  const explore = Math.round(slots * (opts.exploreShare ?? EXPLORE_SHARE))
  const kept = slots - explore
  const next = rng(opts.seed)
  // Score slots: a weighted draw without repeats (Gumbel-max: order by log
  // weight plus Gumbel noise), so the order inside them varies too. With too
  // few scored apps, unscored apps fill the rest of the score slots by name.
  const keyed: Array<[T, number]> = []
  for (const app of ranked) {
    const s = usageScore(app, scores)
    if (s === undefined) continue
    keyed.push([app, SCORE_WEIGHT_POWER * Math.log(Math.max(s, Number.MIN_VALUE)) - Math.log(-Math.log(next()))])
  }
  const drawn = keyed.sort((a, b) => b[1] - a[1]).slice(0, kept).map(([app]) => app)
  const inHead = new Set(drawn)
  const head = [...drawn, ...ranked.filter(app => !inHead.has(app)).slice(0, kept - drawn.length)]
  head.forEach(app => inHead.add(app))
  const pool = ranked.filter(app => !inHead.has(app))
  // Partial Fisher-Yates over the pool: `explore` distinct picks.
  for (let i = 0; i < explore && i < pool.length; i++) {
    const j = i + Math.floor(next() * (pool.length - i))
    ;[pool[i], pool[j]] = [pool[j], pool[i]]
  }
  const picks = pool.slice(0, explore)
  picks.forEach(app => inHead.add(app))
  // Spread the picks through the first screen rather than parking them last.
  picks.forEach((app, k) => {
    head.splice(Math.min(head.length, Math.floor(((k + 1) * slots) / (explore + 1))), 0, app)
  })
  return [...head, ...ranked.filter(app => !inHead.has(app))]
}
