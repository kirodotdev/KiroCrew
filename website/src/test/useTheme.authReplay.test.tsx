import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ApiError } from '../api/apiError'
import { pendingRefresh, refreshOnce, RENEWAL_WAIT_MS, __resetRefreshOnceForTests } from '../api/refreshOnce'

// Bare-factory mock, exactly how the bulk of the corpus mocks this module: the
// replay path must work without any export beyond `api`, which is why useTheme
// reaches ApiError and pendingRefresh through leaf modules instead.
const themesFn = vi.fn()
const themeDetailFn = vi.fn()
const themeBootFn = vi.fn()
vi.mock('../api/client', () => ({
  api: {
    themes: () => themesFn(),
    themeDetail: (slug: string) => themeDetailFn(slug),
    themeBoot: () => themeBootFn(),
    updateThemeConfig: () => Promise.resolve({}),
  },
}))

import { CUSTOM_THEMES_CHANGED_EVENT, ThemeProvider, useTheme } from '../hooks/useTheme'

let queryClient: QueryClient
/** Wait for the installed-theme catalog read to settle in error, the state change
 *  the refusal tests would otherwise let land after their last barrier. */
const catalogErrored = () => waitFor(() => expect(queryClient.getQueryState(['custom-themes-catalog'])?.status).toBe('error'))

const wrapper = ({ children }: { children: ReactNode }) => {
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return (
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>{children}</ThemeProvider>
    </QueryClientProvider>
  )
}

const SLUG = 'godspeed-mission-control'
const catalog = { themes: [{ slug: SLUG, name: 'Godspeed Mission Control', emoji: '🚀', source: 'installed' }] }
const detail = {
  slug: SLUG,
  name: 'Godspeed Mission Control',
  emoji: '🚀',
  dark: { '--bg': '#141b21' },
  light: { '--bg': '#f4f1de' },
  level: 1,
  assets: { branding: { botName: 'Godspeed' }, hasOverrides: false },
}

/** Mount the hook and wait for the workspace boot read to apply its colour theme,
 *  the state update that otherwise lands after a test's last barrier. */
async function renderBootedTheme() {
  const view = renderHook(() => useTheme(), { wrapper })
  await waitFor(() => expect(view.result.current.colorTheme).toBe(`custom-${SLUG}`))
  return view
}

/** What `checkSessionExpired` does on a 403: start the silent refresh in the
 *  background and let the ORIGINAL request reject through `j`. */
function authDeniedWithRefreshStarted(): Promise<never> {
  void refreshOnce()
  return Promise.reject(new ApiError(403, 'Session expired', 'Token required', true))
}

/** Deferred control over POST /api/auth/refresh so the test decides when
 *  recovery lands, and with which outcome. */
function installRefreshFetch() {
  let settle!: (status: number) => void
  const gate = new Promise<number>((resolve) => { settle = resolve })
  const fetchFn = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url
    if (!url.includes('/api/auth/refresh')) throw new Error(`unexpected fetch ${url}`)
    const status = await gate
    return new Response(JSON.stringify({}), { status })
  })
  vi.stubGlobal('fetch', fetchFn)
  return { settle, fetchFn }
}

describe('useTheme: installed-theme catalog replay after silent auth recovery', () => {
  beforeEach(() => {
    localStorage.clear()
    document.head.querySelectorAll('style[data-custom-theme]').forEach((n) => n.remove())
    delete document.documentElement.dataset.theme
    window.matchMedia = vi.fn().mockReturnValue({
      matches: true,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }) as unknown as typeof window.matchMedia
    themesFn.mockReset()
    themeDetailFn.mockReset()
    themeBootFn.mockReset()
    themeBootFn.mockResolvedValue({ mode: 'dark', color: `custom-${SLUG}` })
    themeDetailFn.mockResolvedValue(detail)
    __resetRefreshOnceForTests()
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    __resetRefreshOnceForTests()
  })

  it('replays /api/themes once the refresh lands, so the selected theme loads on the first page load', async () => {
    const { settle, fetchFn } = installRefreshFetch()
    themesFn.mockImplementationOnce(authDeniedWithRefreshStarted).mockResolvedValue(catalog)

    const { result } = renderHook(() => useTheme(), { wrapper })
    await waitFor(() => expect(result.current.colorTheme).toBe(`custom-${SLUG}`))
    await waitFor(() => expect(fetchFn).toHaveBeenCalledTimes(1))

    // Recovery is still in flight: nothing has been replayed yet.
    expect(themesFn).toHaveBeenCalledTimes(1)
    expect(result.current.customThemes).toEqual([])

    settle(200)

    await waitFor(() => expect(themesFn).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(result.current.customThemes).toHaveLength(1))
    await waitFor(() => expect(result.current.brandName).toBe('Godspeed'))
    expect(result.current.customThemeDataMap.get(SLUG)).toEqual(detail)
  })

  it('does not replay when the refresh itself fails — the re-auth banner owns recovery', async () => {
    const { settle } = installRefreshFetch()
    themesFn.mockImplementationOnce(authDeniedWithRefreshStarted).mockResolvedValue(catalog)

    const { result } = await renderBootedTheme()
    await waitFor(() => expect(themesFn).toHaveBeenCalledTimes(1))
    settle(401)
    await catalogErrored()

    await new Promise((r) => setTimeout(r, 30))
    expect(themesFn).toHaveBeenCalledTimes(1)
    expect(result.current.customThemes).toEqual([])
  })

  it('does not replay when no refresh rotated the session since the read went out, as while the banner is up', async () => {
    // With the sign-in banner already up, `checkSessionExpired` starts no refresh: a
    // replay would only send the same refused sign-in, one more denial in the
    // gateway's audit log. The banner's own recovery reads the catalog again.
    const { fetchFn } = installRefreshFetch()
    themesFn.mockRejectedValueOnce(new ApiError(403, 'Session expired', 'Token required', true)).mockResolvedValue(catalog)

    const { result } = await renderBootedTheme()
    // The replay would run inside the same read, so a read settled in error made none.
    await catalogErrored()
    expect(themesFn).toHaveBeenCalledTimes(1)
    expect(fetchFn).not.toHaveBeenCalled()
    expect(result.current.customThemesLoadError).toBeNull()
  })

  it('stops waiting on a refresh with no answer within RENEWAL_WAIT_MS, and the boot loop reads again', async () => {
    // The refresh POST never answers. The catalog read gives up on it as a transient
    // failure, which the boot loop retries, instead of staying pending with nothing
    // on screen; the refresh itself stays in flight.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    const { fetchFn } = installRefreshFetch()
    themesFn.mockImplementationOnce(authDeniedWithRefreshStarted).mockResolvedValue(catalog)

    const { result } = await renderBootedTheme()
    await waitFor(() => expect(fetchFn).toHaveBeenCalledTimes(1))
    await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS - 1)
    expect(themesFn).toHaveBeenCalledTimes(1)

    // The wait ends, then the first retry step of the boot loop.
    await vi.advanceTimersByTimeAsync(1 + 1_000)
    await waitFor(() => expect(result.current.customThemes).toHaveLength(1))
    expect(themesFn).toHaveBeenCalledTimes(2)
    expect(pendingRefresh()).not.toBeNull()
  })

  it('replays at once when the session rotated while the read was out, without waiting on a later refresh', async () => {
    // The first refresh answers 200 while the listing is out. A refusal from before
    // it answers late and starts a second refresh, which never answers: waiting on
    // it would hold for RENEWAL_WAIT_MS a read the renewed session can answer now.
    const fetchFn = vi.fn<(input: RequestInfo | URL) => Promise<Response>>()
      .mockResolvedValueOnce(new Response(JSON.stringify({}), { status: 200 }))
      .mockReturnValue(new Promise<Response>(() => {}))
    vi.stubGlobal('fetch', fetchFn)
    themesFn
      .mockImplementationOnce(async () => {
        await refreshOnce()
        return authDeniedWithRefreshStarted()
      })
      .mockResolvedValue(catalog)

    const { result } = await renderBootedTheme()
    await waitFor(() => expect(result.current.customThemes).toHaveLength(1))
    expect(themesFn).toHaveBeenCalledTimes(2)
    expect(fetchFn).toHaveBeenCalledTimes(2)
    expect(pendingRefresh()).not.toBeNull()
  })

  it('reads a loaded catalog again when the refresh its reload gave up on rotates the session after the retries', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    const { settle, fetchFn } = installRefreshFetch()
    const updated = { themes: [...catalog.themes, { slug: 'second-pack', name: 'Second Pack', emoji: '🎨', source: 'installed' }] }
    themesFn
      .mockResolvedValueOnce(catalog)
      // The reload and its one retry are both refused while the refresh hangs.
      .mockImplementationOnce(authDeniedWithRefreshStarted)
      .mockImplementationOnce(authDeniedWithRefreshStarted)
      .mockResolvedValue(updated)

    const { result } = await renderBootedTheme()
    await waitFor(() => expect(result.current.customThemes).toHaveLength(1))
    act(() => { window.dispatchEvent(new Event(CUSTOM_THEMES_CHANGED_EVENT)) })
    await waitFor(() => expect(fetchFn).toHaveBeenCalledTimes(1))
    // The wait ends, the one retry of a loaded catalog runs a second later, and its wait ends too.
    await act(async () => { await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS + 1_000) })
    await waitFor(() => expect(themesFn).toHaveBeenCalledTimes(3))
    await act(async () => { await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS) })
    await catalogErrored()
    expect(result.current.customThemes).toHaveLength(1)

    // Nothing else reads it again: the banner never came up, so no `mc-auth-recovered`.
    await act(async () => { settle(200) })
    await waitFor(() => expect(result.current.customThemes).toHaveLength(2))
    expect(themesFn).toHaveBeenCalledTimes(4)
    expect(fetchFn).toHaveBeenCalledTimes(1)
  })

  it('reads a loaded catalog again after one late refresh only, while every refresh answers late and every read is refused', async () => {
    // A proxy that drops the access cookie and passes the refresh cookie on: each
    // refusal starts a refresh, which rotates the session after the wait.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    onTestFinished(() => { vi.useRealTimers() })
    const refreshes: Array<(status: number) => void> = []
    const fetchFn = vi.fn(async () => {
      const status = await new Promise<number>((resolve) => { refreshes.push(resolve) })
      return new Response(JSON.stringify({}), { status })
    })
    vi.stubGlobal('fetch', fetchFn)
    themesFn.mockResolvedValueOnce(catalog).mockImplementation(authDeniedWithRefreshStarted)

    const { result } = await renderBootedTheme()
    await waitFor(() => expect(result.current.customThemes).toHaveLength(1))
    act(() => { window.dispatchEvent(new Event(CUSTOM_THEMES_CHANGED_EVENT)) })
    await waitFor(() => expect(fetchFn).toHaveBeenCalledTimes(1))
    // The reload and its one retry both give up on the first refresh.
    await act(async () => { await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS + 1_000) })
    await waitFor(() => expect(themesFn).toHaveBeenCalledTimes(3))
    await act(async () => { await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS) })
    await catalogErrored()

    // It rotates late: the catalog is read once more, refused, and starts the next refresh.
    await act(async () => { refreshes[0](200) })
    await waitFor(() => expect(fetchFn).toHaveBeenCalledTimes(2))
    await act(async () => { await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS + 1_000) })
    await waitFor(() => expect(themesFn).toHaveBeenCalledTimes(5))
    await act(async () => { await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS) })
    await catalogErrored()

    // That one rotates late too: the late read is spent, and nothing starts another refresh.
    await act(async () => { refreshes[1](200) })
    await act(async () => { await vi.advanceTimersByTimeAsync(RENEWAL_WAIT_MS * 2) })
    expect(themesFn).toHaveBeenCalledTimes(5)
    expect(fetchFn).toHaveBeenCalledTimes(2)
    expect(result.current.customThemes).toHaveLength(1)
  })

  it('replays at most once — a second auth denial is not retried again', async () => {
    const { settle } = installRefreshFetch()
    themesFn
      .mockImplementationOnce(authDeniedWithRefreshStarted)
      .mockImplementationOnce(authDeniedWithRefreshStarted)
      .mockResolvedValue(catalog)

    renderHook(() => useTheme(), { wrapper })
    await waitFor(() => expect(themesFn).toHaveBeenCalledTimes(1))
    settle(200)

    await waitFor(() => expect(themesFn).toHaveBeenCalledTimes(2))
    await new Promise((r) => setTimeout(r, 30))
    expect(themesFn).toHaveBeenCalledTimes(2)
  })

  it("surfaces an interposed proxy's refusal instead of swallowing it as a gateway auth denial", async () => {
    // The proxy challenge sets `authRequired` too, but NOTHING starts a refresh for it
    // (`checkSessionExpired` needs the gateway's own `X-Auth-Required`), so the auth
    // branch would await a refresh that does not exist and replay into the same
    // refusal — while the notice stayed suppressed and `retry` refused. The outcome
    // was an unstyled dashboard with nothing on screen saying why.
    const { fetchFn } = installRefreshFetch()
    const challenge = new ApiError(403, 'your access proxy’s session expired', '<!DOCTYPE html>', true, true)
    themesFn.mockRejectedValue(challenge)

    const { result } = renderHook(() => useTheme(), { wrapper })
    await waitFor(() => expect(result.current.customThemesLoadError).not.toBeNull())

    // Reported, not silent — this is what DisplayPanel renders through `ErrorNotice`.
    expect(result.current.customThemesLoadError).toBe(challenge)
    // No refresh was awaited and no replay was attempted: both would be futile here.
    expect(fetchFn).not.toHaveBeenCalled()
    expect(themesFn).toHaveBeenCalledTimes(1)
    expect(result.current.customThemes).toEqual([])
  })

  it('still withholds the notice for the GATEWAY’s own auth denial, which the banner owns', async () => {
    // The negative control for the test above: tightening the proxy case must not start
    // double-reporting the gateway case, whose recovery the re-auth banner already owns.
    const { settle } = installRefreshFetch()
    themesFn.mockImplementation(authDeniedWithRefreshStarted)

    const { result } = await renderBootedTheme()
    await waitFor(() => expect(themesFn).toHaveBeenCalledTimes(1))
    settle(401)
    await catalogErrored()

    await new Promise((r) => setTimeout(r, 30))
    expect(result.current.customThemesLoadError).toBeNull()
  })

  it('does not route non-auth failures through the refresh path', async () => {
    // Retry/backoff for these failures is covered in useTheme.signInReplay.test.tsx;
    // here only that the auth branch (pendingRefresh + replay) is not entered.
    const { fetchFn } = installRefreshFetch()
    themesFn.mockRejectedValueOnce(new ApiError(503, 'unavailable')).mockResolvedValue(catalog)

    const { result } = await renderBootedTheme()
    await waitFor(() => expect(themesFn).toHaveBeenCalledTimes(1))

    await new Promise((r) => setTimeout(r, 30))
    // The first backoff step is 1s away: nothing replayed yet, and nothing refreshed.
    expect(themesFn).toHaveBeenCalledTimes(1)
    expect(fetchFn).not.toHaveBeenCalled()
    expect(result.current.customThemes).toEqual([])
  })
})
