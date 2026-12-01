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

import { registerModuleStateReset, settleInThisTest, testResetGeneration } from '../lib/moduleStateReset'

export interface RefreshResult {
  ok: boolean
  status: number
  body: unknown
}

let _inFlight: Promise<RefreshResult> | null = null

/** The POST itself. A network error answers status 0, which no real response carries. */
async function postRefresh(): Promise<RefreshResult> {
  try {
    const resp = await fetch('/api/auth/refresh', { method: 'POST', credentials: 'include' })
    let body: unknown = null
    try { body = await resp.json() } catch { /* no / invalid JSON body */ }
    return { ok: resp.ok, status: resp.status, body }
  } catch {
    return { ok: false, status: 0, body: null }
  }
}

function logRefreshOutcome({ ok, status }: RefreshResult): void {
  if (ok) {
    // eslint-disable-next-line no-console -- intentional refresh breadcrumb (status only)
    console.info('[refresh] /api/auth/refresh -> 200 (session rotated)')
  } else if (status === 0) {
    // eslint-disable-next-line no-console -- intentional refresh breadcrumb (status only)
    console.warn('[refresh] /api/auth/refresh network error (transient; will retry)')
  } else if (status === 401) {
    // eslint-disable-next-line no-console -- intentional refresh breadcrumb (status only)
    console.warn('[refresh] /api/auth/refresh -> 401 (terminal: chain revoked / no refresh cookie)')
  } else {
    // eslint-disable-next-line no-console -- intentional refresh breadcrumb (status only)
    console.warn(`[refresh] /api/auth/refresh -> ${status} (transient; will retry on next trigger)`)
  }
}

export function refreshOnce(): Promise<RefreshResult> {
  if (_inFlight) return _inFlight
  const startedIn = testResetGeneration()
  // The breadcrumb runs on the fenced promise, so a refresh a reset made stale logs nothing.
  _inFlight = settleInThisTest(postRefresh()).then((result) => {
    logRefreshOutcome(result)
    return result
  })
  // Clear the single-flight slot once settled so the next lapse starts fresh.
  void _inFlight.finally(() => { if (startedIn === testResetGeneration()) _inFlight = null })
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
 * never attempted (the embedded hub hand-off reloads the whole document).
 */
export function pendingRefresh(): Promise<RefreshResult> | null {
  return _inFlight
}

/** Test-only: clear the single-flight slot between cases. */
export function __resetRefreshOnceForTests(): void {
  _inFlight = null
}
registerModuleStateReset(__resetRefreshOnceForTests)
