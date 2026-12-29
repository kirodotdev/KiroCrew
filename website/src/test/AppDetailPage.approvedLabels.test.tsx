/**
 * AppDetailPage — the "Approved:" line names a held-back flag grant in words.
 *
 * An update can hold back a whole-permission flag (`permissions.pods`,
 * `permissions.slack`, a link family's whole-address switch, ...). Approving it on
 * the app's page ends in one line listing what was approved. Each flag is listed by
 * its translated label, never by its manifest key.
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

const NAME = 'ledger-lens'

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

async function approve(grants: Record<string, unknown>, held?: () => void): Promise<string> {
  getApp.mockResolvedValue(installedApp(grants))
  renderDetail()
  await screen.findByTestId('app-icon')
  held?.()
  // The page reads the app again after approving; the line shows once nothing waits.
  getApp.mockResolvedValue(installedApp({}))
  fireEvent.click(screen.getByRole('button', { name: 'Approve new permissions' }))
  await waitFor(() => expect(enableApp).toHaveBeenCalledTimes(1))
  const line = await screen.findByText(/^Approved: /)
  return line.textContent || ''
}

describe('AppDetailPage — approved flag grants', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    enableApp.mockResolvedValue({ ok: true })
  })

  it('does not say the app can use an approval that may not be in effect', async () => {
    const said = 'The permissions you approved are saved. They may not all be in effect yet.'
    enableApp.mockResolvedValue({ ok: true, notice: 'approval_not_in_effect', approval_held: said, warnings: ['skill missing', said] })
    getApp.mockResolvedValue(installedApp({ podsGrant: { approved: false, staged: true } }))
    renderDetail()
    await screen.findByTestId('app-icon')
    getApp.mockResolvedValue(installedApp({}))
    fireEvent.click(screen.getByRole('button', { name: 'Approve new permissions' }))
    // The approval is saved, so its next step reads as a status and never as a failed enable.
    expect((await screen.findByText(said)).closest('[role="status"]')).not.toBeNull()
    // Another step's warning is still an error, without the approval's words in it.
    expect(screen.getByText(/not every step finished/).textContent).toContain('skill missing')
    expect(screen.getByText(/not every step finished/).textContent).not.toContain(said)
    expect(screen.queryByText(/^Approved: /)).toBeNull()
  })

  it.each([
    ['hosts', 'hostsGrant', /^Launching machines in your AWS account/],
    ['members', 'membersGrant', /^Adding bots of its own/],
    ['unattended', 'unattendedGrant', /^Running tasks of its own agents/],
    ['slack', 'slackGrant', /^Posting and editing its own messages/],
    ['pods', 'podsGrant', /^Reading a running pod's API/],
    ['pullRequests', 'pullRequestsGrant', /^Reading pull requests/],
  ])('lists %s in the permissions card while it waits and once approved', async (key, grant, text) => {
    const app = (staged: boolean) => ({
      ...installedApp({ [grant]: { approved: !staged, staged } }),
      manifest: { displayName: 'Ledger Lens', permissions: { api: [], events: [], [key]: true } },
    })
    getApp.mockResolvedValue(app(true))
    const { unmount } = renderDetail()
    const box = await screen.findByTestId(`flag-grant-${key}`)
    expect(box.querySelector('span')?.textContent).toMatch(text)
    expect(box.textContent).toContain('not approved')
    unmount()
    getApp.mockResolvedValue(app(false))
    renderDetail()
    expect((await screen.findByTestId(`flag-grant-${key}`)).textContent).not.toContain('not approved')
  })

  it('names no approved permissions to stay on while none was approved', async () => {
    const waiting = { hostsGrant: { approved: false, staged: true } }
    getApp.mockResolvedValue(installedApp(waiting))
    const { unmount } = renderDetail()
    await screen.findByTestId('hosts-staged')
    expect(screen.queryByText(/on the permissions you already approved/)).toBeNull()
    unmount()
    getApp.mockResolvedValue(installedApp({ ...waiting, slackGrant: { approved: true, staged: false } }))
    renderDetail()
    expect(await screen.findByText(/on the permissions you already approved/)).toBeTruthy()
  })

  it('names a held-back pods grant by its label', async () => {
    const text = await approve({ podsGrant: { approved: false, staged: true } }, () => {
      expect(screen.getByTestId('pods-staged').textContent).toMatch(/^Reading a running pod's API/)
      expect(screen.getByTestId('pods-staged').textContent).toContain('starting, restarting and deleting a pod for a checkout it names')
    })
    // Both entries go back: an approval from before the lifecycle entry held only the first.
    expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ pods: ['pinnedCheckouts', 'detachedLifecycle'] }))
    expect(text).toBe('Approved: Pod reads, starts, restarts and deletes. The app can use them now.')
  })

  it('names a held-back pull requests grant by its label', async () => {
    const text = await approve({ pullRequestsGrant: { approved: false, staged: true } }, () => {
      expect(screen.getByTestId('pull-requests-staged').textContent).toMatch(/^Reading pull requests/)
    })
    expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ pullRequests: ['read'] }))
    expect(text).toBe('Approved: Pull request reads. The app can use them now.')
  })

  it('names a held-back hosts grant by its label', async () => {
    const text = await approve({ hostsGrant: { approved: false, staged: true } }, () => {
      expect(screen.getByTestId('hosts-staged').textContent).toMatch(/^Launching machines in your AWS account, billed to you, .* about \$0\.13 to \$0\.17 an hour each/)
    })
    expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ hosts: ['ownLaunches'] }))
    expect(text).toBe('Approved: Machine launches. The app can use them now.')
  })

  it('names a held-back webhook connections grant by its label', async () => {
    const text = await approve({ webhookConnectionsGrant: { approved: false, staged: true } }, () => {
      expect(screen.getByTestId('webhook-connections-staged').textContent).toMatch(/^Connecting programs to its own Bots and chats/)
    })
    expect(enableApp).toHaveBeenCalledWith(NAME, false, expect.objectContaining({ webhookConnections: ['ownTargets'] }))
    expect(text).toBe('Approved: Webhook connections. The app can use them now.')
  })

  it('names every held-back flag grant by its label, never by its manifest key', async () => {
    const text = await approve({
      linkPreviewGrant: { stagedFullUrl: true },
      linkOpenGrant: { stagedFullUrl: true },
      workerAutoApproveGrant: { approved: false, staged: true },
      membersGrant: { approved: false, staged: true },
      unattendedGrant: { approved: false, staged: true },
      slackGrant: { approved: false, staged: true },
      podsGrant: { approved: false, staged: true },
      pullRequestsGrant: { approved: false, staged: true },
      hostsGrant: { approved: false, staged: true },
      webhookConnectionsGrant: { approved: false, staged: true },
    })
    for (const label of ['Whole link addresses', 'Whole addresses of opened links', 'Background approvals', 'Bots of its own', 'Unattended tasks', 'Slack posts', 'Pod reads, starts, restarts and deletes', 'Pull request reads', 'Machine launches', 'Webhook connections']) {
      expect(text).toContain(label)
    }
    const words = text.split(/[\s,.:]+/)
    for (const key of ['fullUrl', 'workerAutoApprove', 'members', 'unattended', 'slack', 'pods', 'pullRequests', 'hosts', 'webhookConnections']) {
      expect(words).not.toContain(key)
    }
  })
})
