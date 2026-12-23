import { fmtCurrency } from '../i18n/format'
import { SIZE_TIERS, X86_TIERS } from '../pages/settings/remoteCrewPanelModel'

/** The sizes an app may launch a host in by default (`app_hosts.sizes`), cheapest first. */
const DEFAULT_SIZES = { low: 'light', high: 'light-x86' } as const

/** `{{low}}` and `{{high}}` of the texts that ask the owner to approve `permissions.hosts`:
 *  the hourly price of those sizes, as the launcher shows it. */
export function appHostCost(): { low: string; high: string } {
  const usd = (key: string) => fmtCurrency(
    [...SIZE_TIERS, ...X86_TIERS].find(tier => tier.key === key)?.approxUsdPerHr ?? NaN,
    'USD', { minimumFractionDigits: 2, maximumFractionDigits: 2 },
  )
  return { low: usd(DEFAULT_SIZES.low), high: usd(DEFAULT_SIZES.high) }
}
