/**
 * The retry ladder stops only where retrying cannot possibly work.
 *
 * The first version of this stopped on `authRequired`, which the gateway's OWN
 * `X-Auth-Required` 403 also sets. That silently cancelled the recovery a slept
 * laptop depends on: `attemptSilentRefresh` re-mints the cookie, but a successful
 * refresh invalidates only `['auth-me']` and the default `staleTime` is `Infinity`,
 * so the one retry ~1s later is the ONLY thing that refetches the query that 403'd.
 * The proxy case has no such recovery, because the request never reached the gateway.
 */
import { describe, it, expect } from 'vitest'
import { ApiError } from '../api/apiError'
import { instancesQueryDefaults, refetchWhileFailed, retryPolicy, retryThroughRestart } from '../api/queryClient'

/** The gateway's own lapse: `authRequired`, but NOT a proxy challenge. */
const gatewayLapse = () => new ApiError(403, 'session expired', '', true, false)
/** An interposed proxy's sign-in page: both flags, since no retry reaches through. */
const proxyChallenge = () => new ApiError(403, 'proxy expired', '', true, true)
const throttled = () => new ApiError(429, 'slow down', '', false, false)

describe('retryPolicy', () => {
  it('keeps the retry a gateway lapse recovers through', () => {
    // The regression guard. Without it the silent refresh lands and nothing refetches.
    expect(retryPolicy(0, gatewayLapse())).toBe(true)
    expect(retryPolicy(1, gatewayLapse())).toBe(false)
  })

  it('does not retry an interposed proxy that never reached the gateway', () => {
    for (const attempt of [0, 1, 2, 3]) {
      expect(retryPolicy(attempt, proxyChallenge()), `attempt ${attempt}`).toBe(false)
    }
  })

  it('does not retry the relay\'s plain 401, but keeps the retry for a 401 with the sign-in signal', () => {
    // Only the app holding the relay token can renew it, so a retry sends the same one.
    expect(retryPolicy(0, new ApiError(401, 'Unauthorized', 'Unauthorized', false, false))).toBe(false)
    expect(retryPolicy(0, new ApiError(401, 'session expired', '', true, false))).toBe(true)
  })

  it('still climbs the ladder for a throttle', () => {
    // Without this the assertion above would pass on a policy that never retries.
    expect(retryPolicy(0, throttled())).toBe(true)
    expect(retryPolicy(3, throttled())).toBe(true)
    expect(retryPolicy(4, throttled())).toBe(false)
  })

  it('still allows one retry for an ordinary failure', () => {
    const boom = new ApiError(500, 'boom', 'boom', false, false)
    expect(retryPolicy(0, boom)).toBe(true)
    expect(retryPolicy(1, boom)).toBe(false)
  })
})

describe('instancesQueryDefaults', () => {
  const off = () => new ApiError(403, 'instances feature is disabled', '{"code":"instances_disabled"}', false, false)
  // The route's Slack-origin refusal: a 403 with no code.
  const slackOrigin = () => new ApiError(403, 'owner-only', '{"error":"instances control plane is owner-only (not reachable via Slack)"}', false, false)

  it('does not retry the instances read while the feature is off', () => {
    // Each ask writes a denied row to the security event log, and the answer
    // only changes when the setting does.
    expect(instancesQueryDefaults.retry(0, off())).toBe(false)
    // Any other failure runs the dashboard's own ladder.
    expect(instancesQueryDefaults.retry(0, slackOrigin())).toBe(true)
    expect(instancesQueryDefaults.retry(1, slackOrigin())).toBe(false)
    expect(instancesQueryDefaults.retry(3, throttled())).toBe(true)
    expect(instancesQueryDefaults.retry(0, proxyChallenge())).toBe(false)
  })

  it('does not re-read it when the tab is shown again, as an errored read otherwise is', () => {
    expect(instancesQueryDefaults.refetchOnWindowFocus({ state: { error: off() } })).toBe(false)
    expect(instancesQueryDefaults.refetchOnWindowFocus({ state: { error: slackOrigin() } })).toBe(true)
    expect(instancesQueryDefaults.refetchOnWindowFocus({ state: {} })).toBe(true)
  })
})

describe('retryThroughRestart', () => {
  it('rides out a dropped connection for three retries, where retryPolicy gives one', () => {
    const drop = new TypeError('Failed to fetch')
    expect(retryPolicy(1, drop)).toBe(false)
    for (const attempt of [0, 1, 2]) expect(retryThroughRestart(attempt, drop), `attempt ${attempt}`).toBe(true)
    expect(retryThroughRestart(3, drop)).toBe(false)
  })

  it('rides out a proxy 502/504 and the gateway\'s own 503 the same way', () => {
    for (const status of [502, 503, 504]) {
      const err = new ApiError(status, 'bad gateway', '', false, false)
      expect(retryPolicy(1, err), `retryPolicy ${status}`).toBe(false)
      expect(retryThroughRestart(2, err), `${status}`).toBe(true)
      expect(retryThroughRestart(3, err), `${status}`).toBe(false)
    }
  })

  it('is retryPolicy for every answered failure and for our own deadline', () => {
    const boom = new ApiError(500, 'boom', 'boom', false, false)
    expect(retryThroughRestart(0, boom)).toBe(true)
    expect(retryThroughRestart(1, boom)).toBe(false)
    expect(retryThroughRestart(0, proxyChallenge())).toBe(false)
    expect(retryThroughRestart(3, throttled())).toBe(true)
    const deadline = Object.assign(new Error('deadline'), { name: 'TimeoutError' })
    expect(retryThroughRestart(0, deadline)).toBe(false)
  })
})

describe('refetchWhileFailed', () => {
  it('re-reads every 30s only while the read is failed', () => {
    expect(refetchWhileFailed({ state: { status: 'error' } })).toBe(30_000)
    expect(refetchWhileFailed({ state: { status: 'success' } })).toBe(false)
    expect(refetchWhileFailed({ state: { status: 'pending' } })).toBe(false)
  })

  it('never re-reads a permission refusal, which answers the same every time', () => {
    const guestRefused = new ApiError(403, 'owner only', '{"code":"owner_only"}', false, false)
    expect(refetchWhileFailed({ state: { status: 'error', error: guestRefused } })).toBe(false)
    // A session-expiry 403 is not one: a refreshed cookie does recover it.
    const lapse = new ApiError(403, 'Session expired', '{"code":"owner_only"}', true, false)
    expect(refetchWhileFailed({ state: { status: 'error', error: lapse } })).toBe(30_000)
  })
})
