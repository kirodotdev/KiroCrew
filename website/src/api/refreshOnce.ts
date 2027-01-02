/**
 * Process-wide single-flight POST /api/auth/refresh.
 *
 * Both recovery paths call this:
 *  - the proactive scheduler + on-boot /api/auth/me recovery (useRefreshScheduler)
 *  - the reactive warm-path background-poll recovery (api/client checkSessionExpired)
 *
 * Funnelling through ONE single-flight means at most one refresh is ever in
 * flight regardless of which path detects the access-cookie lapse. Without it,
 * a cold reopen could fire the hook's /api/auth/me-403 refresh and the first
 * background-poll-403 refresh near-simultaneously — two POSTs presenting the
 * same pre-rotation refresh cookie. (The server tolerates that via its
 * multi-tab grace window, but de-duping removes the redundant POST entirely.)
 *
 * The outcome is logged here once per actual refresh (status only, never the
 * token/cookie) so BOTH paths emit a console breadcrumb — a recurrence is
 * visible in the browser console, not only from server-side rotation counts.
 */

import { registerModuleStateReset, settleInThisTest } from '../lib/moduleStateReset'
import { noteNotSignedIn } from './signInState'

export interface RefreshResult {
  ok: boolean
  status: number
  body: unknown
}

let _inFlight: Promise<RefreshResult> | null = null
// Rotations so far in this page. Only ever counts up, so no test reset clears it:
// a reader compares two of its own readings and never the value itself.
let _rotations = 0

/**
 * How long a read that a renewal refused waits for that renewal to answer
 * (`waitForRefresh`). Well above a slow gateway's answer. The exchange itself has
 * no deadline: a rotation the gateway committed must still install its cookies
 * however late they arrive, and a late 401 must still reach the scheduler's
 * sign-in recovery, so only the wait ends.
 */
export const RENEWAL_WAIT_MS = 20_000

/**
 * How many refreshes have rotated the session in this page so far. A read notes
 * it as it goes out; when the gateway refuses it, a higher count says a renewal
 * answered since, and an unchanged one that none did (`checkSessionExpired` starts
 * none while the banner is up), so the same sign-in would only be refused again.
 */
export function sessionRotations(): number {
  return _rotations
}

/**
 * `mc-auth-renewed`: a refresh rotated the session. Sent here, once per
 * rotation, so both callers above say it: a read that failed on the lapse and
 * that nothing reads again on its own can listen for it. No banner was up for
 * a silent or scheduled rotation, so `removeAuthBanner` sends no
 * `mc-auth-recovered` for it.
 */
function announceRenewal(): void {
  if (typeof window === 'undefined') return
  try { window.dispatchEvent(new CustomEvent('mc-auth-renewed')) } catch { /* ignore */ }
}

export function refreshOnce(): Promise<RefreshResult> {
  if (_inFlight) return _inFlight
  _inFlight = (async (): Promise<RefreshResult> => {
    let status = 0
    let ok = false
    let body: unknown = null
    try {
      // Fenced: an answer a test reset made stale never arrives, so it logs and settles nothing.
      const resp = await settleInThisTest(fetch('/api/auth/refresh', { method: 'POST', credentials: 'include' }))
      status = resp.status
      ok = resp.ok
      try { body = await settleInThisTest(resp.json()) } catch { /* no / invalid JSON body */ }
      if (ok) {
        noteNotSignedIn(false)
        _rotations++
        // eslint-disable-next-line no-console -- intentional refresh breadcrumb (status only)
        console.info('[refresh] /api/auth/refresh -> 200 (session rotated)')
        announceRenewal()
      } else if (status === 401) {
        // No refresh cookie at all: this browser never signed in, or its cookies are gone.
        noteNotSignedIn((body as { error?: unknown } | null)?.error === 'no_refresh_cookie')
        // eslint-disable-next-line no-console -- intentional refresh breadcrumb (status only)
        console.warn('[refresh] /api/auth/refresh -> 401 (terminal: chain revoked / no refresh cookie)')
      } else {
        // eslint-disable-next-line no-console -- intentional refresh breadcrumb (status only)
        console.warn(`[refresh] /api/auth/refresh -> ${status} (transient; will retry on next trigger)`)
      }
    } catch {
      // eslint-disable-next-line no-console -- intentional refresh breadcrumb (status only)
      console.warn('[refresh] /api/auth/refresh network error (transient; will retry)')
    }
    return { ok, status, body }
  })()
  // Clear the single-flight slot once settled so the next lapse starts fresh.
  void _inFlight.finally(() => { _inFlight = null })
  return _inFlight
}

/**
 * The refresh in flight right now, or null when none is running.
 *
 * `checkSessionExpired` (api/client) starts a refresh on a 403 and hands the
 * ORIGINAL response back unchanged, so the request that tripped it still
 * rejects. Polls come around again on their own; a one-shot boot request (the
 * installed-theme catalog) has nothing to come around, so it awaits this and
 * replays once `ok` is true. Null means recovery has already settled or was
 * never attempted (the banner is up, or the embedded hub hand-off reloads the
 * whole document); `sessionRotations` tells the two apart.
 */
export function pendingRefresh(): Promise<RefreshResult> | null {
  return _inFlight
}

/** Who waits on one renewal: the waits still open, and the late recoveries. */
interface RenewalWatch {
  waiting: Set<(result: RefreshResult) => void>
  /** One recovery per key, run once if the renewal rotates the session. */
  late: Map<unknown, () => void>
}

// One watch per renewal, with ONE handler on it however many reads wait: a
// renewal that stalls while reads keep timing out and retrying would otherwise
// gain a handler, and keep what it holds, on every attempt.
let _watches = new WeakMap<Promise<RefreshResult>, RenewalWatch>()

function watchOf(renewal: Promise<RefreshResult>): RenewalWatch {
  const known = _watches.get(renewal)
  if (known) return known
  const watch: RenewalWatch = { waiting: new Set(), late: new Map() }
  _watches.set(renewal, watch)
  const settle = (result: RefreshResult): void => {
    _watches.delete(renewal)
    for (const answer of watch.waiting) answer(result)
    if (result.ok) for (const recover of watch.late.values()) recover()
    watch.waiting.clear()
    watch.late.clear()
  }
  // Fenced, so an answer that arrives after a test reset settles nothing.
  void settleInThisTest(renewal).then(settle, () => settle({ ok: false, status: 0, body: null }))
  return watch
}

/**
 * `renewal`'s answer, or null when it has not answered within `RENEWAL_WAIT_MS`.
 * For a read that waits on a renewal before it reads again: a POST or an answer
 * body that never ends would otherwise leave that read pending with no message
 * and no retry. On null the wait lets go of the renewal, which keeps running,
 * still the one in flight; a rotation it makes later says so with
 * `mc-auth-renewed`, and runs `recover` once for each `key` whose wait ran out:
 * a read that gave up on the renewal and that nothing reads again on its own
 * reads again from it, however many of its attempts gave up on that renewal.
 * A read that is given up on (*signal*) stops waiting then, with null too.
 */
export function waitForRefresh(
  renewal: Promise<RefreshResult>,
  recover?: () => void,
  key: unknown = recover,
  signal?: AbortSignal,
): Promise<RefreshResult | null> {
  if (signal?.aborted) return Promise.resolve(null)
  const watch = watchOf(renewal)
  const wait = new Promise<RefreshResult | null>(resolve => {
    const end = (result: RefreshResult | null): void => {
      clearTimeout(timer)
      signal?.removeEventListener('abort', giveUp)
      watch.waiting.delete(end)
      resolve(result)
    }
    const giveUp = (): void => end(null)
    const timer = setTimeout(() => {
      if (recover) watch.late.set(key, recover)
      end(null)
    }, RENEWAL_WAIT_MS)
    signal?.addEventListener('abort', giveUp, { once: true })
    watch.waiting.add(end)
  })
  // Fenced, so a wait an earlier test left running settles nothing in the next one.
  return settleInThisTest(wait)
}

/** Test-only: clear the single-flight slot and the waits on it between cases. */
export function __resetRefreshOnceForTests(): void {
  _inFlight = null
  _watches = new WeakMap()
}
registerModuleStateReset(__resetRefreshOnceForTests)
