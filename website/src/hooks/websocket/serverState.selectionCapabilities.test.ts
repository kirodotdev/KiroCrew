/**
 * Each open chat's model chip names its harness from the slot's selection
 * capabilities (`['slot-selection-capabilities', slot]`). A chat with no live
 * session answers the harness its next session starts on, which a harness change
 * from any writer moves: the gateway announces that change with an `agents` frame,
 * and a reconnect stands in for a frame the socket missed.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { QueryClient, QueryObserver } from '@tanstack/react-query'

vi.mock('../../api/client', () => ({
  api: { getCredentialRedaction: () => new Promise(() => {}) },
}))

import { registerRecoverableQueryClient } from '../../api/queryClient'
import { invalidateRefreshQueries, refreshServerStateAfterReconnect } from './serverState'

const KEY = ['slot-selection-capabilities', 'chat-7']

let qc: QueryClient

afterEach(() => { qc.clear() })

function seeded(): QueryClient {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  qc.setQueryData(KEY, { known: false, backend: 'kas' })
  return qc
}

describe('a chat harness read', () => {
  it('is marked stale by the frame a harness change sends', () => {
    const client = seeded()
    invalidateRefreshQueries(client, ['agents'], vi.fn(), vi.fn())
    expect(client.getQueryState(KEY)?.isInvalidated).toBe(true)
  })

  it('reads again after an in-flight pre-switch capability read settles', async () => {
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const landings: Array<(value: { backend: string }) => void> = []
    const observer = new QueryObserver(qc, {
      queryKey: KEY,
      queryFn: () => new Promise<{ backend: string }>((resolve) => landings.push(resolve)),
    })
    const stop = observer.subscribe(() => {})
    try {
      await vi.waitFor(() => expect(landings).toHaveLength(1))
      invalidateRefreshQueries(qc, ['agents'], vi.fn(), vi.fn())
      expect(landings).toHaveLength(1)

      landings[0]({ backend: 'kas' })
      await vi.waitFor(() => expect(landings).toHaveLength(2))
      landings[1]({ backend: 'claude' })
      await vi.waitFor(() => expect(qc.getQueryData(KEY)).toEqual({ backend: 'claude' }))
    } finally {
      stop()
    }
  })

  it('is marked stale by a reconnect', () => {
    const client = seeded()
    refreshServerStateAfterReconnect(client)
    expect(client.getQueryState(KEY)?.isInvalidated).toBe(true)
  })

  it('is marked stale by a frame with no kinds', () => {
    const client = seeded()
    invalidateRefreshQueries(client, undefined, vi.fn(), vi.fn())
    expect(client.getQueryState(KEY)?.isInvalidated).toBe(true)
  })

  it('is left alone by a cron frame', () => {
    const client = seeded()
    invalidateRefreshQueries(client, ['crons'], vi.fn(), vi.fn())
    expect(client.getQueryState(KEY)?.isInvalidated).toBe(false)
  })

  it('is left alone by a frame that names no harness change, such as a workspace write', () => {
    const client = seeded()
    invalidateRefreshQueries(client, ['config'], vi.fn(), vi.fn())
    expect(client.getQueryState(KEY)?.isInvalidated).toBe(false)
  })
})

// An app's embedded `ChatPanel` reads the chat's capabilities on the app's own client.
describe("an app chat's harness read", () => {
  function appClient(): QueryClient {
    const app = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    registerRecoverableQueryClient(app)
    app.setQueryData(KEY, { known: false, backend: 'kas' })
    return app
  }

  it('is marked stale by the frame a harness change sends', () => {
    const app = appClient()
    invalidateRefreshQueries(seeded(), ['agents'], vi.fn(), vi.fn())
    expect(app.getQueryState(KEY)?.isInvalidated).toBe(true)
    app.clear()
  })

  it('is marked stale by a reconnect', () => {
    const app = appClient()
    refreshServerStateAfterReconnect(seeded())
    expect(app.getQueryState(KEY)?.isInvalidated).toBe(true)
    app.clear()
  })
})
