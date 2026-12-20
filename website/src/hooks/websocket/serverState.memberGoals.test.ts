/**
 * An open Goals tab (`MEMBER_GOALS_QUERY_PREFIX`) hears a Bot's own goal change
 * only through a `card_update` frame. A frame sent while the socket was down is
 * recovered only by the reconnect re-read.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { QueryClient, QueryObserver } from '@tanstack/react-query'

vi.mock('../../api/client', () => ({
  api: { getCredentialRedaction: () => new Promise(() => {}) },
}))

import { MEMBER_GOALS_QUERY_PREFIX } from '../../api/membersQuery'
import { refreshServerStateAfterReconnect } from './serverState'

let qc: QueryClient
let unsubscribe: () => void = () => {}

afterEach(() => {
  unsubscribe()
  qc.clear()
})

describe('a Goals tab after a reconnect', () => {
  it('is read again, so a goal a Bot changed while the socket was down shows', async () => {
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    const goals = ['Ship', 'Ship the release notes']
    let reads = 0
    const observer = new QueryObserver(qc, {
      queryKey: [...MEMBER_GOALS_QUERY_PREFIX, 'scout'],
      queryFn: async () => ({ goal: goals[reads++] ?? goals[1] }),
    })
    unsubscribe = observer.subscribe(() => {})
    await vi.waitFor(() => expect(observer.getCurrentResult().data).toEqual({ goal: 'Ship' }))

    refreshServerStateAfterReconnect(qc)
    await vi.waitFor(() =>
      expect(observer.getCurrentResult().data).toEqual({ goal: 'Ship the release notes' }),
    )
    expect(reads).toBe(2)
  })
})
