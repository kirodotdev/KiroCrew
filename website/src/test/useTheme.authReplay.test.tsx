import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ApiError } from '../api/apiError'
import { refreshOnce, __resetRefreshOnceForTests } from '../api/refreshOnce'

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

import { ThemeProvider, useTheme } from '../hooks/useTheme'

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

  it('reports a transient refresh failure the refusal carries as a retryable error, not the auth denial', async () => {
    // The client waits for the refresh before it rejects, so by the time the
    // catalog sees the refusal the single-flight slot is empty again: the
    // settled answer rides on the error instead.
    const { fetchFn } = installRefreshFetch()
    const denial = new ApiError(403, 'Session expired', 'Token required', true)
    denial.refresh = { ok: false, status: 503, body: null }
    themesFn.mockRejectedValueOnce(denial).mockResolvedValue(catalog)

    const { result } = await renderBootedTheme()
    await waitFor(() => expect(result.current.customThemesLoadError).not.toBeNull())

    expect(result.current.customThemesLoadError).toMatchObject({ status: 503, authRequired: false })
    expect(fetchFn).not.toHaveBeenCalled()
    expect(themesFn).toHaveBeenCalledTimes(1)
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
