/**
 * The Overview reports OPEN issues, whatever the issue list was last filtered to.
 *
 * The shared context's `issues` follows the list's Open/Closed filter, and that
 * filter is persisted. After a person looks at Closed issues and opens the
 * Overview, its tiles, the needs-attention cards and the label and age charts were
 * computed over the CLOSED list. The Tagging dashboard and repository settings
 * already read the open list on their own for the same reason.
 *
 * The context stand-in serves what the real one would for each filter: under
 * Closed its `issues`, `countByLabel`, `sortedRepoLabels`, refresh and error all
 * describe the closed list, so a view that falls back to any of them fails here.
 * The open list itself comes from `issueRadarApi.issues`, the call the view makes.
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { Issue, IssuesResponse, LabelsResponse } from '../api'
import { REFRESH_DEFAULTS } from '../lib/format'
import { repoScopeKey } from '../lib/links'
import OverviewView from './OverviewView'

const ctx = vi.hoisted(() => ({ value: {} as Record<string, unknown> }))
vi.mock('../context', () => ({ useIssueRadar: () => ctx.value }))

const api = vi.hoisted(() => ({
  issues: vi.fn<(ref: unknown, opts?: { state?: string; refresh?: boolean }) => Promise<IssuesResponse>>(),
  labels: vi.fn<(ref: unknown, opts?: { refresh?: boolean }) => Promise<LabelsResponse>>(),
}))
vi.mock('../api', () => ({ issueRadarApi: api }))

const NOW = Date.parse('2026-03-01T12:00:00Z')
const DAY = 86400000
const issue = (number: number, title: string, labels: string[]) =>
  ({
    number, title, author: 'someone', comments: 0, thumbs_up: 0, assignees: [], labels,
    author_association: 'MEMBER',
    created_at: new Date(NOW - 2 * DAY).toISOString(), updated_at: new Date(NOW - 2 * DAY).toISOString(),
  }) as unknown as Issue

const OPEN = [issue(1, 'Open one', ['bug']), issue(2, 'Open two', []), issue(3, 'Open three', [])]
const CLOSED = [issue(91, 'Closed one', ['bug']), issue(92, 'Closed two', ['bug']),
  issue(93, 'Closed three', ['bug']), issue(94, 'Closed four', []), issue(95, 'Closed five', [])]
const LABELS = [{ name: 'bug', color: 'd73a4a' }]
const ACTIVE = { owner: 'acme', repo: 'widgets', provider: 'github' as const }
const openKey = (ref: typeof ACTIVE) => ['issue-radar', 'issues', repoScopeKey(ref), 'open']
const CLOSED_LIST_ERROR = 'closed list failed'

const labelCount = (list: Issue[], name: string) => list.filter((i) => i.labels.includes(name)).length
const fn = (name: string) => ctx.value[name] as ReturnType<typeof vi.fn>

function setContext(stateFilter: 'open' | 'closed') {
  const shown = stateFilter === 'open' ? OPEN : CLOSED
  ctx.value = {
    issues: shown,
    stateFilter,
    setStateFilter: vi.fn(),
    repoLabels: LABELS,
    sortedRepoLabels: LABELS,
    countByLabel: new Map([['bug', labelCount(shown, 'bug')]]),
    refreshPrefs: REFRESH_DEFAULTS,
    me: 'octocat',
    openIssues: vi.fn(),
    setSelectedIssue: vi.fn(),
    toggleLabel: vi.fn(),
    toggleAssignedToMe: vi.fn(),
    refresh: vi.fn(),
    assignedToMe: false,
    refreshing: false,
    issuesLoading: false,
    issuesError: stateFilter === 'closed' ? new Error(CLOSED_LIST_ERROR) : null,
    needsTriage: () => true,
    isGoodFirstIssue: () => false,
    active: ACTIVE,
  }
}

let qc: QueryClient
function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

const openTile = () => screen.getByText('Open issues').previousElementSibling as HTMLElement
const panelOf = (title: string) => within(screen.getByText(title).closest('section') as HTMLElement)
const showsOpenCount = () => waitFor(() => expect(openTile()).toHaveTextContent(String(OPEN.length)))
// Every shortcut from the Overview into the issue list.
const shortcuts: [string, () => void][] = [
  ['a tile', () => fireEvent.click(screen.getByText('Open issues'))],
  ['a needs-attention card', () => fireEvent.click(panelOf('Needs attention').getByText(OPEN[0].title))],
  ['a recently updated row', () => fireEvent.click(panelOf('Recently updated').getByText(OPEN[0].title))],
  ['a label', () => fireEvent.click(panelOf('Label distribution').getByText('bug'))],
  ['Assigned to you', () => fireEvent.click(screen.getByText('Assigned to you'))],
]

beforeEach(() => {
  vi.setSystemTime(NOW)
  qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  api.issues.mockReset().mockResolvedValue({ issues: OPEN } as IssuesResponse)
  api.labels.mockReset().mockResolvedValue({ labels: LABELS } as LabelsResponse)
})

afterEach(() => {
  vi.useRealTimers()
})

describe('OverviewView with the issue list filtered to Closed', () => {
  it('reports the open issues, not the closed ones, and leaves the filter alone', async () => {
    setContext('closed')
    render(<OverviewView />, { wrapper })

    await showsOpenCount()
    expect(api.issues).toHaveBeenCalledWith(ACTIVE, expect.objectContaining({ state: 'open' }))
    expect(screen.queryByText('Closed one')).toBeNull()
    expect(screen.getAllByText('Open one').length).toBeGreaterThan(0)
    const bugs = labelCount(OPEN, 'bug')
    expect(panelOf('Label distribution').getByText(`${bugs} · ${Math.round((bugs / OPEN.length) * 100)}%`)).toBeInTheDocument()
    // The closed list's error describes a list this page does not show.
    expect(screen.queryByText(CLOSED_LIST_ERROR)).toBeNull()
    expect(fn('setStateFilter')).not.toHaveBeenCalled()
  })

  it('shows the loader while the open list is still loading', async () => {
    let resolve: (r: IssuesResponse) => void = () => {}
    api.issues.mockReturnValue(new Promise<IssuesResponse>((r) => { resolve = r }))
    setContext('closed')
    render(<OverviewView />, { wrapper })

    expect(screen.getByText('Loading overview…')).toBeInTheDocument()
    expect(screen.queryByText('Closed one')).toBeNull()
    resolve({ issues: OPEN } as IssuesResponse)
    await showsOpenCount()
  })

  it('says so when the open list fails to load', async () => {
    api.issues.mockRejectedValue(new Error('open list failed'))
    setContext('closed')
    render(<OverviewView />, { wrapper })

    expect(await screen.findByRole('alert')).toHaveTextContent('open list failed')
  })

  it('refreshes the open list it shows, not the closed one', async () => {
    setContext('closed')
    render(<OverviewView />, { wrapper })
    await showsOpenCount()

    fireEvent.click(screen.getByRole('button', { name: 'Refresh issues' }))
    await waitFor(() => expect(api.issues).toHaveBeenCalledWith(ACTIVE, { refresh: true, state: 'open' }))
    expect(api.labels).toHaveBeenCalledWith(ACTIVE, { refresh: true })
    expect(fn('refresh')).not.toHaveBeenCalled()
  })

  it('reports a failed refresh until the open list loads again', async () => {
    setContext('closed')
    render(<OverviewView />, { wrapper })
    await showsOpenCount()

    api.issues.mockRejectedValueOnce(new Error('refresh failed'))
    fireEvent.click(screen.getByRole('button', { name: 'Refresh issues' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('refresh failed')

    vi.setSystemTime(NOW + DAY)
    await act(() => qc.refetchQueries({ queryKey: openKey(ACTIVE) }))
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull())
  })

  it('stores a refresh that outlives a repo switch under the repo it fetched', async () => {
    setContext('closed')
    const { rerender } = render(<OverviewView />, { wrapper })
    await showsOpenCount()

    let resolve: (r: IssuesResponse) => void = () => {}
    api.issues.mockReturnValueOnce(new Promise<IssuesResponse>((r) => { resolve = r }))
    fireEvent.click(screen.getByRole('button', { name: 'Refresh issues' }))
    await waitFor(() => expect(api.issues).toHaveBeenCalledWith(ACTIVE, { refresh: true, state: 'open' }))
    const other = { ...ACTIVE, repo: 'gadgets' }
    ctx.value = { ...ctx.value, active: other }
    rerender(<OverviewView />)
    await waitFor(() => expect(qc.getQueryData(openKey(other))).toEqual({ issues: OPEN }))
    const refreshed = [OPEN[0]]
    await act(async () => { resolve({ issues: refreshed } as IssuesResponse) })

    await waitFor(() => expect(qc.getQueryData(openKey(ACTIVE))).toEqual({ issues: refreshed }))
    expect(qc.getQueryData(openKey(other))).toEqual({ issues: OPEN })
  })

  it.each(shortcuts)('opens the Open list from %s', async (_name, click) => {
    setContext('closed')
    render(<OverviewView />, { wrapper })
    await showsOpenCount()

    click()
    expect(fn('setStateFilter')).toHaveBeenCalledWith('open')
  })

  it('opens an open issue from its card', async () => {
    setContext('closed')
    render(<OverviewView />, { wrapper })
    await showsOpenCount()

    fireEvent.click(panelOf('Needs attention').getByText(OPEN[0].title))
    expect(fn('setSelectedIssue')).toHaveBeenCalledWith(OPEN[0].number)
    expect(fn('openIssues')).toHaveBeenCalledTimes(1)
  })
})

describe('OverviewView with the issue list on Open', () => {
  it('shows the same numbers, with no second fetch, and leaves the filter alone', () => {
    setContext('open')
    render(<OverviewView />, { wrapper })

    expect(openTile()).toHaveTextContent(String(OPEN.length))
    expect(screen.queryByText('Closed one')).toBeNull()
    const bugs = labelCount(OPEN, 'bug')
    expect(panelOf('Label distribution').getByText(`${bugs} · ${Math.round((bugs / OPEN.length) * 100)}%`)).toBeInTheDocument()
    for (const [, click] of shortcuts) click()
    fireEvent.click(screen.getByRole('button', { name: 'Refresh issues' }))
    expect(fn('refresh')).toHaveBeenCalledTimes(1)
    expect(api.issues).not.toHaveBeenCalled()
    expect(fn('setStateFilter')).not.toHaveBeenCalled()
  })
})
