/**
 * After an outage, a failed query that already held data is left alone (a draft
 * may be built from it), except one that opts in with `meta.refetchAfterOutage`:
 * a sign-in poll stopped on a transport error must poll again once the link is
 * back, or a sign-in finished meanwhile never lands.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { QueryObserver } from '@tanstack/react-query'
import { queryClient, refetchQueriesThatNeverLoaded } from '../api/queryClient'

afterEach(() => { queryClient.clear() })

async function failAfterData(key: string, meta?: Record<string, unknown>) {
  const fn = vi.fn().mockResolvedValueOnce({ status: 'pending' }).mockRejectedValueOnce(new TypeError('Failed to fetch')).mockResolvedValue({ status: 'authorized' })
  await queryClient.fetchQuery({ queryKey: [key], queryFn: fn, meta, retry: false })
  await queryClient.fetchQuery({ queryKey: [key], queryFn: fn, meta, retry: false, staleTime: 0 }).catch(() => {})
  // An observer, as the dialog's poll has, so invalidation refetches it.
  const unsubscribe = new QueryObserver(queryClient, { queryKey: [key], queryFn: fn, meta, retry: false, refetchOnMount: false }).subscribe(() => {})
  return { fn, unsubscribe }
}

describe('refetchQueriesThatNeverLoaded', () => {
  it('refetches a failed sign-in poll that opted in, and not a failed query with data', async () => {
    const poll = await failAfterData('kas-login-poll', { refetchAfterOutage: true })
    const other = await failAfterData('spec')
    refetchQueriesThatNeverLoaded()
    await vi.waitFor(() => expect(poll.fn).toHaveBeenCalledTimes(3))
    expect(other.fn).toHaveBeenCalledTimes(2)
    poll.unsubscribe(); other.unsubscribe()
  })
})
