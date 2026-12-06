/**
 * A failed repository list is an error, not "no repositories connected".
 *
 * `IssueRadarPage` reads `reposQuery.data?.repos ?? []`, and an empty list opens the
 * first-run onboarding carousel. When `/repos` cannot be read (a 5xx, an expired
 * sign-in, a request that never reaches the backend) and nothing is cached, the
 * page must say the read failed instead of inviting a person with connected
 * repositories to connect their first one. A failed background refetch over a
 * cached list keeps the workspace.
 */
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'

const { reposMock } = vi.hoisted(() => ({ reposMock: vi.fn() }))

vi.mock('./api', () => ({ issueRadarApi: { repos: reposMock } }))
vi.mock('./lib/format', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./lib/format')>()
  return {
    ...actual,
    loadActiveRepo: () => null,
    saveActiveRepo: vi.fn(),
    markAutoSelectFirstIssue: vi.fn(),
    patchUiState: vi.fn(),
  }
})
vi.mock('./context', () => ({
  IssueRadarProvider: ({ active }: { active: Record<string, unknown> }) => (
    <span data-testid="active-identity">{`${active.owner}/${active.repo}`}</span>
  ),
}))
vi.mock('./Workspace', () => ({ default: () => <span /> }))
vi.mock('./components/RefSheet', () => ({ default: () => <span /> }))
vi.mock('./WelcomeCarousel', () => ({ default: () => <span data-testid="welcome" /> }))
vi.mock('./ConnectRepoModal', () => ({ default: () => <span /> }))

const { QueryClient, QueryClientProvider, useQuery } = await import('@tanstack/react-query')
const IssueRadarPage = (await import('./IssueRadarPage')).default

const REPOS_KEY = ['issue-radar', 'repos']
const REPO = {
  owner: 'acme', repo: 'alpha', provider: 'github', host: 'github.com',
  enabled: true, permissions: { admin: false, maintain: false, push: true, triage: true, pull: true },
}

const newClient = () => new QueryClient({ defaultOptions: { queries: { retry: false } } })
const renderPage = () =>
  render(<QueryClientProvider client={newClient()}><IssueRadarPage /></QueryClientProvider>)

beforeEach(() => {
  vi.clearAllMocks()
})

describe('IssueRadarPage when the repository list cannot be read', () => {
  it('shows the failure, not the first-run onboarding, on a 5xx', async () => {
    reposMock.mockRejectedValue(new Error('repos unavailable (503)'))
    renderPage()
    await waitFor(() => expect(screen.getByText(/repos unavailable \(503\)/)).toBeTruthy())
    expect(screen.queryByTestId('welcome')).toBeNull()
    expect(screen.queryByTestId('active-identity')).toBeNull()
  })

  it('shows the failure when the request never reaches the backend', async () => {
    reposMock.mockRejectedValue(new TypeError('Failed to fetch'))
    renderPage()
    await waitFor(() => expect(screen.getByText(/Failed to fetch/)).toBeTruthy())
    expect(screen.queryByTestId('welcome')).toBeNull()
  })

  it('keeps the workspace when a refetch fails over a cached list', async () => {
    const qc = newClient()
    qc.setQueryData(REPOS_KEY, { repos: [REPO] })
    reposMock.mockRejectedValue(new Error('repos unavailable (503)'))
    // A second observer of the same query, notified in the same batch as the page,
    // so the page has rendered the failed state once this probe shows it.
    const FailedProbe = () => {
      const q = useQuery({ queryKey: REPOS_KEY, queryFn: reposMock, enabled: false })
      return q.isError ? <span data-testid="refetch-failed" /> : null
    }
    render(
      <QueryClientProvider client={qc}><IssueRadarPage /><FailedProbe /></QueryClientProvider>,
    )
    await waitFor(() => expect(screen.getByTestId('refetch-failed')).toBeTruthy())
    expect(reposMock).toHaveBeenCalled()
    expect(screen.getByTestId('active-identity').textContent).toBe(`${REPO.owner}/${REPO.repo}`)
    expect(screen.queryByText(/repos unavailable/)).toBeNull()
    expect(screen.queryByTestId('welcome')).toBeNull()
  })

  it('still shows onboarding when the list loads and is empty', async () => {
    reposMock.mockResolvedValue({ repos: [] })
    renderPage()
    await waitFor(() => expect(screen.getByTestId('welcome')).toBeTruthy())
  })

  it('still opens the workspace when the list loads', async () => {
    reposMock.mockResolvedValue({ repos: [REPO] })
    renderPage()
    await waitFor(() => expect(screen.getByTestId('active-identity').textContent).toBe(`${REPO.owner}/${REPO.repo}`))
  })
})
