import type { KiroCreditUsage, KiroUsageWindow } from './client'
import type { KiroAddOnCredits, KiroAddOnPack } from './kiroUsageTypes'

/**
 * What a reached usage window means for the account: whether work waits, which
 * credits pay meanwhile, and what the user can do. Every view asks here.
 */

/** Whether *window* has reached its limit, as of the reading. */
export const isSpent = (window: KiroUsageWindow): boolean => window.percent >= 100

/** The credits Kiro serves requests from once a window is spent, at *nowMs*: the first the gateway
 *  names that has not expired since the reading. `undefined` when none can pay. */
export function extraCreditsInUse(usage: KiroCreditUsage, nowMs: number): 'bonus' | 'add_on' | undefined {
  return usage.extraCredits?.find(credits => credits.until === undefined || credits.until > nowMs)?.kind
}

/** Whether a spent window stops work at *nowMs*: only when the gateway says that no credits can pay. */
export function nothingPays(usage: KiroCreditUsage, nowMs: number): boolean {
  return usage.extraCredits !== undefined && extraCreditsInUse(usage, nowMs) === undefined
}

/**
 * The spent window work waits for at *nowMs*: the one that resets last, since every
 * spent window must reset first. `undefined` when no window is spent, when its reset
 * has passed, or unless nothing else pays ({@link nothingPays}). Display only: the service's refusal is
 * what stops a request.
 */
export function windowToWaitFor(usage: KiroCreditUsage, nowMs: number): KiroUsageWindow | undefined {
  if (!nothingPays(usage, nowMs)) return undefined
  return (usage.windows ?? [])
    .filter(w => isSpent(w) && w.resetsAt !== undefined && w.resetsAt > nowMs)
    .reduce<KiroUsageWindow | undefined>((last, w) => (last && last.resetsAt! >= w.resetsAt! ? last : w), undefined)
}

/** Whether an `accountType` is a person's own sign-in: a Builder ID or a social one. Any other,
 *  an API key's and an unknown one included, may be an organization's seat, whose plan an
 *  administrator manages. */
function isPersonalAccount(accountType?: string): boolean {
  const type = accountType?.trim().toLowerCase() ?? ''
  return type === 'builderid' || type.startsWith('social')
}

/** What the viewer can do at a limit: only on their own account, and only what its plan allows. The
 *  links open the Kiro account of the viewer's own browser, so only the Crew's owner, whose account
 *  this reading is, is offered them: a teammate would buy credits this Crew never uses. */
export function limitOptions(usage: KiroCreditUsage, viewerIsOwner: boolean): { upgrade: boolean; buyAddOns: boolean } {
  const own = viewerIsOwner && isPersonalAccount(usage.accountType)
  return { upgrade: own && usage.canUpgrade === true, buyAddOns: own && usage.canBuyAddOns === true }
}

/** What *addOn*'s sum holds beyond the packs it lists, as one pack; `undefined` when it lists
 *  them all, or none. The list is capped, so without this the packs would not add up to the sum.
 *  It carries money only when the sum and every listed pack do. */
export function unlistedPacks(addOn: KiroAddOnCredits): KiroAddOnPack | undefined {
  const packs = addOn.packs ?? []
  // Rounded to the two decimals a view shows, so a sum of fractions leaves no remainder.
  const beyond = (whole: number, listed: number[]) =>
    Math.max(Math.round((whole - listed.reduce((sum, n) => sum + n, 0)) * 100) / 100, 0)
  const total = beyond(addOn.total, packs.map(pack => pack.total))
  if (packs.length === 0 || total === 0) return undefined
  const used = beyond(addOn.total - addOn.left, packs.map(pack => Math.min(pack.used, pack.total)))
  const rest: KiroAddOnPack = { used: Math.min(used, total), total }
  const { usedAmount, limitAmount } = addOn
  if (usedAmount === undefined || limitAmount === undefined || packs.some(pack => pack.limitAmount === undefined)) return rest
  const limit = beyond(limitAmount, packs.map(pack => pack.limitAmount ?? 0))
  if (limit === 0) return rest
  return { ...rest, usedAmount: Math.min(beyond(usedAmount, packs.map(pack => pack.usedAmount ?? 0)), limit), limitAmount: limit }
}
