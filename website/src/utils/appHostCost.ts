import { fmtCurrency } from '../i18n/format'

/** The hourly on-demand rates of the two sizes an app may launch a host in by default
 *  (`app_hosts.sizes`: `light`, `light-x86`), as `cloud/sizes.py` lists them. Kept here so
 *  a consent text does not load the Remote Crew panel; `appHostCost.test.ts` holds them
 *  equal to its tiers. Display only. */
export const APP_HOST_USD_PER_HR = { low: 0.134, high: 0.166 } as const

/** `{{low}}` and `{{high}}` of the texts that ask the owner to approve `permissions.hosts`. */
export function appHostCost(): { low: string; high: string } {
  const usd = (value: number) => fmtCurrency(value, 'USD', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
  return { low: usd(APP_HOST_USD_PER_HR.low), high: usd(APP_HOST_USD_PER_HR.high) }
}
