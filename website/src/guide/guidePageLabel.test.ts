import { describe, expect, it } from 'vitest'
import type { TFunction } from 'i18next'

import '../surfaces/builtins'
import { getBuiltinSurfaces, surfaceLabel } from '../surfaces/registry'
import { guidePageLabel } from './guidePageLabel'

// Echoes the key it was asked for, so the test pins which page name is chosen, not its wording.
const keyOf = ((key: string, opts?: { defaultValue?: string }) => (key.startsWith('settings.tabs.') && !key.includes('nosuchtab') ? `key:${key}` : opts?.defaultValue ?? key)) as unknown as TFunction

describe('guidePageLabel', () => {
  it('names a Settings tab by that tab', () => {
    expect(guidePageLabel('/settings/memory', keyOf)).toBe('key:settings.tabs.memory.label')
    expect(guidePageLabel('/settings/memory/extra', keyOf)).toBe('key:settings.tabs.memory.label')
  })

  it('falls back to the most specific rail page, its query included', () => {
    const surfaces = getBuiltinSurfaces()
    const settings = surfaces.find(s => s.route === '/settings')!
    expect(guidePageLabel('/settings/nosuchtab', keyOf)).toBe(surfaceLabel(settings))
    const mcp = surfaces.find(s => s.route === '/capabilities?tab=mcp-servers')
    const customize = surfaces.find(s => s.route === '/capabilities')!
    expect(guidePageLabel('/capabilities?tab=mcp-servers', keyOf)).toBe(surfaceLabel(mcp ?? customize))
    expect(mcp).toBeDefined()
  })

  it('names nothing for a route no page holds', () => {
    expect(guidePageLabel('/no-such-page', keyOf)).toBeNull()
  })
})
