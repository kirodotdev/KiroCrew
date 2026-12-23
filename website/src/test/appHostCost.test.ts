/** What the owner reads about the price of a machine an app may launch. */
import { expect, it } from 'vitest'
import { APP_HOST_USD_PER_HR, appHostCost } from '../utils/appHostCost'
import { SIZE_TIERS, X86_TIERS } from '../pages/settings/remoteCrewPanelModel'

it('is the price of the two sizes an app may launch by default, as the launcher shows them', () => {
  const rate = (key: string) => [...SIZE_TIERS, ...X86_TIERS].find(tier => tier.key === key)?.approxUsdPerHr
  expect(APP_HOST_USD_PER_HR).toEqual({ low: rate('light'), high: rate('light-x86') })
})

it('is written as money with cents', () => {
  expect(appHostCost()).toEqual({ low: '$0.13', high: '$0.17' })
})
