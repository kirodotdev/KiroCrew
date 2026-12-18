import { useEffect, useRef } from 'react'
import { hashKey, notifyManager, useQueryClient, type QueryKey } from '@tanstack/react-query'

/**
 * THE NOTICE LEAVES WITH THE FIRST GOOD PAGE READ THAT STARTED AFTER IT WENT UP.
 *
 * The refetch notice says the whole read the page asked for never came. Every page
 * read the tab makes (the fallback read, the read a write or fold frame triggers, the
 * reconnect read) also brings a whole, current read, which the tab puts into the page
 * as a refill or a new document. So once a read that started after the notice went up
 * has succeeded, the notice is cleared with `clear(null)`.
 *
 * Read from the query cache's own events, never from rendered fetching edges: reads
 * that run back to back never render an idle state between them, so an edge would be
 * missed. Every read that starts sends `fetch`, a replacement that cancels the read in
 * flight included; resuming a paused read sends `continue`, and a call that joins the
 * read in flight sends nothing. A read that lands sends `success`; a failed or
 * cancelled one does not, and a hand-written answer is `manual`. When the notice goes
 * up, a read already out (fetching or paused) may predate the gap, so its success does
 * not count; the next read's does. `failure` numbers the failed ask behind the notice
 * (0 while none is up), and a new failure starts again. A new query key (the language,
 * preview) only arrives after the notice went up, so a read already out on it counts.
 *
 * The clear is queued with the query's own observer update (`notifyManager.schedule`),
 * so the notice leaves in the render that hands the page its new values, not before.
 */
export function useClearOnLaterRead(failure: number, queryKey: QueryKey, clear: (value: null) => void): void {
  const queryClient = useQueryClient()
  const hash = hashKey(queryKey)
  const subscribed = useRef<{ failure: number; hash: string } | null>(null)
  useEffect(() => {
    if (!failure) {
      subscribed.current = null
      return
    }
    const cache = queryClient.getQueryCache()
    const out = cache.get(hash)?.state.fetchStatus
    const before = subscribed.current
    const newKey = before !== null && before.failure === failure && before.hash !== hash
    // Whether the read now out, if any, started after the notice went up.
    let fresh = newKey || !out || out === 'idle'
    subscribed.current = { failure, hash }
    return cache.subscribe((event) => {
      if (event.type !== 'updated' || event.query.queryHash !== hash) return
      if (event.action.type === 'fetch') fresh = true
      if (event.action.type !== 'success' || event.action.manual) return
      if (fresh) notifyManager.schedule(() => clear(null))
      fresh = true
    })
  }, [failure, hash, queryClient, clear])
}
