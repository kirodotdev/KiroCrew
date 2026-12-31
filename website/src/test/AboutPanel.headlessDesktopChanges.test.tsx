// Contract under test: About > Updates never tells a headless Windows desktop
// install that its update has no changelog entries.
//
// A Windows desktop install whose gateway runs without the app
// (docs/decisions/2026-11-26-a-headless-windows-desktop-install-updates-from-its-gateway.md)
// checks the desktop app's own feed (`_check_desktop_feed`) and reports
// `managed_by: "electron"`, `can_apply: true`. Like the policy provider's
// check, that check carries no changelog lines (`changes: ""` always), so an
// empty result proves nothing about the update. The panel must not offer
// "Show what's in this update" (a check that can bring nothing) and must not
// say "No changelog entries between your build and this update." It shows the
// release-notes link, as for every other feed-installed gateway.
//
// Counted: the load offers, the "no entries" statements and the release-notes
// links the card draws.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup, act, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { store } from '../store'
import { sseStatus } from '../store/dashboardSlice'
import { AboutPanel } from '../pages/settings/AboutPanel'

const RELEASES = {
  current_version: '0.14.3',
  stale: false,
  releases: [
    { version: '0.14.3', date: '2026-12-05', body: 'Notes for 0.14.3.', is_current: true, in_progress: false },
    { version: '0.14.2', date: '2026-12-02', body: 'Notes for 0.14.2.', is_current: false, in_progress: false },
  ],
}

const BLANK_STATUS = { uptime: '1m', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0 } as const

/** Routes the panel's requests; `check` answers /api/update/check. */
function stubFetch(check: Record<string, unknown> = {}) {
  const json = (body: unknown) => ({
    ok: true, status: 200,
    json: async () => body,
    text: async () => JSON.stringify(body),
    headers: new Headers({ 'content-type': 'application/json' }),
  })
  const spy = vi.fn(async (input: unknown) => {
    const url = String(input)
    if (url.includes('/api/releases')) return json(RELEASES)
    if (url.includes('/api/update/check')) return json(check)
    return json({})
  })
  vi.stubGlobal('fetch', spy)
  return spy
}

function mount() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <AboutPanel />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

function setStatus(extra: Record<string, unknown>) {
  act(() => { store.dispatch(sseStatus({ ...BLANK_STATUS, version: '0.14.3', ...extra } as never)) })
}

/** The headless Windows desktop check: the app's feed, no changelog lines. */
const HEADLESS_CHECK = {
  managed_by: 'electron', mode: 'consent', supported: true, can_download: true, can_apply: true,
  can_arm: false, channel: 'stable', check_status: 'succeeded', update_available: true,
  version_newer: true, latest_version: '0.15.0', latest_version_display: '0.15.0', changes: '',
  error_code: null, unavailable_reason: null,
}

const HEADLESS_STATUS = {
  update_managed_by: 'electron', update_can_apply: true, update_can_arm: false, update_channel: 'stable',
  update_check_status: 'succeeded',
}

/** What the card claims about the update's changes. */
function changeClaims() {
  return {
    loadOffers: screen.queryAllByTestId('update-changes-load').length,
    noEntriesStatements: screen.queryAllByTestId('update-changes-none').length,
    releaseNotesLinks: screen.queryAllByTestId('update-changes-empty').length,
  }
}

const LINK_ONLY = { loadOffers: 0, noEntriesStatements: 0, releaseNotesLinks: 1 }

describe('AboutPanel changes for a headless Windows desktop install', () => {
  beforeEach(() => setStatus({}))
  afterEach(() => {
    cleanup()
    vi.unstubAllGlobals()
    delete (window as unknown as { updateAPI?: unknown }).updateAPI
  })

  it('links the release notes for an update the background check found, and offers no load', async () => {
    stubFetch(HEADLESS_CHECK)
    setStatus({ ...HEADLESS_STATUS, update_available: true, update_latest_version: '0.15.0', update_latest_version_display: '0.15.0' })
    mount()
    expect(await screen.findByText(/Update to v0\.15\.0/)).toBeInTheDocument()
    expect(changeClaims()).toEqual(LINK_ONLY)
    expect(screen.getByTestId('update-changes-empty'))
      .toHaveAttribute('href', 'https://github.com/kirodotdev/KiroCrew/releases/tag/v0.15.0')
  })

  it('after this tab’s own check, still links the release notes instead of saying there are no entries', async () => {
    const fetchSpy = stubFetch(HEADLESS_CHECK)
    setStatus({ ...HEADLESS_STATUS, update_available: false })
    mount()
    fireEvent.click(await screen.findByTestId('about-check-for-updates'))
    expect(await screen.findByText(/Update to v0\.15\.0/)).toBeInTheDocument()
    await waitFor(() => expect(fetchSpy.mock.calls.some(([u]) => String(u).includes('/api/update/check'))).toBe(true))
    await waitFor(() => expect(changeClaims().releaseNotesLinks + changeClaims().noEntriesStatements).toBe(1))
    expect(changeClaims()).toEqual(LINK_ONLY)
  })

  it('links the releases page for a nightly, which is published with no notes and no tag', async () => {
    const nightly = '0.16.0-nightly.202612160930'
    stubFetch({ ...HEADLESS_CHECK, channel: 'nightly', latest_version: nightly, latest_version_display: nightly })
    setStatus({
      ...HEADLESS_STATUS, version: '0.16.0-nightly.202612150930', update_channel: 'nightly',
      update_available: true, update_latest_version: nightly, update_latest_version_display: nightly,
    })
    mount()
    expect(await screen.findByText(/Update to v0\.16\.0-nightly\.202612160930/)).toBeInTheDocument()
    expect(changeClaims()).toEqual(LINK_ONLY)
    expect(screen.getByTestId('update-changes-empty'))
      .toHaveAttribute('href', 'https://github.com/kirodotdev/KiroCrew/releases')
  })

  it('control: a gateway the desktop app hosts, opened in a browser, keeps its release-notes link', async () => {
    stubFetch({ ...HEADLESS_CHECK, can_apply: false, can_download: false })
    setStatus({
      ...HEADLESS_STATUS, update_can_apply: false, update_available: true,
      update_latest_version: '0.15.0', update_latest_version_display: '0.15.0',
    })
    mount()
    expect(await screen.findByTestId('update-changes-empty')).toBeInTheDocument()
    expect(changeClaims()).toEqual(LINK_ONLY)
  })

  it('control: a git checkout still offers the load and says when its check found no entries', async () => {
    stubFetch({ ...HEADLESS_CHECK, managed_by: 'git', mode: 'notify', channel: '', latest_version_display: '0.15.0' })
    setStatus({ update_available: true, update_can_apply: true, update_check_status: 'succeeded', update_latest_version: '0.15.0', update_managed_by: 'git' })
    mount()
    fireEvent.click(await screen.findByTestId('update-changes-load'))
    expect(await screen.findByTestId('update-changes-none'))
      .toHaveTextContent('No changelog entries between your build and this update.')
  })
})
