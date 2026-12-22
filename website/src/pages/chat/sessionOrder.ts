import { i18nT } from '../../i18n/t'
import { compareText, fmtDateFields } from '../../i18n/format'
import { safeGetItem } from '../../utils/safeStorage'

/**
 * Session ordering + timestamp formatting, shared by the session sidebar and
 * the collapsed-sidebar hover flyout.
 *
 * These lived inside ChatSidebar.tsx until the flyout needed the same
 * "most-recent-first" order. Two copies of a comparator drift silently — the
 * flyout would keep claiming "recent" while ranking by something else — so
 * there is one definition and both surfaces import it.
 */

/** The order a session list draws with when no choice is stored. */
export const DEFAULT_SESSION_SORT: SortKey = 'date-desc'
/** The gateway config path the sort choice is stored at. */
export const SESSION_SORT_CONFIG_PATH = 'dashboard.session_sort'
/**
 * Where earlier builds kept the choice, in this browser only. Read once by the
 * sidebar's carry-over into the gateway config and then removed; nothing else
 * reads or writes it.
 */
export const LEGACY_SESSION_SORT_STORAGE_KEY = 'mc-session-sort'
// Mirrors SESSION_SORT_MODES in src/kiro_crew/config/sections.py.
const SORT_KEYS = new Set<SortKey>([
  'date-desc', 'date-asc', 'created-desc', 'created-asc', 'name-asc', 'name-desc', 'manual', 'active-then-date',
  'unread-then-date',
])

function isSessionSortKey(raw: unknown): raw is SortKey {
  return typeof raw === 'string' && SORT_KEYS.has(raw as SortKey)
}

/**
 * A stored `dashboard.session_sort` value read as a sort key. Missing (no config
 * body yet, or an older gateway) or unknown reads as the default, the same
 * choice the gateway's loader makes.
 */
export function readSessionSortKey(raw: unknown): SortKey {
  return isSessionSortKey(raw) ? raw : DEFAULT_SESSION_SORT
}

/** The slice of the `['kirocrewConfig']` body the session sort is read from. */
export type SessionSortConfigBody = { dashboard?: { session_sort?: unknown } }

/** The browser-held choice from an earlier build, or null when absent or unknown. */
export function readLegacySessionSortKey(): SortKey | null {
  const stored = safeGetItem(LEGACY_SESSION_SORT_STORAGE_KEY)
  return isSessionSortKey(stored) ? stored : null
}

/** `manual` is the person's own drag order, kept on the gateway (each slot row
 *  carries its place as `manual_rank`). `active-then-date` is the running rows
 *  first, then the rest, each part `date-desc`; `unread-then-date` is the same
 *  with the unread rows first. */
export type SortKey = 'date-desc' | 'date-asc' | 'created-desc' | 'created-asc' | 'name-asc' | 'name-desc' | 'manual' | 'active-then-date'
  | 'unread-then-date'

/** Catalog key per sort option, the label the sort menu shows for it. */
export const SORT_LABEL_KEY: Record<SortKey, string> = {
  'date-desc': 'pages.chatSidebar.sort_newest',
  'date-asc': 'pages.chatSidebar.sort_oldest',
  'created-desc': 'pages.chatSidebar.sort_created_newest',
  'created-asc': 'pages.chatSidebar.sort_created_oldest',
  'name-asc': 'pages.chatSidebar.sort_name_asc',
  'name-desc': 'pages.chatSidebar.sort_name_desc',
  manual: 'pages.chatSidebar.sort_manual',
  'active-then-date': 'pages.chatSidebar.sort_active_then_date',
  'unread-then-date': 'pages.chatSidebar.sort_unread_then_date',
}

/** Whether the stale-session collapse applies under a sort: the sorts that end
 *  in the oldest activity. `active-then-date` and `unread-then-date` only lift
 *  running or unread rows, which are never stale. */
export function staleCollapseApplies(key: SortKey): boolean {
  return key === 'date-desc' || liftsRows(key)
}

/** The sorts that draw one set of rows above the rest, each part newest first:
 *  the running rows (`active-then-date`) or the unread ones (`unread-then-date`). */
export function liftsRows(key: SortKey): key is 'active-then-date' | 'unread-then-date' {
  return key === 'active-then-date' || key === 'unread-then-date'
}

/** The subset of a session either surface needs in order to rank it. Active
 *  slots carry ISO `last_turn_ts` / `last_ts`; history items carry epoch-seconds
 *  `modified`. */
export interface Sortable {
  title?: string
  key: string
  created?: string
  last_turn_ts?: string
  last_ts?: string
  modified?: number
  /** Place in the gateway's manual order, or null/absent when it has none. */
  manual_rank?: number | null
}

/**
 * The manual order: sessions with no place first (a new session shows at the
 * top), newest created first among them, then the placed ones by place. `rank`
 * reads a session's place; the default reads the row's own `manual_rank`, and
 * the sidebar passes the order it is drawing, which may be a gesture the
 * gateway has not answered yet.
 */
export function compareManual(
  a: Sortable,
  b: Sortable,
  rank: (item: Sortable) => number | undefined = item => item.manual_rank ?? undefined,
): number {
  const ra = rank(a)
  const rb = rank(b)
  if (ra === undefined || rb === undefined) {
    if (ra !== rb) return ra === undefined ? -1 : 1
    return compareBySort(a, b, 'created-desc')
  }
  return ra - rb
}

/** Settled activity instant of an ACTIVE slot, as the ISO string the backend
 *  sent. `last_turn_ts` moves only when a prompt arrives or a turn ends, whereas
 *  `last_ts` is the newest saved row of any role and advances on every streamed tool
 *  call — ranking or labelling a row by that makes the list churn while agents
 *  work. Display, date segmenting and the recency tint all read THIS so a row's
 *  visible timestamp cannot disagree with the position it was sorted into. */
export function slotActivityTs(
  slot: { last_turn_ts?: string; last_ts?: string; created?: string },
): string | undefined {
  return slot.last_turn_ts || slot.last_ts || slot.created // last-ts: reached only without last_turn_ts, whose rows take every bump
}

/** ISO-string -> epoch-seconds parse cache. A sidebar sort runs the comparator
 *  O(n log n) times per slots mutation and the same few hundred ISO strings
 *  recur across every run, so `new Date(iso)` per comparison is pure re-parse
 *  cost on a hot path. Bounded: cleared wholesale at a size no realistic
 *  session count reaches, so a long-lived tab cannot grow it without limit. */
const _epochCache = new Map<string, number>()
const _EPOCH_CACHE_MAX = 10000

/** Last-activity instant in epoch SECONDS, with the fallback ladder both
 *  surfaces rely on. Returns 0 for a session with no usable timestamp, which
 *  sorts it last under `date-desc`. */
export function lastActivityEpoch(item: Sortable): number {
  if (item.modified != null) return item.modified
  const iso = slotActivityTs(item)
  if (!iso) return 0
  const hit = _epochCache.get(iso)
  if (hit !== undefined) return hit
  const ms = new Date(iso).getTime()
  // An unparseable timestamp ranks as "no timestamp" rather than poisoning the
  // comparator: NaN makes every comparison false, which leaves the whole list in
  // an arbitrary order rather than just misplacing the one broken row.
  const epoch = Number.isNaN(ms) ? 0 : ms / 1000
  if (_epochCache.size >= _EPOCH_CACHE_MAX) _epochCache.clear()
  _epochCache.set(iso, epoch)
  return epoch
}

/** Shared comparator for both active sessions and history items. `lifted` is
 *  the set a `liftsRows` sort draws first (running or unread rows); a caller
 *  that passes none reads those sorts as `date-desc`. */
export function compareBySort<T extends Sortable>(
  a: T,
  b: T,
  key: SortKey,
  lifted?: (item: T) => boolean,
): number {
  if (key === 'manual') return compareManual(a, b)
  if (liftsRows(key)) {
    const ra = !!lifted?.(a)
    const rb = !!lifted?.(b)
    if (ra !== rb) return ra ? -1 : 1
    return compareBySort(a, b, 'date-desc')
  }
  if (key === 'name-asc' || key === 'name-desc') {
    // Session titles are free text, so ordering follows the app language:
    // `compareText` is case- and accent-insensitive with numeric collation, so
    // "reviewer-2" precedes "reviewer-10" instead of following it.
    const na = a.title || a.key
    const nb = b.title || b.key
    return key === 'name-asc' ? compareText(na, nb) : compareText(nb, na)
  }
  if (key === 'created-desc' || key === 'created-asc') {
    const ca = a.created || ''
    const cb = b.created || ''
    // BYTE order, deliberately not a Collator: `created` is an ISO-8601 string,
    // where lexicographic order IS chronological order. Collation weights `-`,
    // `:` and `T` at a lower level, which would make "newest first" depend on
    // the active language.
    const cmp = ca < cb ? -1 : ca > cb ? 1 : 0
    return key === 'created-desc' ? -cmp : cmp
  }
  // date-desc / date-asc: last SETTLED activity (modified epoch, else the
  // last_turn_ts → last_ts → created ISO ladder)
  const ta = lastActivityEpoch(a)
  const tb = lastActivityEpoch(b)
  return key === 'date-desc' ? tb - ta : ta - tb
}

/**
 * Pinned sessions first, then the chosen sort. Pinning is a reachability
 * promise, not a ranking hint: a pinned session the user parked stays findable
 * even when it is the least recently touched thing in the list.
 *
 * Inside the pinned group the chosen sort applies, the same as below it. The
 * person's own pinned order (`pinnedRank`) is read only under `manual`, just
 * as an unpinned row's manual place is: under "Newest" the freshest pinned
 * session is the first one. `lifted` is the set a `liftsRows` sort draws
 * first, for the pinned rows as for the rest.
 */
export function comparePinnedThenSort<T extends Sortable>(
  a: T,
  b: T,
  key: SortKey,
  pinned: ReadonlySet<string>,
  pinnedRank?: ReadonlyMap<string, number>,
  lifted?: (item: T) => boolean,
): number {
  const aPinned = pinned.has(a.key)
  const bPinned = pinned.has(b.key)
  if (aPinned !== bPinned) return aPinned ? -1 : 1
  if (key === 'manual' && aPinned && bPinned && pinnedRank) {
    const rankDiff = (pinnedRank.get(a.key) ?? Number.MAX_SAFE_INTEGER)
      - (pinnedRank.get(b.key) ?? Number.MAX_SAFE_INTEGER)
    if (rankDiff !== 0) return rankDiff
  }
  return compareBySort(a, b, key, lifted)
}

/**
 * How many local calendar days back an instant falls, seen from `now`.
 *
 * `Date.UTC` projects the LOCAL calendar fields onto fixed-length UTC days, so
 * the result counts civil days rather than elapsed time. That is what makes it
 * survive DST: a local day is not always 86_400_000 ms long, but its
 * (year, month, date) triple is unambiguous, and both sides are projected the
 * same way. Negative for a future instant, which the caller folds into today.
 *
 * Deliberately stateless. An earlier revision of this file cached the
 * local-midnight instants and kept them honest with a growing set of validity
 * terms: the clock leaving the cached day in either direction, the zone
 * changing under it, and then the offset at each cached midnight moving
 * independently of the others. Each boundary added to such a cache needs its
 * own offset probe or it silently serves a label from a day that no longer
 * begins where it did. Deriving the day index per call retires that whole class
 * -- nothing is retained, so nothing can outlive the zone it was built in --
 * and measures cheaper than the guarded cache it replaces, because comparing
 * two day indices allocates no `Date` where re-probing three midnights did.
 * It is the shape the command palette's own relative-time formatter already uses.
 */
export function localDaysAgo(now: Date, then: Date): number {
  const DAY_MS = 86_400_000
  const nowDay = Math.floor(Date.UTC(now.getFullYear(), now.getMonth(), now.getDate()) / DAY_MS)
  const thenDay = Math.floor(Date.UTC(then.getFullYear(), then.getMonth(), then.getDate()) / DAY_MS)
  return nowDay - thenDay
}

/** Relative timestamp for a session row.
 *  Accepts ISO string (active slots) or Unix epoch seconds (history `modified`). */
export function fmtRelativeTime(ts: string | number | undefined): string {
  if (ts == null) return ''
  const d = typeof ts === 'number' ? new Date(ts * 1000) : new Date(ts)
  if (isNaN(d.getTime())) return ''
  const now = new Date()
  const daysAgo = localDaysAgo(now, d)
  // Every branch read the BROWSER's locale before this, so a zh dashboard on an
  // en-US browser showed "3:04 PM" and "Jul 30". This is the twin of
  // `commandPalette/providers/recentsProvider.ts`; the two are now consistent.
  const time = fmtDateFields(d, { hour: '2-digit', minute: '2-digit' })
  if (daysAgo <= 0) return time
  // The existing catalog key, NOT `fmtRelative`: CLDR returns a lowercase
  // "yesterday", which clashed with the capitalized group header in chat-sidebar/chrome.tsx
  // that already uses this same key. One key, one casing.
  if (daysAgo === 1) return `${i18nT('pages.chatSidebar.yesterday')} ${time}`
  if (daysAgo <= 6) return `${fmtDateFields(d, { weekday: 'short' })} ${time}`
  if (d.getFullYear() === now.getFullYear()) return fmtDateFields(d, { month: 'short', day: 'numeric' })
  return fmtDateFields(d, { year: 'numeric', month: 'short', day: 'numeric' })
}
