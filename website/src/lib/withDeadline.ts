/**
 * SCOPE BOUNDARY: a per-endpoint deadline is for a fetch the user waits on where an
 * unsettled promise is indistinguishable from an empty result AND the surface behind it
 * names a timeout apart from a failure in its own copy. That second half is the real
 * limit: a consumer rendering the server's message verbatim would surface this
 * rejection's untranslated `deadline exceeded` in every locale, trading a spinner for a
 * worse bug -- which is why the git panel and the knowledge search stay unbounded.
 *
 * So a bound is opted into per read, never a transport default: a default would reach the
 * consumers that render the raw message, and the long-poll endpoints and the streaming reader
 * must stay unbounded. A read opts in through `withDeadline` or the transport's
 * `withJournaledDeadline` (which also journals the expiry), with its budget justified where it
 * is declared; the file reads' budgets are in `api/client/files.ts`, the file peek's beside its
 * read in `components/markdown/filePeekRead.ts`. Every bound MUST reject
 * with a `TimeoutError`-named `Error`: `isDeadlineError` and `searchErrorCause` key on that
 * name, so any other shape degrades every cause-keyed notice to the generic "failed" copy.
 *
 * RETRY is not uniform and that is deliberate: a listing takes one bounded attempt, since a retry
 * re-enters the bound and doubles it, while the @-menu search alone keeps the shared throttle
 * ladder so a 429 recovers instead of reading as an absence of matches.
 */

import { ApiError } from '../api/apiError'

/** An `Error` and not a `DOMException`, which the abort reason would otherwise be:
 *  the i18n gate exempts `Error` as a diagnostic callee, `DOMException` it reports. */
function timeoutReason(): Error {
  const e = new Error('deadline exceeded')
  e.name = 'TimeoutError'
  return e
}

/** What stops and starts a running deadline, by the signal it aborts. */
const deadlines = new WeakMap<AbortSignal, { stop: () => void; start: () => void }>()

/** Stop the deadline behind *signal*, if there is one, for a read that is kept back
 *  (`api/readGate`): a deadline measures a request that is out. The answer starts it, whole. */
export function holdDeadline(signal: AbortSignal | null | undefined): () => void {
  const deadline = signal ? deadlines.get(signal) : undefined
  deadline?.stop()
  return () => deadline?.start()
}

/** What a bound may keep of the attempt's own rejection. */
export interface DeadlineOptions {
  /** A non-2xx the server already answered stays that refusal (an `ApiError`) when
   *  the deadline cuts only its body: the status is the verdict, the body its
   *  explanation. Off by default, where a caller names the timeout's own cause. */
  keepRefusal?: boolean
}

/** Run `attempt` under a deadline, rejecting with TimeoutError if it has not
 *  settled in `ms`. Relays `outer` (react-query's unmount/cancel signal) and
 *  releases both the timer and the relay listener once settled.
 *
 *  Not `AbortSignal.timeout` + `AbortSignal.any`: the former exposes no handle
 *  so its timer cannot be released, and the latter's browser floor sits well
 *  above the rest of this codebase's. See the CR description. */
export function withDeadline<T>(
  ms: number,
  outer: AbortSignal | undefined,
  attempt: (signal: AbortSignal) => Promise<T>,
  { keepRefusal = false }: DeadlineOptions = {},
): Promise<T> {
  const ac = new AbortController()
  // Set when the deadline fires. The rejection is decided by this, not by the
  // error the attempt throws: a browser aborting a body read that has started
  // rejects with a plain AbortError and drops the reason, which a caller would
  // read as a cancellation.
  let expired: Error | null = null
  let timer: ReturnType<typeof setTimeout> | undefined
  const start = () => {
    timer = setTimeout(() => {
      // A request the caller already cancelled stays a cancellation.
      if (ac.signal.aborted) return
      expired = timeoutReason()
      ac.abort(expired)
    }, ms)
  }
  start()
  deadlines.set(ac.signal, { stop: () => clearTimeout(timer), start })
  const relay = () => ac.abort(outer?.reason)
  // A listener added to an already-aborted signal never fires, so we would
  // otherwise sit out the full deadline on an abandoned request.
  if (outer?.aborted) ac.abort(outer.reason)
  else outer?.addEventListener('abort', relay, { once: true })

  const release = () => {
    clearTimeout(timer)
    outer?.removeEventListener('abort', relay)
  }
  try {
    return attempt(ac.signal).then(
      (value) => { release(); return value },
      (e: unknown) => { release(); throw expired && !(keepRefusal && e instanceof ApiError) ? expired : e },
    )
  } catch (e) {
    release()   // a synchronous throw never reaches the handlers above
    throw e
  }
}
