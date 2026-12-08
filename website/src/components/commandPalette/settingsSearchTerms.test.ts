import { afterEach, describe, expect, it, vi } from 'vitest'
import type { NavigateFunction } from 'react-router-dom'

import '../../i18n/all'
import { i18next } from '../../i18n'
import { createSettingsProvider } from './providers/settingsProvider'
import { SETTINGS_REGISTRY } from './settingsRegistry.gen'
import { SETTINGS_SEARCH_TERMS } from './settingsSearchTerms'
import type { SettingsSearchGovernance } from './settingsSearchCore'

const OFFERED: SettingsSearchGovernance = {
  decisionsEnabled: true,
  tipsEnabled: true,
  updateSwitches: { app: true, gateway: true },
}

function searchIds(query: string): string[] {
  const navigate = vi.fn() as unknown as NavigateFunction
  const provider = createSettingsProvider(navigate, OFFERED)
  return provider.search(query).map(result => result.id.replace(/^settings:/, ''))
}

afterEach(async () => {
  if (i18next.language !== 'en') await i18next.changeLanguage('en')
})

describe('settings search terms in the active locale', () => {
  it.each(['ダークモード', '外観'])('ranks display.mode near the top for %s in Japanese', async query => {
    await i18next.changeLanguage('ja')
    expect(searchIds(query).slice(0, 3)).toContain('display.mode')
  })

  it.each([
    ['キーボード', 'shortcuts.enable-shortcuts'],
    ['ヘッドレス', 'browser.run-with-no-window'],
    ['ログイン', 'kiro-account.kiro-sign-in'],
  ])('finds %2$s for %1$s in Japanese', async (query, settingId) => {
    await i18next.changeLanguage('ja')
    expect(searchIds(query).slice(0, 3)).toContain(settingId)
  })

  it('every registered Japanese term hits its own setting', async () => {
    await i18next.changeLanguage('ja')
    const misses: string[] = []
    for (const [settingId, locales] of Object.entries(SETTINGS_SEARCH_TERMS)) {
      for (const term of locales.ja ?? []) {
        if (!searchIds(term).includes(settingId)) misses.push(`${settingId}: ${term}`)
      }
    }
    expect(misses).toEqual([])
  })

  it('every setting id with localized terms exists in the registry', () => {
    const registryIds = new Set(SETTINGS_REGISTRY.map(entry => entry.id))
    const unknown = Object.keys(SETTINGS_SEARCH_TERMS).filter(id => !registryIds.has(id))
    expect(unknown).toEqual([])
  })

  it('Japanese terms do not affect the English locale', async () => {
    await i18next.changeLanguage('en')
    expect(searchIds('ダークモード')).toEqual([])
  })

  it('keeps the existing Chinese setting terms working in the Chinese locale', async () => {
    await i18next.changeLanguage('zh-CN')
    expect(searchIds('深色模式').slice(0, 3)).toContain('display.mode')
  })
})
