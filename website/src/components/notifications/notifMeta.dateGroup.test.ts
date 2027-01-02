import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { dateGroup } from './notifMeta'
import { i18nT } from '../../i18n/t'

describe('dateGroup across a DST change', () => {
  const tz = process.env.TZ
  beforeEach(() => { process.env.TZ = 'America/New_York'; vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers(); if (tz === undefined) delete process.env.TZ; else process.env.TZ = tz })

  it('does not call the day before yesterday "yesterday" after spring forward', () => {
    vi.setSystemTime(new Date(2026, 2, 9, 12, 0))
    expect(dateGroup(new Date(2026, 2, 7, 23, 30))).toBe(i18nT('components.notifications.notifMeta.this_week'))
  })
  it('keeps early yesterday in "yesterday" after fall back', () => {
    vi.setSystemTime(new Date(2026, 10, 2, 12, 0))
    expect(dateGroup(new Date(2026, 10, 1, 0, 30))).toBe(i18nT('components.notifications.notifMeta.yesterday'))
  })
})
