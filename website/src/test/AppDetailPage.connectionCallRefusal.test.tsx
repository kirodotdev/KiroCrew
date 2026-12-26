/**
 * AppDetailPage: a refused Connection tool approval keeps its error on screen.
 *
 * Approving a Connection tool whose sign-in changed since the page loaded is refused
 * (409 `connection_grant_changed`). The page reads the app again to show the current
 * sign-in, and that read clears the error first, so the refusal must be set after it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const getApp = vi.fn()
const enableApp = vi.fn()

vi.mock('../api/client', () => ({
  api: {
    getApp: (...a: unknown[]) => getApp(...a),
    listApps: async () => [],
    listRegistry: async () => ({ apps: [], serverPlatform: { os: 'linux', arch: 'arm64' } }),
    system: async () => ({ hostname: '' }),
    enableApp: (...a: unknown[]) => enableApp(...a),
    disableApp: vi.fn(),
    updateApp: vi.fn(),
    uninstallApp: vi.fn(),
    installFromRegistryStream: vi.fn(),
    trustApp: vi.fn(),
    untrustApp: vi.fn(),
    getAppBotGrants: vi.fn(),
    members: vi.fn(),
    getAppBrowserSites: () => Promise.resolve({ sites: [], active: [] }),
    kirocrewConfig: () => Promise.resolve({}),
    patchConfig: vi.fn(),
  },
}))

vi.mock('../hooks/useTheme', () => ({ useTheme: () => ({ theme: 'light' }) }))
vi.mock('../components/AppIcon', () => ({ default: () => <div data-testid="app-icon" /> }))

import AppDetailPage from '../pages/AppDetailPage'

const NAME = 'jira-board'

function installedApp(grants: Record<string, unknown>): Record<string, unknown> {
  return {
    name: NAME, displayName: 'Ledger Lens', version: '1.0.0', enabled: true,
    origin: 'registry', resources: 'gateway', lifecycle: 'gateway', installedAt: '2026-07-01T00:00:00Z',
    trustRepository: 'https://clone.example.test/Owner/ledger-lens',
    manifest: { displayName: 'Ledger Lens', description: 'Reads your books and explains them.', author: 'zezhexu', permissions: { api: [], events: [] } },
    approvedGrants: { api: [], events: [] },
    ...grants,
  }
}

function renderDetail() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[{ pathname: `/apps/detail/${NAME}` }]}>
        <Routes>
          <Route path="/apps/detail/:name" element={<AppDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const ENTRY = 'atlassian/getJiraIssue'

describe('AppDetailPage — refused Connection tool approval', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('shows the refusal after the page reads the app again', async () => {
    const staged = { connectionCallsGrant: { approved: [], staged: [ENTRY], grants: { atlassian: 'g-old' } } }
    getApp.mockResolvedValue(installedApp(staged))
    enableApp.mockRejectedValue(new Error('The sign-in for this Connection changed. Approve again.'))
    renderDetail()
    await screen.findByTestId('app-icon')
    getApp.mockResolvedValue(installedApp({ connectionCallsGrant: { approved: [], staged: [ENTRY], grants: { atlassian: 'g-new' } } }))
    fireEvent.click(screen.getByRole('button', { name: 'Approve Atlassian · getJiraIssue' }))
    await waitFor(() => expect(enableApp).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(getApp).toHaveBeenCalledTimes(2))
    expect(await screen.findByText(/The sign-in for this Connection changed/)).toBeTruthy()
  })
})
