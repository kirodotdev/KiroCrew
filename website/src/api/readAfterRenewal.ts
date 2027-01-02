// Leaf modules, not `./client`: most tests mock that module with a bare
// factory, and the refusal check below must not depend on exports they leave out.
import type { QueryClient, QueryKey } from '@tanstack/react-query'
import { ApiError } from './apiError'
import { pendingRefresh, sessionRotations, waitForRefresh } from './refreshOnce'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/**
 * One read, tried once more when the gateway refused it because the dashboard
 * sign-in had run out. On that refusal the client starts renewing the sign-in
 * and hands the refusal back unchanged (`checkSessionExpired`), so the first
 * read after a lapse fails while the same read a moment later answers. For a
 * read that opts out of the default retry, nothing else reads it again soon.
 * The second read goes out at once when a renewal has rotated the session since
 * the first read did, even while another renewal runs: a refusal that answered
 * late, from before that rotation, starts one, and it cannot improve a session
 * that is already renewed. Otherwise it waits for a renewal that is still
 * running, and goes out once that renewal rotated the session. With the sign-in
 * banner already up the client starts no renewal, and a second read would only
 * add the same refusal to the gateway's audit log. A renewal that failed, none
 * at all, or a second read that fails, leaves the read failed, and so does a
 * renewal with no answer within `RENEWAL_WAIT_MS`: the refusal is handed back
 * while the renewal goes on, so the read does not hang on it. If that renewal
 * rotates the session later, `onLateRenewal` is called once for each `lateKey`
 * (by default the function itself), however many reads gave up on it. A read whose
 * *signal* aborts stops waiting for the renewal and is not sent again.
 */
export async function readAfterRenewal<T>(
  read: () => Promise<T>,
  { onLateRenewal, lateKey, signal }: { onLateRenewal?: () => void; lateKey?: unknown; signal?: AbortSignal } = {},
): Promise<T> {
  const rotationsBefore = sessionRotations()
  try {
    return await read()
  } catch (e) {
    // A proxy's own sign-in page sets `authRequired` too, and no renewal clears it.
    if (!(e instanceof ApiError && e.authRequired && !e.edgeChallenge)) throw e
    if (sessionRotations() !== rotationsBefore) return read()
    const renewal = pendingRefresh()
    if (!renewal || (await waitForRefresh(renewal, onLateRenewal, lateKey ?? onLateRenewal, signal)) === null) throw e
    if (sessionRotations() === rotationsBefore) throw e
    return read()
  }
}

// The queries a late renewal has read once more and that no read has answered
// since: their late read is spent.
let lateReadSpent = new WeakSet<object>()
registerModuleStateReset(() => { lateReadSpent = new WeakSet() })

/**
 * `readAfterRenewal` for a query, given its query function's `client` and
 * `queryKey`. When the renewal its read stopped waiting on rotates the session
 * later, the query is read once more if it is still failed; a read already in
 * flight then is kept, not cancelled. The recovery is registered as the read
 * gives up, so no listener has to be in place by then, and once per query and
 * renewal, however many of its reads gave up on it.
 *
 * A query gets one such late read until a read of it answers. The late read
 * the gateway refuses again starts a renewal of its own, and where every
 * renewal answers after the wait (a proxy that drops the access cookie and
 * passes the refresh cookie on, say), a second late read would start the next:
 * a renewal and a refused read every cycle, for as long as the page is open.
 */
export function readQueryAfterRenewal<T>(
  { client, queryKey }: { client: QueryClient; queryKey: QueryKey },
  read: () => Promise<T>,
): Promise<T> {
  const query: object = client.getQueryCache().find({ queryKey, exact: true }) ?? queryKey
  return readAfterRenewal(read, {
    lateKey: query,
    onLateRenewal: () => {
      if (lateReadSpent.has(query)) return
      lateReadSpent.add(query)
      void client.invalidateQueries(
        { queryKey, exact: true, predicate: entry => entry.state.status === 'error' },
        { cancelRefetch: false },
      )
    },
  }).then((answer) => {
    lateReadSpent.delete(query)
    return answer
  })
}
