/**
 * The host's side of `useComposerSpots` around `StartupModules`: each admitted startup
 * component is a caller, the cap leaves a third app without a box, and a disabled app's
 * box goes with its component.
 *
 * Seams: the installed-app list (`useInstalledAppsWhen`) and the bundle import (each
 * startup bundle is a probe that portals a button into its box).
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { screen, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { renderWithProviders } from './helpers'
import type { InstalledApp } from '../components/appstore/types'

vi.mock('../app-sdk', () => ({
  AppApiProvider: (props: { children: ReactNode }) => <>{props.children}</>,
}))

const state = vi.hoisted(() => ({
  apps: [] as Partial<InstalledApp>[],
}))

vi.mock('../hooks/panelTabRegistry', () => ({
  useInstalledAppsWhen: () => ({ apps: state.apps, loadError: null, retry: vi.fn() }),
}))
vi.mock('../lib/safeReload', () => ({ isSafeReload: () => false }))
vi.mock('../lib/embedded', () => ({ isEmbeddedPane: () => false }))
vi.mock('../api/client', () => ({ api: {} }))
vi.mock('../components/appBundleImport', () => ({
  importAppBundle: async (path: string) => {
    const name = path.split('/')[2]
    const { useComposerSpots } = await import('../app-sdk/composerSpots')
    function Startup() {
      const spots = useComposerSpots()
      return <>{spots.map(spot => spot.box && createPortal(<button type="button">{`${name} control`}</button>, spot.box))}</>
    }
    return { default: Startup }
  },
}))

import StartupModules from '../components/StartupModules'
// The region as the composer mounts it: loaded once an app holds a box.
import AppComposerSpots from '../components/chat-input/LazyAppComposerSpots'

function app(name: string, extra: Partial<InstalledApp> = {}): Partial<InstalledApp> {
  return {
    name,
    version: '1.0.0',
    enabled: true,
    manifest: { ui: { entry: 'page.mjs' } },
    startup: { entry: 'startup.mjs', state: 'admitted', reason: '' },
    ...extra,
  } as Partial<InstalledApp>
}

function Page() {
  return (
    <>
      <StartupModules />
      <AppComposerSpots sessionKey="chat-1" empty canSend />
    </>
  )
}

// AppHost's lazy import of each startup bundle.
const STARTUP_READY = { timeout: 5000 }

function boxOrder(): (string | null)[] {
  return [...screen.getByTestId('composer-app-spots').querySelectorAll('[data-app-spot]')]
    .map(el => el.getAttribute('data-app-spot'))
}

beforeEach(() => {
  state.apps = []
})

describe('StartupModules and the composer spot', () => {
  it('gives boxes to two startup apps and leaves the third without one', async () => {
    state.apps = [app('alpha'), app('beta'), app('gamma')]
    renderWithProviders(<Page />)

    await waitFor(() => expect(boxOrder()).toEqual(['alpha', 'beta']), STARTUP_READY)
    expect(await screen.findByRole('button', { name: 'beta control' }, STARTUP_READY)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'gamma control' })).toBeNull()
  })

  it("removes a disabled app's box from the tab", async () => {
    state.apps = [app('alpha')]
    const view = renderWithProviders(<Page />)
    expect(await screen.findByRole('button', { name: 'alpha control' }, STARTUP_READY)).toBeInTheDocument()

    state.apps = [app('alpha', { enabled: false })]
    view.rerender(<Page />)

    await waitFor(() => expect(screen.queryByTestId('composer-app-spot-alpha')).toBeNull())
    expect(screen.queryByRole('button', { name: 'alpha control' })).toBeNull()
  })
})
