/**
 * The Kiro credit-usage wire payload (`/api/sessions/usage`) and the view model
 * `api/kiroUsage.ts` normalizes it into, side by side. `api/client.ts` re-exports
 * every name here, so `KiroAccountModal` and `./client/telemetry` keep importing
 * them from the client module.
 */

export interface KiroBonusCreditGrantPayload {
  name: string
  used: number
  total: number
  days_left?: number
}

/**
 * One usage window in the gateway's own normalized shape, never the usage
 * service's: the gateway maps whatever the service sends into this.
 * `window` is `five_hour`, `weekly` or `monthly`; `percent` is the
 * share used (0 up, may pass 100); `resets_at` is epoch seconds.
 */
export interface KiroUsageWindowPayload {
  window: string
  percent: number
  resets_at?: number
}

/** The purchased credit packs (`overageCredits`), summed: credits left and the total. */
export interface KiroAddOnCreditsPayload {
  left: number
  total: number
}

/** The organization's shared credit pool (`dimensionType: POOLED`). */
export interface KiroCreditPoolPayload {
  used: number
  total?: number
}

/** An add-on credit pack: the share used, and when it ends (epoch seconds). */
export interface KiroUsagePackPayload {
  percent: number
  resets_at?: number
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
  /** Usage windows, present only when the usage service reports them. */
  windows?: KiroUsageWindowPayload[]
  pack?: KiroUsagePackPayload
  stale?: boolean
  account?: string
  email?: string
  account_type?: string
  start_url?: string
  /** The account's user id (`userInfo.userId`), the one the Kiro IDE shows. */
  user_id?: string
}

/** `POST /api/sessions/usage/refresh` — the GET envelope plus the declined-scrape marker. */
export interface KiroUsageRefreshResponse {
  usage?: KiroUsagePayload
  skipped?: 'scrape_parked'
  retry_after?: number
}

export interface KiroBonusCreditGrant {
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
  window: 'five_hour' | 'weekly' | 'monthly'
}

export interface KiroAddOnCredits {
  left: number
  total: number
}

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
   * Set only when the gateway sent at least one window (it sends them only
   * while the `usage_limit_windows` Feature Preview is on). With no credit plan in the reading, `limit` is 0 and
   * these bars are the whole reading.
   */
  windows?: KiroUsageWindow[]
  pack?: KiroUsageBar
  stale: boolean
  account?: string
  email?: string
  accountType?: string
  startUrl?: string
  userId?: string
}
