/**
 * AppHost when the gateway refuses an app's bundle because the app's `ui/` files
 * changed since its startup approval.
 *
 * The gateway answers that refusal with 409 `app_startup_approval_required`
 * (`apps/routes_static.py`). A failed `import()` carries no status, so the host
 * asks the same URL again and, on that refusal, names the two commands that
 * settle it and offers a reload, instead of the raw import error.
 *
 * The bundle import is stood in (`appBundleImport`) to reject at once; the
 * follow-up request is answered by MSW.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import { renderWithProviders } from './helpers'
import type { AppHostProps } from '../components/AppHost'

vi.mock('../app-sdk', () => ({
  AppApiProvider: (props: { children: ReactNode }) => <div>{props.children}</div>,
}))

vi.mock('../components/appBundleImport', () => ({
  importAppBundle: () => Promise.reject(new TypeError('Failed to fetch dynamically imported module')),
}))

import AppHost from '../components/AppHost'

// The fallback renders through AppHost's React.lazy once the import and the
// follow-up request both settle.
const LAZY_APP_TIMEOUT_MS = 5000

const NAME = 'ledger-lens'

function app(): AppHostProps['app'] {
  return { name: NAME, displayName: 'Ledger Lens', enabled: true, manifest: { ui: { entry: 'page.mjs' } } }
}

function answer(path: string, status: number, body: Record<string, unknown>) {
  server.use(http.get(`*/apps/${NAME}/ui/${path}`, () => HttpResponse.json(body, { status })))
}

const origReload = window.location.reload
let reloadSpy: ReturnType<typeof vi.fn>

beforeEach(() => {
  reloadSpy = vi.fn()
  Object.defineProperty(window.location, 'reload', { configurable: true, value: reloadSpy })
  vi.spyOn(console, 'error').mockImplementation(() => {})
})

afterEach(() => {
  Object.defineProperty(window.location, 'reload', { configurable: true, value: origReload })
  vi.restoreAllMocks()
})

describe('AppHost: bundle refused for a changed startup approval', () => {
  it('names the approve and revoke commands and offers a reload', async () => {
    answer('page.mjs', 409, { code: 'app_startup_approval_required', error: 'ui changed since the startup approval' })
    renderWithProviders(<AppHost app={app()} />)

    const notice = await screen.findByTestId('app-host-startup-approval', undefined, { timeout: LAZY_APP_TIMEOUT_MS })
    expect(notice.textContent).toContain('Ledger Lens changed since its startup approval')
    expect(screen.getByText(`kirocrew app startup ${NAME}`)).toBeTruthy()
    expect(screen.getByText(`kirocrew app startup ${NAME} --revoke`)).toBeTruthy()
    expect(screen.queryByTestId('app-host-load-error')).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: /reload page/i }))
    expect(reloadSpy).toHaveBeenCalledTimes(1)
  })

  it('asks for the panel tab entry it loads, not the page entry', async () => {
    answer('panel/tab.mjs', 409, { code: 'app_startup_approval_required' })
    renderWithProviders(<AppHost app={app()} entry="panel/tab.mjs" />)

    expect(await screen.findByTestId('app-host-startup-approval', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
  })

  it('keeps the load error for any other refusal', async () => {
    answer('page.mjs', 409, { code: 'something_else' })
    renderWithProviders(<AppHost app={app()} />)

    expect(await screen.findByTestId('app-host-load-error', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
    expect(screen.queryByTestId('app-host-startup-approval')).toBeNull()
  })

  it('keeps the load error when the follow-up request fails', async () => {
    server.use(http.get(`*/apps/${NAME}/ui/page.mjs`, () => HttpResponse.error()))
    renderWithProviders(<AppHost app={app()} />)

    expect(await screen.findByTestId('app-host-load-error', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
  })

  it('keeps the load error when the file is simply missing', async () => {
    answer('page.mjs', 404, { error: 'not found' })
    renderWithProviders(<AppHost app={app()} />)

    expect(await screen.findByTestId('app-host-load-error', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
    expect(screen.queryByTestId('app-host-startup-approval')).toBeNull()
  })
})
