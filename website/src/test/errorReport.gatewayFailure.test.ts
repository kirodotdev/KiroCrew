/**
 * `isGatewayFailure` says whether a notice shows a failure a gateway call
 * produced (#34355): only those hide while the offline band is up. It reads a
 * pinned report's source, or the set of messages gateway calls carried, which
 * is kept apart from the 20-entry journal and its transport caps.
 */
import { describe, it, expect, beforeEach, afterEach, onTestFinished, vi } from 'vitest'
import {
  __resetErrorJournalForTests,
  __resetGatewayConnectedForTests,
  findReport,
  GATEWAY_FAILURE_CAP,
  isGatewayFailure,
  MAX_JOURNAL,
  recordError,
  recordTransportRejection,
  TRANSPORT_REJECTION_COOLDOWN_MS,
  TRANSPORT_REJECTION_WINDOW_CAP,
  type ErrorReport,
} from '../utils/errorReport'

const report = (source: ErrorReport['source']): ErrorReport => ({
  id: 'err-x', at: 0, source, message: 'HTTP 502', route: '/',
})

describe('isGatewayFailure', () => {
  beforeEach(() => {
    __resetErrorJournalForTests()
    __resetGatewayConnectedForTests()
  })
  afterEach(() => {
    __resetErrorJournalForTests()
    __resetGatewayConnectedForTests()
  })

  it('is true for a report from a gateway call, and false for any other report', () => {
    expect(isGatewayFailure('Die Ordner konnten nicht geladen werden.', report('api'))).toBe(true)
    expect(isGatewayFailure('Could not copy', report('system'))).toBe(false)
  })

  it('is true for a message a gateway call carried, and false for a local one', () => {
    recordError({ source: 'api', message: 'Could not load folders', status: 500, endpoint: '/api/folders' })
    recordError({ source: 'system', message: 'Could not copy to the clipboard.' })
    expect(isGatewayFailure('Could not load folders')).toBe(true)
    expect(isGatewayFailure('Could not copy to the clipboard.')).toBe(false)
    expect(isGatewayFailure('Pick a file first.')).toBe(false)
    expect(isGatewayFailure(null)).toBe(false)
    expect(isGatewayFailure('')).toBe(false)
  })

  it('counts a transport rejection the caps kept out of the journal', () => {
    vi.useFakeTimers()
    onTestFinished(() => { vi.useRealTimers() })
    vi.setSystemTime(new Date('2026-12-08T12:00:00Z'))
    // Fill the window: every slot is inside its cooldown.
    for (let i = 0; i < TRANSPORT_REJECTION_WINDOW_CAP; i++) {
      expect(recordTransportRejection({ message: 'Failed to fetch', endpoint: `/api/e${i}` })).toBeDefined()
    }
    // A new key past the window ceiling: nothing recorded.
    expect(recordTransportRejection({ message: 'Load failed', endpoint: '/api/new' })).toBeUndefined()
    // A repeat on a key inside its cooldown, with words of its own: handed the old report.
    vi.advanceTimersByTime(TRANSPORT_REJECTION_COOLDOWN_MS - 1)
    expect(recordTransportRejection({ message: 'NetworkError when attempting to fetch resource.', endpoint: '/api/e0' })?.message)
      .toBe('Failed to fetch')
    expect(findReport('Load failed')).toBeUndefined()
    expect(findReport('NetworkError when attempting to fetch resource.')).toBeUndefined()
    expect(isGatewayFailure('Load failed')).toBe(true)
    expect(isGatewayFailure('NetworkError when attempting to fetch resource.')).toBe(true)
  })

  it('still counts the first failure after the journal has moved past it', () => {
    recordError({ source: 'api', message: 'Could not load folders', status: 500, endpoint: '/api/folders' })
    for (let i = 0; i < MAX_JOURNAL + 5; i++) {
      recordError({ source: 'api', message: `Other failure ${i}`, status: 500, endpoint: `/api/o${i}` })
    }
    expect(findReport('Could not load folders')).toBeUndefined()
    expect(isGatewayFailure('Could not load folders')).toBe(true)
  })

  it(`drops the failure seen longest ago past ${GATEWAY_FAILURE_CAP} distinct messages`, () => {
    const note = (m: string) => recordError({ source: 'api', message: m, status: 500 })
    for (let i = 0; i < GATEWAY_FAILURE_CAP; i++) note(`failure ${i}`)
    // Seen again, so it is now the newest and survives the next overflow.
    note('failure 0')
    note('one more')
    expect(isGatewayFailure('failure 0')).toBe(true)
    expect(isGatewayFailure('failure 1')).toBe(false)
    expect(isGatewayFailure('failure 2')).toBe(true)
    expect(isGatewayFailure('one more')).toBe(true)
  })

  it.each([
    ['__resetErrorJournalForTests', __resetErrorJournalForTests],
    ['__resetGatewayConnectedForTests', __resetGatewayConnectedForTests],
  ])('is cleared by %s', (_name, reset) => {
    recordError({ source: 'api', message: 'Could not load folders', status: 500 })
    recordTransportRejection({ message: 'Failed to fetch', endpoint: '/api/x' })
    reset()
    expect(isGatewayFailure('Could not load folders')).toBe(false)
    expect(isGatewayFailure('Failed to fetch')).toBe(false)
  })
})
