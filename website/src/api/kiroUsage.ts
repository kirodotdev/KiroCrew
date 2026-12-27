/**
 * The one parser for the `/api/sessions/usage` envelope.
 *
 * Both readers of that envelope share it: the top-bar credit pill's query in
 * `shell/topbar/kiroUsageReadout.tsx` (the polled GET) and the account modal's Refresh button (the POST to
 * `/api/sessions/usage/refresh`, which answers with the same `{usage}` shape).
 * One parser means the reading the modal shows after a click can never be
 * normalized differently from the reading the pill polls thirty seconds later.
 */
import type { KiroAddOnPack, KiroExtraCredits, KiroUsagePause, KiroUsagePausePayload } from './kiroUsageTypes'
import type { KiroAddOnCredits, KiroAmounts, KiroAmountsPayload, KiroCreditPool, KiroCreditUsage, KiroUsagePayload, KiroUsageWindow } from './client'

const MAX_KIRO_BONUS_GRANT_NAME_CHARS = 100
// Matches the gateway's usage API credit cap; well below 2**53.
const MAX_KIRO_BONUS_CREDITS = 1_000_000_000
const MAX_KIRO_BONUS_DAYS_LEFT = 3_650
// Bounds on the gateway's usage windows (the service sends at most five, each
// 0 to 100 used, with a short name).
const MAX_KIRO_WINDOWS = 5
const MAX_KIRO_WINDOW_NAME_CHARS = 60
const MAX_KIRO_ADD_ON_PACKS = 5

/** One validated window, or `undefined` for a malformed one. */
function parseUsageWindow(raw: unknown): KiroUsageWindow | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const { name, percent, resets_at: resetsAt } = raw as { name?: unknown; percent?: unknown; resets_at?: unknown }
  // Counted in code points, as the gateway caps it, so an emoji name is not dropped.
  if (typeof name !== 'string' || !name || [...name].length > MAX_KIRO_WINDOW_NAME_CHARS) return undefined
  if (typeof percent !== 'number' || !Number.isFinite(percent) || percent < 0 || percent > 100) return undefined
  const resets = typeof resetsAt === 'number' && Number.isFinite(resetsAt) && resetsAt > 0
    ? resetsAt * 1000
    : undefined
  return { name, percent, resetsAt: resets }
}

/** The gateway's usage windows, validated, in its order; empty when it sent none. */
function parseUsageWindows(raw: unknown): KiroUsageWindow[] {
  if (!Array.isArray(raw)) return []
  return raw.slice(0, MAX_KIRO_WINDOWS).flatMap(entry => {
    const window = parseUsageWindow(entry)
    return window ? [window] : []
  })
}

/** The usage pause the gateway sent, validated; `undefined` from a gateway that sends none. */
function parseUsagePause(raw: unknown): KiroUsagePause | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const { enabled, percent, paused_until: until, window } = raw as KiroUsagePausePayload
  if (typeof enabled !== 'boolean' || !isUsagePausePercent(percent)) return undefined
  if (typeof until !== 'number' || !Number.isFinite(until) || until <= 0) return { enabled, percent }
  const name = typeof window === 'string' && window && [...window].length <= MAX_KIRO_WINDOW_NAME_CHARS
    ? window
    : undefined
  return { enabled, percent, pausedUntil: until * 1000, ...(name ? { window: name } : {}) }
}

/** The shares the gateway's `agent.usage_pause_percent` accepts: a whole number, 1 to 100. */
export const USAGE_PAUSE_MIN_PERCENT = 1
export const USAGE_PAUSE_MAX_PERCENT = 100

export function isUsagePausePercent(value: unknown): value is number {
  return Number.isInteger(value)
    && (value as number) >= USAGE_PAUSE_MIN_PERCENT
    && (value as number) <= USAGE_PAUSE_MAX_PERCENT
}

/** Money used and granted, when both are sent and sane; `{}` otherwise, so the view shows credits. */
function parseAmounts(raw: KiroAmountsPayload): KiroAmounts {
  const { used_amount: used, limit_amount: limit } = raw
  const ok = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v) && v >= 0
  return ok(used) && ok(limit) && limit > 0 ? { usedAmount: used, limitAmount: limit } : {}
}

/** The reading's currency: a three-letter code, or `undefined`. */
function parseCurrency(raw: unknown): string | undefined {
  return typeof raw === 'string' && /^[A-Z]{3}$/.test(raw) ? raw : undefined
}

/** A credit count within the gateway's bound, or `undefined`. */
function credits(raw: unknown): number | undefined {
  return typeof raw === 'number' && Number.isFinite(raw) && raw >= 0 && raw <= MAX_KIRO_BONUS_CREDITS
    ? raw
    : undefined
}

/** Whole days left on a grant or pack within the gateway's bound, or `undefined`. */
function daysLeft(raw: unknown): number | undefined {
  return typeof raw === 'number' && Number.isFinite(raw) && raw >= 0 && raw <= MAX_KIRO_BONUS_DAYS_LEFT
    ? raw
    : undefined
}

/** The packs the gateway lists beside the sums, validated; a malformed one is dropped. */
function parseAddOnPacks(raw: unknown): KiroAddOnPack[] {
  if (!Array.isArray(raw)) return []
  return raw.slice(0, MAX_KIRO_ADD_ON_PACKS).flatMap(entry => {
    if (!entry || typeof entry !== 'object') return []
    const pack = entry as { used?: unknown; total?: unknown; days_left?: unknown }
    const used = credits(pack.used)
    const total = credits(pack.total)
    if (used === undefined || total === undefined || total <= 0) return []
    return [{ used, total, daysLeft: daysLeft(pack.days_left), ...parseAmounts(entry as KiroAmountsPayload) }]
  })
}

/** The purchased credit packs, summed and validated; `undefined` when the gateway sent none. */
function parseAddOnCredits(raw: unknown): KiroAddOnCredits | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const { left, total, packs: listed } = raw as { left?: unknown; total?: unknown; packs?: unknown }
  // A sum, so not held to the one-pack bound `credits()` applies.
  const finite = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) && v >= 0 ? v : undefined)
  const l = finite(left)
  const t = finite(total)
  if (l === undefined || t === undefined || t <= 0) return undefined
  const packs = parseAddOnPacks(listed)
  return {
    left: Math.min(l, t),
    total: t,
    ...parseAmounts(raw as KiroAmountsPayload),
    ...(packs.length > 0 ? { packs } : {}),
  }
}

/** The kinds of credits that can pay once a window is spent, validated; an unknown kind is dropped. */
function parseExtraCredits(raw: unknown[]): KiroExtraCredits[] {
  return raw.flatMap((entry: unknown) => {
    const { kind, until } = (entry ?? {}) as { kind?: unknown; until?: unknown }
    if (kind !== 'bonus' && kind !== 'add_on') return []
    return [{ kind, ...(typeof until === 'number' && Number.isFinite(until) ? { until: until * 1000 } : {}) }]
  })
}

/** The organization's shared credit pool, validated; `undefined` when the gateway sent none. */
function parseCreditPool(raw: unknown): KiroCreditPool | undefined {
  if (!raw || typeof raw !== 'object') return undefined
  const { used, total } = raw as { used?: unknown; total?: unknown }
  const u = credits(used)
  if (u === undefined) return undefined
  const t = credits(total)
  return t !== undefined && t > 0 ? { used: u, total: t } : { used: u }
}

/**
 * What the envelope resolves to: a reading, or one of the terminal sentinels the
 * pill and modal branch on, or `null` while the gateway's cache is still warming.
 * `null` is the only value that means "still loading".
 */
export type KiroUsageNoReadingState =
  | KiroAccountOnly
  | 'none'
  | 'signin-required'
  | 'signin-rejected'
  | 'api-key'
  | 'api-key-no-credits'
  | 'no-limit'
  | null

export type KiroUsageSettledNoReadingState = Exclude<KiroUsageNoReadingState, null>

/** An enabled usage pause beside a settled state with no current usage reading. */
export interface KiroUsagePauseState<TState = KiroUsageSettledNoReadingState> {
  usagePauseState: true
  state: TState
  usagePause: KiroUsagePause
}

export type KiroUsageState =
  | KiroCreditUsage
  | KiroUsageNoReadingState
  | KiroUsagePauseState

export function isUsagePauseState(value: unknown): value is KiroUsagePauseState<unknown> {
  return typeof value === 'object'
    && value !== null
    && (value as { usagePauseState?: unknown }).usagePauseState === true
}

export function unwrapUsagePauseState<TState>(value: TState | KiroUsagePauseState<TState>): TState {
  return isUsagePauseState(value) ? value.state as TState : value as TState
}

/**
 * A sign-in with no balance (`reason: account_unproven`): the whoami names
 * the provider and no user, so only the account type is known. The gateway
 * publishes this state only when email and start URL are absent, so the type
 * is the one field it carries.
 */
export interface KiroAccountOnly {
  accountOnly: true
  accountType?: string
}

/** True for the signed-in-account-without-a-balance state. */
export const isAccountOnly = (state: unknown): state is KiroAccountOnly =>
  typeof state === 'object' && state !== null && (state as { accountOnly?: unknown }).accountOnly === true

/**
 * The gateway sends `windows` only when the usage service reports them, and such a
 * reading carries no monthly credit fields; a payload without them parses as the
 * monthly reading it always was.
 */
export function parseKiroUsagePayload(
  d: { usage?: KiroUsagePayload; usage_pause?: KiroUsagePausePayload } | undefined,
): KiroUsageState {
  const u: KiroUsagePayload = d?.usage || {}
  const windows = parseUsageWindows(u.windows)
  const usagePause = parseUsagePause(d?.usage_pause)
  const currency = parseCurrency(u.currency)
  const str = (v: unknown) => (typeof v === 'string' && v ? v : undefined)
  const identity = {
    stale: u.stale === true,
    account: str(u.account),
    email: str(u.email),
    accountType: str(u.account_type),
    startUrl: str(u.start_url),
    userId: str(u.user_id),
  }
  const bars = {
    ...(windows.length > 0 ? { windows } : {}),
    ...(Array.isArray(u.extra_credits) ? { extraCredits: parseExtraCredits(u.extra_credits) } : {}),
    ...(currency ? { currency } : {}),
    ...(u.can_upgrade === true ? { canUpgrade: true } : {}),
    ...(u.can_buy_add_ons === true ? { canBuyAddOns: true } : {}),
    ...(windows.length > 0 && usagePause ? { usagePause } : {}),
  }
  const addOnCredits = parseAddOnCredits(u.add_on_credits)
  const creditPool = parseCreditPool(u.credit_pool)
  const packs = {
    ...(addOnCredits ? { addOnCredits } : {}),
    ...(creditPool ? { creditPool } : {}),
  }
  // Bonus grants come from untrusted CLI output. Validate every field so
  // one malformed grant cannot poison the readout or account panel.
  const bonusCredits = parseBonusCredits(u.bonus_credits)
  // Kiro credit plan (internal) — the only usage this pill surfaces.
  // Number.isFinite guards against a stray NaN ever rendering as "NaN / NaN".
  if (typeof u.credits_plan === 'number' && Number.isFinite(u.credits_plan)) {
    const limit = Math.round(u.credits_plan)
    // credits_used is the real total (backend sets it to covered + overage);
    // fall back to 0 (not the limit) when the source omits it, so a partial
    // payload never implies a maxed plan.
    const used = typeof u.credits_used === 'number' && Number.isFinite(u.credits_used)
      ? Math.round(u.credits_used)
      : 0
    const overage = typeof u.credits_overage === 'number' && Number.isFinite(u.credits_overage)
      ? u.credits_overage
      : Math.max(0, used - limit)
    const parsedOverageRate = typeof u.overage_rate === 'number'
      ? u.overage_rate
      : Number.parseFloat(u.overage_rate ?? '')
    const normalized: KiroCreditUsage = {
      used,
      limit,
      overage,
      resets: u.resets,
      plan: u.plan,
      costUsd: u.cost_usd,
      overageRate: Number.isFinite(parsedOverageRate) ? parsedOverageRate : undefined,
      bonusCredits,
      ...packs,
      ...bars,
      ...identity,
    }
    return normalized
  }
  // A shared credit pool's user with no personal limit: the used amount is the
  // reading. There is no balance, so `limit` is 0 and the views draw no bar.
  const poolUsed = credits(u.credits_used)
  if (u.credits_no_limit === true && poolUsed !== undefined) {
    return {
      // Not rounded here: a used amount under one credit stays visible, and each
      // view rounds when it formats the figure.
      used: poolUsed,
      limit: 0,
      overage: 0,
      noLimit: true,
      resets: u.resets,
      plan: str(u.plan),
      bonusCredits,
      ...packs,
      ...bars,
      ...identity,
    }
  }
  // A reading of usage windows: the gateway sends no monthly credit numbers beside
  // them, so the credit fields are zero and the views draw the window bars, the
  // bonuses and the packs.
  if (windows.length > 0 && u.available !== false) {
    return {
      used: 0,
      limit: 0,
      overage: 0,
      plan: str(u.plan),
      costUsd: u.cost_usd,
      bonusCredits,
      ...packs,
      ...bars,
      ...identity,
    }
  }
  const noReading = parseNoReading(u)
  return usagePause?.enabled && noReading !== null
    ? { usagePauseState: true, state: noReading, usagePause }
    : noReading
}

/** The bonus grants of a reading, validated; empty when the gateway sent none. */
function parseBonusCredits(raw: KiroUsagePayload['bonus_credits']): KiroCreditUsage['bonusCredits'] {
  return Array.isArray(raw)
    ? raw.flatMap(grant => {
        if (
          !grant
          || typeof grant.name !== 'string'
          || !grant.name
          // Counted in code points, as the gateway caps it.
          || [...grant.name].length > MAX_KIRO_BONUS_GRANT_NAME_CHARS
          || typeof grant.used !== 'number'
          || !Number.isFinite(grant.used)
          || grant.used < 0
          || grant.used > MAX_KIRO_BONUS_CREDITS
          || typeof grant.total !== 'number'
          || !Number.isFinite(grant.total)
          || grant.total <= 0
          || grant.total > MAX_KIRO_BONUS_CREDITS
          || (grant.days_left !== undefined
            && (typeof grant.days_left !== 'number'
              || !Number.isFinite(grant.days_left)
              || grant.days_left < 0
              || grant.days_left > MAX_KIRO_BONUS_DAYS_LEFT))
        ) return []
        return [{
          name: grant.name,
          used: grant.used,
          total: grant.total,
          daysLeft: grant.days_left,
          ...parseAmounts(grant),
        }]
      })
    : []
}

/** The terminal sentinel, or `null`, for an envelope that carries no reading. */
function parseNoReading(u: KiroUsagePayload): KiroUsageNoReadingState {
  // No reading (kiro-cli absent, or neither the API nor the /usage scrape
  // produced a plan) -> 'none': on a Kiro harness or beside a Bot on KAS a dash
  // whose modal carries the Refresh that can fill it, so the segment stays on
  // screen; elsewhere shell/topbar/kiroUsageReadout.tsx hides the segment (see
  // isKiroHarness and kasInUse). No readable Kiro credential -> terminal, with its remedy
  // named: sign in again. Empty cache (Kiro warming) -> spinner. On kiro-cli,
  // API-key auth with no stored login is not a terminal state: the /usage scrape
  // returns the real balance for it just as it does for an SSO sign-in, so it
  // resolves to a reading. A KIRO_API_KEY beside a stored login, or the key the
  // built-in engine signs in with, is `api-key`, below.
  if (u.available === false) {
    // `signin-rejected`: the API refused a credential, so a read failed.
    // `signin-required`: no credential was read, so there may be no sign-in.
    if (u.reason === 'signin_required') {
      return u.credential_rejected === true ? 'signin-rejected' as const : 'signin-required' as const
    }
    // The sessions run on a KIRO_API_KEY while kiro-cli's own login is another
    // identity, or the built-in engine signs in with the key: the gateway reads
    // no balance for the key's account. Permanent until the key is removed, so a
    // terminal state like `signin-required`, with no refresh to offer.
    if (u.reason === 'api_key') return 'api-key' as const
    // The usage service refused the key itself: it can chat, and its credits cannot be read.
    if (u.reason === 'api_key_no_credits') return 'api-key-no-credits' as const
    if (u.reason === 'account_unproven') {
      const type = u.account_type
      return { accountOnly: true, accountType: typeof type === 'string' && type ? type : undefined }
    }
    // `no-limit`: the usage service reports a used amount and no credit limit
    // for this account, so there is no balance to show, now or on a re-read.
    if (u.reason === 'plan_without_limit') return 'no-limit' as const
    return 'none' as const
  }
  return null
}

/** Fast poll while the reading has not settled; the steady cadence once it has. */
export const KIRO_USAGE_WARMING_POLL_MS = 2_500
export const KIRO_USAGE_STEADY_POLL_MS = 30_000

/**
 * How often the credit pill should re-poll `/api/sessions/usage`, given the last
 * settled state and whether the last read errored.
 *
 * The gateway serves the reading from a cache that the GET itself warms in the
 * background: a reopen hits an empty cache (`null`) and, before kiro-cli
 * readiness is verified, a 503 the query surfaces as an error with no data. At
 * the steady cadence each of those unsettled reads costs a full interval before
 * the next poll sees the warmed value, so the pill sits "checking" for roughly
 * two intervals after a reopen. Polling fast while the state is unsettled
 * collapses that wait to a couple of seconds; a settled state — a real reading,
 * or a terminal `none` / `api-key` / `no-limit` / `signin-required` / `signin-rejected` the next poll would not
 * change — drops back to the steady cadence so a resolved pill is not polled
 * every few seconds forever.
 *
 * `null` is the warming cache. `isError` is the pre-readiness 503 (and any other
 * failed read): the query holds no data, so `state` is `null` there too, but it
 * is called out explicitly because an errored read is exactly the boot condition
 * this acceleration targets.
 *
 * The fast cadence is bounded by `settledReads`, the number of reads the query
 * has finished so far (data plus error updates). A reopen settles within a few
 * reads; a state that never settles — a signed-out kiro-cli's standing 503, a
 * gateway that is down, a cache that stays empty — or a pill that had a reading
 * and then starts failing is past the cap, so it falls back to the steady
 * cadence instead of polling 12x faster for as long as the tab is open.
 */
export const KIRO_USAGE_WARMING_MAX_READS = 12

/**
 * A failed read backs off: the warming cadence doubles with each failure
 * (`failedReads`, the errors the query has settled so far), up to the steady
 * cadence. A boot 503 is retried in seconds; a standing one (kiro-cli missing
 * or signed out) stops being asked every few seconds after the first few.
 */
export function kiroUsageRefetchInterval(
  state: KiroUsageState,
  isError: boolean,
  settledReads: number,
  failedReads: number,
): number {
  if (settledReads >= KIRO_USAGE_WARMING_MAX_READS) return KIRO_USAGE_STEADY_POLL_MS
  if (isError) {
    return Math.min(KIRO_USAGE_WARMING_POLL_MS * 2 ** Math.max(failedReads - 1, 0), KIRO_USAGE_STEADY_POLL_MS)
  }
  if (state === null) return KIRO_USAGE_WARMING_POLL_MS
  return KIRO_USAGE_STEADY_POLL_MS
}
