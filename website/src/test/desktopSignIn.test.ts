/**
 * In the desktop app, a lapse the silent refresh cannot recover asks the app to
 * sign the page in once per expiry before the session banner shows. The page
 * never handles a token; the bridge answers two booleans. Without the bridge
 * the banner shows as before.
 */

import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { checkSessionExpired, removeAuthBanner, __resetAuthRecoveryStateForTests } from '../api/client'
import { queryClient } from '../api/queryClient'

type SignIn = { tokenAccepted: boolean; ownerOk: boolean }
type Win = { desktopSignInAPI?: { signInAgain: () => Promise<SignIn> } }

const deny403 = (): Response =>
  new Response(JSON.stringify({ error: 'Token required' }), {
    status: 403,
    headers: { 'content-type': 'application/json', 'X-Auth-Required': 'true' },
  })
const revoked401 = (): Response =>
  new Response(JSON.stringify({ error: 'refresh_chain_revoked' }), { status: 401 })
const bannerEl = (): HTMLElement | null => document.getElementById('mc-session-expired')
const flushMicrotasks = (): Promise<void> => new Promise((r) => setTimeout(r, 0))
const NO: SignIn = { tokenAccepted: false, ownerOk: false }
const YES: SignIn = { tokenAccepted: true, ownerOk: true }

function installBridge(...answers: SignIn[]) {
  const signInAgain = vi.fn(async () => answers.shift() ?? NO)
  ;(window as unknown as Win).desktopSignInAPI = { signInAgain }
  return signInAgain
}

describe('desktop sign-in before the session banner', () => {
  let originalFetch: typeof fetch

  beforeEach(() => {
    __resetAuthRecoveryStateForTests()
    originalFetch = globalThis.fetch
    globalThis.fetch = vi.fn().mockImplementation(async () => revoked401()) as unknown as typeof fetch
  })

  afterEach(() => {
    globalThis.fetch = originalFetch
    delete (window as unknown as Win).desktopSignInAPI
    vi.restoreAllMocks()
    __resetAuthRecoveryStateForTests()
  })

  it('without the app bridge, shows the banner as before', async () => {
    checkSessionExpired(deny403())
    await vi.waitFor(() => expect(bannerEl()).not.toBeNull())
  })

  it('signs in through the app with no banner, and refetches only what the lapse broke', async () => {
    const signInAgain = installBridge(YES)
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    checkSessionExpired(deny403())
    await vi.waitFor(() => expect(invalidate).toHaveBeenCalled())
    expect(signInAgain).toHaveBeenCalledTimes(1)
    expect(signInAgain).toHaveBeenCalledWith()
    expect(bannerEl()).toBeNull()
    const predicate = (invalidate.mock.calls[0][0] as { predicate: (q: unknown) => boolean }).predicate
    expect(predicate({ state: { status: 'error', data: undefined } })).toBe(true)
    expect(predicate({ state: { status: 'error', data: { kept: 1 } } })).toBe(false)
  })

  it('a burst asks once; a refusal shows the banner and later 403s do not ask again', async () => {
    const signInAgain = installBridge(NO)
    checkSessionExpired(deny403())
    checkSessionExpired(deny403())
    await vi.waitFor(() => expect(bannerEl()).not.toBeNull())
    checkSessionExpired(deny403())
    checkSessionExpired(deny403())
    await flushMicrotasks()
    expect(signInAgain).toHaveBeenCalledTimes(1)
  })

  it('dismissing the banner re-arms one try for the next expiry', async () => {
    const signInAgain = installBridge(NO, YES)
    checkSessionExpired(deny403())
    await vi.waitFor(() => expect(bannerEl()).not.toBeNull())
    ;(bannerEl()!.querySelector('button[aria-label]') as HTMLButtonElement).click()
    expect(bannerEl()).toBeNull()
    checkSessionExpired(deny403())
    await vi.waitFor(() => expect(signInAgain).toHaveBeenCalledTimes(2))
    await flushMicrotasks()
    expect(bannerEl()).toBeNull()
  })

  it('an automatic sign-in alone does not earn another try; a real 2xx does', async () => {
    const signInAgain = installBridge(YES, YES)
    checkSessionExpired(deny403())
    await vi.waitFor(() => expect(signInAgain).toHaveBeenCalledTimes(1))
    await flushMicrotasks()
    // Requests still fail after that "success": banner, no second ask.
    checkSessionExpired(deny403())
    await vi.waitFor(() => expect(bannerEl()).not.toBeNull())
    expect(signInAgain).toHaveBeenCalledTimes(1)
    // A request proves auth works; the next expiry gets its own try.
    removeAuthBanner()
    checkSessionExpired(deny403())
    await vi.waitFor(() => expect(signInAgain).toHaveBeenCalledTimes(2))
  })

  it('a burst while the try is out asks once and refetches once', async () => {
    let answer: (r: SignIn) => void = () => {}
    const signInAgain = vi.fn(() => new Promise<SignIn>((res) => { answer = res }))
    ;(window as unknown as Win).desktopSignInAPI = { signInAgain }
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    for (let i = 0; i < 5; i++) checkSessionExpired(deny403())
    await vi.waitFor(() => expect(signInAgain).toHaveBeenCalledTimes(1))
    for (let i = 0; i < 5; i++) checkSessionExpired(deny403())
    await flushMicrotasks()
    answer(YES)
    await vi.waitFor(() => expect(invalidate).toHaveBeenCalled())
    await flushMicrotasks()
    expect(signInAgain).toHaveBeenCalledTimes(1)
    expect(invalidate.mock.calls.filter((c) => typeof (c[0] as { predicate?: unknown })?.predicate === 'function')).toHaveLength(1)
    expect(bannerEl()).toBeNull()
  })

  it('an accepted sign-in tells recovery listeners, as an accepted paste does', async () => {
    installBridge(YES)
    const recovered = vi.fn()
    window.addEventListener('mc-auth-recovered', recovered)
    try {
      checkSessionExpired(deny403())
      await vi.waitFor(() => expect(recovered).toHaveBeenCalledTimes(1))
    } finally {
      window.removeEventListener('mc-auth-recovered', recovered)
    }
  })

  it('a refusal that lands after a request proved recovery shows no banner', async () => {
    let answer: (r: SignIn) => void = () => {}
    const signInAgain = vi.fn(() => new Promise<SignIn>((res) => { answer = res }))
    ;(window as unknown as Win).desktopSignInAPI = { signInAgain }
    checkSessionExpired(deny403())
    await vi.waitFor(() => expect(signInAgain).toHaveBeenCalledTimes(1))
    removeAuthBanner()
    answer(NO)
    await flushMicrotasks()
    expect(bannerEl()).toBeNull()
  })

  it('a bridge that rejects (a refused sender) shows the banner', async () => {
    ;(window as unknown as Win).desktopSignInAPI = { signInAgain: vi.fn(async () => { throw new Error('restricted') }) }
    checkSessionExpired(deny403())
    await vi.waitFor(() => expect(bannerEl()).not.toBeNull())
  })
})
