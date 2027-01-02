import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { __resetPanelTabs, openPanelView, panelStripOf } from '../../../hooks/usePanelTabs'
import { renderWithProviders } from '../../../test/helpers'
import { kasControls, kasFailedRow, kasListedRow, kasRow } from '../../../test/kasFixtures'
import { namedCeiling } from '../../../test/namedCeiling'
import { KasTaskRunnerWorkflowsTab, useKasTaskRunnerWorkflows, type KasTaskRunnerWorkflows } from './KasTaskRunnerSection'
import { KAS_PROJECT_STORAGE_KEY } from './KasWorkflowsPanel'
import { getKasSelection, resetKasSelections } from './kasSelection'
import { KAS_STATE_KEY } from './useKasWorkflows'

/** A test's first wait on what the tab draws: the engine probe answers first, and only then do the project's run and workflow reads start. */
const chainedReads = () => namedCeiling('CHAINED_READS', 5000)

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

/** Every button on a card's line after the line's own button: the
 *  run's controls and the More menu's trigger. */
const lineControls = (el: HTMLElement) => within(within(el).getByTestId('kas-run-card-actions')).queryAllByRole('button')

/** The names of a card line's control buttons, the More menu's trigger left out. */
const lineButtons = (el: HTMLElement) =>
  lineControls(el)
    .filter(b => b.getAttribute('data-testid') !== 'kas-run-more')
    .map(b => b.getAttribute('aria-label') ?? b.textContent?.trim())

/** Open the card's More menu and list its items. */
async function moreItems(el: HTMLElement): Promise<string[]> {
  fireEvent.pointerDown(within(el).getByTestId('kas-run-more'), { button: 0, ctrlKey: false, pointerType: 'mouse' })
  return (await screen.findAllByRole('menuitem')).map(i => i.textContent ?? '')
}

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
    await waitFor(() => expect(screen.getAllByTestId('kas-run-section')).toHaveLength(2), chainedReads())
    // Then: under "Runs in this project", Paused before Finished, each with its count
    expect(api.kasRuns).toHaveBeenCalledWith('/p')
    expect(screen.getByRole('heading', { name: 'Runs in this project' })).toBeInTheDocument()
    expect(screen.getAllByTestId('kas-section-heading').map(el => el.textContent)).toEqual(['Paused (10)', 'Finished (8)'])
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
    const more = await screen.findByTestId('kas-show-more', {}, chainedReads())
    // When: the person presses Show more
    fireEvent.click(more)
    // Then: all eight show, and Show less sticks to the page's bottom edge
    expect(screen.getAllByTestId('kas-run-card')).toHaveLength(8)
    expect(more).toHaveTextContent('Show less')
    const row = screen.getByTestId('kas-show-more-row')
    expect(row).toHaveAttribute('data-pinned', 'true')
    expect(row.className.split(' ')).toEqual(expect.arrayContaining(['sticky', 'bottom-0']))
  })

  it('selecting a card outlines it and unfolds its steps, and selecting another folds it back', async () => {
    // Given: a project with two finished runs
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [finished(1), finished(2)], approvals: [], revision: 1 })
    renderWithProviders(<Tab />)
    await waitFor(() => expect(screen.getAllByTestId('kas-run-card')).toHaveLength(2), chainedReads())
    // When: the person clicks the first card's line
    fireEvent.click(within(card('done-1')).getByTestId('kas-run-card-line'))
    // Then: that card is selected and unfolded, with its steps
    expect(card('done-1')).toHaveAttribute('data-selected', 'true')
    expect(within(card('done-1')).getByTestId('kas-run-card-body')).toBeInTheDocument()
    expect(within(card('done-1')).getByTestId('kas-steps-tree')).toBeInTheDocument()
    // When: the person clicks the second card's line
    fireEvent.click(within(card('done-2')).getByTestId('kas-run-card-line'))
    // Then: the selection moves, and the first card folds back to its line
    expect(card('done-2')).toHaveAttribute('data-selected', 'true')
    expect(card('done-1')).not.toHaveAttribute('data-selected')
    expect(within(card('done-1')).queryByTestId('kas-run-card-body')).toBeNull()
  })

  it('a second click on the selected card folds it, and a third unfolds it, keeping it selected', async () => {
    // Given: a project with one finished run, its card selected and unfolded
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [finished(1)], approvals: [], revision: 1 })
    renderWithProviders(<Tab />)
    const line = await screen.findByTestId('kas-run-card-line', {}, chainedReads())
    fireEvent.click(line)
    expect(within(card('done-1')).getByTestId('kas-run-card-body')).toBeInTheDocument()
    // When: the person clicks its line again
    fireEvent.click(line)
    // Then: the card folds and stays selected
    expect(within(card('done-1')).queryByTestId('kas-run-card-body')).toBeNull()
    expect(within(card('done-1')).getByTestId('kas-run-card-line')).toHaveAttribute('aria-expanded', 'false')
    expect(card('done-1')).toHaveAttribute('data-selected', 'true')
    // When: the person clicks it once more
    fireEvent.click(line)
    // Then: it unfolds again
    expect(within(card('done-1')).getByTestId('kas-run-card-body')).toBeInTheDocument()
  })

  it('gives the title a line of its own on a phone and cuts neither it nor the detail there', async () => {
    // Given: a project with one running run
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [kasRow({ workflowId: 'run-1' })], approvals: [], revision: 1 })
    // When: the tab lists its card
    renderWithProviders(<Tab />)
    await waitFor(() => expect(screen.getAllByTestId('kas-run-card')).toHaveLength(1), chainedReads())
    // Then: the cut and the half-width cap start at `sm`; below it the title takes the whole line
    const title = within(card('run-1')).getByTestId('kas-run-card-title')
    const detail = within(card('run-1')).getByTestId('kas-run-card-detail')
    expect(title).toHaveClass('basis-full', 'sm:truncate', 'sm:max-w-[50%]')
    for (const part of [title, detail]) expect(part).not.toHaveClass('truncate')
    expect(title).not.toHaveClass('max-w-[50%]')
  })

  it("draws no control between the card's title and its detail, and names the line's own button by both", async () => {
    // Given: a project with one running run its chat launched
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [kasRow({ workflowId: 'run-1', slotKey: 'chat-1' })], approvals: [], revision: 1 })
    // When: the tab lists its card
    renderWithProviders(<Tab />)
    await waitFor(() => expect(screen.getAllByTestId('kas-run-card')).toHaveLength(1), chainedReads())
    // Then: the detail follows the title, and the line's text holds no button but its own
    expect(within(card('run-1')).getByTestId('kas-run-card-title').nextElementSibling).toBe(within(card('run-1')).getByTestId('kas-run-card-detail'))
    expect(within(card('run-1')).getByTestId('kas-run-card-line').parentElement?.querySelectorAll('button')).toHaveLength(1)
    // and the line's own button is still named by the run's title and detail
    expect(within(card('run-1')).getByTestId('kas-run-card-line')).toHaveAccessibleName(/^Review and fix Step 1\/3 · Review/)
  })

  it("Open run on a finished run's line opens the run in its chat's Workflows tab", async () => {
    // Given: a project with one finished run its chat launched, its card selected, and that chat left on its Git tab
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [finished(1)], approvals: [], revision: 1 })
    openPanelView('chat-1', 'git')
    const { store } = renderWithProviders(<Tab />)
    fireEvent.click(await screen.findByTestId('kas-run-card-line', {}, chainedReads()))
    // When: the person presses Open run
    fireEvent.click(screen.getByRole('button', { name: 'Open run' }))
    // Then: the chat's side panel opens with its Workflows tab in front, showing that run on its default step
    expect(getKasSelection('chat-1')).toEqual({ workflowId: 'done-1' })
    expect(panelStripOf('chat-1').activeId).toBe('workflows')
    expect(store.getState().chat.activityOpen).toBe(true)
  })

  it("Open run under a live run's More menu opens the run in its chat's Workflows tab", async () => {
    // Given: a project with one running run its chat launched, and that chat left on its Git tab
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [kasRow({ workflowId: 'run-1', slotKey: 'chat-1' })], approvals: [], revision: 1 })
    openPanelView('chat-1', 'git')
    const { store } = renderWithProviders(<Tab />)
    await waitFor(() => expect(screen.getAllByTestId('kas-run-card')).toHaveLength(1), chainedReads())
    // When: the person picks Open run under the card's More menu
    await moreItems(card('run-1'))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Open run' }))
    // Then: the chat's side panel opens with its Workflows tab in front, showing that run
    expect(getKasSelection('chat-1')).toEqual({ workflowId: 'run-1' })
    expect(panelStripOf('chat-1').activeId).toBe('workflows')
    expect(store.getState().chat.activityOpen).toBe(true)
  })

  it.each([
    { state: 'running', row: kasRow({ workflowId: 'run-1', slotKey: 'chat-1' }), line: ['Pause'], menu: ['Stop run', 'Open run'] },
    {
      state: 'waiting on the person',
      row: kasRow({
        workflowId: 'run-1',
        slotKey: 'chat-1',
        blocking: { nodeId: 'review', label: 'Review', sessionId: 's-review', toolCallId: null, kind: 'question' },
        controls: kasControls({ primary: 'open', needsAttention: true }),
      }),
      line: ['Open run'],
      menu: ['Stop run'],
    },
    {
      // Kiro Crew's own approval: the engine still calls the run running, with its Pause.
      state: 'running run with an approval waiting, so another',
      row: kasRow({
        workflowId: 'run-1',
        slotKey: 'chat-1',
        blocking: { nodeId: 'review', label: 'Review', sessionId: 's-review', toolCallId: 't-1', kind: 'permission' },
        controls: kasControls({ primary: 'pause', needsAttention: true }),
      }),
      line: ['Open run'],
      menu: ['Pause', 'Stop run'],
    },
    {
      // Pause just pressed on that run: the mark that it was taken stays in sight.
      state: 'pausing run with an approval waiting, so another',
      row: kasRow({
        workflowId: 'run-1',
        slotKey: 'chat-1',
        blocking: { nodeId: 'review', label: 'Review', sessionId: 's-review', toolCallId: 't-1', kind: 'permission' },
        controls: kasControls({ display: 'pausing', primary: null, needsAttention: true }),
      }),
      line: ['Open run'],
      mark: 'Pausing…',
      menu: ['Stop run'],
    },
    { state: 'paused', row: { ...paused(1), workflowId: 'run-1' }, line: ['Resume'], menu: ['Stop run', 'Open run'] },
    {
      state: 'failed',
      row: kasFailedRow({ workflowId: 'run-1', slotKey: 'chat-1' }),
      line: ['Retry failed steps'],
      menu: ['Run again', 'Open run'],
    },
    { state: 'completed', row: { ...finished(1), workflowId: 'run-1', actions: ['restart' as const] }, line: ['Run again', 'Open run'], menu: null },
  ])("a $state run's card line holds at most two controls, with Stop only under More", async ({ row, line, mark, menu }) => {
    // Given: a project with one run in that state, launched by a chat
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [row], approvals: [], revision: 1 })
    // When: the tab lists its card
    renderWithProviders(<Tab />)
    await waitFor(() => expect(screen.getAllByTestId('kas-run-card')).toHaveLength(1), chainedReads())
    // Then: its line holds at most two controls, the More menu's trigger counted, and no Stop
    expect(lineControls(card('run-1')).length).toBeLessThanOrEqual(2)
    expect(lineButtons(card('run-1'))).toEqual(line)
    if (mark) expect(within(card('run-1')).getByRole('img', { name: mark })).toBeInTheDocument()
    // and Open run, where the line has it, is a word a person can read
    if (line.includes('Open run')) expect(within(card('run-1')).getByRole('button', { name: 'Open run' })).toHaveTextContent('Open run')
    // and its More menu holds the rest, Open run among them, or there is none
    if (menu) expect(await moreItems(card('run-1'))).toEqual(menu)
    else expect(within(card('run-1')).queryByTestId('kas-run-more')).toBeNull()
  })

  it("Stop under a live run's More menu stops the run once the person confirms", async () => {
    // Given: a project with one running run, its card selected
    const control = vi.spyOn(api, 'kasRunControl').mockResolvedValue({ workflowId: 'run-1', row: null })
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [kasRow({ workflowId: 'run-1', slotKey: 'chat-1' })], approvals: [], revision: 1 })
    renderWithProviders(<Tab />)
    fireEvent.click(await screen.findByTestId('kas-run-card-line', {}, chainedReads()))
    // When: the person picks Stop run under More
    await moreItems(card('run-1'))
    fireEvent.click(screen.getByRole('menuitem', { name: 'Stop run' }))
    // Then: the Stop confirm opens first, and its yes stops the run
    const dialog = await screen.findByRole('dialog')
    expect(control).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: /stop run/i }))
    await waitFor(() => expect(control).toHaveBeenCalledWith('run-1', 'cancel'))
  })

  it('a run no chat launched unfolds its steps but offers no Open run', async () => {
    // Given: a project run with no chat of this dashboard behind it
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [{ ...finished(1), slotKey: null }], approvals: [], revision: 1 })
    renderWithProviders(<Tab />)
    // When: the person selects its card
    fireEvent.click(await screen.findByTestId('kas-run-card-line', {}, chainedReads()))
    // Then: its steps show, and nothing offers to open it
    expect(screen.getByTestId('kas-steps-tree')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /in the Workflows panel$/ })).toBeNull()
    expect(screen.queryByTestId('kas-run-more')).toBeNull()
  })

  it("a finished run listed without its tree unfolds its start, then its steps and count once its chat's read brings the tree", async () => {
    // Given: a finished run as the project list returns it after a gateway restart, with no tree and no counts
    const listed = kasListedRow({ workflowId: 'done-1', name: 'Done 1', slotKey: 'chat-1', endedAt: '2026-10-16T10:03:40Z' })
    const base = kasRow()
    const tree = [base.nodes[0], { ...base.nodes[1], status: 'completed', children: base.nodes[1].children.map(n => ({ ...n, status: 'completed' })) }]
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [listed], approvals: [], revision: 1 })
    const { queryClient } = renderWithProviders(<Tab />)
    // When: the tab lists it
    await waitFor(() => expect(within(card('done-1')).getByTestId('kas-run-card-detail')).toHaveTextContent('3m 40s'), chainedReads())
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
    await waitFor(() => expect(api.kasChatRuns).toHaveBeenCalledWith('chat-1'), chainedReads())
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
    await waitFor(() => expect(screen.getAllByTestId('kas-run-card')).toHaveLength(6), chainedReads())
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
    // Given: a finished run's card revealed from the rail, then folded with its line
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [finished(1), finished(2)], approvals: [], revision: 1 })
    const state: { current: KasTaskRunnerWorkflows | null } = { current: null }
    renderWithProviders(
      <Tab
        onState={s => {
          state.current = s
        }}
      />,
    )
    await waitFor(() => expect(screen.getAllByTestId('kas-run-card')).toHaveLength(2), chainedReads())
    act(() => state.current?.reveal('done-1'))
    fireEvent.click(within(card('done-1')).getByTestId('kas-run-card-line'))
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
    expect(await screen.findByTestId('kas-runs-empty', {}, chainedReads())).toBeInTheDocument()
    expect(screen.queryByTestId('kas-run-section')).toBeNull()
  })

  it("says the runs are loading for a project just picked, and shows none of the earlier project's", async () => {
    // Given: /p with a run on screen, and /q whose runs stay out until `answer`
    let answer: () => void = () => {}
    vi.spyOn(api, 'kasRuns').mockImplementation(cwd =>
      cwd === '/p'
        ? Promise.resolve({ runs: [finished(1)], approvals: [], revision: 1 })
        : new Promise(resolve => { answer = () => resolve({ runs: [finished(2)], approvals: [], revision: 1 }) }),
    )
    renderWithProviders(<Tab />)
    await waitFor(() => expect(card('done-1')).toBeInTheDocument(), chainedReads())
    // When: the person picks /q
    const field = screen.getByLabelText('Project')
    fireEvent.change(field, { target: { value: '/q' } })
    fireEvent.keyDown(field, { key: 'Enter' })
    await waitFor(() => expect(api.kasRuns).toHaveBeenCalledWith('/q'))
    // Then: the tab says the runs are loading, with no card of /p under /q and no claim that there are none
    expect(screen.getByText('Loading…')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-run-card')).toBeNull()
    expect(screen.queryByTestId('kas-runs-empty')).toBeNull()
    // When: the read answers
    await act(async () => { answer() })
    // Then: /q's run is there
    await waitFor(() => expect(card('done-2')).toBeInTheDocument())
    expect(screen.queryByText('Loading…')).toBeNull()
  })

  it('shows a failed read without claiming the project has no runs', async () => {
    // Given: a project whose history read fails
    vi.spyOn(api, 'kasRuns').mockRejectedValue(new Error('history read failed'))
    renderWithProviders(<Tab />)
    // When / Then: the failure shows, and the empty line does not
    expect(await screen.findByText('history read failed', {}, chainedReads())).toBeInTheDocument()
    expect(screen.queryByTestId('kas-runs-empty')).toBeNull()
  })
})

/** The alert that holds `text`, for a notice whose title is checked beside its message. */
async function alertWith(text: string): Promise<HTMLElement> {
  const message = await screen.findByText(text, {}, chainedReads())
  const alert = message.closest<HTMLElement>('[role="alert"]')
  if (!alert) throw new Error(`no alert holds ${text}`)
  return alert
}

describe('the Task Runner Workflows tab: each failed read under the notice, titled', () => {
  it("a failed read of the workflow list is titled Couldn't load saved workflows", async () => {
    // Given: the workflow list read refused
    vi.spyOn(api, 'kasRecipes').mockRejectedValue(new Error('workflow list unavailable'))
    // When: the tab draws
    renderWithProviders(<Tab />)
    // Then: the notice's title names the failed read
    expect(await alertWith('workflow list unavailable')).toHaveTextContent("Couldn't load saved workflows")
  })

  it("a failed read of the project's runs is titled Couldn't load the workflow runs", async () => {
    // Given: the project's run history read refused
    vi.spyOn(api, 'kasRuns').mockRejectedValue(new Error('run history unavailable'))
    // When: the tab draws
    renderWithProviders(<Tab />)
    // Then: the notice's title names the failed read
    expect(await alertWith('run history unavailable')).toHaveTextContent("Couldn't load the workflow runs")
  })
})
