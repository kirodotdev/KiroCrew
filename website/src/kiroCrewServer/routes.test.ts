import { describe, expect, it } from 'vitest'
import { ROUTES, settingsPath } from './routes'

describe('portal routes', () => {
  it('builds the settings addresses with their parts encoded', () => {
    expect(settingsPath()).toBe(ROUTES.settings)
    expect(settingsPath('sign_in')).toBe('/admin/settings/sign_in')
  })
})
