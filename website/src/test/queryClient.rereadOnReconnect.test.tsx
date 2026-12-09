/**
 * When the gateway is back, every active query the outage left in error is read
 * once (#34355), so its failure does not wait for that poll's next tick and the
 * offline band leaves nothing stale behind. Queries that hold an answer, and
 * queries nobody watches, are not read.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { QueryObserver } from '@tanstack/react-query'
import { queryClient, refetchNeverLoadedOnReconnect } from '../api/queryClient'
import { __resetGatewayConnectedForTests, setGatewayConnected } from '../utils/errorReport'

describe('refetchNeverLoadedOnReconnect', () => {
  beforeEach(() => { __resetGatewayConnectedForTests() })
  afterEach(() => { __resetGatewayConnectedForTests() })

  it('reads each active errored query once when the gateway comes back', async () => {
    // The sweep a sign-in recovery runs (`refetchQueriesThatNeverLoaded`), on the shared client.
    const client = queryClient
    const stop = refetchNeverLoadedOnReconnect()
    const failing = vi.fn().mockRejectedValue(new Error('boom'))
    const fine = vi.fn().mockResolvedValue('ok')
    const failingObs = new QueryObserver(client, { queryKey: ['failing'], queryFn: failing, retry: false })
    const fineObs = new QueryObserver(client, { queryKey: ['fine'], queryFn: fine, retry: false })
    const unsubA = failingObs.subscribe(() => {})
    const unsubB = fineObs.subscribe(() => {})
    await vi.waitFor(() => expect(client.getQueryState(['failing'])?.status).toBe('error'))
    await vi.waitFor(() => expect(client.getQueryState(['fine'])?.status).toBe('success'))
    // Holds data from an earlier read: left to its own poll, so a draft seeded from it is not overwritten.
    let heldCalls = 0
    const held = vi.fn().mockImplementation(() => (heldCalls++ === 0 ? Promise.resolve('v1') : Promise.reject(new Error('later'))))
    const heldObs = new QueryObserver(client, { queryKey: ['held'], queryFn: held, retry: false })
    const unsubC = heldObs.subscribe(() => {})
    await vi.waitFor(() => expect(client.getQueryState(['held'])?.status).toBe('success'))
    await client.refetchQueries({ queryKey: ['held'] })
    await vi.waitFor(() => expect(client.getQueryState(['held'])?.status).toBe('error'))
    expect(client.getQueryData(['held'])).toBe('v1')
    expect(held).toHaveBeenCalledTimes(2)
    // Not watched: an inactive errored query is left alone.
    const idle = vi.fn().mockRejectedValue(new Error('idle'))
    await client.prefetchQuery({ queryKey: ['idle'], queryFn: idle, retry: false })
    expect(failing).toHaveBeenCalledTimes(1)
    expect(fine).toHaveBeenCalledTimes(1)
    expect(idle).toHaveBeenCalledTimes(1)

    setGatewayConnected(false)
    // Going offline reads nothing.
    expect(failing).toHaveBeenCalledTimes(1)
    setGatewayConnected(true)
    await vi.waitFor(() => expect(failing).toHaveBeenCalledTimes(2))
    expect(fine).toHaveBeenCalledTimes(1)
    expect(idle).toHaveBeenCalledTimes(1)
    expect(held).toHaveBeenCalledTimes(2)

    unsubC()
    unsubA()
    unsubB()
    stop()
    client.clear()
  })
})
