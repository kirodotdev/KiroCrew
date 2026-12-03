/**
 * A revoked refresh chain used to navigate the page to "/", throwing away
 * whatever the person was typing. In the desktop app the scheduler now lets the
 * app sign the page back in first (the try the session banner shares), and
 * navigates only when that fails. Without the app it navigates as before.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, cleanup, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useRefreshScheduler } from '../hooks/useRefreshScheduler'
import { __resetRefreshOnceForTests } from '../api/refreshOnce'
import { __resetDesktopSignInForTests } from '../api/desktopSignIn'

type SignIn = { tokenAccepted: boolean; ownerOk: boolean }
type Win = { desktopSignInAPI?: { signInAgain: () => Promise<SignIn> } }

const Probe = (): null => {
  useRefreshScheduler()
  return null
}

const advance = (ms: number): Promise<void> =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms)
  })

function renderProbe() {
  const qc = new QueryClient({
    defaultOptions: {
      queries: { retry: false, refetchOnWindowFocus: false, refetchOnReconnect: false, gcTime: Infinity, staleTime: Infinity },
      mutations: { retry: false },
    },
  })
  return render(
    <QueryClientProvider client={qc}>
      <Probe />
    </QueryClientProvider>,
  )
}

const json = (code: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status: code, headers: { 'content-type': 'application/json' } })

const TWENTY_H = 20 * 3600
const ONE_HOUR_MS = 60 * 60 * 1000

describe('useRefreshScheduler on a revoked chain, in the desktop app', () => {
  let fetchMock: ReturnType<typeof vi.fn>
  let originalFetch: typeof fetch
  let assign: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    __resetRefreshOnceForTests()
    __resetDesktopSignInForTests()
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-03T00:00:00Z'))
    fetchMock = vi.fn()
    originalFetch = globalThis.fetch
    globalThis.fetch = fetchMock as unknown as typeof fetch
    assign = vi.spyOn(window.location, 'assign').mockImplementation(() => {})
  })

  afterEach(() => {
    cleanup()
    vi.useRealTimers()
    globalThis.fetch = originalFetch
    delete (window as unknown as Win).desktopSignInAPI
    vi.restoreAllMocks()
    __resetDesktopSignInForTests()
  })

  async function revokeChain(): Promise<void> {
    const nowSec = Math.floor(Date.now() / 1000)
    fetchMock.mockResolvedValueOnce(json(200, { user_id: 'alice', session_exp: nowSec + TWENTY_H, refresh_exp: 0 }))
    renderProbe()
    await advance(0)
    fetchMock.mockResolvedValueOnce(json(401, { error: 'refresh_chain_revoked' }))
    fetchMock.mockResolvedValue(json(200, { user_id: 'alice', session_exp: nowSec + 2 * TWENTY_H, refresh_exp: 0 }))
    await advance(19 * ONE_HOUR_MS + 1000)
  }

  it('signs in through the app and resumes, without navigating', async () => {
    const signInAgain = vi.fn(async () => ({ tokenAccepted: true, ownerOk: true }))
    ;(window as unknown as Win).desktopSignInAPI = { signInAgain }
    await revokeChain()
    expect(signInAgain).toHaveBeenCalledTimes(1)
    expect(assign).not.toHaveBeenCalled()
    const meCalls = fetchMock.mock.calls.filter((c) => c[0] === '/api/auth/me').length
    expect(meCalls).toBeGreaterThanOrEqual(2)
  })

  it('navigates as before when the app cannot sign in', async () => {
    ;(window as unknown as Win).desktopSignInAPI = { signInAgain: vi.fn(async () => ({ tokenAccepted: false, ownerOk: false })) }
    await revokeChain()
    expect(assign).toHaveBeenCalledTimes(1)
  })

  it('navigates at once without the app', async () => {
    await revokeChain()
    expect(assign).toHaveBeenCalledTimes(1)
  })
})
