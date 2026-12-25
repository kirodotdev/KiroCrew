/**
 * The Permissions card's pure rules: the desktop app's grant readings as the
 * card reads them, what each row shows, and when the panel shows the card.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  GRANT_READINGS,
  GRANT_ROWS,
  canReadGrantState,
  grantNeedsPerson,
  grantRowView,
  readGrantState,
  type GrantState,
} from './permissionGrants'

type Win = { computerUseGrantAPI?: { ask?: unknown; state?: unknown } }
const win = window as unknown as Win

afterEach(() => {
  delete win.computerUseGrantAPI
})

const both = (accessibility: GrantState['accessibility'], screen_recording: GrantState['screen_recording']): GrantState => ({ accessibility, screen_recording })

describe('readGrantState', () => {
  it('reads the words the desktop app answers, one for one', () => {
    const source = readFileSync(resolve(__dirname, '../../../electron/computer-use-grant.js'), 'utf8')
    const words = ['READ_GRANTED', 'READ_MISSING', 'READ_UNKNOWN', 'READ_RESTART'].map(name => {
      const at = source.indexOf(`const ${name} = "`)
      expect(at, name).toBeGreaterThan(-1)
      const start = at + `const ${name} = "`.length
      return source.slice(start, source.indexOf('"', start))
    })
    expect([...words].sort()).toEqual([...GRANT_READINGS].sort())
    expect(source).toContain('const GRANTS = Object.freeze(["accessibility", "screen_recording"]);')
    expect([...GRANT_ROWS]).toEqual(['accessibility', 'screen_recording'])
  })

  it('passes each reading through', async () => {
    for (const reading of GRANT_READINGS) {
      win.computerUseGrantAPI = { ask: vi.fn(), state: vi.fn(async () => ({ accessibility: 'granted', screen_recording: reading })) }
      expect(await readGrantState()).toEqual(both('granted', reading))
    }
  })

  it('reads a word outside the set as unknown, and restart only for Screen Recording', async () => {
    win.computerUseGrantAPI = { ask: vi.fn(), state: vi.fn(async () => ({ accessibility: 'restart', screen_recording: 'yes' })) }
    expect(await readGrantState()).toEqual(both('unknown', 'unknown'))
    win.computerUseGrantAPI = { ask: vi.fn(), state: vi.fn(async () => ({ accessibility: true })) }
    expect(await readGrantState()).toEqual(both('unknown', 'unknown'))
  })

  it('rejects a refused call, an answer that is not an object, and no bridge, so the card can say so', async () => {
    win.computerUseGrantAPI = { ask: vi.fn(), state: vi.fn(async () => { throw new Error('computer-use:grant-state is restricted to the local dashboard') }) }
    await expect(readGrantState()).rejects.toThrow('restricted to the local dashboard')
    for (const answer of [null, 'granted', 7]) {
      win.computerUseGrantAPI = { ask: vi.fn(), state: vi.fn(async () => answer) }
      await expect(readGrantState()).rejects.toThrow('answered no readings')
    }
    win.computerUseGrantAPI = { ask: vi.fn() }
    await expect(readGrantState()).rejects.toThrow('not offered here')
    delete win.computerUseGrantAPI
    await expect(readGrantState()).rejects.toThrow('not offered here')
  })

  it('has the readings only where the bridge has both the readings and the ask', () => {
    expect(canReadGrantState()).toBe(false)
    win.computerUseGrantAPI = { ask: vi.fn() }
    expect(canReadGrantState()).toBe(false)
    win.computerUseGrantAPI = { state: vi.fn() }
    expect(canReadGrantState()).toBe(false)
    win.computerUseGrantAPI = { ask: vi.fn(), state: vi.fn() }
    expect(canReadGrantState()).toBe(true)
  })
})

describe('grantRowView', () => {
  it('reads granted as on, restart as restart, and anything else as its Allow', () => {
    expect(grantRowView('accessibility', 'granted')).toBe('on')
    expect(grantRowView('screen_recording', 'restart')).toBe('restart')
    expect(grantRowView('accessibility', 'missing')).toBe('allow')
    expect(grantRowView('screen_recording', 'unknown')).toBe('allow')
  })

  it('reads a Screen Recording turn-on the host saw as a restart, and only for Screen Recording', () => {
    expect(grantRowView('screen_recording', 'granted', true)).toBe('restart')
    expect(grantRowView('screen_recording', 'missing', true)).toBe('restart')
    expect(grantRowView('accessibility', 'granted', true)).toBe('on')
  })
})

describe('grantNeedsPerson', () => {
  it('is any grant that does not read granted: missing, waiting for a restart, or unreadable', () => {
    expect(grantNeedsPerson(both('granted', 'granted'))).toBe(false)
    expect(grantNeedsPerson(both('missing', 'granted'))).toBe(true)
    expect(grantNeedsPerson(both('granted', 'missing'))).toBe(true)
    expect(grantNeedsPerson(both('granted', 'restart'))).toBe(true)
    expect(grantNeedsPerson(both('granted', 'granted'), true)).toBe(true)
    // A reading that failed keeps its Allow, so the panel shows it.
    expect(grantNeedsPerson(both('unknown', 'granted'))).toBe(true)
    expect(grantNeedsPerson(both('granted', 'unknown'))).toBe(true)
  })

  it('is false with no readings', () => {
    expect(grantNeedsPerson(null)).toBe(false)
    expect(grantNeedsPerson(undefined)).toBe(false)
  })
})
