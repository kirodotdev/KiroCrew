import { describe, it, expect, afterEach } from 'vitest'
import { backOnlineAt, noteConnection, readsOffline, resetOfflineClock } from '../lib/offlineReading'

describe('offlineReading', () => {
  afterEach(() => resetOfflineClock())

  it('reads offline only in an embedded pane', () => {
    expect(readsOffline()).toBe(false) // the test page is top-level
  })

  it('marks the moment the socket came back from an outage, once', () => {
    noteConnection(false, 1_000) // online with no outage before it: nothing to mark
    expect(backOnlineAt()).toBeNull()
    noteConnection(true, 2_000)
    noteConnection(true, 3_000)
    expect(backOnlineAt()).toBeNull()
    noteConnection(false, 5_000)
    expect(backOnlineAt()).toBe(5_000)
    noteConnection(false, 9_000) // still online: the moment stays
    expect(backOnlineAt()).toBe(5_000)
    noteConnection(true, 12_000) // a new outage clears it
    expect(backOnlineAt()).toBeNull()
  })
})
