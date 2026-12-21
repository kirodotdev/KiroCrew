/**
 * Conductor mode Board > Status > Milestones: the sort menu and the search box.
 * By default open milestones keep dispatch order and the done fold lists the
 * latest finished first; a picked sort applies to every group and is kept per
 * browser; a search narrows the rows, opens the folds, and makes the header
 * read how many of all milestones are shown, while the Recap still reads all.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from '../../../test/helpers'

const api = vi.hoisted(() => ({ crewWorkers: vi.fn(), resumeChatSlot: vi.fn(), crewBoard: vi.fn(), crewBoardAction: vi.fn(), sessionSummary: vi.fn(), sendMessage: vi.fn() }))
vi.mock('../../../api/client', () => ({ api }))
vi.mock('../../../hooks/usePanelTabs', () => ({ openPanelView: vi.fn() }))

import ConductorModeCrewPanel, { CONDUCTOR_MILESTONES_SORT_KEY } from './ConductorModeCrewPanel'
import type { WorkBoardItem } from '../../../api/crewBoard'

const ITEM = (over: Partial<WorkBoardItem>): WorkBoardItem => ({
  schema: 1, item_id: 'it_a', title: 'x', acceptance: { kind: 'human_approval' }, state: 'accepted', verdict: 'pass',
  decision: '', round: 1, fails: 0, status: 'done', summary: 'Merged.', artifacts: {}, pr: null,
  last_report_at: null, created_at: '', closed_at: null, decided_at: null,
  orphaned: false, stale: false, acceptance_concrete: true, outstanding: false, terminal: true, alive: 'closed', events: [],
  reason: null, awaits_person: false, ...over,
} as WorkBoardItem)

// Dispatched in this order; finished Plan review, Vision doc, CI guardrails, Market research.
const DONE = [
  ITEM({ item_id: 'd1', title: 'Vision doc', created_at: '2026-12-07T22:23:08Z', closed_at: '2026-12-07T22:29:59Z', pr: 2 }),
  ITEM({ item_id: 'd2', title: 'CI guardrails', created_at: '2026-12-07T22:23:27Z', closed_at: '2026-12-07T22:34:51Z' }),
  ITEM({ item_id: 'd3', title: 'Market research', created_at: '2026-12-07T22:23:37Z', closed_at: '2026-12-07T22:39:39Z' }),
  ITEM({ item_id: 'd4', title: 'Plan review', created_at: '2026-12-07T22:23:46Z', closed_at: '2026-12-07T22:27:34Z' }),
]
const OPEN = [
  ITEM({ item_id: 'o1', title: 'Wizard UI', state: 'open', status: 'progress', terminal: false, alive: 'running', verdict: null, summary: 'Building the form', created_at: '2026-12-07T23:09:44Z', last_report_at: '2026-12-07T23:30:00Z' }),
  ITEM({ item_id: 'o2', title: 'Benchmark suite', state: 'open', status: 'progress', terminal: false, alive: 'running', verdict: null, summary: 'Runner done', created_at: '2026-12-07T22:28:49Z', last_report_at: '2026-12-07T23:40:00Z' }),
]
// The server sends any order; the panel re-sorts by dispatch.
const BOARD = { conductor: { schema: 1, slot_key: 'root-1', goal: 'Build the factory.', round: 1, depth: 0, parent_item: null, created_at: '' }, conductor_alive: 'idle', items: [...OPEN, ...DONE].reverse(), take_over_available: false }

function renderPanel(root = 'root-1') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const store = createTestStore({ dashboard: { slots: [] } } as never)
  return render(<QueryClientProvider client={qc}><Provider store={store}><ConductorModeCrewPanel root={root} viewing={root} active /></Provider></QueryClientProvider>)
}

const titles = (scope: HTMLElement) => within(scope).queryAllByTestId('conductor-mode-milestone').map(r => r.querySelector('.font-medium')?.textContent)
const doneFold = () => screen.getByTestId('conductor-mode-milestones-done')
const openList = () => screen.getByTestId('conductor-mode-milestones').querySelector(':scope > ol') as HTMLElement

describe('Conductor mode: sort and search the milestones', () => {
  beforeEach(() => {
    Object.values(api).forEach(mock => mock.mockReset())
    localStorage.clear()
    sessionStorage.clear()
    api.crewWorkers.mockResolvedValue({ root: 'root-1', workers: [] })
    api.sessionSummary.mockResolvedValue({ enabled: false, stale: false, intents: [], constraints: [], generated_at: null, user_turns: null, last_activity: null })
    api.crewBoard.mockResolvedValue(BOARD)
  })
  afterEach(() => { vi.clearAllMocks() })

  it('by default lists open milestones by start and done ones by finish, newest first', async () => {
    renderPanel()
    await screen.findByText('Wizard UI')
    expect(titles(openList())).toEqual(['Benchmark suite', 'Wizard UI'])
    expect(titles(doneFold())).toEqual(['Market research', 'CI guardrails', 'Vision doc', 'Plan review'])
    expect(screen.getByTestId('conductor-mode-milestones-sort')).toHaveAttribute('data-sort', 'auto')
  })

  it('applies a picked sort to every group and keeps it for the next visit', async () => {
    const u = userEvent.setup()
    const first = renderPanel()
    await screen.findByText('Wizard UI')
    await u.click(screen.getByRole('button', { name: 'Sort milestones' }))
    await u.click(await screen.findByRole('menuitemradio', { name: 'A → Z' }))
    await waitFor(() => expect(titles(doneFold())).toEqual(['CI guardrails', 'Market research', 'Plan review', 'Vision doc']))
    expect(titles(openList())).toEqual(['Benchmark suite', 'Wizard UI'])
    expect(localStorage.getItem(CONDUCTOR_MILESTONES_SORT_KEY)).toBe('name-asc')
    first.unmount()
    renderPanel()
    await screen.findByText('Wizard UI')
    expect(screen.getByTestId('conductor-mode-milestones-sort')).toHaveAttribute('data-sort', 'name-asc')
    expect(titles(doneFold())).toEqual(['CI guardrails', 'Market research', 'Plan review', 'Vision doc'])
  })

  it('narrows the rows by title, summary or PR, opens the fold, and shows N of M in the header', async () => {
    const u = userEvent.setup()
    renderPanel()
    await screen.findByText('Wizard UI')
    const count = () => screen.getByTestId('conductor-mode-milestones-count')
    const recap = screen.getByTestId('conductor-mode-recap').textContent
    expect(count()).toHaveTextContent('Milestones · 4 of 6')
    expect(doneFold()).not.toHaveAttribute('open')
    const box = screen.getByTestId('conductor-mode-milestones-search')
    await u.type(box, '#2')
    await waitFor(() => expect(titles(doneFold())).toEqual(['Vision doc']))
    expect(doneFold()).toHaveAttribute('open')
    expect(titles(openList())).toEqual([])
    expect(count()).toHaveTextContent('Milestones · 1 of 6 shown')
    // The Recap still reads every milestone.
    expect(screen.getByTestId('conductor-mode-recap').textContent).toBe(recap)
    await u.clear(box)
    await u.type(box, 'i')
    await waitFor(() => expect(count()).toHaveTextContent('Milestones · 5 of 6 shown'))
    await u.clear(box)
    await u.type(box, 'runner')
    await waitFor(() => expect(titles(openList())).toEqual(['Benchmark suite']))
    expect(count()).toHaveTextContent('Milestones · 1 of 6 shown')
    expect(screen.queryByTestId('conductor-mode-milestones-done')).toBeNull()
    await u.clear(box)
    await u.type(box, 'nothing like this')
    expect(await screen.findByTestId('conductor-mode-milestones-no-match')).toHaveTextContent('No milestone matches.')
    expect(count()).toHaveTextContent('Milestones · 0 of 6 shown')
    // Cleared, the fold goes back to the person's own choice: folded.
    await u.clear(box)
    await waitFor(() => expect(doneFold()).not.toHaveAttribute('open'))
    expect(count().textContent).toBe('Milestones · 4 of 6')
    // Blank space is no search: the done count stays.
    await u.type(box, '   ')
    expect(count().textContent).toBe('Milestones · 4 of 6')
  })

  it('lets the person fold and unfold during a search, and keeps their own choice for after', async () => {
    const u = userEvent.setup()
    renderPanel()
    await screen.findByText('Wizard UI')
    const summary = () => doneFold().querySelector('summary') as HTMLElement
    // Opened by the person before searching.
    await u.click(summary())
    await waitFor(() => expect(doneFold()).toHaveAttribute('open'))
    const box = screen.getByTestId('conductor-mode-milestones-search')
    await u.type(box, 'doc')
    await waitFor(() => expect(titles(doneFold())).toEqual(['Vision doc']))
    await u.click(summary())
    await waitFor(() => expect(doneFold()).not.toHaveAttribute('open'))
    await u.click(summary())
    await waitFor(() => expect(doneFold()).toHaveAttribute('open'))
    await u.click(summary())
    await waitFor(() => expect(doneFold()).not.toHaveAttribute('open'))
    // Cleared: their own choice from before the search, open, comes back.
    await u.clear(box)
    await waitFor(() => expect(doneFold()).toHaveAttribute('open'))
    // A new search opens the fold again, whatever the last search left.
    await u.click(summary())
    await waitFor(() => expect(doneFold()).not.toHaveAttribute('open'))
    await u.type(box, 'plan')
    await waitFor(() => expect(doneFold()).toHaveAttribute('open'))
  })
})
