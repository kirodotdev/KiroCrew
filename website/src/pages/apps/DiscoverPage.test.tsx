/**
 * DiscoverPage — the header's manual store refresh must REPORT its outcome.
 *
 * The refresh handler fires `api.refreshAppStore()` + `api.refreshRegistries()`
 * through `Promise.allSettled` (deliberate: one unreachable source must not stop
 * the other from being repaired). These tests pin that the settled results are
 * READ, not discarded:
 *
 * - a fulfilled registries call reporting `ok: false` with a populated `failed`
 *   array surfaces the failed source names in the page error banner;
 * - an outright rejected refresh POST surfaces its error message;
 * - reporting a failure still runs BOTH query invalidations, so the source that
 *   was repairable is still refetched (a `return` after the report would look
 *   like a harmless simplification and silently break that);
 * - a fully successful refresh surfaces nothing and CLEARS a banner left by an
 *   earlier failed refresh, but does NOT clear a banner another writer put
 *   there — `setError` is shared page state, and Update All's failure notice
 *   has no auto-dismiss.
 *
 * `i18nT` is mocked to `key {params}` so assertions pin the KEY and the
 * interpolated names, not any locale's copy (same style as useAppUpdates.test).
 * `useAppsData` is mocked to an empty, settled shelf: these tests exercise the
 * refresh wiring, not the query layer. `useAppUpdates` is mocked to capture the
 * REAL `setError` the page hands it, which is how a test stands in for one of
 * the other writers of that shared banner without mocking the banner itself.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { createConnectedTestStore, renderWithProviders } from '../../test/helpers'

const { refreshAppStore, refreshRegistries } = vi.hoisted(() => ({
  refreshAppStore: vi.fn(),
  refreshRegistries: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  api: {
    refreshAppStore: (...a: unknown[]) => refreshAppStore(...a),
    refreshRegistries: (...a: unknown[]) => refreshRegistries(...a),
  },
}))

vi.mock('../../i18n/t', async importOriginal => {
  const orig = await importOriginal<typeof import('../../i18n/t')>()
  return {
    ...orig,
    i18nT: (key: string, params?: Record<string, unknown>) =>
      params ? `${key} ${JSON.stringify(params)}` : key,
  }
})

// An empty, settled data shape: no featured blocks, no shelf rows, no pending
// updates — the page renders its empty states and the header controls, which is
// all the refresh wiring needs. `shelf` lets one test fill the browse list.
const shelf = vi.hoisted(() => ({ browseApps: [] as unknown[], categories: [] as unknown[] }))

vi.mock('./useAppsData', async importOriginal => {
  const orig = await importOriginal<typeof import('./useAppsData')>()
  return {
    ...orig,
    default: () => ({
      apps: [],
      appsLoading: false,
      appsError: null,
      registryError: null,
      loading: false,
      browseApps: shelf.browseApps,
      featuredSections: [],
      categories: shelf.categories,
      sources: [],
      installedApps: [],
      updatables: [],
      announceAppsChanged: vi.fn(),
    }),
  }
})

/**
 * The page's own `setError`, captured through the seam the update hook uses.
 *
 * The real `useAppUpdates` writes the shared banner via this exact setter
 * (`setError` in its input), so calling it in a test reproduces a foreign
 * write faithfully while the banner state itself stays real.
 */
let pageSetError: ((message: string) => void) | null = null
/** The page's Update All next-step setter, captured the same way. */
let pageSetNotice: ((message: string) => void) | null = null

vi.mock('./useAppUpdates', () => ({
  useAppUpdates: ({ setError, setNotice }: { setError: (m: string) => void; setNotice?: (m: string) => void }) => {
    pageSetError = setError
    pageSetNotice = setNotice ?? null
    return {
      updatingAll: false,
      updatePending: {},
      runUpdate: vi.fn(),
      updateAll: vi.fn(),
      trustHandoff: [],
    }
  },
}))

import DiscoverPage from './DiscoverPage'

/** The registries response shape (api/client/apps.ts `refreshRegistries`). */
function registriesResult(over: Partial<{
  ok: boolean; refreshed: string[]; failed: string[]
  results: { name: string; ok: boolean; reason?: 'auth'; host?: string }[]; apps: number; lastSyncedAt: string
}> = {}) {
  return {
    ok: true, refreshed: [], failed: [], results: [], apps: 0, lastSyncedAt: '',
    ...over,
  }
}

const REFRESH_LABEL = 'pages.appsPage.refresh_store'
const PARTIAL_FAILURE_KEY = 'components.registryManager.could_not_refresh_still_showing_last_synced'
const FAILED_BANNER = `${PARTIAL_FAILURE_KEY} {"names":"broken-registry"}`

/**
 * Click refresh and wait for the handler to have SETTLED.
 *
 * The wait observes the handler's own progress (both refresh calls made, then
 * the button re-enabled in its `finally`). Waiting only on the disabled
 * attribute would be satisfied on the first poll by a button that was never
 * disabled, so a click that did nothing would read as a completed refresh —
 * which false-greens any assertion that something is ABSENT afterwards.
 */
async function clickRefresh() {
  const callsBefore = refreshRegistries.mock.calls.length
  const btn = await screen.findByRole('button', { name: REFRESH_LABEL })
  fireEvent.click(btn)
  await waitFor(() => {
    expect(refreshRegistries.mock.calls.length).toBe(callsBefore + 1)
    expect(refreshAppStore.mock.calls.length).toBeGreaterThan(callsBefore)
    expect(btn).not.toBeDisabled()
  })
}

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  pageSetError = null
  shelf.browseApps = []
  shelf.categories = []
  refreshAppStore.mockResolvedValue({ ok: true })
  refreshRegistries.mockResolvedValue(registriesResult())
})

describe('DiscoverPage manual refresh outcome reporting', () => {
  it('surfaces failed registry sources when the refresh reports ok:false', async () => {
    refreshRegistries.mockResolvedValue(
      registriesResult({ ok: false, failed: ['broken-registry'] }),
    )
    renderWithProviders(<DiscoverPage />, { store: createConnectedTestStore() })
    await clickRefresh()
    expect(await screen.findByText(FAILED_BANNER)).toBeInTheDocument()
  })

  it('leads with the fix and names the host when a registry refused sign-in', async () => {
    refreshRegistries.mockResolvedValue(registriesResult({
      ok: false,
      failed: ['locked-registry', 'down-registry'],
      results: [
        { name: 'locked-registry', ok: false, reason: 'auth', host: 'git.example.com' },
        { name: 'down-registry', ok: false },
      ],
    }))
    renderWithProviders(<DiscoverPage />, { store: createConnectedTestStore() })
    await clickRefresh()
    expect(await screen.findByText(
      'components.registryManager.refresh_sign_in_refused '
      + '{"host":"git.example.com","names":"locked-registry"} '
      + `${PARTIAL_FAILURE_KEY} {"names":"locked-registry, down-registry"}`,
    )).toBeInTheDocument()
  })

  it('surfaces a rejected refresh POST via its error message, and still refetches', async () => {
    refreshRegistries.mockRejectedValue(new Error('registry backend unreachable'))
    const { queryClient } = renderWithProviders(<DiscoverPage />, { store: createConnectedTestStore() })
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    await clickRefresh()
    expect(
      await screen.findByText('registry backend unreachable'),
    ).toBeInTheDocument()
    await waitFor(() => {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['registry'] })
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['apps'] })
    })
  })

  it('keeps both sources firing: a rejected store refresh still reports, and the registries call still ran', async () => {
    refreshAppStore.mockRejectedValue(new Error('store refresh failed'))
    renderWithProviders(<DiscoverPage />, { store: createConnectedTestStore() })
    await clickRefresh()
    expect(await screen.findByText('store refresh failed')).toBeInTheDocument()
    expect(refreshRegistries).toHaveBeenCalledTimes(1)
  })

  it('still refetches both lists when it reports a failure, so the healthy source is repaired', async () => {
    refreshRegistries.mockResolvedValue(
      registriesResult({ ok: false, failed: ['broken-registry'] }),
    )
    const { queryClient } = renderWithProviders(<DiscoverPage />, { store: createConnectedTestStore() })
    const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
    await clickRefresh()
    expect(await screen.findByText(FAILED_BANNER)).toBeInTheDocument()
    await waitFor(() => {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['registry'] })
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['apps'] })
    })
  })

  it('shows no banner on a fully successful refresh, and clears one left by an earlier failure', async () => {
    refreshRegistries.mockResolvedValueOnce(
      registriesResult({ ok: false, failed: ['broken-registry'] }),
    )
    renderWithProviders(<DiscoverPage />, { store: createConnectedTestStore() })
    await clickRefresh()
    expect(await screen.findByText(FAILED_BANNER)).toBeInTheDocument()

    // The next refresh succeeds (the beforeEach default resumes after the
    // mockResolvedValueOnce above): the stale banner must clear.
    await clickRefresh()
    await waitFor(() =>
      expect(screen.queryByText(FAILED_BANNER)).not.toBeInTheDocument(),
    )
  })

  it('says so when the refreshed listing is the offline fallback', async () => {
    // Offline the store POST still resolves ok and the listing still answers
    // 200, so only the listing's own flag can explain why the store shrank.
    const { queryClient } = renderWithProviders(<DiscoverPage />, { store: createConnectedTestStore() })
    queryClient.setQueryData(['registry'], { apps: [], catalogUnavailable: true })
    await clickRefresh()
    expect(await screen.findByText('pages.appsPage.store_catalog_unreachable')).toBeInTheDocument()

    queryClient.setQueryData(['registry'], { apps: [], catalogUnavailable: false })
    await clickRefresh()
    await waitFor(() =>
      expect(screen.queryByText('pages.appsPage.store_catalog_unreachable')).not.toBeInTheDocument(),
    )
  })

  it('leaves a banner another writer set alone on a successful refresh', async () => {
    renderWithProviders(<DiscoverPage />, { store: createConnectedTestStore() })
    await screen.findByRole('button', { name: REFRESH_LABEL })

    // Stand in for the update hook reporting a failed Update All — the same
    // shared setter, and a notice with no auto-dismiss.
    const foreign = 'pages.appsPage.failed_to_update {"names":"some-app"}'
    act(() => pageSetError!(foreign))
    expect(await screen.findByText(foreign)).toBeInTheDocument()

    await clickRefresh()
    expect(screen.getByText(foreign)).toBeInTheDocument()
  })
})

describe('DiscoverPage Update All notices', () => {
  it('renders consent lines in a warn-toned status notice, apart from the error alert', async () => {
    renderWithProviders(<DiscoverPage />, { store: createConnectedTestStore() })
    await screen.findByRole('button', { name: REFRESH_LABEL })

    const failure = 'pages.appsPage.failed_to_update {"names":"Docs"}'
    const nextStep = 'pages.appsPage.updated_needs_session_approval_consent {"name":"Notes"}'
    act(() => {
      pageSetError!(failure)
      pageSetNotice!(nextStep)
    })

    const notice = await screen.findByTestId('update-all-notice')
    expect(notice).toHaveAttribute('role', 'status')
    expect(notice).toHaveAttribute('data-tone', 'warn')
    expect(notice).toHaveTextContent(nextStep)
    expect(notice).not.toHaveTextContent(failure)
    const alert = screen.getByText(failure).closest('[role="alert"]')
    expect(alert).not.toBeNull()
    expect(alert).not.toHaveTextContent(nextStep)

    fireEvent.click(within(notice).getByRole('button'))
    expect(screen.queryByTestId('update-all-notice')).toBeNull()
    expect(screen.getByText(failure)).toBeInTheDocument()
  })
})

describe('DiscoverPage category names', () => {
  it('names a category by its catalog label in the rail and the heading, and still filters by its id', async () => {
    // The category id ('Developer Tools') is English by design; only its
    // catalog label may be shown. `i18nT` echoes the key, so the key on screen
    // proves the label went through the catalog.
    shelf.browseApps = [{ name: 'demo', displayName: 'Demo', description: '', version: '1.0.0', author: 'acme', tags: ['developer-tools'] }]
    shelf.categories = [{ category: 'Developer Tools', count: 1 }]
    renderWithProviders(<DiscoverPage />)
    fireEvent.click(await screen.findByRole('radio', { name: 'components.appstore.categories.developer_tools 1' }))
    expect(screen.getByRole('heading', { level: 3, name: 'components.appstore.categories.developer_tools' })).toBeInTheDocument()
    expect(screen.getByText('Demo')).toBeInTheDocument()
    expect(screen.queryByText('Developer Tools')).toBeNull()
  })
})

describe('DiscoverPage sort', () => {
  const app = (name: string, updatedAt?: string) => ({ name, displayName: name, description: '', version: '1.0.0', author: 'acme', tags: [], updatedAt })

  it('lists apps by name first and, on "Recently updated", newest first with undated apps last', async () => {
    shelf.browseApps = [
      app('Alpha'),
      app('Bravo', '2026-01-01T00:00:00Z'),
      app('Charlie', '2026-09-01T00:00:00Z'),
    ]
    renderWithProviders(<DiscoverPage />)
    await screen.findByText('Alpha')
    // Default sort is unchanged: by name.
    const order = () => screen.getAllByText(/^(Alpha|Bravo|Charlie)$/).map(el => el.textContent)
    expect(order()).toEqual(['Alpha', 'Bravo', 'Charlie'])
    fireEvent.click(screen.getByLabelText('pages.appsPage.sort_apps'))
    fireEvent.click(await screen.findByRole('option', { name: 'pages.appsPage.recently_updated' }))
    expect(order()).toEqual(['Charlie', 'Bravo', 'Alpha'])
    // Radix hands focus back to the trigger on a frame: await it before the test ends.
    await waitFor(() => expect(screen.getByLabelText('pages.appsPage.sort_apps')).toHaveFocus())
  })
})
