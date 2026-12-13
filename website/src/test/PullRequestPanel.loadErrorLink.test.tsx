/**
 * #45553: a failed provider read must still offer the review's own page. The
 * panel draws the same "Open pull request" link as its loaded header, built
 * from the URL it was asked to load and sanitized the same way.
 *
 * The real panel and the real API client run against MSW, so the failure is a
 * gateway answer, not a mocked rejection.
 */
import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { http, HttpResponse } from 'msw'
import { server } from '../../integration/mocks/server'
import type { PullRequestSource } from '../types'
import type { PullRequestLink } from '../utils/pullRequestLinks'
import PullRequestPanel from '../components/PullRequestPanel'

const GITHUB_URL = 'https://github.com/acme/widgets/pull/12'
const GITLAB_URL = 'https://gitlab.com/acme/service/-/merge_requests/7'
const LINK_NAME = 'Open pull request'

const loaded: PullRequestSource = {
  provider: 'github',
  url: GITHUB_URL,
  number: 12,
  title: 'Add source tabs',
  description: '',
  state: 'OPEN',
  draft: false,
  mergedAt: '',
  updatedAt: '2026-07-13T12:00:00Z',
  headBranch: 'feature/source-tabs',
  baseBranch: 'main',
  headSha: 'abcdef123456',
  author: 'octocat',
  additions: 1,
  deletions: 1,
  changedFiles: 0,
  files: [],
  commits: [],
  checks: [],
  comments: [],
}

type SourceAnswer = () => Response | Promise<Response>

function serveSource(answer: SourceAnswer) {
  server.use(
    http.post('/api/source/pull-request', answer),
    http.post('/api/source/pull-request/checks', () => HttpResponse.json({ checks: [] })),
    http.post('/api/source/pull-request/status', () => HttpResponse.json({ statuses: {} })),
  )
}

const unavailable: SourceAnswer = () => HttpResponse.json(
  { error: 'This draft can only be listed by its author.', code: 'provider_error' },
  { status: 503 },
)

function renderPanel(source: PullRequestLink) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <PullRequestPanel sources={[source]} selectedUrl={source.url} onSelect={() => {}} />
    </QueryClientProvider>,
  )
}

const githubLink: PullRequestLink = { url: GITHUB_URL, provider: 'github', number: 12, repo: 'widgets' }

describe('PullRequestPanel load failure offers the review page (#45553)', () => {
  it('draws one link to the requested review when the read fails', async () => {
    serveSource(unavailable)
    renderPanel(githubLink)

    const card = await screen.findByTestId('pull-request-panel-load-error')
    expect(card).toHaveTextContent('Could not load this pull request')
    expect(card).toHaveTextContent('This draft can only be listed by its author.')
    expect(card).toHaveTextContent('Ask the agent')
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()

    const links = screen.getAllByRole('link', { name: LINK_NAME })
    expect(links).toHaveLength(1)
    expect(links[0]).toHaveAttribute('href', GITHUB_URL)
    expect(links[0]).toHaveAttribute('target', '_blank')
    expect(links[0]).toHaveAttribute('rel', 'noopener noreferrer')
  })

  it('gives the failed link the same href, target and rel as the loaded header link', async () => {
    serveSource(() => HttpResponse.json(loaded))
    const loadedView = renderPanel(githubLink)
    await screen.findByText('Add source tabs')
    const header = screen.getAllByRole('link', { name: LINK_NAME })
    expect(header).toHaveLength(1)
    const expected = ['href', 'target', 'rel'].map(name => header[0].getAttribute(name))
    loadedView.unmount()

    serveSource(unavailable)
    renderPanel(githubLink)
    await screen.findByTestId('pull-request-panel-load-error')
    const failed = screen.getByRole('link', { name: LINK_NAME })
    expect(['href', 'target', 'rel'].map(name => failed.getAttribute(name))).toEqual(expected)
  })

  it('serves a GitLab merge request the same way', async () => {
    serveSource(unavailable)
    renderPanel({ url: GITLAB_URL, provider: 'gitlab', number: 7, repo: 'service' })
    await screen.findByTestId('pull-request-panel-load-error')
    expect(screen.getByRole('link', { name: LINK_NAME })).toHaveAttribute('href', GITLAB_URL)
  })

  it('keeps a query and a fragment in the link', async () => {
    const url = `${GITHUB_URL}/files?w=1#diff-abc`
    serveSource(unavailable)
    renderPanel({ ...githubLink, url })
    await screen.findByTestId('pull-request-panel-load-error')
    expect(screen.getByRole('link', { name: LINK_NAME })).toHaveAttribute('href', url)
  })

  it('draws no link for a URL the sanitizer refuses', async () => {
    serveSource(unavailable)
    renderPanel({ ...githubLink, url: 'javascript:alert(1)' })
    await screen.findByTestId('pull-request-panel-load-error')
    expect(screen.queryByRole('link', { name: LINK_NAME })).not.toBeInTheDocument()
  })

  it('draws no link while the first read is still loading', async () => {
    let release: () => void = () => {}
    const released = new Promise<void>(resolve => { release = resolve })
    serveSource(async () => {
      await released
      return HttpResponse.json(loaded)
    })
    renderPanel(githubLink)
    expect(await screen.findByText('Loading source provider', { exact: false })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: LINK_NAME })).not.toBeInTheDocument()
    release()
    await screen.findByText('Add source tabs')
  })

  it('keeps exactly one link when a refresh fails after a successful load', async () => {
    let fail = false
    serveSource(() => (fail ? unavailable() : HttpResponse.json(loaded)))
    renderPanel(githubLink)
    await screen.findByText('Add source tabs')

    fail = true
    fireEvent.click(screen.getByRole('button', { name: 'Refresh pull request' }))
    await screen.findByText("Couldn't refresh", { exact: false })
    expect(screen.queryByTestId('pull-request-panel-load-error')).not.toBeInTheDocument()
    const links = screen.getAllByRole('link', { name: LINK_NAME })
    expect(links).toHaveLength(1)
    expect(links[0]).toHaveAttribute('href', GITHUB_URL)
  })

  it('offers the link beside a login command or a secret name too', async () => {
    serveSource(() => HttpResponse.json(
      { error: 'gh: not logged in.', code: 'provider_error', loginCommand: 'gh auth login --hostname ghe.example.com' },
      { status: 401 },
    ))
    const login = renderPanel(githubLink)
    const loginCard = await screen.findByTestId('pull-request-panel-load-error')
    expect(within(loginCard).getByText('gh auth login --hostname ghe.example.com')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: LINK_NAME })).toHaveAttribute('href', GITHUB_URL)
    login.unmount()

    serveSource(() => HttpResponse.json(
      { error: 'The token for this host is missing.', code: 'provider_error', secretName: 'BITBUCKET_SERVER_TOKEN' },
      { status: 403 },
    ))
    renderPanel(githubLink)
    await waitFor(() => expect(screen.getByTestId('pull-request-panel-load-error')).toHaveTextContent('BITBUCKET_SERVER_TOKEN'))
    expect(screen.getByRole('link', { name: LINK_NAME })).toHaveAttribute('href', GITHUB_URL)
  })
})
