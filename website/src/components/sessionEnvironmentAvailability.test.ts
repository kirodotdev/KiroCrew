import { describe, expect, it } from 'vitest'
import { i18nT } from '../i18n/t'
import { runnerAvailabilityNote } from './sessionEnvironmentHooks'
import type { RunnerAvailability } from '../api/client'

const t = (key: string, values?: Record<string, string>) => i18nT(key, values)
const reading = (over: Partial<RunnerAvailability> = {}): RunnerAvailability => ({
  pool: 'Build', runners_online: 2, capacity: 2, in_use: 2, free: 0,
  autoscales: false, position: 3, typical_wait_seconds: null, ...over,
})

describe('runnerAvailabilityNote', () => {
  it('says at once that a pool has no runner online, with the way out', () => {
    const note = runnerAvailabilityNote(t, reading({ runners_online: 0, capacity: 0, in_use: 0, typical_wait_seconds: 30 }))
    expect(note).toEqual({ text: 'No runners are online in Build. Pick another pool, or start a runner for this one.', empty: true })
  })

  it('says a runner is coming up in a pool that adds its own', () => {
    expect(runnerAvailabilityNote(t, reading({ runners_online: 0, autoscales: true }))?.text)
      .toBe('No runner is up in Build yet. One is being started.')
  })

  it('gives a busy pool its load, the place in line and the typical wait', () => {
    const note = runnerAvailabilityNote(t, reading({ typical_wait_seconds: 45 }))
    expect(note?.empty).toBe(false)
    expect(note?.text).toMatch(/^Runners busy in Build: 2 of 2\. Your place in line: 3\. Typical wait: .*45/)
  })

  it('says nothing without a reading', () => {
    expect(runnerAvailabilityNote(t, undefined)).toBeNull()
  })
})
