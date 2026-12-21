import fs from 'node:fs'
import path from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'

import { i18next } from './index'
import './all'
import { i18nT } from './t'

// #32176: each count is one plural key with the number inside it, so a number is
// never glued to a fixed plural label ("1 keys").
const KEYS = 'pages.localStorageDebug.keys_count'
const OVERFLOW = 'pages.localStorageDebug.showing_200_of_count'

afterEach(async () => {
  if (i18next.language !== 'en') await i18next.changeLanguage('en')
})

describe('count labels pick the plural form for their number (#32176)', () => {
  it('uses the English singular for one and keeps the plural text', () => {
    expect(i18nT(KEYS, { count: 1, n: '1' })).toBe('1 key')
    expect(i18nT(KEYS, { count: 3, n: '3' })).toBe('3 keys')
    expect(i18nT(OVERFLOW, { count: 205, n: '205' })).toBe('Showing 200 of 205 — use filter to narrow')
  })

  it('agrees the Russian noun with the number', async () => {
    await i18next.changeLanguage('ru')
    expect(i18nT(KEYS, { count: 1, n: '1' })).toBe('1 ключ')
    expect(i18nT(KEYS, { count: 3, n: '3' })).toBe('3 ключа')
    expect(i18nT(KEYS, { count: 5, n: '5' })).toBe('5 ключей')
  })

  it('glues no number to a fixed label in the page', () => {
    const storage = fs.readFileSync(path.resolve(__dirname, '../pages/LocalStorageDebug.tsx'), 'utf8')
    for (const old of ["'pages.localStorageDebug.keys'", 'showing_200_of\')', 'use_filter_to_narrow']) {
      expect(storage).not.toContain(old)
    }
  })
})
