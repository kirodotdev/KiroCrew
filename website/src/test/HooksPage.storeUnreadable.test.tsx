/**
 * kirodotdev/KiroCrew#47850 — an unreadable `hooks.json`.
 *
 * The gateway answers `GET /api/hooks` with HTTP 503 and
 * `{"error": "…", "code": "store_unreadable"}` while the store file cannot be
 * parsed, then 200 with the list once it is fixed. The page goes through the real
 * transport (`api.hooks()` → `j` → `parseJson` → `ApiError`), so this pins
 * that the refusal's own sentence reaches the notice — not a bare `HTTP 503` —
 * that a list the page could not read claims no count and no "No hooks yet", and
 * that Retry stays reachable and actually clears the failure on the next read.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { i18nT } from '../i18n/t'

/** The backend's refusal text for an unparseable store, carried in `error`. */
const STORE_DETAIL = 'hooks.json could not be loaded: Expecting value'

/** A hook the store holds, for the read that succeeds after the file is fixed. */
const GUARD_HOOK = {
  id: 'guard-1', name: 'Guard git push', event: 'PreToolUse', matcher: '', matcher_mode: 'glob',
  command: 'exit 1', skills: [], timeout: 30, enabled: true,
  last_run: 0, last_status: '', last_error: '', run_count: 0,
}

/** `'unreadable'` answers the 503; `'ok'` answers the repaired store's list. */
let storeState: 'unreadable' | 'ok' = 'unreadable'

const json = (payload: unknown, status = 200) =>
  new Response(JSON.stringify(payload), { status, headers: { 'Content-Type': 'application/json' } })

// The provider reads are stubbed so the page's provider/unsent sections answer
// cleanly; the hooks read under test stays the real `api.hooks()` transport.
vi.mock('../providers', () => ({
  useProvider: () => ({
    id: 'acp',
    capabilities: { hooks: true },
    labels: { hooksSection: 'Provider hooks', configFile: '~/.kiro/agents/kirocrew.json' },
    fetchProviderHooks: async () => ({}),
    fetchUnsentProviderHooks: async () => [],
  }),
}))

import HooksPage from '../pages/HooksPage'

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <HooksPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const dismiss = () => i18nT('app.dismiss')
const retry = () => i18nT('pages.hooksPage.retry')

beforeEach(() => {
  storeState = 'unreadable'
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input: RequestInfo | URL) => {
    const url = String(input)
    if (url.startsWith('/api/hooks')) {
      return storeState === 'unreadable'
        ? json({ error: STORE_DETAIL, code: 'store_unreadable' }, 503)
        : json({ hooks: [GUARD_HOOK] })
    }
    // The Bots roster the page names bots from: the Crew owner route, whose
    // `/api/members` fallback answers the same body. Read cleanly so the only
    // failure on the page — and the only Retry — is the hooks read's.
    if (url.startsWith('/v1/crew/owner/bots') || url.startsWith('/api/members')) {
      return json({ members: [] })
    }
    return json({})
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('hooks page — an unreadable hooks store', () => {
  it('shows the store refusal, claims no list, and keeps Retry beside a dismissed notice', async () => {
    renderPage()
    const notice = await screen.findByTestId('hooks-error')
    // The backend's sentence reaches the reader, not the collapsed status line.
    expect(notice.textContent).toContain(STORE_DETAIL)
    // A list the page never read is unknown, so nothing says "none" and nothing counts.
    expect(screen.queryByText(i18nT('pages.hooksPage.no_hooks_yet'))).toBeNull()
    expect(screen.queryByText(i18nT('pages.hooksPage.total'))).toBeNull()

    fireEvent.click(within(notice).getByRole('button', { name: dismiss() }))
    await waitFor(() => expect(screen.queryByTestId('hooks-error')).toBeNull())
    expect(screen.getByRole('button', { name: retry() })).toBeTruthy()
    expect(screen.queryByText(i18nT('pages.hooksPage.no_hooks_yet'))).toBeNull()
    expect(screen.queryByText(i18nT('pages.hooksPage.total'))).toBeNull()
  })

  it('Retry after the store reads again clears the notice and lists the hook', async () => {
    renderPage()
    await screen.findByTestId('hooks-error')

    storeState = 'ok'
    fireEvent.click(screen.getByRole('button', { name: retry() }))

    await waitFor(() => expect(screen.queryByTestId('hooks-error')).toBeNull())
    expect(await screen.findByText(GUARD_HOOK.name)).toBeTruthy()
    expect(screen.getByText(i18nT('pages.hooksPage.total'))).toBeTruthy()
    expect(screen.queryByText(i18nT('pages.hooksPage.no_hooks_yet'))).toBeNull()
  })
})
