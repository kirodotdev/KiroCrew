// The Task Runner's run rail lists the picked project's workflow runs among the
// Task Runner's own runs, and a workflow row opens the Workflows tab on its card.
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ProjectsPage from '../pages/ProjectsPage'
import { api } from '../api/client'
import { KAS_PROJECT_STORAGE_KEY } from '../components/workflows/kas/KasWorkflowsPanel'
import { KAS_STATE_KEY, useKasWorkflowsEnabled } from '../components/workflows/kas/useKasWorkflows'
import { kasControls, kasListedRow, kasRow } from './kasFixtures'
import type { ProjectRun } from '../types'

vi.mock('../pages/ProjectDetailPage', () => ({ default: () => <div data-testid="project-detail">Detail</div> }))
vi.mock('../components/AgentSelector', () => ({ default: () => <select data-testid="agent-select" aria-label="agent" /> }))

vi.mock('../api/client', () => ({
  api: {
    taskRunnerStatus: vi.fn(),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    refineStatus: vi.fn().mockResolvedValue({ status: 'idle', text: '', error: '' }),
    workflowEngine: vi.fn(),
    kasRecipes: vi.fn().mockResolvedValue({ recipes: [] }),
    kasState: vi.fn().mockResolvedValue({ runs: [], approvals: [], revision: 1, recipesRevision: 1 }),
    kasRuns: vi.fn(),
    kasChatRuns: vi.fn(),
  },
}))

const seconds = (iso: string) => Date.parse(iso) / 1000

function taskRun(id: string, name: string, startedAt: number): ProjectRun {
  return {
    task_id: id, name, running: false, status: startedAt ? 'completed' : 'planned',
    tasks: 2, completed: startedAt ? 2 : 0, failed: 0, skipped: 0, current_task: 1,
    spec: '', spec_name: '', error: '', tokens_used: 0, replan_count: 0,
    task_details: [], started_at: startedAt, finished_at: 0,
    work_dir: '', branch_name: '', spec_content: 'spec', lessons_learned: [],
    commits: 0, original_input: '', source: 'text', groups: [],
  }
}

const finished = (i: number) =>
  kasRow({
    workflowId: `done-${i}`,
    name: `Done ${i}`,
    slotKey: 'chat-1',
    status: 'completed',
    endedAt: `2026-10-16T10:0${i}:00Z`,
    controls: kasControls({ display: 'completed', primary: null, canStop: false }),
  })

/** Time for a test's first wait on the rail's workflow rows: the engine probe answers first, and only then does the project's run read start. */
const CHAINED_READS_TIMEOUT_MS = 5000

const live = kasRow({ workflowId: 'live', name: 'Live run', slotKey: 'chat-1', updatedAt: '2026-10-16T10:45:00Z' })

/** Drawn once the engine probe has answered, beside the page that reads the
 *  same probe: a case about what the page draws for an answer waits on it, not
 *  on the request, since a Crew answer and a probe in flight draw alike. */
function EngineAnswered() {
  const { loading } = useKasWorkflowsEnabled()
  return loading ? null : <span data-testid="engine-answered" />
}

/** The rail's rows in order: a workflow run by its id, a Task Runner run by its name. */
const railOrder = () => {
  const list = screen.getByRole('button', { name: 'Open project Task A' }).parentElement as HTMLElement
  return Array.from(list.children).map(el => el.getAttribute('data-workflow-id') ?? el.getAttribute('aria-label'))
}

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  localStorage.setItem(KAS_PROJECT_STORAGE_KEY, '/p')
  vi.mocked(api.taskRunnerStatus).mockResolvedValue({
    running: false,
    available: true,
    runs: [taskRun('plan-1', 'Plan B', 0), taskRun('task-a', 'Task A', seconds('2026-10-16T10:30:00Z'))],
  })
  vi.mocked(api.workflowEngine).mockResolvedValue({ engine: 'kas', backend: 'kas', kas_backend: true, kas_workflows: true })
  vi.mocked(api.kasState).mockResolvedValue({ runs: [], approvals: [], revision: 1, recipesRevision: 1 })
  vi.mocked(api.kasRuns).mockResolvedValue({ runs: [...[1, 2, 3, 4, 5, 6, 7].map(finished), live], approvals: [], revision: 1 })
  vi.mocked(api.kasChatRuns).mockResolvedValue({ runs: [], approvals: [], revision: 1 })
})

afterEach(() => {
  localStorage.clear()
  vi.restoreAllMocks()
})

describe('ProjectsPage run rail with workflow runs', () => {
  it("lists the project's live workflow runs and its five newest finished ones among the Task Runner's runs, newest first", async () => {
    // Given: two Task Runner runs (one never started) and a project with a live workflow run and seven finished ones
    renderWithProviders(<ProjectsPage />)
    // When: the rail lists them, the Task Runner's from its own read and the workflow runs from theirs
    await screen.findByRole('button', { name: 'Open project Plan B' })
    await waitFor(() => expect(screen.getAllByTestId('kas-rail-run')).toHaveLength(6), { timeout: CHAINED_READS_TIMEOUT_MS })
    // Then: one list, newest first, the two oldest finished runs left out, the unstarted plan last
    expect(railOrder()).toEqual(['live', 'Open project Task A', 'done-7', 'done-6', 'done-5', 'done-4', 'done-3', 'Open project Plan B'])
    // and each workflow row reads its step count and status word under its title
    const row = screen.getAllByTestId('kas-rail-run').find(el => el.getAttribute('data-workflow-id') === 'live') as HTMLElement
    expect(row).toHaveTextContent('Live run')
    expect(row).toHaveTextContent('1/3 · Running')
    // and the rail ends on the row that opens every workflow run
    expect(screen.getByTestId('kas-rail-all-runs')).toHaveTextContent('All workflow runs')
  })

  it("counts a finished run's steps on its row once its chat's read brings its tree", async () => {
    // Given: a finished run as the project list returns it after a gateway restart, with no tree and no counts
    const listed = kasListedRow({ workflowId: 'listed', name: 'Listed run', slotKey: 'chat-1', endedAt: '2026-10-16T10:50:00Z' })
    const base = kasRow()
    const tree = [base.nodes[0], { ...base.nodes[1], status: 'completed', children: base.nodes[1].children.map(n => ({ ...n, status: 'completed' })) }]
    vi.mocked(api.kasRuns).mockResolvedValue({ runs: [listed], approvals: [], revision: 1 })
    const { queryClient } = renderWithProviders(<ProjectsPage />)
    const row = await screen.findByTestId('kas-rail-run', {}, { timeout: CHAINED_READS_TIMEOUT_MS })
    // When: the rail lists it before its tree is read
    // Then: the row reads its status word alone, and its chat is read
    expect(row).toHaveTextContent('Listed run')
    expect(row).toHaveTextContent(/Completed$/)
    expect(row).not.toHaveTextContent('3/3')
    await waitFor(() => expect(api.kasChatRuns).toHaveBeenCalledWith('chat-1'))
    // When: the revision frame that follows the chat read re-reads the live state, which now holds the run's tree
    vi.mocked(api.kasState).mockResolvedValue({ runs: [{ ...listed, nodes: tree }], approvals: [], revision: 2, recipesRevision: 1 })
    act(() => void queryClient.invalidateQueries({ queryKey: KAS_STATE_KEY }))
    // Then: the row counts the tree's steps
    await waitFor(() => expect(screen.getByTestId('kas-rail-run')).toHaveTextContent('3/3 · Completed'))
  })

  it("opens the Workflows tab on a workflow row's card, selected and scrolled into view", async () => {
    // Given: the rail, with a Task Runner run open in the main panel
    const original = Element.prototype.scrollIntoView
    const scrolled = vi.fn()
    Element.prototype.scrollIntoView = scrolled
    onTestFinished(() => {
      Element.prototype.scrollIntoView = original
    })
    renderWithProviders(<ProjectsPage />)
    fireEvent.click(await screen.findByRole('button', { name: 'Open project Task A' }))
    expect(await screen.findByTestId('project-detail')).toBeInTheDocument()
    await waitFor(() => expect(screen.getAllByTestId('kas-rail-run')).toHaveLength(6), { timeout: CHAINED_READS_TIMEOUT_MS })
    // When: the person clicks the row of a finished workflow run
    const row = screen.getAllByTestId('kas-rail-run').find(el => el.getAttribute('data-workflow-id') === 'done-5') as HTMLElement
    fireEvent.click(row)
    // Then: the Workflows tab shows with that run's card selected and unfolded
    expect(await screen.findByRole('radio', { name: 'Workflows' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.queryByTestId('project-detail')).toBeNull()
    const card = (await screen.findAllByTestId('kas-run-card')).find(el => el.getAttribute('data-workflow-id') === 'done-5') as HTMLElement
    expect(card).toHaveAttribute('data-selected', 'true')
    expect(within(card).getByTestId('kas-run-card-body')).toBeInTheDocument()
    // and the card was scrolled into view, and its rail row is the current one
    expect(scrolled.mock.contexts).toContain(card)
    expect(row).toHaveAttribute('aria-current', 'true')
  })

  it('leads back from the Workflows tab while a plan is generated', async () => {
    // Given: a plan being generated, its banner on the Compose tab and the tab chips held
    sessionStorage.setItem('tr-planning', '1')
    renderWithProviders(<ProjectsPage />)
    expect(await screen.findByText('Analyzing task and building step-by-step plan')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'From Spec' })).toBeDisabled()
    // When: the person clicks a workflow row in the rail meanwhile
    await waitFor(() => expect(screen.getAllByTestId('kas-rail-run')).toHaveLength(6), { timeout: CHAINED_READS_TIMEOUT_MS })
    fireEvent.click(screen.getAllByTestId('kas-rail-run')[0])
    // Then: the Workflows tab shows, and the chips that lead back are enabled
    expect(await screen.findByRole('radio', { name: 'Workflows' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.queryByText('Analyzing task and building step-by-step plan')).toBeNull()
    expect(screen.getByRole('radio', { name: 'Compose' })).toBeEnabled()
    // When: the person goes back to Compose
    fireEvent.click(screen.getByRole('radio', { name: 'Compose' }))
    // Then: the plan's banner and its Cancel show again, and the chips are held again
    expect(screen.getByText('Analyzing task and building step-by-step plan')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Workflows' })).toBeDisabled()
  })

  it('New Task on the Workflows tab opens Compose', async () => {
    // Given: the Workflows tab, opened from the rail's last row
    renderWithProviders(<ProjectsPage />)
    fireEvent.click(await screen.findByTestId('kas-rail-all-runs'))
    expect(screen.getByRole('radio', { name: 'Workflows' })).toHaveAttribute('aria-checked', 'true')
    // When: the person presses New Task
    fireEvent.click(screen.getByRole('button', { name: 'New Task' }))
    // Then: the Compose tab shows its task field
    expect(screen.getByRole('radio', { name: 'Compose' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByRole('textbox', { name: 'Describe your task' })).toBeInTheDocument()
  })

  it('opens the Workflows tab from the rail\'s last row', async () => {
    // Given: the Task Runner on its Compose tab
    renderWithProviders(<ProjectsPage />)
    expect(await screen.findByRole('radio', { name: 'Compose' })).toHaveAttribute('aria-checked', 'true')
    // When: the person clicks "All workflow runs"
    fireEvent.click(await screen.findByTestId('kas-rail-all-runs'))
    // Then: the Workflows tab shows the project's runs
    expect(screen.getByRole('radio', { name: 'Workflows' })).toHaveAttribute('aria-checked', 'true')
    expect(await screen.findByRole('heading', { name: 'Runs in this project' })).toBeInTheDocument()
  })

  it('on the Workflows tab, the last row clears the selected card, opens the whole list and scrolls to it', async () => {
    // Given: the Workflows tab with a finished run's card selected from the rail, Completed folded at five
    const original = Element.prototype.scrollIntoView
    const scrolled = vi.fn()
    Element.prototype.scrollIntoView = scrolled
    onTestFinished(() => {
      Element.prototype.scrollIntoView = original
    })
    renderWithProviders(<ProjectsPage />)
    await waitFor(() => expect(screen.getAllByTestId('kas-rail-run')).toHaveLength(6), { timeout: CHAINED_READS_TIMEOUT_MS })
    fireEvent.click(screen.getAllByTestId('kas-rail-run').find(el => el.getAttribute('data-workflow-id') === 'done-5') as HTMLElement)
    await waitFor(() => expect(screen.getAllByTestId('kas-run-card')).toHaveLength(6))
    expect(screen.getByTestId('kas-show-more')).toHaveTextContent('Show more')
    scrolled.mockClear()
    // When: the person clicks "All workflow runs"
    fireEvent.click(screen.getByTestId('kas-rail-all-runs'))
    // Then: no card is selected, and every run of the project has its card, Completed past its Show more included
    await waitFor(() => expect(screen.getAllByTestId('kas-run-card')).toHaveLength(8))
    expect(screen.getAllByTestId('kas-run-card').filter(el => el.hasAttribute('data-selected'))).toEqual([])
    expect(screen.getByTestId('kas-show-more')).toHaveTextContent('Show less')
    // and the list's heading was scrolled into view
    expect(scrolled.mock.contexts).toContain(screen.getByRole('heading', { name: 'Runs in this project' }))
  })

  it('lists no workflow row and no last row while Kiro Agent does not own workflows', async () => {
    // Given: a gateway whose engine is Crew's
    vi.mocked(api.workflowEngine).mockResolvedValue({ engine: 'crew', backend: 'kiro-cli' })
    renderWithProviders(
      <>
        <ProjectsPage />
        <EngineAnswered />
      </>,
    )
    // When: the rail lists the Task Runner's runs, after the page has the probe's answer
    await screen.findByRole('button', { name: 'Open project Plan B' })
    await screen.findByTestId('engine-answered')
    // Then: only the Task Runner's own rows
    expect(railOrder()).toEqual(['Open project Task A', 'Open project Plan B'])
    expect(screen.queryByTestId('kas-rail-all-runs')).toBeNull()
  })
})
