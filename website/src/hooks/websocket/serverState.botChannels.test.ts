/**
 * A Bot's Channels group (`['bot-channels', slug, member]`) is read with the app's
 * infinite stale time. Its warning follows the Bot's approval mode and its restart
 * line follows the gateway's start, so a config refresh frame and a reconnect (a
 * gateway restart) both mark it stale.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { QueryClient } from '@tanstack/react-query'

vi.mock('../../api/client', () => ({
  api: { getCredentialRedaction: () => new Promise(() => {}) },
}))

import { invalidateRefreshQueries, refreshServerStateAfterReconnect } from './serverState'

const KEY = ['bot-channels', 'momo', 'Momo']

let qc: QueryClient

afterEach(() => { qc.clear() })

function seeded(): QueryClient {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  qc.setQueryData(KEY, { preview: true, channel_types: ['slack'], connections: [] })
  return qc
}

describe('Bot channels cache', () => {
  it('is marked stale by a config refresh frame', () => {
    const client = seeded()
    invalidateRefreshQueries(client, ['config'], vi.fn(), vi.fn())
    expect(client.getQueryState(KEY)?.isInvalidated).toBe(true)
  })

  it('is marked stale by a reconnect', () => {
    const client = seeded()
    refreshServerStateAfterReconnect(client)
    expect(client.getQueryState(KEY)?.isInvalidated).toBe(true)
  })
})
