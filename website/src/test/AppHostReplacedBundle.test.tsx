/**
 * AppHost after the gateway replaced an app's files while no host showed it.
 *
 * The browser keeps every module it imported for the life of the document, so
 * importing the same bundle URL again returns the old module. A host that
 * mounts an app whose bundle this document already imported, after an
 * `mc:app-reload` for that app, reloads the window instead of importing again.
 * `AppHostCoverage.test.tsx` pins the reload while a host is mounted.
 *
 * The bundle import is stood in (`appBundleImport`) so the test can count the
 * imports and settle each one at once. Each case uses its own app name: what the
 * document imported lasts as long as the module does, as it does in the browser.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import { renderWithProviders } from './helpers'
import type { AppHostProps } from '../components/AppHost'

vi.mock('../app-sdk', () => ({
  AppApiProvider: (props: { children: ReactNode }) => <div>{props.children}</div>,
}))

const bundle = vi.hoisted(() => ({ calls: [] as string[] }))

vi.mock('../components/appBundleImport', () => ({
  importAppBundle: (path: string) => {
    bundle.calls.push(path)
    return Promise.resolve({ default: () => <div data-testid="the-app">app body</div> })
  },
}))

import AppHost from '../components/AppHost'

// The app body renders through AppHost's React.lazy (LazyApp) over the
// appBundleImport stub, so a find waits for that lazy to settle and commit.
const LAZY_APP_TIMEOUT_MS = 5000

function app(name: string): AppHostProps['app'] {
  return { name, displayName: name, enabled: true, manifest: { ui: { entry: 'index.mjs' } } }
}

/** What the dashboard socket dispatches for an `app_reload` frame. */
function announce(name: string) {
  act(() => { window.dispatchEvent(new CustomEvent('mc:app-reload', { detail: { app: name } })) })
}

const origReload = window.location.reload
let reloadSpy: ReturnType<typeof vi.fn>

beforeEach(() => {
  bundle.calls = []
  reloadSpy = vi.fn()
  Object.defineProperty(window.location, 'reload', { configurable: true, value: reloadSpy })
})

afterEach(() => {
  Object.defineProperty(window.location, 'reload', { configurable: true, value: origReload })
})

describe('AppHost: a bundle replaced while no host showed it', () => {
  it('reloads the window on the next mount instead of importing the old module again', async () => {
    const first = renderWithProviders(<AppHost app={app('ledger-lens')} />)
    expect(await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
    first.unmount()

    announce('ledger-lens')
    expect(reloadSpy).not.toHaveBeenCalled()

    renderWithProviders(<AppHost app={app('ledger-lens')} />)
    expect(reloadSpy).toHaveBeenCalledTimes(1)
    expect(bundle.calls).toEqual(['/apps/ledger-lens/ui/index.mjs'])
    expect(screen.queryByTestId('the-app')).toBeNull()
  })

  it('offers the reload again when the first one was cancelled, instead of a blank host', async () => {
    const first = renderWithProviders(<AppHost app={app('draft-pad')} />)
    expect(await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
    first.unmount()
    announce('draft-pad')

    // The reload spy returns without reloading, as a page whose unsaved-changes
    // prompt the user answered with Stay.
    renderWithProviders(<AppHost app={app('draft-pad')} />)
    expect(reloadSpy).toHaveBeenCalledTimes(1)
    const notice = screen.getByTestId('app-host-replaced-bundle')
    expect(notice.textContent).toContain('This app was updated')

    fireEvent.click(screen.getByRole('button', { name: /Reload page/ }))
    expect(reloadSpy).toHaveBeenCalledTimes(2)
    expect(bundle.calls).toEqual(['/apps/draft-pad/ui/index.mjs'])
  })

  it('shows no second notice when an automatic update arrives while the replaced-bundle notice is up', async () => {
    const first = renderWithProviders(<AppHost app={app('twice-pad')} />)
    expect(await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
    first.unmount()
    announce('twice-pad')
    renderWithProviders(<AppHost app={app('twice-pad')} />)
    expect(screen.getByTestId('app-host-replaced-bundle')).toBeTruthy()

    act(() => {
      window.dispatchEvent(new CustomEvent('mc:app-reload', { detail: { app: 'twice-pad', unattended: true } }))
    })
    expect(screen.getByTestId('app-host-replaced-bundle')).toBeTruthy()
    expect(screen.queryByTestId('app-host-updated-notice')).toBeNull()
  })

  it('keeps a mounted app on screen when the reload the announcement started is cancelled', async () => {
    const view = renderWithProviders(<AppHost app={app('open-form')} />)
    expect(await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()

    // The mounted host's handler reloads; the spy returns as a Stay would.
    announce('open-form')
    expect(reloadSpy).toHaveBeenCalledTimes(1)

    // A routine re-render, such as a refetched app record, keeps the running app.
    view.rerender(<AppHost app={{ ...app('open-form'), displayName: 'Open Form' }} />)
    expect(screen.getByTestId('the-app')).toBeTruthy()
    expect(screen.queryByTestId('app-host-replaced-bundle')).toBeNull()
    expect(reloadSpy).toHaveBeenCalledTimes(1)
  })

  it('keeps a mounted app running after an automatic update, and the next mount loads the new files', async () => {
    const view = renderWithProviders(<AppHost app={app('auto-pad')} />)
    expect(await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()

    act(() => {
      window.dispatchEvent(new CustomEvent('mc:app-reload', { detail: { app: 'auto-pad', unattended: true } }))
    })
    expect(reloadSpy).not.toHaveBeenCalled()
    expect(screen.getByTestId('the-app')).toBeTruthy()
    expect(screen.queryByTestId('app-host-replaced-bundle')).toBeNull()
    // A warning above the running app says it is out of date, and reloads only on a click.
    const notice = screen.getByTestId('app-host-updated-notice')
    expect(notice.textContent).toContain('This app was updated. Reload the page to open the new version.')
    fireEvent.click(within(notice).getByRole('button', { name: /Reload page/ }))
    expect(reloadSpy).toHaveBeenCalledTimes(1)
    expect(screen.getByTestId('the-app')).toBeTruthy()

    view.unmount()
    renderWithProviders(<AppHost app={app('auto-pad')} />)
    expect(reloadSpy).toHaveBeenCalledTimes(2)
    expect(bundle.calls).toEqual(['/apps/auto-pad/ui/index.mjs'])
  })

  it('lets the person dismiss the automatic-update warning and keep working', async () => {
    renderWithProviders(<AppHost app={app('dismiss-pad')} />)
    expect(await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
    act(() => {
      window.dispatchEvent(new CustomEvent('mc:app-reload', { detail: { app: 'dismiss-pad', unattended: true } }))
    })
    fireEvent.click(within(screen.getByTestId('app-host-updated-notice')).getByRole('button', { name: /Dismiss/ }))
    expect(screen.queryByTestId('app-host-updated-notice')).toBeNull()
    expect(screen.getByTestId('the-app')).toBeTruthy()
    expect(reloadSpy).not.toHaveBeenCalled()
  })

  it('shows the warning when a hidden kept page an automatic update replaced comes back on screen', async () => {
    const view = renderWithProviders(<AppHost app={app('kept-pad')} />)
    expect(await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()

    // Hidden, the kept page's host runs with suppressReload and does not hear the event.
    view.rerender(<AppHost app={app('kept-pad')} suppressReload />)
    act(() => {
      window.dispatchEvent(new CustomEvent('mc:app-reload', { detail: { app: 'kept-pad', unattended: true } }))
    })
    expect(screen.queryByTestId('app-host-updated-notice')).toBeNull()

    view.rerender(<AppHost app={app('kept-pad')} />)
    expect(screen.getByTestId('app-host-updated-notice').textContent).toContain('This app was updated. Reload the page to open the new version.')
    expect(screen.getByTestId('the-app')).toBeTruthy()
    expect(reloadSpy).not.toHaveBeenCalled()
    expect(bundle.calls).toEqual(['/apps/kept-pad/ui/index.mjs'])

    // Dismissed, it stays dismissed when the page is hidden and shown again.
    fireEvent.click(within(screen.getByTestId('app-host-updated-notice')).getByRole('button', { name: /Dismiss/ }))
    view.rerender(<AppHost app={app('kept-pad')} suppressReload />)
    view.rerender(<AppHost app={app('kept-pad')} />)
    expect(screen.queryByTestId('app-host-updated-notice')).toBeNull()
    expect(screen.getByTestId('the-app')).toBeTruthy()

    // A later automatic update while it is hidden shows the warning again.
    view.rerender(<AppHost app={app('kept-pad')} suppressReload />)
    act(() => {
      window.dispatchEvent(new CustomEvent('mc:app-reload', { detail: { app: 'kept-pad', unattended: true } }))
    })
    view.rerender(<AppHost app={app('kept-pad')} />)
    expect(screen.getByTestId('app-host-updated-notice')).toBeTruthy()
    expect(reloadSpy).not.toHaveBeenCalled()
  })

  it.each([
    ['kept page', 'moved-page', undefined, undefined],
    ['side-panel tab', 'moved-tab', 'panel-1.mjs', 'panel-2.mjs'],
  ])('keeps a %s running when the updated app names another entry', async (_surface, name, entry, nextEntry) => {
    const updated = { ...app(name), manifest: { ui: { entry: 'index-2.mjs' } } }
    const view = renderWithProviders(<AppHost app={app(name)} entry={entry} />)
    const running = await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })

    view.rerender(<AppHost app={app(name)} entry={entry} suppressReload />)
    act(() => {
      window.dispatchEvent(new CustomEvent('mc:app-reload', { detail: { app: name, unattended: true } }))
    })
    view.rerender(<AppHost app={updated} entry={nextEntry} />)
    expect(screen.getByTestId('the-app')).toBe(running)
    expect(screen.getByTestId('app-host-updated-notice')).toBeTruthy()
    expect(bundle.calls).toEqual([`/apps/${name}/ui/${entry ?? 'index.mjs'}`])
    expect(reloadSpy).not.toHaveBeenCalled()
  })

  it('shows no automatic-update warning for a Sync whose reload was cancelled', async () => {
    const view = renderWithProviders(<AppHost app={app('synced-pad')} />)
    expect(await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
    announce('synced-pad')
    view.rerender(<AppHost app={app('synced-pad')} suppressReload />)
    view.rerender(<AppHost app={app('synced-pad')} />)
    expect(screen.getByTestId('the-app')).toBeTruthy()
    expect(screen.queryByTestId('app-host-updated-notice')).toBeNull()
  })

  it('shows nothing on a startup mount an automatic update replaced', async () => {
    renderWithProviders(<AppHost app={app('startup-pad')} suppressReload />)
    expect(await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
    act(() => {
      window.dispatchEvent(new CustomEvent('mc:app-reload', { detail: { app: 'startup-pad', unattended: true } }))
    })
    expect(screen.queryByTestId('app-host-updated-notice')).toBeNull()
    expect(reloadSpy).not.toHaveBeenCalled()
  })

  it('shows no warning in a desktop window, where an overlay would not take the click', async () => {
    const onFailure = vi.fn()
    renderWithProviders(<AppHost app={app('desktop-pad')} entry="desktop/pet.mjs" onFailure={onFailure} />)
    expect(await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
    act(() => {
      window.dispatchEvent(new CustomEvent('mc:app-reload', { detail: { app: 'desktop-pad', unattended: true } }))
    })
    expect(screen.queryByTestId('app-host-updated-notice')).toBeNull()
    expect(screen.getByTestId('the-app')).toBeTruthy()
    expect(reloadSpy).not.toHaveBeenCalled()
    expect(onFailure).not.toHaveBeenCalled()
  })

  it('imports an app this document never loaded, whatever was announced for it', async () => {
    announce('fresh-app')

    renderWithProviders(<AppHost app={app('fresh-app')} />)
    expect(await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
    expect(reloadSpy).not.toHaveBeenCalled()
    expect(bundle.calls).toEqual(['/apps/fresh-app/ui/index.mjs'])
  })

  it('remounts normally when the announcement named another app', async () => {
    const first = renderWithProviders(<AppHost app={app('notes')} />)
    expect(await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
    first.unmount()

    announce('other-app')

    renderWithProviders(<AppHost app={app('notes')} />)
    expect(await screen.findByTestId('the-app', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).toBeTruthy()
    expect(reloadSpy).not.toHaveBeenCalled()
  })
})
