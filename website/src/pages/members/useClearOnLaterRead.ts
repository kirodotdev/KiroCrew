import { useEffect } from 'react'
import { hashKey, useQueryClient, type QueryKey } from '@tanstack/react-query'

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
 * not count; the next read's does. A new query key (the language, preview) starts
 * again.
 */
export function useClearOnLaterRead(raised: boolean, queryKey: QueryKey, clear: (value: null) => void): void {
  const queryClient = useQueryClient()
  const hash = hashKey(queryKey)
  useEffect(() => {
    if (!raised) return
    const cache = queryClient.getQueryCache()
    const out = cache.get(hash)?.state.fetchStatus
    // Whether the read now out, if any, started after the notice went up.
    let fresh = !out || out === 'idle'
    return cache.subscribe((event) => {
      if (event.type !== 'updated' || event.query.queryHash !== hash) return
      if (event.action.type === 'fetch') fresh = true
      if (event.action.type !== 'success' || event.action.manual) return
      if (fresh) clear(null)
      fresh = true
    })
  }, [raised, hash, queryClient, clear])
}
