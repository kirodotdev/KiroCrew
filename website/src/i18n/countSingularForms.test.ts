import fs from 'node:fs'
import path from 'node:path'
import { afterEach, describe, expect, it } from 'vitest'

import { i18next } from './index'
import './all'
import { fmtNumber } from './format'
import { i18nT } from './t'

const SRC = path.resolve(__dirname, '..')
const SESSIONS = 'pages.performanceTab.session_storage_detail'

const sessions = (count: number) => i18nT(SESSIONS, { count, sessions: fmtNumber(count), reclaimable: '2 MB' })
afterEach(async () => {
  if (i18next.language !== 'en') await i18next.changeLanguage('en')
})

describe('singular forms on session storage', () => {
  it('says one, not ones, in English', () => {
    expect(sessions(1)).toBe('1 session · 2 MB reclaimable')
    expect(sessions(4)).toBe('4 sessions · 2 MB reclaimable')
  })

  it('uses every Russian plural form', async () => {
    await i18next.changeLanguage('ru')
    expect(sessions(1)).toBe('1 сессия · 2 MB можно освободить')
    expect(sessions(3)).toBe('3 сессии · 2 MB можно освободить')
    expect(sessions(5)).toBe('5 сессий · 2 MB можно освободить')
  })

  it('passes the session count into the storage line', () => {
    const src = fs.readFileSync(path.join(SRC, 'pages/system/PerformanceTab.tsx'), 'utf8')
    expect(src).toMatch(/session_storage_detail', \{\s*count: data\.total_sessions,/)
  })
})
