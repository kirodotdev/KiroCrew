/**
 * AppDetailPage: the owner picks which waiting Connection tools to approve.
 *
 * Each waiting tool has its own checkbox, unticked at first. The button sends only the
 * ticked ones and is off while none is; the others stay in the banner and can be
 * approved later from the same place. A tool waiting alone has no checkbox and the button
 * names it only while the app holds no approval of any kind: once it holds one (a Kiro
 * operation, an api entry, a tool under any sign-in), a tool left out keeps its checkbox,
 * across a reload too. Other permissions in the banner are approved as before.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react'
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

const READ = 'atlassian/getJiraIssue'
const WRITE = 'atlassian/createJiraIssue'
const SEARCH = 'notion/search'
const GRANTS = { atlassian: 'g-atl', notion: 'g-notion' }

// As the gateway sends it: the stored set lists a family only once it holds an entry.
const calls = (approved: string[], staged: string[], grants: Record<string, string | null> = GRANTS) =>
  ({
    connectionCallsGrant: { approved, staged, grants },
    approvedGrants: { api: [], events: [], ...(approved.length ? { connectionCalls: approved } : {}) },
  })

async function show(grants: Record<string, unknown>) {
  getApp.mockResolvedValue(installedApp(grants))
  renderDetail()
  await screen.findByTestId('app-icon')
}

const box = (name: string) => screen.getByRole<HTMLInputElement>('checkbox', { name })
const approve = () => screen.getByRole<HTMLButtonElement>('button', { name: /^Approve / })

describe('AppDetailPage — choosing Connection tools', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    enableApp.mockResolvedValue({ ok: true })
  })

  it('starts with nothing ticked and nothing to approve', async () => {
    await show(calls([], [READ, WRITE, SEARCH]))
    const group = screen.getByRole('group', { name: /^Connection tools:/ })
    expect(group.getAttribute('aria-describedby')).toBeTruthy()
    expect(screen.getAllByRole<HTMLInputElement>('checkbox').map(c => c.checked)).toEqual([false, false, false])
    expect(approve().textContent).toBe('Approve selected tools')
    expect(approve().disabled).toBe(true)
    fireEvent.click(box('Atlassian · getJiraIssue'))
    expect(approve().disabled).toBe(false)
    fireEvent.click(box('Atlassian · getJiraIssue'))
    expect(approve().disabled).toBe(true)
  })

  it('approves only the ticked tools, says so, and offers the rest in the same place', async () => {
    await show(calls([], [READ, WRITE, SEARCH]))
    fireEvent.click(box('Atlassian · getJiraIssue'))
    getApp.mockResolvedValue(installedApp(calls([READ], [WRITE, SEARCH])))
    fireEvent.click(approve())
    await screen.findByText('Approved: Atlassian · getJiraIssue. The app can use them now.')
    expect(enableApp.mock.calls[0][2]).toMatchObject({ connectionCalls: [READ] })
    // Only the ticked tool's sign-in is sent.
    expect(enableApp.mock.calls[0][4]).toEqual({ atlassian: 'g-atl' })
    // The banner does not call the tools left out new, and starts again with none ticked.
    expect(screen.queryByText(/asks for new permissions/)).toBeNull()
    expect(box('Atlassian · createJiraIssue').checked).toBe(false)
    expect(approve().disabled).toBe(true)
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('group', { name: /^Connection tools:/ })))

    fireEvent.click(box('Notion · search'))
    getApp.mockResolvedValue(installedApp(calls([READ, SEARCH], [WRITE])))
    fireEvent.click(approve())
    await waitFor(() => expect(enableApp).toHaveBeenCalledTimes(2))
    expect(enableApp.mock.calls[1][2]).toMatchObject({ connectionCalls: [SEARCH] })
    expect(enableApp.mock.calls[1][4]).toEqual({ notion: 'g-notion' })
    // The one left out keeps its checkbox, unticked, and never becomes the button.
    await waitFor(() => expect(screen.getAllByRole('checkbox')).toEqual([box('Atlassian · createJiraIssue')]))
    expect(box('Atlassian · createJiraIssue').checked).toBe(false)
    expect(approve().textContent).toBe('Approve selected tools')
    expect(approve().disabled).toBe(true)
  })

  it('names the only tool of the app on the button, with no checkbox', async () => {
    await show(calls([], [READ]))
    expect(approve().textContent).toBe('Approve Atlassian · getJiraIssue')
    expect(approve().disabled).toBe(false)
    expect(screen.queryByRole('checkbox')).toBeNull()
  })

  it('starts unticked again when an approved tool waits again under the same sign-in', async () => {
    await show(calls([], [READ, WRITE]))
    fireEvent.click(box('Atlassian · getJiraIssue'))
    // The page reads the app again and the tool is held once more.
    fireEvent.click(approve())
    await screen.findByText(/^Approved: /)
    await waitFor(() => expect(getApp).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(box('Atlassian · getJiraIssue').checked).toBe(false))
  })

  it('unticks a tool whose sign-in changed', async () => {
    await show(calls([], [READ, SEARCH]))
    fireEvent.click(box('Atlassian · getJiraIssue'))
    enableApp.mockRejectedValue(new Error('The sign-in for this Connection changed.'))
    getApp.mockResolvedValue(installedApp(calls([], [READ, SEARCH], { ...GRANTS, atlassian: 'g-new' })))
    fireEvent.click(approve())
    await screen.findByText(/The sign-in for this Connection changed/)
    expect(box('Atlassian · getJiraIssue').checked).toBe(false)
    expect(approve().disabled).toBe(true)
    await waitFor(() => expect(document.activeElement).toBe(screen.getByRole('group', { name: /^Connection tools:/ })))
  })

  it('keeps the ticks when an approval fails for another reason', async () => {
    await show(calls([], [READ, SEARCH]))
    fireEvent.click(box('Notion · search'))
    enableApp.mockRejectedValue(new Error('the change was not saved; try again'))
    fireEvent.click(approve())
    await screen.findByText(/the change was not saved/)
    expect(box('Notion · search').checked).toBe(true)
  })

  it('leaves other permissions as they are: they need no tick, and a tool beside them does', async () => {
    await show({ ...calls([], [READ]), kiroOperationsGrant: { approved: [], staged: ['ListSpaces'] } })
    expect(box('Atlassian · getJiraIssue').checked).toBe(false)
    expect(approve().textContent).toBe('Approve these permissions')
    expect(approve().disabled).toBe(false)
    getApp.mockResolvedValue(installedApp({ ...calls([], [READ]), kiroOperationsGrant: { approved: ['ListSpaces'], staged: [] } }))
    fireEvent.click(approve())
    await screen.findByText('Approved: ListSpaces. The app can use them now.')
    expect(enableApp.mock.calls[0][2]).toMatchObject({ kiroOperations: ['ListSpaces'] })
    expect(enableApp.mock.calls[0][2]).not.toHaveProperty('connectionCalls')
  })

  it('keeps the checkbox after a reload when the owner approved something else and left the tool out', async () => {
    await show({ ...calls([], [READ]), kiroOperationsGrant: { approved: [], staged: ['ListSpaces'] } })
    const after = installedApp({
      ...calls([], [READ]),
      kiroOperationsGrant: { approved: ['ListSpaces'], staged: [] },
      approvedGrants: { api: [], events: [], kiroOperations: ['ListSpaces'] },
    })
    getApp.mockResolvedValue(after)
    fireEvent.click(approve())
    await screen.findByText('Approved: ListSpaces. The app can use them now.')
    // A real reload: the page is gone and reads the stored row afresh.
    cleanup()
    renderDetail()
    await screen.findByTestId('app-icon')
    await waitFor(() => expect(screen.getAllByRole('checkbox')).toEqual([box('Atlassian · getJiraIssue')]))
    expect(box('Atlassian · getJiraIssue').checked).toBe(false)
    expect(approve().textContent).toBe('Approve selected tools')
    expect(approve().disabled).toBe(true)
    expect(enableApp.mock.calls.some(c => 'connectionCalls' in (c[2] ?? {}))).toBe(false)
    fireEvent.click(box('Atlassian · getJiraIssue'))
    fireEvent.click(approve())
    await waitFor(() => expect(enableApp).toHaveBeenCalledTimes(2))
    expect(enableApp.mock.calls[1][2]).toMatchObject({ connectionCalls: [READ] })
  })

  it.each([
    ['an approved Kiro operation', { kiroOperations: ['ListSpaces'] }],
    ['an approved api entry', { api: ['GET /api/sessions'] }],
    ['approved hosts', { hosts: ['api.example.test'] }],
    ['an approved Slack permission', { slack: ['chat:write'] }],
    ['a tool approved under an older sign-in', { connectionCalls: [READ] }],
    ['a tool approved on another Connection that is now signed out', { connectionCalls: [SEARCH] }],
  ])('keeps the checkbox on a lone waiting tool when the app holds %s', async (_what, held) => {
    const grants = { atlassian: 'g-atl', notion: null }
    await show({ ...calls([], [READ], grants), approvedGrants: { api: [], events: [], ...held } })
    expect(box('Atlassian · getJiraIssue').checked).toBe(false)
    expect(approve().textContent).toBe('Approve selected tools')
    expect(approve().disabled).toBe(true)
  })

  it('offers no choice while the app is off', async () => {
    getApp.mockResolvedValue({ ...installedApp(calls([], [READ, WRITE])), enabled: false })
    renderDetail()
    await screen.findByTestId('staged-connection-calls')
    expect(screen.queryByRole('checkbox')).toBeNull()
    expect(screen.queryByRole('button', { name: /^Approve / })).toBeNull()
  })
})
