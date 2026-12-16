import { describe, expect, it } from 'vitest'
import { legacySettingsMove } from './legacySettingsMoves'

describe('legacy Overview drill-ins', () => {
  it.each(['usage', 'wakatime'])('forwards a bare /settings?view=%s to Usage', view => {
    expect(legacySettingsMove(undefined, undefined, view)).toEqual({ path: '/settings/usage', view })
  })

  it('forwards /settings/overview?view=usage to Usage', () => {
    expect(legacySettingsMove('overview', undefined, 'usage')).toEqual({ path: '/settings/usage', view: 'usage' })
  })

  it('leaves a bare /settings with no drill-in alone', () => {
    expect(legacySettingsMove(undefined, undefined, null)).toBeNull()
    expect(legacySettingsMove(undefined, undefined, 'other')).toBeNull()
  })
})

describe('legacy Display highlights', () => {
  it.each([
    ['display.translucent-panels', '/settings/display/appearance'],
    ['display.show-discover-in-the-sidebar', '/settings/display/dock'],
    ['key:taskrunner.enabled', '/settings/display/dock'],
    ['key:dashboard.channels_enabled', '/settings/display/dock'],
  ])('forwards %s from View without changing its highlight', (highlight, path) => {
    expect(legacySettingsMove('display', 'view', null, highlight)).toEqual({ path, highlight })
  })

  it('leaves a current link on its own page', () => {
    expect(legacySettingsMove('display', 'dock', null, 'display.show-discover-in-the-sidebar')).toBeNull()
  })

  it('forwards a renamed row using its new id', () => {
    expect(legacySettingsMove('display', 'view', null, 'display.interface')).toEqual({
      path: '/settings/chat/transcript', highlight: 'chat.interface',
    })
  })
})
