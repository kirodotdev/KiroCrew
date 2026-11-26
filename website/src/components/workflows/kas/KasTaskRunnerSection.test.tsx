import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { __resetPanelTabs, openPanelView, panelStripOf } from '../../../hooks/usePanelTabs'
import { renderWithProviders } from '../../../test/helpers'
import { kasControls, kasListedRow, kasRow } from '../../../test/kasFixtures'
import { KasTaskRunnerWorkflowsTab, useKasTaskRunnerWorkflows, type KasTaskRunnerWorkflows } from './KasTaskRunnerSection'
import { KAS_PROJECT_STORAGE_KEY } from './KasWorkflowsPanel'
import { getKasSelection, resetKasSelections } from './kasSelection'
import { KAS_STATE_KEY } from './useKasWorkflows'

const finished = (i: number) =>
  kasRow({
    workflowId: `done-${i}`,
    name: `Done ${i}`,
    slotKey: 'chat-1',
    status: 'completed',
    updatedAt: `2026-10-15T10:${String(i).padStart(2, '0')}:00Z`,
    controls: kasControls({ display: 'completed', primary: null, canStop: false, canDelete: true }),
  })

const paused = (i: number) =>
  kasRow({
    workflowId: `paused-${i}`,
    name: `Paused ${i}`,
    slotKey: 'chat-1',
    status: 'paused',
    controls: kasControls({ display: 'paused', primary: 'resume' }),
  })

/** The tab as the Task Runner page draws it, with its state from the hook;
 *  `onState` hands the test that state, as the page's run rail holds it. */
function Tab({ onState }: { onState?: (workflows: KasTaskRunnerWorkflows) => void }) {
  const workflows = useKasTaskRunnerWorkflows()
  onState?.(workflows)
  return workflows.enabled ? <KasTaskRunnerWorkflowsTab workflows={workflows} /> : null
}

const card = (id: string) => screen.getAllByTestId('kas-run-card').find(el => el.getAttribute('data-workflow-id') === id) as HTMLElement

beforeEach(() => {
  resetKasSelections()
  __resetPanelTabs()
  localStorage.setItem(KAS_PROJECT_STORAGE_KEY, '/p')
  vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas', kas_backend: true, kas_workflows: true })
  vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes: [] })
  vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1, recipesRevision: 1 })
  vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
  vi.spyOn(api, 'kasChatRuns').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
})

afterEach(() => {
  vi.restoreAllMocks()
  localStorage.clear()
})

describe('the Task Runner Workflows tab runs', () => {
  it("lists the picked project's runs by status as one-line cards, with the five newest finished before Show more", async () => {
    // Given: a project whose history holds ten paused runs and eight finished ones, and a live run of another project
    vi.spyOn(api, 'kasRuns').mockResolvedValue({
      runs: [...Array.from({ length: 8 }, (_, i) => finished(i)), ...Array.from({ length: 10 }, (_, i) => paused(i))],
      approvals: [],
      revision: 1,
    })
    vi.spyOn(api, 'kasState').mockResolvedValue({
      runs: [kasRow({ workflowId: 'elsewhere', name: 'Elsewhere', slotKey: 'chat-2' })],
      approvals: [],
      revision: 1,
      recipesRevision: 1,
    })
    // When: the tab lists them
    renderWithProviders(<Tab />)
    await waitFor(() => expect(screen.getAllByTestId('kas-run-section')).toHaveLength(2))
    // Then: under "Runs in this project", Paused before Completed, each with its count
    expect(api.kasRuns).toHaveBeenCalledWith('/p')
    expect(screen.getByRole('heading', { name: 'Runs in this project' })).toBeInTheDocument()
    expect(screen.getAllByTestId('kas-section-heading').map(el => el.textContent)).toEqual(['Paused (10)', 'Completed (8)'])
    // and every card is folded to its line
    expect(screen.queryByTestId('kas-run-card-body')).toBeNull()
    // and Completed shows its five newest, then Show more with the three it holds besides
    const completed = screen.getAllByTestId('kas-run-section')[1]
    expect(within(completed).getAllByTestId('kas-run-card').map(r => r.getAttribute('data-workflow-id'))).toEqual(['done-7', 'done-6', 'done-5', 'done-4', 'done-3'])
    expect(within(completed).getByTestId('kas-show-more-count')).toHaveTextContent('3')
    // and the other project's run is not listed
    expect(screen.queryByText('Elsewhere')).toBeNull()
  })

  it('Show more lists every finished run and becomes a Show less pinned to the bottom of the page', async () => {
    // Given: a project with eight finished runs
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: Array.from({ length: 8 }, (_, i) => finished(i)), approvals: [], revision: 1 })
    renderWithProviders(<Tab />)
    const more = await screen.findByTestId('kas-show-more')
    // When: the person presses Show more
    fireEvent.click(more)
    // Then: all eight show, and Show less sticks to the page's bottom edge
    expect(screen.getAllByTestId('kas-run-card')).toHaveLength(8)
    expect(more).toHaveTextContent('Show less')
    const row = screen.getByTestId('kas-show-more-row')
    expect(row).toHaveAttribute('data-pinned', 'true')
    expect(row.className.split(' ')).toEqual(expect.arrayContaining(['sticky', 'bottom-0']))
  })

  it('selecting a card outlines it, unfolds its steps and shows Open run, and selecting another folds it back', async () => {
    // Given: a project with two finished runs
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [finished(1), finished(2)], approvals: [], revision: 1 })
    renderWithProviders(<Tab />)
    await waitFor(() => expect(screen.getAllByTestId('kas-run-card')).toHaveLength(2))
    // When: the person clicks the first card's line
    fireEvent.click(within(card('done-1')).getByTestId('kas-run-card-line'))
    // Then: that card is selected and unfolded, with Open run and its steps
    expect(card('done-1')).toHaveAttribute('data-selected', 'true')
    expect(within(card('done-1')).getByTestId('kas-run-card-body')).toBeInTheDocument()
    expect(within(card('done-1')).getByTestId('kas-open-run').className).not.toMatch(/(^| )hidden( |$)/)
    expect(within(card('done-1')).getByTestId('kas-steps-tree')).toBeInTheDocument()
    // When: the person clicks the second card's line
    fireEvent.click(within(card('done-2')).getByTestId('kas-run-card-line'))
    // Then: the selection moves, and the first card folds back to its line
    expect(card('done-2')).toHaveAttribute('data-selected', 'true')
    expect(card('done-1')).not.toHaveAttribute('data-selected')
    expect(within(card('done-1')).queryByTestId('kas-run-card-body')).toBeNull()
    expect(within(card('done-1')).getByTestId('kas-open-run').className.split(' ')).toContain('hidden')
  })

  it("Open run opens the run in its chat's Workflows tab", async () => {
    // Given: a project with one finished run its chat launched, its card selected, and that chat left on its Git tab
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [finished(1)], approvals: [], revision: 1 })
    openPanelView('chat-1', 'git')
    const { store } = renderWithProviders(<Tab />)
    fireEvent.click(await screen.findByTestId('kas-run-card-line'))
    // When: the person presses Open run
    fireEvent.click(screen.getByRole('button', { name: 'Open run' }))
    // Then: the chat's side panel opens with its Workflows tab in front, showing that run on its default step
    expect(getKasSelection('chat-1')).toEqual({ workflowId: 'done-1' })
    expect(panelStripOf('chat-1').activeId).toBe('workflows')
    expect(store.getState().chat.activityOpen).toBe(true)
  })

  it('a run no chat launched unfolds its steps but offers no Open run', async () => {
    // Given: a project run with no chat of this dashboard behind it
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [{ ...finished(1), slotKey: null }], approvals: [], revision: 1 })
    renderWithProviders(<Tab />)
    // When: the person selects its card
    fireEvent.click(await screen.findByTestId('kas-run-card-line'))
    // Then: its steps show, and nothing offers to open it
    expect(screen.getByTestId('kas-steps-tree')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-open-run')).toBeNull()
  })

  it("a finished run listed without its tree unfolds its start, then its steps and count once its chat's read brings the tree", async () => {
    // Given: a finished run as the project list returns it after a gateway restart, with no tree and no counts
    const listed = kasListedRow({ workflowId: 'done-1', name: 'Done 1', slotKey: 'chat-1', endedAt: '2026-10-16T10:03:40Z' })
    const base = kasRow()
    const tree = [base.nodes[0], { ...base.nodes[1], status: 'completed', children: base.nodes[1].children.map(n => ({ ...n, status: 'completed' })) }]
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [listed], approvals: [], revision: 1 })
    const { queryClient } = renderWithProviders(<Tab />)
    // When: the tab lists it
    await waitFor(() => expect(within(card('done-1')).getByTestId('kas-run-card-detail')).toHaveTextContent('3m 40s'))
    // Then: its chat is read, since the run is among the rail's
    await waitFor(() => expect(api.kasChatRuns).toHaveBeenCalledWith('chat-1'))
    // When: the person selects its card before the tree arrives
    fireEvent.click(within(card('done-1')).getByTestId('kas-run-card-line'))
    // Then: it unfolds when it started, and no steps yet
    expect(within(card('done-1')).getByTestId('kas-run-card-meta')).toHaveTextContent(/^Started /)
    expect(within(card('done-1')).queryByTestId('kas-steps-tree')).toBeNull()
    // When: the revision frame that follows the chat read re-reads the live state, which now holds the run's tree
    vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [{ ...listed, nodes: tree }], approvals: [], revision: 2, recipesRevision: 1 })
    act(() => void queryClient.invalidateQueries({ queryKey: KAS_STATE_KEY }))
    // Then: the card counts its steps from the tree and draws them
    expect(await within(card('done-1')).findByTestId('kas-steps-tree')).toBeInTheDocument()
    expect(within(card('done-1')).getByTestId('kas-run-card-detail')).toHaveTextContent('Step 3/3 · 3m 40s')
  })

  it("reads the chat of a card selected past the rail's runs", async () => {
    // Given: six finished runs listed without their trees, the oldest launched by another chat
    const runs = Array.from({ length: 6 }, (_, i) =>
      kasListedRow({
        workflowId: `done-${i}`,
        name: `Done ${i}`,
        slotKey: i === 0 ? 'chat-old' : 'chat-1',
        endedAt: `2026-10-15T10:0${i}:00Z`,
      }),
    )
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs, approvals: [], revision: 1 })
    renderWithProviders(<Tab />)
    await waitFor(() => expect(api.kasChatRuns).toHaveBeenCalledWith('chat-1'))
    expect(api.kasChatRuns).not.toHaveBeenCalledWith('chat-old')
    // When: the person opens the rest of Completed and selects the oldest run
    fireEvent.click(screen.getByTestId('kas-show-more'))
    fireEvent.click(within(card('done-0')).getByTestId('kas-run-card-line'))
    // Then: that run's chat is read for its tree
    await waitFor(() => expect(api.kasChatRuns).toHaveBeenCalledWith('chat-old'))
  })

  it('a reveal selects the card, scrolls it into view once and lists the rail cut of the runs', async () => {
    // Given: a project with a paused run and seven finished ones
    const original = Element.prototype.scrollIntoView
    const scrolled = vi.fn()
    Element.prototype.scrollIntoView = scrolled
    onTestFinished(() => {
      Element.prototype.scrollIntoView = original
    })
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [paused(1), ...Array.from({ length: 7 }, (_, i) => finished(i))], approvals: [], revision: 1 })
    const state: { current: KasTaskRunnerWorkflows | null } = { current: null }
    renderWithProviders(
      <Tab
        onState={s => {
          state.current = s
        }}
      />,
    )
    await waitFor(() => expect(screen.getAllByTestId('kas-run-card')).toHaveLength(6))
    // When: the rail reveals a finished run's card
    act(() => state.current?.reveal('done-4'))
    // Then: that card is selected and unfolded, and scrolled into view once
    expect(card('done-4')).toHaveAttribute('data-selected', 'true')
    expect(within(card('done-4')).getByTestId('kas-run-card-body')).toBeInTheDocument()
    expect(scrolled.mock.contexts).toEqual([card('done-4')])
    expect(state.current?.revealing).toBeNull()
    // and the rail's runs are the paused one and the five newest finished ones
    expect(state.current?.railRuns.map(r => r.workflowId).sort()).toEqual(['done-2', 'done-3', 'done-4', 'done-5', 'done-6', 'paused-1'])
  })

  it('a second reveal unfolds a selected card the person folded', async () => {
    // Given: a finished run's card revealed from the rail, then folded with its chevron
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [finished(1), finished(2)], approvals: [], revision: 1 })
    const state: { current: KasTaskRunnerWorkflows | null } = { current: null }
    renderWithProviders(
      <Tab
        onState={s => {
          state.current = s
        }}
      />,
    )
    await waitFor(() => expect(screen.getAllByTestId('kas-run-card')).toHaveLength(2))
    act(() => state.current?.reveal('done-1'))
    fireEvent.click(within(card('done-1')).getByTestId('kas-run-card-toggle'))
    expect(within(card('done-1')).queryByTestId('kas-run-card-body')).toBeNull()
    // When: the rail reveals the same run again
    act(() => state.current?.reveal('done-1'))
    // Then: the card is unfolded and still selected
    expect(within(card('done-1')).getByTestId('kas-run-card-body')).toBeInTheDocument()
    expect(card('done-1')).toHaveAttribute('data-selected', 'true')
  })

  it('says so when the project has no runs', async () => {
    // Given: a project with no runs
    renderWithProviders(<Tab />)
    // When / Then: the tab shows the empty line
    expect(await screen.findByTestId('kas-runs-empty')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-run-section')).toBeNull()
  })

  it('shows a failed read without claiming the project has no runs', async () => {
    // Given: a project whose history read fails
    vi.spyOn(api, 'kasRuns').mockRejectedValue(new Error('history read failed'))
    renderWithProviders(<Tab />)
    // When / Then: the failure shows, and the empty line does not
    expect(await screen.findByText('history read failed')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-runs-empty')).toBeNull()
  })
})
