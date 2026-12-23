import type { KiroCreditUsage, KiroUsageWindow } from './client'
import type { KiroAddOnPack } from './kiroUsageTypes'

/**
 * What a reached usage window means for the account: whether work waits, which
 * credits pay meanwhile, and what the user can do. Every view asks here.
 */

/** Whether *window* has reached its limit, as of the reading. */
export const isSpent = (window: KiroUsageWindow): boolean => window.percent >= 100

/** The credits Kiro serves requests from once a window is spent: bonus credits are used
 *  first, then the add-on packs. `undefined` when none are left. */
export function extraCreditsInUse(usage: KiroCreditUsage): 'bonus' | 'add_on' | undefined {
  if (usage.bonusCredits.some(grant => grant.total > grant.used)) return 'bonus'
  return (usage.addOnCredits?.left ?? 0) > 0 ? 'add_on' : undefined
}

/**
 * The spent window work waits for at *nowMs*: the one that resets last, since every
 * spent window must reset first. `undefined` when no window is spent, when its reset
 * has passed, or when extra credits are left. Display only: the service's refusal is
 * what stops a request.
 */
export function windowToWaitFor(usage: KiroCreditUsage, nowMs: number): KiroUsageWindow | undefined {
  if (extraCreditsInUse(usage)) return undefined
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

/** What the user can do at a limit: only on their own account, and only what its plan allows. */
export function limitOptions(usage: KiroCreditUsage): { upgrade: boolean; buyAddOns: boolean } {
  const own = isPersonalAccount(usage.accountType)
  return { upgrade: own && usage.canUpgrade === true, buyAddOns: own && usage.canBuyAddOns === true }
}

/** *packs* as the user reads them: the ones in use, then the untouched, then the used up;
 *  within each, the soonest to expire first. */
export function packsByUse(packs: KiroAddOnPack[]): KiroAddOnPack[] {
  const rank = (pack: KiroAddOnPack) => (pack.used >= pack.total ? 2 : pack.used > 0 ? 0 : 1)
  const expiry = (pack: KiroAddOnPack) => pack.daysLeft ?? Number.MAX_SAFE_INTEGER
  return [...packs].sort((a, b) => rank(a) - rank(b) || expiry(a) - expiry(b))
}
