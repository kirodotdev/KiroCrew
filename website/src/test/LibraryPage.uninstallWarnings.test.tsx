/**
 * LibraryPage — an uninstall that landed with gateway warnings says so.
 *
 * The uninstall route still succeeds when a teardown step fails (a hook stop,
 * a backend it could not verify stopped), and names that in `warnings`; the
 * tile menu's Uninstall must show it in the page notice instead of dropping it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, within, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { createConnectedTestStore, createTestStore } from './helpers'

// happy-dom cannot drive real Radix menus — swap in the repo's stateful mock.
vi.mock('@radix-ui/react-dropdown-menu', async () => await import('./__mocks__/@radix-ui/react-dropdown-menu'))

const listApps = vi.fn()
const enableApp = vi.fn()
const disableApp = vi.fn()
const uninstallApp = vi.fn()
const viewerOwnerOk = vi.fn()
const uninstallPreview = vi.fn()

vi.mock('../api/client', () => ({
  api: {
    listApps: (...a: unknown[]) => listApps(...a),
    listRegistry: vi.fn().mockResolvedValue({ apps: [] }),
    listRegistries: vi.fn().mockResolvedValue({ registries: [] }),
    enableApp: (...a: unknown[]) => enableApp(...a),
    disableApp: (...a: unknown[]) => disableApp(...a),
    updateApp: vi.fn(),
    uninstallApp: (...a: unknown[]) => uninstallApp(...a),
    viewerOwnerOk: () => viewerOwnerOk(),
    viewerOwnerOnlyActions: async () => ['app_data.delete'],
    uninstallPreview: (...a: unknown[]) => uninstallPreview(...a),
    openApp: vi.fn(),
  },
}))

vi.mock('../hooks/useTheme', () => ({ useTheme: () => ({ theme: 'dark' }) }))

import LibraryPage from '../pages/apps/LibraryPage'

function installedApp(name: string, displayName: string, enabled: boolean) {
  return {
    name, displayName, version: '1.0.0', enabled,
    installedAt: '2026-08-01T00:00:00Z', origin: 'registry', resources: 'gateway', lifecycle: 'gateway',
    manifest: {
      name, version: '1.0.0', displayName, description: `${displayName} does things.`,
      ui: { pages: [{ route: `/${name}-ui`, label: displayName, icon: 'Bot' }] },
    },
  }
}

function renderLibrary(store: ReturnType<typeof createTestStore>) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } })
  render(
    <Provider store={store}>
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/apps/library']}>
          <LibraryPage />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  viewerOwnerOk.mockResolvedValue(true)
  listApps.mockResolvedValue([installedApp('secretary', 'Secretary', true), installedApp('weather', 'Weather', false)])
  enableApp.mockResolvedValue({ ok: true })
  disableApp.mockResolvedValue({ ok: true })
  uninstallApp.mockResolvedValue({ ok: true })
  uninstallPreview.mockResolvedValue({ dependencies: { removable: [], shared: [], userInstalled: [] } })
})

async function openUninstall() {
  renderLibrary(createConnectedTestStore())
  const scope = within(await screen.findByTestId('launchpad-tile-secretary'))
  fireEvent.click(scope.getByRole('button', { name: 'More actions for Secretary' }))
  fireEvent.click(scope.getByRole('menuitem', { name: 'Uninstall' }))
  return screen.findByRole('dialog', { name: 'Confirm uninstall' })
}

async function uninstallSecretary() {
  const dialog = await openUninstall()
  fireEvent.click(within(dialog).getByRole('button', { name: 'Uninstall' }))
  await waitFor(() => expect(uninstallApp).toHaveBeenCalledWith('secretary', true, false, []))
}

describe('LibraryPage uninstall warnings', () => {
  it('shows the warning the uninstall response carried', async () => {
    uninstallApp.mockResolvedValue({ ok: true, warnings: ["could not verify secretary's backend stopped"] })
    await uninstallSecretary()
    expect(await screen.findByText(
      /Secretary is uninstalled, but not every step finished\. Details: could not verify secretary's backend stopped/,
    )).toBeInTheDocument()
  })

  it('shows no notice when the uninstall carried no warnings', async () => {
    await uninstallSecretary()
    // The dialog closes in the handler's `finally`, so the response was read.
    await waitFor(() => expect(screen.queryByRole('dialog', { name: 'Confirm uninstall' })).not.toBeInTheDocument())
    expect(screen.queryByText(/not every step finished/)).not.toBeInTheDocument()
  })

  it('keeps the app data for a teammate, who still uninstalls', async () => {
    viewerOwnerOk.mockResolvedValue(false)
    const dialog = await openUninstall()
    expect(await within(dialog).findByTestId('owner-only-notice')).toHaveTextContent("Only this Crew's owner can delete app data.")
    const keep = within(dialog).getByRole('checkbox', { name: 'Keep app data' })
    expect(keep).toBeDisabled()
    expect(keep).toBeChecked()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Uninstall' }))
    await waitFor(() => expect(uninstallApp).toHaveBeenCalledWith('secretary', true, false, []))
  })
})
