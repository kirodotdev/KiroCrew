/**
 * First run waits on the owner check, and a failed check says so with a
 * retry. When the check failed because this browser is not signed in and the
 * session-expired banner says so, the on-hold notice would be a second message
 * with the wrong cause and a Try again that cannot answer: it stays away, also
 * after the banner is closed. A refusal no banner covered keeps the notice and
 * its retry. The check is read again once the sign-in works, and a refusal that
 * started a renewal is read again only after that renewal answers.
 *
 * The refusals here take the client's real path: the 403 goes through
 * `checkSessionExpired`, which renews the session through `/api/auth/refresh`
 * and raises the banner when the renewal is refused. While the browser is
 * signed out every other read is refused the same way, as on a real gateway:
 * one 2xx would take the banner down.
 */
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, fireEvent, renderHook, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'

const themeState = {
  colorTheme: 'kiro',
  theme: 'dark' as const,
  mode: 'dark' as const,
  // The host answered that first run is still owed.
  onboarded: false,
  importOnboarded: false,
  themeBootReady: true,
  themeBootRead: true,
  themes: [],
  allThemes: [],
  markOnboarded: vi.fn(),
  markImportOnboarded: vi.fn(),

  setColorTheme: vi.fn(),
  setMode: vi.fn(),
}

vi.mock('../hooks/useTheme', () => ({
  useTheme: () => themeState,
  ThemeProvider: ({ children }: { children: ReactNode }) => children,
}))

vi.mock('../pages/ChatPage', () => ({ default: () => <div data-testid="chat-page">ChatPage</div> }))
vi.mock('../pages/SystemPage', () => ({ default: () => null }))
vi.mock('../pages/ProjectsPage', () => ({ default: () => null }))
vi.mock('../pages/LogsPage', () => ({ default: () => null }))
vi.mock('../pages/KiroCrewAgentsPage', () => ({ default: () => null }))
// It reads the owner check in the app's own client (`api/queryClient`), which
// the page shares in production but which is a second cache beside the one
// `renderWithProviders` makes: one more read of the check that no reader here
// waits on.
vi.mock('../components/YoloMigrationNotice', () => ({ default: () => null }))

import { server } from '../../integration/mocks/server'
import { renderWithProviders } from './helpers'
import App from '../App'
import { api, checkSessionExpired, removeAuthBanner } from '../api/client'
import { ApiError } from '../api/apiError'
import { pendingRefresh, refreshOnce, RENEWAL_WAIT_MS } from '../api/refreshOnce'
import { useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'

const NOTICE = 'first-run-owner-check-error'
/** The chapters and this notice load on first use; a wait for them crosses that import. */
const CHAPTERS_LOAD = { timeout: 5000 }
const importChapterOpen = () => screen.queryByText(/bring your crew with you/i) !== null
const banner = () => document.getElementById('mc-session-expired')
const OWNER_CHECK = ['shared-crew', 'viewer', 'owner-ok']

// What the client does with the gateway's session-expiry answer (403 +
// `X-Auth-Required`): hand it to `checkSessionExpired`, then reject the read.
const refusedForSignIn = () => {
  checkSessionExpired(new Response('', { status: 403, headers: { 'X-Auth-Required': 'true' } }))
  return Promise.reject(new ApiError(403, 'Session expired', '', true))
}

// `/api/auth/refresh` answers what the test says. Signed out, every other
// read gets the session-expiry answer, or with `proxyGate` a proxy's own
// sign-in page; signed in, the suite's own handlers.
let renewalAnswer: () => Promise<number> = async () => 401
let signedOut = true
let proxyGate = false
const renewalsAnswer = (status: number) => { renewalAnswer = async () => status }
function holdRenewal(): (status: number) => void {
  let answer: (status: number) => void = () => {}
  const held = new Promise<number>(resolve => { answer = resolve })
  renewalAnswer = () => held
  return status => answer(status)
}

// Resolves once the proxy's reload banner is on the page.
const proxyBannerUp = () => new Promise<void>(resolve => {
  const up = () => banner()?.dataset.variant === 'edge-challenge'
  if (up()) { resolve(); return }
  const seen = new MutationObserver(() => {
    if (!up()) return
    seen.disconnect()
    resolve()
  })
  seen.observe(document.body, { childList: true })
})

// The check has failed and nothing is in flight: no read of it, no renewal.
// Every reader that mounts re-reads a failed check, so how many reads that
// took is not fixed.
const ownerCheckSettled = (client: QueryClient) => waitFor(() => {
  expect(client.getQueryState(OWNER_CHECK)?.status).toBe('error')
  expect(client.isFetching({ queryKey: OWNER_CHECK })).toBe(0)
  expect(pendingRefresh()).toBeNull()
})

// Whether the notice was on screen at any moment, not only at the end: a
// notice that flashes until a later read answers is the second message all
// the same.
let noticeSeen = false
let watcher: MutationObserver | null = null
beforeEach(() => {
  localStorage.clear()
  renewalsAnswer(401)
  signedOut = true
  proxyGate = false
  const expired = () => {
    if (!signedOut) return undefined
    if (proxyGate) {
      return new HttpResponse('<!doctype html><html><body>Sign in</body></html>', {
        status: 403, headers: { 'Content-Type': 'text/html' },
      })
    }
    return new HttpResponse('', { status: 403, headers: { 'X-Auth-Required': 'true' } })
  }
  server.use(http.all('*/api/*', expired), http.all('*/v1/*', expired))
  // Added last, so it answers first.
  server.use(http.post('*/api/auth/refresh', async () => HttpResponse.json({}, { status: await renewalAnswer() })))
  noticeSeen = false
  watcher = new MutationObserver(() => {
    if (document.querySelector(`[data-testid="${NOTICE}"]`)) noticeSeen = true
  })
  watcher.observe(document.body, { childList: true, subtree: true })
})
afterEach(() => {
  watcher?.disconnect()
  vi.restoreAllMocks()
})

describe('first run while the browser is not signed in', () => {
  it('says a check that failed for another cause holds first run', async () => {
    signedOut = false
    vi.spyOn(api, 'viewerOwnerOk').mockRejectedValue(new Error('502'))
    renderWithProviders(<App />, { route: '/chat' })
    expect(await screen.findByTestId(NOTICE, {}, CHAPTERS_LOAD)).toBeInTheDocument()
    // The watcher the other cases rely on sees it.
    await waitFor(() => expect(noticeSeen).toBe(true))
  })

  it('shows no on-hold notice while the banner says the sign-in is needed, even once it is closed', async () => {
    vi.spyOn(api, 'viewerOwnerOk').mockImplementation(refusedForSignIn)
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await waitFor(() => expect(banner()).not.toBeNull())
    await ownerCheckSettled(queryClient)
    expect(noticeSeen).toBe(false)

    // The banner's X leaves the session as broken as it was.
    const dismiss = Array.from(banner()?.querySelectorAll('button') ?? [])
      .find(b => b.querySelector('svg.lucide-x') !== null)
    act(() => { dismiss?.click() })
    expect(banner()).toBeNull()
    await act(async () => {})
    expect(noticeSeen).toBe(false)
    expect(importChapterOpen()).toBe(false)
  })

  it('shows no notice when the banner was up during the read and is closed before its refusal comes back', async () => {
    // The 403 reaches the client under the banner, which starts no renewal and
    // hands the refusal back once the body is read: the reader can close the
    // banner in between.
    let refuse: () => void = () => {}
    vi.spyOn(api, 'viewerOwnerOk').mockImplementation(() => new Promise<boolean>((_resolve, reject) => {
      refuse = () => reject(new ApiError(403, 'Session expired', '', true))
    }))
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await waitFor(() => expect(banner()).not.toBeNull())
    await waitFor(() => expect(queryClient.isFetching({ queryKey: OWNER_CHECK })).toBe(1))
    await act(async () => {})
    checkSessionExpired(new Response('', { status: 403, headers: { 'X-Auth-Required': 'true' } }))

    const dismiss = Array.from(banner()?.querySelectorAll('button') ?? [])
      .find(b => b.querySelector('svg.lucide-x') !== null)
    act(() => {
      dismiss?.click()
      refuse()
    })
    await waitFor(() => expect(queryClient.getQueryState(OWNER_CHECK)?.status).toBe('error'))
    await act(async () => {})
    expect(noticeSeen).toBe(false)
  })

  it('reads the check again when the sign-in through the banner works before the refusal of the read already out comes back', async () => {
    // The 403 reaches the client under the banner, and its body is still being
    // read when the sign-in through the banner works: a refetch then would join
    // that read, so its refusal, from before the sign-in, settles the check.
    let refuse: () => void = () => {}
    const read = vi.spyOn(api, 'viewerOwnerOk').mockImplementationOnce(() => new Promise<boolean>((_resolve, reject) => {
      refuse = () => reject(new ApiError(403, 'Session expired', '', true))
    })).mockResolvedValue(true)
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await waitFor(() => expect(banner()).not.toBeNull())
    await waitFor(() => expect(queryClient.isFetching({ queryKey: OWNER_CHECK })).toBe(1))
    await act(async () => {})
    checkSessionExpired(new Response('', { status: 403, headers: { 'X-Auth-Required': 'true' } }))

    signedOut = false
    act(() => { removeAuthBanner() })
    act(() => { refuse() })
    await screen.findByText(/bring your crew with you/i, {}, CHAPTERS_LOAD)
    expect(read.mock.calls.length).toBeGreaterThan(1)
    expect(noticeSeen).toBe(false)
  })

  it('keeps the notice and its retry when the check fails for another cause while the banner is up for another read', async () => {
    // Every other read is refused for sign-in and its renewal is refused, so
    // the banner goes up; the owner check itself meets a proxy's 502.
    const read = vi.spyOn(api, 'viewerOwnerOk').mockRejectedValue(new Error('502'))
    renderWithProviders(<App />, { route: '/chat' })
    await waitFor(() => expect(banner()).not.toBeNull())
    const notice = await screen.findByTestId(NOTICE, {}, CHAPTERS_LOAD)

    signedOut = false
    read.mockResolvedValue(true)
    fireEvent.click(within(notice).getByRole('button', { name: 'Try again' }))
    await screen.findByText(/bring your crew with you/i, {}, CHAPTERS_LOAD)
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })

  it('keeps the notice and its retry for a gateway sign-in refusal while the proxy banner is up', async () => {
    // A proxy refuses the other reads with its own page and raises its reload
    // banner. Then the owner check reaches the gateway and is refused for
    // sign-in: the client starts no renewal under the shared banner, and the
    // proxy's banner names neither that cause nor a way to sign in.
    proxyGate = true
    const read = vi.spyOn(api, 'viewerOwnerOk').mockImplementation(() => proxyBannerUp().then(refusedForSignIn))
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await proxyBannerUp()
    await ownerCheckSettled(queryClient)
    const notice = await screen.findByTestId(NOTICE, {}, CHAPTERS_LOAD)

    signedOut = false
    read.mockResolvedValue(true)
    fireEvent.click(within(notice).getByRole('button', { name: 'Try again' }))
    await screen.findByText(/bring your crew with you/i, {}, CHAPTERS_LOAD)
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })

  it('shows no notice when the proxy refused the check too, since its banner says so', async () => {
    proxyGate = true
    vi.spyOn(api, 'viewerOwnerOk').mockImplementation(() => proxyBannerUp()
      .then(() => Promise.reject(new ApiError(403, 'Sign in', '', true, true))))
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await proxyBannerUp()
    await ownerCheckSettled(queryClient)
    await act(async () => {})
    expect(noticeSeen).toBe(false)
    expect(importChapterOpen()).toBe(false)
  })

  it('keeps the notice and its retry when the renewal fails with no banner, and Try again reads again', async () => {
    // A 429 is not a refused sign-in: the client raises no banner for it.
    renewalsAnswer(429)
    const read = vi.spyOn(api, 'viewerOwnerOk').mockImplementation(refusedForSignIn)
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await ownerCheckSettled(queryClient)
    const notice = await screen.findByTestId(NOTICE, {}, CHAPTERS_LOAD)
    expect(banner()).toBeNull()

    signedOut = false
    read.mockResolvedValue(true)
    fireEvent.click(within(notice).getByRole('button', { name: 'Try again' }))
    await screen.findByText(/bring your crew with you/i, {}, CHAPTERS_LOAD)
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })

  it('asks the check again once the sign-in through the banner works, and first run goes on', async () => {
    const read = vi.spyOn(api, 'viewerOwnerOk').mockImplementation(refusedForSignIn)
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await waitFor(() => expect(banner()).not.toBeNull())
    await ownerCheckSettled(queryClient)
    expect(importChapterOpen()).toBe(false)

    // A token through the banner, or a 2xx: the client drops the banner and
    // sends `mc-auth-recovered`.
    signedOut = false
    read.mockResolvedValue(true)
    act(() => { removeAuthBanner() })
    await screen.findByText(/bring your crew with you/i, {}, CHAPTERS_LOAD)
    expect(noticeSeen).toBe(false)
  })

  it('asks the check again when a later renewal rotates the session, as the scheduler does', async () => {
    renewalsAnswer(429)
    const read = vi.spyOn(api, 'viewerOwnerOk').mockImplementation(refusedForSignIn)
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await ownerCheckSettled(queryClient)
    expect(importChapterOpen()).toBe(false)

    // The refresh scheduler's own renewal: it calls `refreshOnce` directly.
    renewalsAnswer(200)
    signedOut = false
    read.mockResolvedValue(true)
    await act(async () => { await refreshOnce() })
    await screen.findByText(/bring your crew with you/i, {}, CHAPTERS_LOAD)
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })

  it('stops reading when the gateway keeps refusing after accepted renewals', async () => {
    renewalsAnswer(200)
    const read = vi.spyOn(api, 'viewerOwnerOk').mockImplementation(refusedForSignIn)
    const { queryClient } = renderWithProviders(<App />, { route: '/chat' })
    await ownerCheckSettled(queryClient)
    // The refusal's one wake: if an accepted renewal did not already spend it,
    // this one does, and its read is refused again.
    await act(async () => { await refreshOnce() })
    await ownerCheckSettled(queryClient)
    const reads = read.mock.calls.length

    // Every later accepted renewal finds the wake spent: no read goes out.
    await act(async () => { await refreshOnce() })
    await act(async () => { await refreshOnce() })
    await ownerCheckSettled(queryClient)
    expect(read).toHaveBeenCalledTimes(reads)
  })

  it('waits for the renewal the refusal started before it reads again, however slow within the wait', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    const renewed = holdRenewal()
    const read = vi.spyOn(api, 'viewerOwnerOk').mockImplementationOnce(refusedForSignIn).mockResolvedValue(true)
    renderWithProviders(<App />, { route: '/chat' })
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
    // Well past any retry delay, and short of how long a read waits on the
    // renewal: a read on a timer would have gone out by now.
    await act(async () => { await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS / 2) })
    // Held: a second read sent now would carry the same lapsed sign-in.
    expect(read).toHaveBeenCalledTimes(1)
    expect(importChapterOpen()).toBe(false)

    signedOut = false
    await act(async () => { renewed(200) })
    await screen.findByText(/bring your crew with you/i, {}, CHAPTERS_LOAD)
    expect(read).toHaveBeenCalledTimes(2)
    expect(noticeSeen).toBe(false)
  })

  it('says the check failed, with its retry, once the renewal it waits on has not answered in time', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    // The POST to /api/auth/refresh, or its answer's body, does not end; the
    // exchange stays in flight, and only the read stops waiting.
    const renewed = holdRenewal()
    onTestFinished(() => { renewed(401) })
    const read = vi.spyOn(api, 'viewerOwnerOk').mockImplementation(refusedForSignIn)
    renderWithProviders(<App />, { route: '/chat' })
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
    expect(screen.queryByTestId(NOTICE)).toBeNull()

    await act(async () => { await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS) })
    // No banner says the cause: a renewal with no answer yet is not a refused sign-in.
    const notice = await screen.findByTestId(NOTICE, {}, CHAPTERS_LOAD)
    expect(banner()).toBeNull()
    expect(pendingRefresh()).not.toBeNull()

    signedOut = false
    read.mockResolvedValue(true)
    fireEvent.click(within(notice).getByRole('button', { name: 'Try again' }))
    await screen.findByText(/bring your crew with you/i, {}, CHAPTERS_LOAD)
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })

  it('reads the check again with no click once the renewal it stopped waiting on rotates the session', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    const renewed = holdRenewal()
    const read = vi.spyOn(api, 'viewerOwnerOk').mockImplementation(refusedForSignIn)
    renderWithProviders(<App />, { route: '/chat' })
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
    await act(async () => { await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS) })
    await screen.findByTestId(NOTICE, {}, CHAPTERS_LOAD)

    signedOut = false
    read.mockResolvedValue(true)
    await act(async () => { renewed(200) })
    await screen.findByText(/bring your crew with you/i, {}, CHAPTERS_LOAD)
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })
})

describe('the owner check alone, with no shell listening for renewals', () => {
  it('reads again when the renewal it stopped waiting on rotates the session after the wait', async () => {
    // A late rotation can land before the shell's listener is in place; the
    // query follows the renewal it gave up on by itself.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    const renewed = holdRenewal()
    const read = vi.spyOn(api, 'viewerOwnerOk').mockImplementationOnce(refusedForSignIn).mockResolvedValue(true)
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const { result } = renderHook(() => useViewerIsNotOwner(), {
      wrapper: ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>,
    })
    await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
    await act(async () => { await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS) })
    await waitFor(() => expect(client.getQueryState(OWNER_CHECK)?.status).toBe('error'))
    expect(read).toHaveBeenCalledTimes(1)

    signedOut = false
    await act(async () => { renewed(200) })
    await waitFor(() => expect(result.current.owner).toBe(true))
    expect(read).toHaveBeenCalledTimes(2)
  })
})
