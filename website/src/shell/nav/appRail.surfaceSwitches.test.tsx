/**
 * Schedule and Bots leave the rail and Search Everywhere while their setting
 * (`dashboard.schedule_enabled`, `dashboard.bots_enabled`) holds a literal
 * `false`, as Task Runner and Channels do. Absent, unread or `true`, both stay.
 */
import { describe, it, expect, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import type { NavigateFunction } from 'react-router-dom'
import { useAppRailOrder } from './appRail'
import { createPagesProvider } from '../../components/commandPalette/providers/pagesProvider'

const rail = (config: unknown) =>
  renderHook(() => useAppRailOrder([], config)).result.current.advertisedNavItems.map(n => n.path)
const search = (config: unknown, query: string) =>
  (createPagesProvider(vi.fn() as unknown as NavigateFunction, () => config).search(query) as { subtitle?: string }[])
    .map(r => r.subtitle)

describe('the Schedule and Bots switches', () => {
  it('keep both surfaces while the setting is absent, unread or true', () => {
    for (const config of [undefined, {}, { dashboard: { schedule_enabled: true, bots_enabled: true } }]) {
      expect(rail(config)).toEqual(expect.arrayContaining(['/schedule', '/members']))
      expect(search(config, 'Schedule')).toContain('/schedule')
      expect(search(config, 'Bots')).toContain('/members')
    }
  })

  it('take each surface out of the rail and Search Everywhere on its own literal false', () => {
    const scheduleOff = { dashboard: { schedule_enabled: false } }
    expect(rail(scheduleOff)).not.toContain('/schedule')
    expect(rail(scheduleOff)).toContain('/members')
    expect(search(scheduleOff, 'Schedule')).not.toContain('/schedule')

    const botsOff = { dashboard: { bots_enabled: false } }
    expect(rail(botsOff)).not.toContain('/members')
    expect(rail(botsOff)).toContain('/schedule')
    expect(search(botsOff, 'Bots')).not.toContain('/members')
  })
})
