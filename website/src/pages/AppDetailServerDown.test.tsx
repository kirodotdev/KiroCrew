import { act, screen, waitFor } from '@testing-library/react'
import { Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { renderWithProviders } from '../test/helpers'
import AppDetailPage from './AppDetailPage'
import AppDetailServerDown from './AppDetailServerDown'
import AppDetailStartup from './AppDetailStartup'
import LaunchpadTile from './apps/LaunchpadTile'
import type { LibraryApp } from './apps/useAppsData'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: { listApps: vi.fn(), getApp: vi.fn(), listRegistry: vi.fn(), system: vi.fn(), appContributors: vi.fn(), getAppBotGrants: vi.fn(), getAppBrowserSites: vi.fn() },
}))
beforeEach(() => { vi.resetAllMocks() })
afterEach(() => { vi.useRealTimers() })

const app = (backend_status?: object, enabled = true) => ({
  name: 'path-demo', displayName: 'Path Demo', version: '1.0.0', enabled, lifecycle: 'gateway', manifest: {}, backend_status,
}) as unknown as LibraryApp

it.each([
  [{ running: false }, 'Server not running', 'To retry now, disable and re-enable Path Demo.'],
  [{ restart_exhausted: { attempts: 5 } }, 'Path Demo keeps failing to restart', /^Path Demo has failed to restart 5 times/],
])('shows a server that does not run on the details page: %o', async (status, title, message) => {
  vi.mocked(api.listApps).mockResolvedValue([app(status)] as never)
  renderWithProviders(<AppDetailServerDown name="path-demo" label="Path Demo" />)
  expect(await screen.findByText(title)).toBeInTheDocument()
  expect(screen.getByText(message)).toBeInTheDocument()
})

it.each([
  [{ running: false }, 'Server not running'],
  [{ restart_exhausted: { attempts: 5 } }, 'Path Demo keeps failing to restart'],
])('gives an app that manages itself the state without the way to retry: %o', async (status, shown) => {
  vi.mocked(api.listApps).mockResolvedValue([{ ...app(status), resources: 'app' }] as never)
  renderWithProviders(<AppDetailServerDown name="path-demo" label="Path Demo" />)
  expect(await screen.findByText(shown)).toBeInTheDocument()
  expect(screen.queryByText(/disable and re-enable/)).not.toBeInTheDocument()
})

it.each([
  ['a server that came up', { running: true }, null],
  ['a server that failed', { running: false }, 'Server not running'],
])('says the server is starting until the list no longer does, then shows %s', async (_case, ended, shown) => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  vi.mocked(api.listApps).mockResolvedValue([app({ running: false, starting: true })] as never)
  renderWithProviders(<AppDetailServerDown name="path-demo" label="Path Demo" />)
  expect(await screen.findByText('Server starting…')).toBeInTheDocument()
  expect(screen.queryByText('Server not running')).not.toBeInTheDocument()
  vi.mocked(api.listApps).mockResolvedValue([app(ended)] as never)
  await act(async () => { await vi.advanceTimersByTimeAsync(3_000) })
  await waitFor(() => expect(screen.queryByText('Server starting…')).not.toBeInTheDocument())
  expect(screen.queryAllByText('Server not running')).toHaveLength(shown ? 1 : 0)
  // Settled: nothing reads the list on a timer any more.
  const reads = vi.mocked(api.listApps).mock.calls.length
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
  expect(api.listApps).toHaveBeenCalledTimes(reads)
})

it('leaves a failed read to the startup card of the same page, which shows it once', async () => {
  vi.mocked(api.listApps).mockRejectedValue(new Error('cannot read the app list'))
  renderWithProviders(<><AppDetailServerDown name="path-demo" label="Path Demo" /><AppDetailStartup name="path-demo" /></>)
  expect(await screen.findByText('cannot read the app list')).toBeInTheDocument()
  expect(screen.getAllByRole('alert')).toHaveLength(1)
})

it('takes enabled from the list on the real page, whose own copy of the app can be older', async () => {
  vi.mocked(api.getApp).mockResolvedValue(app(undefined, false) as never)
  vi.mocked(api.listApps).mockResolvedValue([app({ running: false })] as never)
  vi.mocked(api.listRegistry).mockResolvedValue({ apps: [] } as never)
  vi.mocked(api.system).mockResolvedValue({ hostname: '' } as never)
  vi.mocked(api.getAppBotGrants).mockResolvedValue({ bots: [], declaredScopes: [], scopes: [] } as never)
  vi.mocked(api.getAppBrowserSites).mockResolvedValue({ sites: [], active: [] } as never)
  renderWithProviders(<Routes><Route path="/apps/detail/:name" element={<AppDetailPage />} /></Routes>, { route: '/apps/detail/path-demo' })
  // This can outlast 1s: AppDetailPage.load() awaits detail, registry, and system before the notice calls api.listApps().
  expect(await screen.findByText('Server not running', {}, { timeout: 5000 })).toBeInTheDocument()
})

it('shows nothing there for a server that runs, one that is back after failed restarts, an app with none, a disabled one, or one that manages itself and has none', async () => {
  const back = { ...app({ running: true, restart_exhausted: { attempts: 5 } }), name: 'back' }
  const off = { ...app({ running: false }, false), name: 'off' }
  const own = { ...app(), name: 'own', resources: 'app' }
  vi.mocked(api.listApps).mockResolvedValue([app({ running: false }), { ...app({ running: true }), name: 'up' }, back, { ...app(), name: 'none' }, off, own] as never)
  renderWithProviders(<>{['path-demo', 'up', 'back', 'none', 'off', 'own'].map(name => <AppDetailServerDown key={name} name={name} label={name} />)}</>)
  expect(await screen.findByText('To retry now, disable and re-enable path-demo.')).toBeInTheDocument()
  expect(screen.getAllByRole('alert')).toHaveLength(1)
})

it.each([
  ['Server not running', app({ running: false }), null],
  ['Server starting…', app({ running: false, starting: true }), null],
  ['Server starting…', app({ running: true, healthy: false, starting: true }), null],
  ['Enable', app({ running: false, starting: true }, false), null],
  ['Working…', app({ running: false }), 'path-demo:update'],
  ['In sidebar', app({ running: true }), null],
  ['Server not running', { ...app({ running: false }), resources: 'app' }, null],
  ['Server not running', { ...app({ restart_exhausted: { attempts: 5 } }), resources: 'app' }, null],
  ['In sidebar', { ...app(), resources: 'app' }, null],
  ['Enable', app({ running: false }, false), null],
])('reads "%s" on its tile', (shown, row, action) => {
  renderWithProviders(<LaunchpadTile app={row} pinned connected actionLoading={action} onTogglePin={() => {}} onAction={() => {}} onOpen={() => {}} onDetail={() => {}} />)
  expect(screen.getByText(shown)).toBeInTheDocument()
  expect(screen.queryAllByText('Server not running')).toHaveLength(shown === 'Server not running' ? 1 : 0)
})
