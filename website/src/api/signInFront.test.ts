/**
 * `probeSignInFront` -- whether the front this dashboard is reached through lets a
 * request with no sign-in through. One credential-less `GET /api/health`; the
 * gateway answers it to anyone with `{"ok": true}`, so only that body proves the
 * front let it pass, a refusal or a redirect proves a sign-in front, and anything
 * else (a sign-in page served with a 200 included) stays unknown.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { probeSignInFront } from './signInFront'

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

describe('probeSignInFront', () => {
  let fetchSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    fetchSpy = vi.spyOn(globalThis, 'fetch')
  })

  afterEach(() => {
    fetchSpy.mockRestore()
  })

  it('reads the gateway health body as a front that lets the request through', async () => {
    fetchSpy.mockResolvedValueOnce(json({ ok: true }))
    expect(await probeSignInFront()).toBe('open')
    // No cookie, no cached answer, and a redirect is seen rather than followed.
    expect(fetchSpy).toHaveBeenCalledWith('/api/health', { credentials: 'omit', cache: 'no-store', redirect: 'manual' })
  })

  it('reads a 2xx that is not the health body as unknown', async () => {
    fetchSpy.mockResolvedValueOnce(new Response('<html><body>Sign in</body></html>', { status: 200, headers: { 'Content-Type': 'text/html' } }))
    expect(await probeSignInFront()).toBe('unknown')
    fetchSpy.mockResolvedValueOnce(json({ status: 'ok' }))
    expect(await probeSignInFront()).toBe('unknown')
  })

  it('reads a 401, a 403 or a redirect as a front that signs in every request', async () => {
    fetchSpy.mockResolvedValueOnce(new Response('Access Required', { status: 403 }))
    expect(await probeSignInFront()).toBe('signin')
    fetchSpy.mockResolvedValueOnce(new Response(null, { status: 401 }))
    expect(await probeSignInFront()).toBe('signin')
    fetchSpy.mockResolvedValueOnce({ type: 'opaqueredirect', status: 0, ok: false } as unknown as Response)
    expect(await probeSignInFront()).toBe('signin')
  })

  it('reads a network error or another status as unknown', async () => {
    fetchSpy.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    expect(await probeSignInFront()).toBe('unknown')
    fetchSpy.mockResolvedValueOnce(new Response('', { status: 502 }))
    expect(await probeSignInFront()).toBe('unknown')
  })
})
