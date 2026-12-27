/**
 * The Kiro credit-usage wire payload (`/api/sessions/usage`) and the view model
 * `api/kiroUsage.ts` normalizes it into, side by side. `api/client.ts` re-exports
 * every name here, so `KiroAccountModal` and `./client/telemetry` keep importing
 * them from the client module.
 */

/** Money used and granted, in the reading's `currency`; sent only when the service sends both. */
export interface KiroAmountsPayload {
  used_amount?: number
  limit_amount?: number
}

export interface KiroBonusCreditGrantPayload extends KiroAmountsPayload {
  name: string
  used: number
  total: number
  days_left?: number
}

/**
 * One usage window in the gateway's own normalized shape, never the usage
 * service's. `name` is the service's label for it, shown as sent; `percent`
 * is the share used (0 to 100); `resets_at` is epoch seconds, absent while
 * the window has not started.
 */
export interface KiroUsageWindowPayload {
  name: string
  percent: number
  resets_at?: number
}

/** One add-on pack: credits used and granted, and money when the service sends it. */
export interface KiroAddOnPackPayload extends KiroAmountsPayload {
  used: number
  total: number
  days_left?: number
}

/** The add-on credit packs, summed: credits left and the total, and money when the service sends it. */
export interface KiroAddOnCreditsPayload extends KiroAmountsPayload {
  left: number
  total: number
  /** At most five packs, in the order they are used; the sums above cover every pack. */
  packs?: KiroAddOnPackPayload[]
}

/** A kind of credits that can pay once a usage window is spent; `until` (epoch seconds) is when
 *  the last of them expires, absent when the service does not say. */
export interface KiroExtraCreditsPayload {
  kind: 'bonus' | 'add_on'
  until?: number
}

/** The organization's shared credit pool (`dimensionType: POOLED`). */
export interface KiroCreditPoolPayload {
  used: number
  total?: number
}

export interface KiroUsagePayload {
  available?: boolean
  /**
   * Why usage is unavailable when `available` is false (`signin_required`,
   * `account_unproven` when the account is named but its reading could not be
   * tied to it, `api_key` when the sessions run on a `KIRO_API_KEY` whose balance
   * cannot be read, or `plan_without_limit` when the account's plan reports no
   * credit limit); absent when the gateway simply holds no reading.
   */
  reason?: string
  /** With `reason: signin_required`: the API refused a credential it was shown. */
  credential_rejected?: boolean
  credits_used?: number
  credits_covered?: number
  credits_overage?: number
  credits_plan?: number
  /** A shared credit pool's user with no personal limit: `credits_used` is the whole reading. */
  credits_no_limit?: boolean
  add_on_credits?: KiroAddOnCreditsPayload
  /** The shared credit pool's own entry: the whole pool's use, and its limit when it has one. */
  credit_pool?: KiroCreditPoolPayload
  resets?: string
  plan?: string
  cost_usd?: number
  overage_rate?: number | string
  bonus_credits?: KiroBonusCreditGrantPayload[]
  /**
   * Usage windows, present only when the usage service reports them. A reading
   * with windows carries none of the monthly credit fields.
   */
  windows?: KiroUsageWindowPayload[]
  /** Sent with `windows`: the credits that can pay once one is spent, first used first; empty
   *  when none can. */
  extra_credits?: KiroExtraCreditsPayload[]
  /** Sent with `windows`, and only when true: the plan has a higher tier to move to. */
  can_upgrade?: boolean
  /** Sent with `windows`, and only when true: the plan can buy add-on credits. */
  can_buy_add_ons?: boolean
  /** The currency of every `used_amount` / `limit_amount`, when any is sent. */
  currency?: string
  stale?: boolean
  account?: string
  email?: string
  account_type?: string
  start_url?: string
  /** The account's user id (`userInfo.userId`), the one the Kiro IDE shows. */
  user_id?: string
}

/**
 * The usage pause beside a usage response (`usage_pause` in the envelope): whether it is armed
 * (`agent.usage_pause_enabled`), the share used it pauses at (`agent.usage_pause_percent`),
 * and, only while it pauses work, the reset it waits for (epoch seconds) and that window's name.
 */
export interface KiroUsagePausePayload {
  enabled?: boolean
  percent?: number
  paused_until?: number
  window?: string
}

/** `POST /api/sessions/usage/refresh` — the GET envelope plus the declined-scrape marker. */
export interface KiroUsageRefreshResponse {
  usage?: KiroUsagePayload
  usage_pause?: KiroUsagePausePayload
  skipped?: 'scrape_parked'
  retry_after?: number
}

/** The usage pause, with `pausedUntil` in epoch milliseconds as `resetsAt` is. */
export interface KiroUsagePause {
  enabled: boolean
  percent: number
  pausedUntil?: number
  window?: string
}

/** Money used and granted, in the reading's `currency`; both set or neither. */
export interface KiroAmounts {
  usedAmount?: number
  limitAmount?: number
}

export interface KiroBonusCreditGrant extends KiroAmounts {
  name: string
  used: number
  total: number
  daysLeft?: number
}

/**
 * One bar of a usage window or pack: the share used and when it resets, in
 * epoch milliseconds. A number, not a `Date`, so a poll that returns the same
 * reading stays structurally equal and re-renders nothing.
 */
export interface KiroUsageBar {
  percent: number
  resetsAt?: number
}

export interface KiroUsageWindow extends KiroUsageBar {
  name: string
}

export interface KiroAddOnPack extends KiroAmounts {
  used: number
  total: number
  daysLeft?: number
}

export interface KiroAddOnCredits extends KiroAmounts {
  left: number
  total: number
  packs?: KiroAddOnPack[]
}

/** `until` in epoch milliseconds, as `resetsAt`. */
export type KiroExtraCredits = KiroExtraCreditsPayload

export interface KiroCreditPool {
  used: number
  total?: number
}

export interface KiroCreditUsage {
  used: number
  limit: number
  overage: number
  /**
   * A shared credit pool's user with no personal limit: `used` is the reading,
   * and `limit` is 0 because there is no balance to draw it against.
   */
  noLimit?: boolean
  /** Purchased credit packs; absent when the service lists none. */
  addOnCredits?: KiroAddOnCredits
  /** The organization's shared pool, never the user's own figure; absent when the service lists none. */
  creditPool?: KiroCreditPool
  resets?: string
  plan?: string
  costUsd?: number
  overageRate?: number
  bonusCredits: KiroBonusCreditGrant[]
  /**
   * Set only when the gateway sent at least one window. Such a reading has no
   * monthly credit numbers: `limit` is 0 and these bars stand in for them.
   */
  windows?: KiroUsageWindow[]
  /** The credits that can pay once a window is spent, first used first: empty when none can,
   *  absent when the gateway does not say. The gateway decides it: the bonus and pack rows leave out what they cannot name or fit. */
  extraCredits?: KiroExtraCredits[]
  /** The plan has a higher tier to move to. */
  canUpgrade?: boolean
  /** The plan can buy add-on credits. */
  canBuyAddOns?: boolean
  /** The usage pause; set only beside windows, the readings it can pause on. */
  usagePause?: KiroUsagePause
  /** The currency of every money amount in the reading; set only when one is sent. */
  currency?: string
  stale: boolean
  account?: string
  email?: string
  accountType?: string
  startUrl?: string
  userId?: string
}
