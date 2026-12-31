/**
 * A remote crew's pane has no sign-in banner and cannot paste a sign-in URL, so
 * its auth-denial message must not point at one, and a pane whose silent refresh
 * was refused must try again once the cause is repaired.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { api, checkSessionExpired, __resetAuthRecoveryStateForTests } from '../api/client'

const authDenial = (): Response =>
  new Response(JSON.stringify({ error: 'invalid signature' }), {
    status: 403,
    headers: { 'content-type': 'application/json', 'X-Auth-Required': 'true' },
  })

describe('pane auth recovery', () => {
  let fetchMock: ReturnType<typeof vi.fn>
  let originalFetch: typeof fetch
  const topDescriptor = Object.getOwnPropertyDescriptor(window, 'top')
  const parentDescriptor = Object.getOwnPropertyDescriptor(window, 'parent')
  let post: ReturnType<typeof vi.fn>

  beforeEach(() => {
    __resetAuthRecoveryStateForTests()
    fetchMock = vi.fn()
    originalFetch = globalThis.fetch
    globalThis.fetch = fetchMock as unknown as typeof fetch
    post = vi.fn()
    Object.defineProperty(window, 'top', { value: {}, configurable: true })
    Object.defineProperty(window, 'parent', { value: { postMessage: post }, configurable: true })
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    if (topDescriptor) Object.defineProperty(window, 'top', topDescriptor)
    if (parentDescriptor) Object.defineProperty(window, 'parent', parentDescriptor)
    vi.useRealTimers()
    __resetAuthRecoveryStateForTests()
  })

  it('words a denial without naming a banner or a paste step', async () => {
    fetchMock.mockImplementation((url: string) =>
      Promise.resolve(url === '/api/auth/refresh' ? new Response('{}', { status: 401 }) : authDenial()),
    )
    const err = (await api.listInstances().then(() => null, (e: unknown) => e)) as Error
    expect(err.message).not.toMatch(/banner|paste/i)
  })

  it('tries the silent refresh again after the retry delay, so a repaired pane recovers', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    fetchMock.mockResolvedValue(new Response('{}', { status: 401 }))
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    const refreshCalls = () => fetchMock.mock.calls.filter(([u]) => u === '/api/auth/refresh').length
    expect(refreshCalls()).toBe(1)

    // The cause is repaired: the next refresh succeeds.
    fetchMock.mockResolvedValue(new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } }))
    vi.setSystemTime(Date.now() + 60_000)
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(refreshCalls()).toBe(2))
  })
})
