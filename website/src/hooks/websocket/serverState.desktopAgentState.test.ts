/**
 * The desktop agent's State (`DESKTOP_AGENT_STATE_QUERY_KEY`) is read once with
 * `staleTime: Infinity` and moved only by `desktop_agent_state` frames. A frame
 * sent while the socket was down (the run ended, or paused for a takeover) is
 * recovered only by the reconnect re-read.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { QueryClient, QueryObserver } from '@tanstack/react-query'

vi.mock('../../api/client', () => ({
  api: { getCredentialRedaction: () => new Promise(() => {}) },
}))

import { DESKTOP_AGENT_STATE_QUERY_KEY } from '../../api/desktopAgentStateQuery'
import { refreshServerStateAfterReconnect } from './serverState'

let qc: QueryClient
let unsubscribe: () => void = () => {}

afterEach(() => {
  unsubscribe()
  qc.clear()
})

describe('desktop agent State after a reconnect', () => {
  it('is read again, so a run that ended while the socket was down does not stay live', async () => {
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const runs = ['running', 'idle']
    let reads = 0
    const observer = new QueryObserver(qc, {
      queryKey: DESKTOP_AGENT_STATE_QUERY_KEY,
      queryFn: async () => ({ run: { state: runs[reads++] ?? 'idle' } }),
    })
    unsubscribe = observer.subscribe(() => {})
    await vi.waitFor(() => expect(observer.getCurrentResult().data).toEqual({ run: { state: 'running' } }))

    refreshServerStateAfterReconnect(qc)
    await vi.waitFor(() => expect(observer.getCurrentResult().data).toEqual({ run: { state: 'idle' } }))
    expect(reads).toBe(2)
  })
})
