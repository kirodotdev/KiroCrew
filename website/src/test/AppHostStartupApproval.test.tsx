/**
 * AppHost's inline load failure when the gateway refuses an app's page because
 * its files changed since the startup approval (`routes_static.handle_app_ui_file`
 * answers 409 `app_startup_approval_required`). A rejected import() carries no
 * status, so the host reads the same URL once and names the approve and revoke
 * commands; any other answer keeps the import's own error.
 *
 * The bundle import is the one seam stood in (`appBundleImport`); `fetch` is
 * stubbed per test.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { renderWithProviders } from './helpers'
import type { AppHostProps } from '../components/AppHost'

vi.mock('../app-sdk', () => ({
  AppApiProvider: (props: { children: ReactNode }) => <div data-testid="sdk-provider">{props.children}</div>,
}))

const IMPORT_ERROR = 'Failed to fetch dynamically imported module: /apps/startup-repro/ui/page.mjs'

vi.mock('../components/appBundleImport', () => ({
  importAppBundle: () => Promise.reject(new TypeError(IMPORT_ERROR)),
}))

import AppHost from '../components/AppHost'

const APP: AppHostProps['app'] = {
  name: 'startup-repro',
  displayName: 'Startup Repro',
  enabled: true,
  manifest: { ui: { entry: 'page.mjs' } },
}

// The notice renders through AppHost's React.lazy (LazyApp) over the
// appBundleImport stub, after the probe's fetch settles, so the wait is that lazy.
const LAZY_APP_TIMEOUT_MS = 5000

const APPROVE = 'kirocrew app startup startup-repro'
const REVOKE = 'kirocrew app startup startup-repro --revoke'

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

let fetchMock: ReturnType<typeof vi.fn>

beforeEach(() => {
  fetchMock = vi.fn()
  vi.stubGlobal('fetch', fetchMock)
  vi.spyOn(console, 'error').mockImplementation(() => {})
})

afterEach(() => {
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

/** The probe's reads of the bundle URL; the providers make reads of their own. */
function bundleReads() {
  return fetchMock.mock.calls.filter(c => String(c[0]).includes('/ui/page.mjs'))
}

async function loadError() {
  return waitFor(() => screen.getByTestId('app-host-load-error'), { timeout: LAZY_APP_TIMEOUT_MS })
}

describe('AppHost — page refused by a changed startup approval', () => {
  it('names both startup commands and offers a reload when the gateway answers the approval 409', async () => {
    fetchMock.mockImplementation(async () => jsonResponse(409, {
      code: 'app_startup_approval_required',
      error: 'startup approval required',
      reason: "app 'startup-repro': ui/page.mjs changed since the startup approval",
      remedy: `Run ${APPROVE} to approve the current code, or ${REVOKE}.`,
    }))
    renderWithProviders(<AppHost app={APP} />)

    const notice = await loadError()
    await waitFor(() => expect(notice.textContent).toContain(APPROVE))
    expect(notice.textContent).toContain(REVOKE)
    expect(notice.textContent).not.toContain(IMPORT_ERROR)
    // Read once, with the default credentials the module import sent.
    expect(bundleReads().map(c => [c[0], c[1]?.credentials])).toEqual([['/apps/startup-repro/ui/page.mjs', undefined]])
    expect(screen.getByRole('button', { name: /Reload page/ })).toBeTruthy()
  })

  it.each([
    ['a 404', () => fetchMock.mockImplementation(async () => jsonResponse(404, { error: 'not found' }))],
    ['a fetch rejection', () => fetchMock.mockRejectedValue(new TypeError('network down'))],
    ['a 409 with another code', () => fetchMock.mockImplementation(async () => jsonResponse(409, { code: 'something_else' }))],
    ['a 409 that is not JSON', () => fetchMock.mockImplementation(async () => new Response('<html>', { status: 409 }))],
  ])('keeps the import error for %s', async (_label, answer) => {
    answer()
    renderWithProviders(<AppHost app={APP} />)

    const notice = await loadError()
    await waitFor(() => expect(notice.textContent).toContain(IMPORT_ERROR))
    expect(notice.textContent).not.toContain('kirocrew app startup')
    expect(screen.queryByRole('button', { name: /Reload page/ })).toBeNull()
  })
})
