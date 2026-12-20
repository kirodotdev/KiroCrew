/**
 * `relayCrewStatusText`: a Remote Crews row's status words for each presence.
 *
 * `relayCrewsPollMs`: the next read's delay for each state of the Remote Crews list.
 * Every read is a control-plane call, so the delay is short only while a person is
 * looking at an offline Crew, and grows while the list is empty or its read fails.
 */
import { afterEach, beforeEach, describe, it, expect, vi } from 'vitest'
import { ApiError, type RelayCrewEntry } from '../api/client'
import { timeAgo } from '../utils/timeAgo'
import {
  isRelayCrewConnecting, relayCrewStatusText, relayCrewsPollMs, RELAY_CREW_CONNECTING_FOR_MS, RELAY_CREWS_POLL_MS,
  RELAY_CREWS_POLL_OFFLINE_MS, RELAY_CREWS_POLL_QUIET_MAX_MS, RELAY_CREWS_POLL_REFUSED_MS,
  RELAY_CREWS_WATCHED_MS, type RelayCrewsPace,
} from './useRelayViewerCrews'

const MINUTE = 60_000
const NOW = 1_700_000_000_000

const crew = (over: Partial<RelayCrewEntry> = {}): RelayCrewEntry => ({
  endpointId: 'ep-1',
  name: 'Build box',
  crewType: 'PERSONAL',
  presence: 'CONNECTED',
  relayConnectionStatus: 'CONNECTED',
  crewUrl: 'https://ep-1.relay.example',
  ...over,
})
const offline = crew({ endpointId: 'ep-2', relayConnectionStatus: 'DISCONNECTED' })

const pace = (over: Partial<RelayCrewsPace> = {}): RelayCrewsPace => ({ quietReads: 0, lastReadFailed: false, watchedUntil: 0, ...over })
const watched = (over: Partial<RelayCrewsPace> = {}) => pace({ watchedUntil: NOW + RELAY_CREWS_WATCHED_MS, ...over })
const listed = (...crews: RelayCrewEntry[]) => ({ error: null, data: { crews } })
const refused = (status: number, body: object) => ({ error: new ApiError(status, 'refused', JSON.stringify(body)) })
const failed = refused(502, { code: 'SERVICE_ERROR' })

describe('relayCrewStatusText', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(NOW)
  })
  afterEach(() => { vi.useRealTimers() })
  const secondsAgo = (ms: number) => Math.floor((NOW - ms) / 1000)
  const noTunnel = (over: Partial<RelayCrewEntry>) => crew({ relayConnectionStatus: 'NOT_CONNECTED', ...over })

  it('says a host that renews its lease but has no tunnel yet is connecting, and how long that usually takes', () => {
    // The host was just started: its first renewal reported no tunnel.
    expect(relayCrewStatusText(noTunnel({ lastSeenAt: secondsAgo(56_000) }), NOW)).toBe('connecting · usually under a minute')
    expect(relayCrewStatusText(noTunnel({ presence: 'HEARTBEAT_LATE', lastSeenAt: secondsAgo(MINUTE) }), NOW))
      .toBe('connecting · usually under a minute')
    expect(relayCrewStatusText(noTunnel({ lastSeenAt: null }), NOW)).toBe('connecting · usually under a minute')
  })

  it('says a host whose renewals stopped is offline, with when it was last seen', () => {
    const seen = secondsAgo(RELAY_CREW_CONNECTING_FOR_MS + 1000)
    expect(relayCrewStatusText(noTunnel({ lastSeenAt: seen }), NOW)).toBe(`offline · last seen ${timeAgo(seen)}`)
    expect(relayCrewStatusText(noTunnel({ presence: 'NOT_CONNECTED' }), NOW)).toBe('offline')
  })

  it('says a Crew with its tunnel up is online', () => {
    expect(relayCrewStatusText(crew({ lastSeenAt: secondsAgo(MINUTE) }), NOW)).toBe('online')
  })

  it('counts as connecting exactly the rows it words as connecting', () => {
    expect(isRelayCrewConnecting(noTunnel({ lastSeenAt: secondsAgo(56_000) }), NOW)).toBe(true)
    expect(isRelayCrewConnecting(noTunnel({ lastSeenAt: secondsAgo(RELAY_CREW_CONNECTING_FOR_MS + 1000) }), NOW)).toBe(false)
    expect(isRelayCrewConnecting(noTunnel({ presence: 'NEVER_CONNECTED' }), NOW)).toBe(false)
    expect(isRelayCrewConnecting(crew({}), NOW)).toBe(false)
  })
})

describe('relayCrewsPollMs', () => {
  it('reads a list whose Crews are all online once a minute, looked at or not', () => {
    expect(relayCrewsPollMs(listed(crew()), pace(), NOW)).toBe(RELAY_CREWS_POLL_MS)
    expect(relayCrewsPollMs(listed(crew()), watched(), NOW)).toBe(RELAY_CREWS_POLL_MS)
  })

  it('reads a list with an offline Crew every 15 s only while the person is looking', () => {
    expect(relayCrewsPollMs(listed(crew(), offline), watched(), NOW)).toBe(RELAY_CREWS_POLL_OFFLINE_MS)
    expect(relayCrewsPollMs(listed(crew(), offline), pace(), NOW)).toBe(RELAY_CREWS_POLL_MS)
    // The window has just closed.
    expect(relayCrewsPollMs(listed(crew(), offline), watched(), NOW + RELAY_CREWS_WATCHED_MS)).toBe(RELAY_CREWS_POLL_MS)
  })

  it.each([
    [0, MINUTE], [1, MINUTE], [2, 2 * MINUTE], [3, 4 * MINUTE], [4, 8 * MINUTE], [5, 15 * MINUTE], [9, 15 * MINUTE],
  ])('after %i quiet reads in a row, waits %i ms: a minute, doubling, up to 15 minutes', (quietReads, ms) => {
    expect(relayCrewsPollMs(listed(), pace({ quietReads }), NOW)).toBe(ms)
    expect(relayCrewsPollMs(failed, pace({ quietReads, lastReadFailed: true }), NOW)).toBe(ms)
    expect(RELAY_CREWS_POLL_QUIET_MAX_MS).toBe(15 * MINUTE)
  })

  it('backs off a failed read even when it keeps an earlier list, looked at or not', () => {
    const state = { ...failed, data: { crews: [crew(), offline] } }
    expect(relayCrewsPollMs(state, watched({ quietReads: 2, lastReadFailed: true }), NOW)).toBe(2 * MINUTE)
  })

  it('after a refusal, 15 minutes, whatever came before', () => {
    expect(relayCrewsPollMs(refused(409, { code: 'SIGNED_OUT' }), watched({ quietReads: 3 }), NOW)).toBe(RELAY_CREWS_POLL_REFUSED_MS)
    expect(relayCrewsPollMs(refused(403, { code: 'REMOTE_ACCESS_DISABLED' }), pace(), NOW)).toBe(RELAY_CREWS_POLL_REFUSED_MS)
  })

  it('a longer Retry-After wins over the backoff', () => {
    const throttled = refused(429, { code: 'THROTTLED', retryAfter: 150 })
    expect(relayCrewsPollMs(throttled, pace({ quietReads: 1, lastReadFailed: true }), NOW)).toBe(150_000)
    expect(relayCrewsPollMs(throttled, pace({ quietReads: 3, lastReadFailed: true }), NOW)).toBe(4 * MINUTE)
  })

  it('stops once the route answers 404 or hides the viewer from this page', () => {
    expect(relayCrewsPollMs(refused(404, {}), pace(), NOW)).toBe(false)
    expect(relayCrewsPollMs(refused(403, { code: 'owner_only' }), watched(), NOW)).toBe(false)
  })
})
