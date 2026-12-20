/**
 * The store says which registry it could not fetch, and what fixes it.
 *
 * A registry whose index clone fails adds no rows to `GET /api/apps/registry`,
 * which still answers 200, so without this notice the store just shows fewer
 * apps and the source reads a count of 0. The listing carries `registryStatus`
 * for each such registry; the page renders one notice naming the remedy for its
 * cause (VPN for a host that did not resolve, known_hosts for an untrusted host
 * key, the credentials for a refused sign-in) and whether its apps are missing
 * or last synced. The real `useAppsData` runs here, so the listing's field is
 * read through the same normalization the page uses.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createConnectedTestStore } from './helpers'
import { MemoryRouter, Routes, Route } from 'react-router-dom'

const listApps = vi.fn()
const listRegistry = vi.fn()
const listRegistries = vi.fn()
const refreshRegistries = vi.fn()

vi.mock('../api/client', () => ({
  api: {
    listApps: (...a: unknown[]) => listApps(...a),
    listRegistry: (...a: unknown[]) => listRegistry(...a),
    listRegistries: (...a: unknown[]) => listRegistries(...a),
    refreshAppStore: vi.fn().mockResolvedValue({ ok: true }),
    refreshRegistries: (...a: unknown[]) => refreshRegistries(...a),
    updateRegistries: vi.fn(),
    enableApp: vi.fn(),
    disableApp: vi.fn(),
    updateApp: vi.fn(),
    uninstallApp: vi.fn(),
    uninstallPreview: vi.fn().mockResolvedValue({ dependencies: { removable: [], shared: [], userInstalled: [] } }),
    installApp: vi.fn(),
    openApp: vi.fn(),
  },
}))

vi.mock('../hooks/useTheme', () => ({ useTheme: () => ({ theme: 'dark' }) }))

vi.mock('../components/AppIcon', () => ({
  default: () => <div data-testid="app-icon" />,
}))

import DiscoverPage from '../pages/apps/DiscoverPage'
import {
  getRegistryFetchNoticeFooter,
  registerRegistryFetchNoticeFooter,
  type RegistryFetchNoticeFooterProps,
} from '../components/appstore/registryFetchNoticeFooter'

const NOTICE = 'registry-fetch-notice'
const CATALOG_UNREACHABLE = 'The official app catalog could not be reached, and the store shows its offline list.'

function renderPage(qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return render(
    <Provider store={createConnectedTestStore()}>
      <QueryClientProvider client={qc}>
        <MemoryRouter initialEntries={['/apps']}>
          <Routes>
            <Route path="/apps" element={<DiscoverPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

function listing(registryStatus: unknown[]) {
  return { apps: [], serverPlatform: { os: 'linux', arch: 'x86_64' }, registryStatus }
}

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  listApps.mockResolvedValue([])
  listRegistries.mockResolvedValue({ registries: [] })
})

describe('the registry fetch notice', () => {
  it('names the host and the VPN remedy when the registry host did not resolve', async () => {
    listRegistry.mockResolvedValue(listing([
      { name: 'internal-community', ok: false, cause: 'dns', host: 'git.example.com', cached: false },
    ]))
    renderPage()

    const notice = await screen.findByTestId(NOTICE)

    expect(notice).toHaveTextContent(
      'git.example.com could not be found for internal-community. '
      + 'Connect to your VPN or check your network, then try again.',
    )
    expect(notice).toHaveTextContent('Apps from internal-community are missing from the store.')
  })

  it('names known_hosts for an untrusted host key, and says the apps are last synced', async () => {
    listRegistry.mockResolvedValue(listing([
      { name: 'team', ok: false, cause: 'host_key', host: 'git.example.com', cached: true },
    ]))
    renderPage()

    const notice = await screen.findByTestId(NOTICE)

    expect(notice).toHaveTextContent('~/.ssh/known_hosts')
    expect(notice).toHaveTextContent('Run ssh git.example.com once in a terminal')
    expect(notice).toHaveTextContent('still showing the last-synced apps for these.')
  })

  it('names the credentials for a refused sign-in', async () => {
    listRegistry.mockResolvedValue(listing([
      { name: 'team', ok: false, cause: 'auth', host: 'git.example.com', cached: false },
    ]))
    renderPage()

    expect(await screen.findByTestId(NOTICE)).toHaveTextContent(
      'Renew the git credentials this machine uses for git.example.com',
    )
  })

  it('says the store is on its offline list on load, before any refresh', async () => {
    // Offline the listing still answers 200 with the bundled seed rows, so its
    // own flag is the only thing that can tell the user why the store is short.
    listRegistry.mockResolvedValue({ ...listing([]), catalogUnavailable: true })
    renderPage()

    expect(await screen.findByTestId(NOTICE)).toHaveTextContent(CATALOG_UNREACHABLE)
  })

  it('names the offline catalog first, then a registry that also failed', async () => {
    listRegistry.mockResolvedValue({
      ...listing([{ name: 'team', ok: false, cause: 'auth', host: 'git.example.com', cached: false }]),
      catalogUnavailable: true,
    })
    renderPage()

    const notice = await screen.findByTestId(NOTICE)

    expect(notice.textContent?.indexOf(CATALOG_UNREACHABLE)).toBe(0)
    expect(notice).toHaveTextContent('Sign-in to git.example.com was refused for team.')
  })

  it('shows no notice when every registry fetched', async () => {
    listRegistry.mockResolvedValue(listing([]))
    renderPage()

    await waitFor(() => expect(listRegistry).toHaveBeenCalledTimes(1))
    await screen.findByRole('button', { name: 'Refresh the store' })
    expect(screen.queryByTestId(NOTICE)).toBeNull()
  })

  it('stays dismissed while the failure it reported stands', async () => {
    listRegistry.mockResolvedValue(listing([
      { name: 'internal-community', ok: false, cause: 'dns', host: 'git.example.com', cached: false },
    ]))
    renderPage()
    const notice = await screen.findByTestId(NOTICE)

    await userEvent.click(within(notice).getByRole('button', { name: 'Dismiss' }))

    await waitFor(() => expect(screen.queryByTestId(NOTICE)).toBeNull())
  })

  describe('beside the refresh report of this page', () => {
    const authFailure = { name: 'team', ok: false, cause: 'auth', host: 'git.example.com', cached: false }
    const SIGN_IN_REFUSED = 'Sign-in to git.example.com was refused for team.'

    it('stays on screen beside the report a failed refresh writes', async () => {
      refreshRegistries.mockResolvedValue({
        ok: false,
        failed: ['team'],
        results: [{ name: 'team', ok: false, reason: 'auth', host: 'git.example.com', cached: false }],
      })
      listRegistry.mockResolvedValue(listing([authFailure]))
      renderPage()
      await screen.findByTestId(NOTICE)
      const calls = listRegistry.mock.calls.length

      await userEvent.click(screen.getByRole('button', { name: 'Refresh the store' }))

      await waitFor(() => expect(listRegistry.mock.calls.length).toBeGreaterThan(calls))
      await waitFor(() => expect(screen.getAllByText(SIGN_IN_REFUSED, { exact: false })).toHaveLength(2))
      expect(screen.getByTestId(NOTICE)).toHaveTextContent(SIGN_IN_REFUSED)
    })

    it('still names the registry when a refresh request itself fails', async () => {
      refreshRegistries.mockRejectedValue(new Error('Failed to fetch'))
      listRegistry.mockResolvedValue(listing([
        { name: 'team', ok: false, cause: 'dns', host: 'git.example.com', cached: false },
      ]))
      renderPage()
      await screen.findByTestId(NOTICE)
      const calls = listRegistry.mock.calls.length

      await userEvent.click(screen.getByRole('button', { name: 'Refresh the store' }))

      await waitFor(() => expect(listRegistry.mock.calls.length).toBeGreaterThan(calls))
      expect(await screen.findByText('Failed to fetch')).toBeInTheDocument()
      expect(screen.getByTestId(NOTICE)).toHaveTextContent(
        'git.example.com could not be found for team. '
        + 'Connect to your VPN or check your network, then try again.',
      )
    })
  })

  describe('with an edition footer (registryFetchNoticeFooter)', () => {
    const MISSING = 'Apps from team are missing from the store.'
    const failure = { name: 'team', ok: false, cause: 'other', host: 'git.example.com', cached: false }

    function EditionFooter({ failures }: RegistryFetchNoticeFooterProps) {
      return (
        <span data-testid="edition-footer">
          {failures.map(f => `${f.name}:${f.cause ?? ''}`).join(',')}
        </span>
      )
    }

    it('adds nothing under the message when no edition registered one', async () => {
      listRegistry.mockResolvedValue(listing([failure]))
      renderPage()
      const notice = await screen.findByTestId(NOTICE)

      expect(getRegistryFetchNoticeFooter()).toBeNull()
      // The notice puts a footer right after its message; with none, what follows
      // the message is nothing or the action row.
      const next = within(notice).getByText(MISSING, { exact: false }).nextElementSibling
      expect(next === null || next.hasAttribute('data-notice-actions')).toBe(true)
    })

    it('renders the registered footer inside the notice with the failures it lists', async () => {
      registerRegistryFetchNoticeFooter({ id: 'test:footer', component: EditionFooter })
      listRegistry.mockResolvedValue(listing([
        failure,
        { name: 'other-team', ok: false, cause: 'dns', host: 'git.example.org', cached: true },
      ]))
      renderPage()
      const notice = await screen.findByTestId(NOTICE)

      expect(within(notice).getByTestId('edition-footer')).toHaveTextContent('team:other,other-team:dns')
      // Right after the message: the place the stock test above finds empty.
      const next = within(notice).getByText(MISSING, { exact: false }).nextElementSibling
      expect(next?.contains(within(notice).getByTestId('edition-footer'))).toBe(true)
    })

    it('closes with the notice', async () => {
      registerRegistryFetchNoticeFooter({ id: 'test:footer', component: EditionFooter })
      listRegistry.mockResolvedValue(listing([failure]))
      renderPage()
      const notice = await screen.findByTestId(NOTICE)
      expect(within(notice).getByTestId('edition-footer')).toBeInTheDocument()

      await userEvent.click(within(notice).getByRole('button', { name: 'Dismiss' }))

      await waitFor(() => expect(screen.queryByTestId('edition-footer')).toBeNull())
    })

    it('keeps the notice when the footer throws', async () => {
      registerRegistryFetchNoticeFooter({
        id: 'test:broken',
        component: () => { throw new Error('footer broke') },
      })
      const quiet = vi.spyOn(console, 'error').mockImplementation(() => {})
      try {
        listRegistry.mockResolvedValue(listing([failure]))
        renderPage()

        const notice = await screen.findByTestId(NOTICE)
        expect(notice).toHaveTextContent(MISSING)
        // The footer was reached and its own boundary caught it, showing nothing
        // in its place: no crash card inside the notice.
        await waitFor(() => expect(quiet).toHaveBeenCalledWith(
          '[ErrorBoundary:registry-fetch-notice-footer:test:broken]', expect.anything(), expect.anything(),
        ))
        expect(within(notice).queryByRole('button', { name: /try again/i })).toBeNull()
      } finally {
        quiet.mockRestore()
      }
    })
  })
})
