/** What the owner reads about the price of a machine an app may launch. */
import { expect, it } from 'vitest'
import { appHostCost } from '../utils/appHostCost'

it('is the hourly price of the two sizes an app may launch by default, with cents', () => {
  expect(appHostCost()).toEqual({ low: '$0.13', high: '$0.17' })
})
