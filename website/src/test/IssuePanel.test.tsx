import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { IssueSource } from '../types'
import type { PullRequestLink } from '../utils/pullRequestLinks'

const mockApi = vi.hoisted(() => ({ fetchIssueSource: vi.fn() }))
vi.mock('../api/client', () => ({ api: mockApi }))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div>{content}</div>,
}))

import IssuePanel, { issueHandoff, issueStateLabel, labelChipStyle } from '../components/IssuePanel'

const openIssue: IssueSource = {
  provider: 'github',
  url: 'https://github.com/acme/widgets/issues/9',
  number: 9,
  title: 'Crash on empty label list',
  description: '## Steps\nOpen the panel with no labels.',
  state: 'open',
  stateReason: '',
  author: 'octocat',
  createdAt: '2026-07-20T09:00:00Z',
  updatedAt: '2026-07-28T09:00:00Z',
  closedAt: '',
  closedBy: '',
  labels: [
    { name: 'bug', color: 'd73a4a', description: 'Something is broken' },
    { name: 'good first issue', color: 'ffffff', description: '' },
  ],
  assignees: ['hubot', 'monalisa'],
  milestone: { title: 'v2.1', state: 'open', dueOn: '2026-08-01' },
  commentCount: 2,
  locked: false,
  reactions: { total: 3, plus1: 2, minus1: 0, laugh: 0, hooray: 1, confused: 0, heart: 0, rocket: 0, eyes: 0 },
  comments: [
    { id: 'c1', author: 'reporter', body: 'Still happening on main.', createdAt: '2026-07-21T09:00:00Z', url: 'https://github.com/acme/widgets/issues/9#issuecomment-1' },
    { id: 'c2', author: 'maintainer', body: 'Reproduced.', createdAt: '2026-07-22T09:00:00Z', url: '' },
  ],
  linkedChanges: [
    { provider: 'github', url: 'https://github.com/acme/widgets/pull/12', number: 12, title: 'Guard the empty label list', state: 'OPEN' },
  ],
  partialSections: [],
}

const closedIssue: IssueSource = {
  ...openIssue,
  url: 'https://gitlab.com/acme/service/-/issues/4',
  provider: 'gitlab',
  number: 4,
  title: 'Old request',
  state: 'closed',
  stateReason: 'not_planned',
  closedAt: '2026-07-25T09:00:00Z',
  closedBy: 'maintainer',
  labels: [],
  assignees: [],
  milestone: null,
  reactions: null,
  comments: [],
  linkedChanges: [],
}

const links: PullRequestLink[] = [
  { url: openIssue.url, provider: 'github', number: 9, repo: 'widgets', kind: 'issue' },
  { url: closedIssue.url, provider: 'gitlab', number: 4, repo: 'service', kind: 'issue' },
]

function renderPanel(overrides?: { issues?: PullRequestLink[]; onAddToChat?: (t: string) => void }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const onAddToChat = overrides?.onAddToChat ?? vi.fn()
  return {
    onAddToChat,
    ...render(
      <QueryClientProvider client={client}>
        <IssuePanel
          issues={overrides?.issues ?? links}
          selectedUrl={(overrides?.issues ?? links)[0].url}
          onSelect={vi.fn()}
          onAddToChat={onAddToChat}
        />
      </QueryClientProvider>,
    ),
  }
}

describe('IssuePanel', () => {
  beforeEach(() => {
    mockApi.fetchIssueSource.mockReset()
    mockApi.fetchIssueSource.mockImplementation((url: string) =>
      Promise.resolve(url === closedIssue.url ? closedIssue : openIssue))
  })

  it('renders the header facts from the contract payload', async () => {
    renderPanel()
    expect(await screen.findByText('Crash on empty label list')).toBeInTheDocument()
    // Both the source strip chip and the header carry the number.
    expect(screen.getAllByText('#9').length).toBeGreaterThan(0)
    expect(screen.getByText('Open')).toBeInTheDocument()
    expect(screen.getByText('octocat')).toBeInTheDocument()
    // Labels, assignees, milestone, reaction tallies.
    expect(screen.getByText('bug')).toBeInTheDocument()
    expect(screen.getByText('good first issue')).toBeInTheDocument()
    expect(screen.getByText('hubot, monalisa')).toBeInTheDocument()
    expect(screen.getByText('v2.1')).toBeInTheDocument()
    expect(screen.getByText('Thumbs up 2')).toBeInTheDocument()
    expect(screen.getByText('Hooray 1')).toBeInTheDocument()
    // Zero-count reactions are dropped rather than rendered as "0".
    expect(screen.queryByText(/^Heart /)).toBeNull()
  })

  it('prefixes # onto the bare label colour and picks a readable foreground', async () => {
    renderPanel()
    const dark = await screen.findByText('bug')
    expect(dark).toHaveStyle({ background: '#d73a4a' })
    const light = screen.getByText('good first issue')
    expect(light).toHaveStyle({ background: '#ffffff' })
    // Auto-contrast: white background must not get white text.
    expect(labelChipStyle('ffffff').color).toBe('#1c1c1c')
    expect(labelChipStyle('d73a4a').color).toBe('#ffffff')
    // A malformed colour degrades to theme tokens instead of an invisible chip.
    expect(labelChipStyle('nothex').background).toBe('var(--bg-hover)')
    expect(labelChipStyle('').background).toBe('var(--bg-hover)')
  })

  it('shows description, comments, and linked changes across its tabs', async () => {
    renderPanel()
    // Description is the default tab.
    expect(await screen.findByText(/Open the panel with no labels/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('tab', { name: /Comments/ }))
    expect(screen.getByText('Still happening on main.')).toBeInTheDocument()
    expect(screen.getByText('Reproduced.')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('tab', { name: /Linked/ }))
    expect(screen.getByText('Guard the empty label list')).toBeInTheDocument()
    expect(screen.getByText('#12')).toBeInTheDocument()
    // #8487: the linked change's `state` ('OPEN') renders through the catalog
    // ("Open"), not the raw wire value CSS-capitalized. The header state and
    // this linked-change state both read "Open", so there are now two.
    expect(screen.getAllByText('Open').length).toBeGreaterThanOrEqual(2)
  })

  // #8487: a linked change's lifecycle `state` used to print the raw wire value
  // lowercased with a CSS `capitalize`. A mapped lifecycle value now renders
  // from the catalog (casing from the catalog, no `capitalize`); an unmapped
  // provider-specific state (e.g. a Jira workflow state) is untranslated by
  // design and KEEPS its `capitalize`, so it does not read all-lowercase next
  // to the catalog-cased siblings.
  it('renders a mapped state from the catalog and keeps capitalize on the unmapped raw fallback', async () => {
    const jiraLinked: IssueSource = {
      ...openIssue,
      linkedChanges: [
        // A mapped lifecycle value.
        { provider: 'github', url: 'https://github.com/acme/widgets/pull/13', number: 13, title: 'Merged change', state: 'MERGED' },
        // An unmapped Jira workflow state.
        { provider: 'jira', url: 'https://jira.example/browse/PROJ-1', number: 1, title: 'Jira ticket', state: 'In Review', issueKey: 'PROJ-1' },
      ],
    }
    mockApi.fetchIssueSource.mockImplementation(() => Promise.resolve(jiraLinked))
    renderPanel()
    await screen.findByText('Crash on empty label list')

    fireEvent.click(screen.getByRole('tab', { name: /Linked/ }))
    // Mapped: catalog label, casing from the catalog — no `capitalize`.
    const mapped = screen.getByText('Merged')
    expect(mapped).toBeInTheDocument()
    expect(mapped.className).not.toContain('capitalize')
    // Unmapped: the raw value (lowercased text node), but `capitalize` restored
    // so it renders "In Review", not "in review", beside the mapped siblings.
    const raw = screen.getByText('in review')
    expect(raw).toBeInTheDocument()
    expect(raw.className).toContain('capitalize')
  })

  it('lists Jira custom fields on a Fields tab by display name, with the id to copy', async () => {
    const withFields: IssueSource = {
      ...openIssue,
      customFields: [
        { id: 'customfield_10050', name: 'Acceptance Criteria', value: 'The panel lists it.' },
        { id: 'customfield_10016', name: 'Story Points', value: '3' },
      ],
    }
    mockApi.fetchIssueSource.mockImplementation(() => Promise.resolve(withFields))
    renderPanel()
    await screen.findByText('Crash on empty label list')

    const tab = screen.getByRole('tab', { name: /Fields/ })
    expect(tab).toHaveTextContent('2')
    fireEvent.click(tab)
    expect(screen.getByText('Acceptance Criteria')).toBeInTheDocument()
    expect(screen.getByText('customfield_10050')).toHaveAttribute('translate', 'no')
    expect(screen.getByText('The panel lists it.')).toBeInTheDocument()
    expect(screen.getByText('Story Points')).toBeInTheDocument()
  })

  it('hides the Fields tab when the issue has no custom fields', async () => {
    renderPanel()
    await screen.findByText('Crash on empty label list')
    expect(screen.queryByRole('tab', { name: /Fields/ })).toBeNull()
  })

  it('hides the Linked tab when the provider reported no linked changes', async () => {
    renderPanel({ issues: [links[1]] })
    expect(await screen.findByText('Old request')).toBeInTheDocument()
    expect(screen.queryByRole('tab', { name: /Linked/ })).toBeNull()
  })

  it('names the close reason for a closed issue', async () => {
    renderPanel({ issues: [links[1]] })
    expect(await screen.findByText('Closed as not planned')).toBeInTheDocument()
    expect(issueStateLabel({ ...closedIssue, stateReason: 'completed' })).toBe('Closed as completed')
    // GitLab reports no reason, so the badge falls back to the plain state.
    expect(issueStateLabel({ ...closedIssue, stateReason: '' })).toBe('Closed')
    expect(issueStateLabel(openIssue)).toBe('Open')
  })

  it('renders empty states for a payload with no description or comments', async () => {
    mockApi.fetchIssueSource.mockResolvedValue({ ...closedIssue, description: '' })
    renderPanel({ issues: [links[1]] })
    expect(await screen.findByText('No description was provided.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: /Comments/ }))
    expect(screen.getByText('No comments were returned.')).toBeInTheDocument()
  })

  it('surfaces a provider failure with a retry, not a blank panel', async () => {
    mockApi.fetchIssueSource.mockRejectedValue(new Error('glab: 404 project not found'))
    renderPanel({ issues: [links[0]] })
    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(screen.getByText('Could not load this issue')).toBeInTheDocument()
    expect(screen.getByText(/404 project not found/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument()
  })

  it('offers the requested issue page from the load-failure card', async () => {
    mockApi.fetchIssueSource.mockRejectedValue(new Error('gh: 503 upstream unavailable'))
    renderPanel({ issues: [links[0]] })
    await screen.findByTestId('issue-panel-load-error')
    const open = screen.getAllByRole('link', { name: 'Open issue' })
    expect(open).toHaveLength(1)
    expect(open[0]).toHaveAttribute('href', openIssue.url)
    expect(open[0]).toHaveAttribute('target', '_blank')
    expect(open[0]).toHaveAttribute('rel', 'noopener noreferrer')
  })

  it('draws no issue link on the failure card for a URL the sanitizer refuses', async () => {
    mockApi.fetchIssueSource.mockRejectedValue(new Error('gh: 503 upstream unavailable'))
    renderPanel({ issues: [{ ...links[0], url: 'javascript:alert(1)' }] })
    await screen.findByTestId('issue-panel-load-error')
    expect(screen.queryByRole('link', { name: 'Open issue' })).toBeNull()
  })

  it('shows a failed section read through ErrorNotice, not only the partial banner', async () => {
    mockApi.fetchIssueSource.mockResolvedValue({
      ...openIssue,
      partialSections: ['comments'],
      failedSections: ['comments'],
    })
    renderPanel({ issues: [links[0]] })
    const failure = await screen.findByTestId('issue-panel-failed-sections')
    expect(failure).toHaveAttribute('role', 'alert')
    expect(failure).toHaveTextContent("Couldn't load comments for this issue")
    expect(failure).toHaveTextContent('Ask the agent')
    expect(screen.queryByText(/Provider results may be partial/)).toBeNull()
  })

  it('turns an authentication failure into the CLI login instruction', async () => {
    mockApi.fetchIssueSource.mockRejectedValue(new Error('not logged in; run `gh auth login`'))
    renderPanel({ issues: [links[0]] })
    expect(await screen.findByText('GitHub CLI login required')).toBeInTheDocument()
    expect(screen.getByText('gh auth login')).toBeInTheDocument()
  })

  it('carries an Enterprise host-scoped login command inside the notice, labelled GitHub', async () => {
    mockApi.fetchIssueSource.mockRejectedValue(new Error(JSON.stringify({
      error: 'gh: not logged in. Run `gh auth login --hostname ghe.example.com`, then retry.',
      code: 'provider_error',
      loginCommand: 'gh auth login --hostname ghe.example.com',
    })))
    renderPanel({ issues: [links[0]] })
    const notice = await screen.findByTestId('issue-panel-load-error')
    expect(notice).toHaveTextContent('GitHub CLI login required')
    expect(notice.querySelector('code')?.textContent).toBe('gh auth login --hostname ghe.example.com')
  })

  it('refreshes only on demand, passing the force flag', async () => {
    renderPanel({ issues: [links[0]] })
    await screen.findByText('Crash on empty label list')
    expect(mockApi.fetchIssueSource).toHaveBeenCalledTimes(1)
    expect(mockApi.fetchIssueSource).toHaveBeenLastCalledWith(openIssue.url, false)
    fireEvent.click(screen.getByRole('button', { name: 'Refresh issue' }))
    await waitFor(() => expect(mockApi.fetchIssueSource).toHaveBeenCalledTimes(2))
    expect(mockApi.fetchIssueSource).toHaveBeenLastCalledWith(openIssue.url, true)
  })

  it('keeps keyboard focus on Refresh while it runs, and ignores a second press', async () => {
    // A native `disabled` takes the focused button out of the tab order, so a
    // keyboard press dropped focus to the page for the whole refresh.
    renderPanel({ issues: [links[0]] })
    await screen.findByText('Crash on empty label list')
    let release: (value: typeof openIssue) => void = () => {}
    mockApi.fetchIssueSource.mockImplementationOnce(
      () => new Promise(resolve => { release = resolve }),
    )

    const button = screen.getByRole('button', { name: 'Refresh issue' })
    button.focus()
    fireEvent.click(button)
    await screen.findByRole('button', { name: 'Refreshing issue' })
    expect(button).toHaveAttribute('aria-disabled', 'true')
    expect(button).not.toBeDisabled()
    expect(button).toHaveFocus()

    fireEvent.click(button)
    expect(mockApi.fetchIssueSource).toHaveBeenCalledTimes(2)

    release(openIssue)
    await screen.findByRole('button', { name: 'Refresh issue' })
    expect(button).not.toHaveAttribute('aria-disabled')
    expect(button).toHaveFocus()
  })

  it('renders the source strip only when the session has more than one issue', async () => {
    const single = renderPanel({ issues: [links[0]] })
    await screen.findByText('Crash on empty label list')
    expect(screen.queryByRole('tablist', { name: 'Issues' })).toBeNull()
    single.unmount()

    renderPanel()
    await screen.findByText('Crash on empty label list')
    const strip = screen.getByRole('tablist', { name: 'Issues' })
    expect(strip).toBeInTheDocument()
    expect(strip.querySelectorAll('[role="tab"]')).toHaveLength(2)
  })

  it('hands the issue off to the chat composer', async () => {
    const onAddToChat = vi.fn()
    renderPanel({ issues: [links[0]], onAddToChat })
    await screen.findByText('Crash on empty label list')
    fireEvent.click(screen.getAllByRole('button', { name: 'Add to chat' })[0])
    expect(onAddToChat).toHaveBeenCalledTimes(1)
    const text = onAddToChat.mock.calls[0][0] as string
    expect(text).toContain('#9')
    expect(text).toContain('Crash on empty label list')
    expect(text).toContain(openIssue.url)
  })

  it('builds a handoff that names the state, labels, and url', () => {
    const text = issueHandoff(openIssue)
    expect(text).toContain('- State: Open')
    expect(text).toContain('- Labels: bug, good first issue')
    expect(text).toContain('- Reported by: octocat')
    expect(text).toContain(`- Issue: ${openIssue.url}`)
  })

  it('qualifies source tabs with their project when two projects share a number', async () => {
    // Issue numbers are only unique per project: group-a/svc#1 and
    // group-b/svc#1 would render two identical `#1` tabs. The qualifier
    // prefixes each with its project path, same as the Changes panel.
    renderPanel({
      issues: [
        { url: 'https://gitlab.com/group-a/svc/-/issues/1', provider: 'gitlab', number: 1, repo: 'svc', kind: 'issue' },
        { url: 'https://gitlab.com/group-b/svc/-/issues/1', provider: 'gitlab', number: 1, repo: 'svc', kind: 'issue' },
      ],
    })

    expect(await screen.findByRole('tab', { name: /group-a\/svc #1/i })).toBeInTheDocument()
    expect(screen.getByRole('tab', { name: /group-b\/svc #1/i })).toBeInTheDocument()
  })

  it('keeps bare numbers on a single-project issue strip', async () => {
    renderPanel({
      issues: [
        { url: 'https://gitlab.com/group-a/svc/-/issues/1', provider: 'gitlab', number: 1, repo: 'svc', kind: 'issue' },
        { url: 'https://gitlab.com/group-a/svc/-/issues/2', provider: 'gitlab', number: 2, repo: 'svc', kind: 'issue' },
      ],
    })

    const tabs = await screen.findAllByRole('tab')
    for (const tab of tabs) expect(tab.textContent ?? '').not.toContain('group-a/svc')
  })

  it('clamps the cached-refresh notice to one line so it cannot push Retry out of the compact row', async () => {
    renderPanel({ issues: [links[0]] })
    await screen.findByText('Crash on empty label list')

    mockApi.fetchIssueSource.mockRejectedValue(new Error('gh: 503 upstream unavailable'))
    fireEvent.click(screen.getByRole('button', { name: 'Refresh issue' }))

    const notice = await screen.findByTestId('issue-panel-refresh-error')
    const msg = within(notice).getByText(/showing the last loaded version/)
    expect(msg).toHaveClass('line-clamp-1')
    // `truncate` would be inert on the inline-flex root, and its nowrap inherits
    // down and cancels the wrap the message declares for itself.
    expect(notice.className).not.toMatch(/truncate|whitespace-nowrap/)
    // Localised: the longest catalogs wrap this label onto a second line.
    const retry = screen.getByRole('button', { name: 'Retry' })
    expect(retry).toHaveClass('shrink-0', 'whitespace-nowrap')
  })
})

// Both rails follow the shared Tablist keyboard model: one Tab stop per rail
// (the selected tab), and the arrow keys, Home and End move between tabs.
describe('IssuePanel tab keyboard', () => {
  beforeEach(() => {
    mockApi.fetchIssueSource.mockReset()
    mockApi.fetchIssueSource.mockImplementation((url: string) =>
      Promise.resolve(url === closedIssue.url ? closedIssue : openIssue))
  })

  const tabStops = (tabs: HTMLElement[]) => tabs.filter(t => t.getAttribute('tabindex') === '0')

  it('keeps the section rail to one Tab stop and moves with the arrows', async () => {
    renderPanel()
    await screen.findByText(/Open the panel with no labels/)
    const rail = screen.getByRole('tablist', { name: 'Issue sections' })
    const tabs = within(rail).getAllByRole('tab')
    expect(tabStops(tabs)).toEqual([tabs[0]])

    fireEvent.keyDown(tabs[0], { key: 'ArrowRight' })
    expect(screen.getByText('Still happening on main.')).toBeInTheDocument()
    const comments = within(rail).getByRole('tab', { name: /Comments/ })
    expect(comments).toHaveFocus()
    expect(comments).toHaveAttribute('aria-selected', 'true')
    expect(tabStops(within(rail).getAllByRole('tab'))).toEqual([comments])

    fireEvent.keyDown(comments, { key: 'End' })
    expect(within(rail).getByRole('tab', { name: /Linked/ })).toHaveFocus()
    fireEvent.keyDown(within(rail).getByRole('tab', { name: /Linked/ }), { key: 'ArrowRight' })
    expect(within(rail).getByRole('tab', { name: /Description/ })).toHaveFocus()
  })

  it('keeps the issue strip to one Tab stop and selects with the arrows', async () => {
    const onSelect = vi.fn()
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}>
        <IssuePanel issues={links} selectedUrl={links[0].url} onSelect={onSelect} onAddToChat={vi.fn()} />
      </QueryClientProvider>,
    )
    await screen.findByText('Crash on empty label list')
    const strip = screen.getByRole('tablist', { name: 'Issues' })
    const tabs = within(strip).getAllByRole('tab')
    expect(tabStops(tabs)).toEqual([tabs[0]])

    fireEvent.keyDown(tabs[0], { key: 'ArrowLeft' })
    expect(onSelect).toHaveBeenCalledWith(links[1].url)
    expect(tabs[1]).toHaveFocus()
  })
})
