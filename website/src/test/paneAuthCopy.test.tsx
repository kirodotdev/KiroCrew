/**
 * A remote crew's pane has no sign-in banner and cannot paste a sign-in URL, so
 * its auth-denial message must not point at one, and a pane whose silent refresh
 * was refused must try again once the cause is repaired.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { api, checkSessionExpired, __resetAuthRecoveryStateForTests } from '../api/client'
import { SessionSignInRequired } from '../components/KiroPrerequisiteSetupShell'
import enManual from '../i18n/locales/en.manual.json'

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
    now = 0
    vi.spyOn(performance, 'now').mockImplementation(() => now)
    Object.defineProperty(window, 'top', { value: {}, configurable: true })
    Object.defineProperty(window, 'parent', { value: { postMessage: post }, configurable: true })
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    if (topDescriptor) Object.defineProperty(window, 'top', topDescriptor)
    if (parentDescriptor) Object.defineProperty(window, 'parent', parentDescriptor)
    vi.restoreAllMocks()
    __resetAuthRecoveryStateForTests()
  })

  const refresh = () => fetchMock.mock.calls.filter(([u]) => u === '/api/auth/refresh').length
  let now = 0
  const advance = (ms: number) => { now += ms }

  it('words a denial as a refused request, with no banner or paste step', async () => {
    fetchMock.mockImplementation((url: string) =>
      Promise.resolve(url === '/api/auth/refresh' ? new Response('{}', { status: 401 }) : authDenial()),
    )
    const err = (await api.listInstances().then(() => null, (e: unknown) => e)) as Error
    expect(err.message).toBe(enManual.api.client.pane_sign_in_refused)
    expect(err.message).not.toMatch(/banner|paste|failed|renew/i)
    expect(err.message).toMatch(/^Try again/)
  })

  it('gives a stale-owner denial a fresh-sign-in instruction, not a promise to retry', async () => {
    fetchMock.mockResolvedValue(new Response(JSON.stringify({ error: 'x', code: 'stale_session_reauth' }), {
      status: 401,
      headers: { 'content-type': 'application/json' },
    }))
    const err = (await api.listInstances().then(() => null, (e: unknown) => e)) as Error
    expect(err.message).toBe(enManual.api.client.pane_stale_owner_sign_in_again)
    expect(err.message).not.toMatch(/banner|paste|tries/i)
    expect(err.message).toMatch(/^Reload this page/)
  })

  it('shows the first-run sign-in screen without a banner instruction in a pane', () => {
    render(<SessionSignInRequired />)
    const notice = screen.getByTestId('kiro-gate-session-sign-in')
    expect(notice.textContent).toContain(enManual.api.client.pane_sign_in_refused)
    expect(notice.textContent).not.toMatch(/banner/i)
  })

  it('probes the silent refresh again after the retry delay, so a repaired pane recovers', async () => {
    fetchMock.mockResolvedValue(new Response('{}', { status: 401 }))
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(refresh()).toBe(1)

    fetchMock.mockResolvedValue(new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } }))
    advance(60_000)
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(refresh()).toBe(2))
  })

  it('asks the hub again when the first hand-off did not repair the pane', async () => {
    fetchMock.mockResolvedValue(new Response('{}', { status: 401 }))
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    checkSessionExpired(authDenial())
    expect(post).toHaveBeenCalledTimes(1)

    advance(60_000)
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(2))
  })

  it('keeps the hand-off closed while a probe is in flight, and asks once when it fails', async () => {
    fetchMock.mockResolvedValue(new Response('{}', { status: 401 }))
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(1))

    let settle: (r: Response) => void = () => {}
    fetchMock.mockReturnValue(new Promise<Response>((resolve) => { settle = resolve }))
    advance(60_000)
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(refresh()).toBe(2))
    checkSessionExpired(authDenial())
    checkSessionExpired(authDenial())
    expect(post).toHaveBeenCalledTimes(1)

    settle(new Response('{}', { status: 401 }))
    await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(2))
    checkSessionExpired(authDenial())
    expect(post).toHaveBeenCalledTimes(2)
  })

  it('runs one completion callback per pending probe, so a later denial adds no hub ask', async () => {
    fetchMock.mockResolvedValue(new Response('{}', { status: 401 }))
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(1))

    let settle: (r: Response) => void = () => {}
    fetchMock.mockReturnValue(new Promise<Response>((resolve) => { settle = resolve }))
    advance(60_000)
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(refresh()).toBe(2))
    advance(60_000)
    checkSessionExpired(authDenial())
    expect(refresh()).toBe(2)

    settle(new Response('{}', { status: 401 }))
    await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(2))
    await Promise.resolve()
    expect(post).toHaveBeenCalledTimes(2)
  })

  it('waits a full interval after a probe that gets a transient answer', async () => {
    fetchMock.mockResolvedValue(new Response('{}', { status: 401 }))
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(1))

    fetchMock.mockResolvedValue(new Response('{}', { status: 503 }))
    advance(60_000)
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(refresh()).toBe(2))
    await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(2))
    checkSessionExpired(authDenial())
    checkSessionExpired(authDenial())
    await Promise.resolve()
    expect(refresh()).toBe(2)
  })

  it('measures the retry delay on a clock that a wall-clock change cannot move', async () => {
    fetchMock.mockResolvedValue(new Response('{}', { status: 401 }))
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(post).toHaveBeenCalledTimes(1))

    fetchMock.mockResolvedValue(new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } }))
    advance(60_000)
    vi.spyOn(Date, 'now').mockReturnValue(1_000)
    checkSessionExpired(authDenial())
    await vi.waitFor(() => expect(refresh()).toBe(2))
  })
})
