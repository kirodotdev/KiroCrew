// The Task Runner's Workflows tab: Kiro Agent's workflows sit in a fourth tab
// after Compose, From Spec and From YAML, and nowhere under the other three.
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ProjectsPage from '../pages/ProjectsPage'
import { NavigationLeaveGuardProvider, useRegisterNavigationLeaveGuard } from '../components/NavigationLeaveGuard'
import { api, type KasRecipe } from '../api/client'
import { KAS_PROJECT_STORAGE_KEY } from '../components/workflows/kas/KasWorkflowsPanel'
import { useKasWorkflowsEnabled } from '../components/workflows/kas/useKasWorkflows'
import { kasControls, kasRow } from './kasFixtures'
import { namedCeiling } from './namedCeiling'

vi.mock('../pages/ProjectDetailPage', () => ({ default: () => <div data-testid="project-detail">Detail</div> }))
vi.mock('../components/AgentSelector', () => ({ default: () => <select data-testid="agent-select" aria-label="agent" /> }))

// The module's constants stay real (the launch form reads KAS_EFFORT_LEVELS); only `api` is mocked.
vi.mock('../api/client', async importOriginal => ({
  ...(await importOriginal<typeof import('../api/client')>()),
  api: {
    taskRunnerStatus: vi.fn().mockResolvedValue({ running: false, available: true, runs: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    refineStatus: vi.fn().mockResolvedValue({ status: 'idle', text: '', error: '' }),
    planTask: vi.fn(),
    executePlan: vi.fn().mockResolvedValue({ ok: true }),
    workflowEngine: vi.fn(),
    kasRecipes: vi.fn().mockResolvedValue({ recipes: [] }),
    kasState: vi.fn().mockResolvedValue({ runs: [], approvals: [], revision: 1, recipesRevision: 1 }),
    kasRuns: vi.fn(),
    kasChatRuns: vi.fn().mockResolvedValue({ runs: [], approvals: [], revision: 1 }),
  },
}))

/** A test's first wait on what the reads draw on the Workflows tab: the engine probe answers first, and only then do the project's run and workflow reads start. */
const chainedReads = () => namedCeiling('CHAINED_READS', 5000)

const modes = () => within(screen.getByRole('radiogroup', { name: 'Planning mode' })).getAllByRole('radio')

/** Drawn once the engine probe has answered, beside the page that reads the
 *  same probe: a case about what the page draws for an answer waits on it, not
 *  on the request, since a Crew answer and a probe in flight draw alike. */
function EngineAnswered() {
  const { loading } = useKasWorkflowsEnabled()
  return loading ? null : <span data-testid="engine-answered" />
}

/** Another page of the dashboard, which asks before its edits go. */
const asked = vi.fn(() => false)
function PageWithEdits() {
  useRegisterNavigationLeaveGuard(asked)
  return null
}

const done = kasRow({
  workflowId: 'wf-done',
  name: 'docs-pass',
  slotKey: 'chat-1',
  status: 'completed',
  endedAt: '2026-10-16T10:04:00Z',
  controls: kasControls({ display: 'completed', primary: null, canStop: false }),
})

const docsPass: KasRecipe = {
  name: 'docs-pass',
  source: '/p/.kiro/workflows/docs-pass.workflow.json',
  description: 'Pass over the docs',
  builtIn: false,
  readOnly: false,
  tier: null,
  inputs: [],
  plan: [],
  stepCount: 1,
  loop: null,
  validationError: null,
  scope: 'workspace',
  group: 'workspace',
  launchable: true,
}

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  localStorage.setItem(KAS_PROJECT_STORAGE_KEY, '/p')
  vi.mocked(api.workflowEngine).mockResolvedValue({ engine: 'kas', backend: 'kas', kas_backend: true, kas_workflows: true })
  vi.mocked(api.kasRecipes).mockResolvedValue({ recipes: [] })
  vi.mocked(api.kasRuns).mockResolvedValue({ runs: [done], approvals: [], revision: 1 })
  // Cases below give these three an answer of their own, and `clearAllMocks` keeps one.
  vi.mocked(api.taskRunnerStatus).mockResolvedValue({ running: false, available: true, runs: [] })
  vi.mocked(api.refineStatus).mockResolvedValue({ status: 'idle', text: '', error: '' })
  vi.mocked(api.planTask).mockReset()
})

afterEach(() => {
  localStorage.clear()
})

describe('ProjectsPage Workflows tab', () => {
  it('adds Workflows as the fourth tab while Kiro Agent owns workflows', async () => {
    // Given: a gateway whose engine is Kiro Agent
    renderWithProviders(<ProjectsPage />)
    // When: the Task Runner renders
    await waitFor(() => expect(modes()).toHaveLength(4))
    // Then: Workflows follows Compose, From Spec and From YAML
    expect(modes().map(m => m.textContent?.trim())).toEqual(['Compose', 'From Spec', 'From YAML', 'Workflows'])
  })

  it("draws the open tab's name in the fill's own text colour in every theme", async () => {
    renderWithProviders(<ProjectsPage />)
    fireEvent.click(await screen.findByRole('radio', { name: 'Workflows' }))
    // Kiro Dark's rule for `.text-accent` outranks a plain utility, and that shade on the
    // accent fill cannot be read, so at the width that fills the tab the colour is important.
    const transcript = readFileSync(resolve(__dirname, '../styles/chat-transcript.css'), 'utf8')
    expect(transcript).toMatch(/\[data-theme="kiro-dark"\] \.text-accent\{/)
    const open = modes().filter(tab => tab.getAttribute('aria-checked') === 'true')
    expect(open.map(tab => tab.textContent?.trim())).toEqual(['Workflows'])
    expect(open[0]).toHaveClass('sm:bg-accent', 'sm:!text-accent-fg')
  })

  it('holds the project, the workflow picker and the runs, without the Agent and Workspace row', async () => {
    // Given: the Task Runner on its Compose tab
    renderWithProviders(<ProjectsPage />)
    expect(await screen.findByRole('textbox', { name: 'Workspace folder' })).toBeInTheDocument()
    // When: the person picks the Workflows tab
    fireEvent.click(await screen.findByTestId('task-runner-workflows-tab'))
    // Then: the tab shows the project's runs under the project field, and no Agent or Workspace row
    expect(await screen.findByRole('heading', { name: 'Runs in this project' })).toBeInTheDocument()
    expect(await screen.findByTestId('kas-run-card', {}, chainedReads())).toHaveTextContent('docs-pass')
    expect(screen.getByRole('textbox', { name: 'Project' })).toHaveValue('/p')
    expect(screen.queryByRole('textbox', { name: 'Workspace folder' })).toBeNull()
    expect(screen.queryByTestId('agent-select')).toBeNull()
  })

  it('draws nothing of the workflows under the Task Runner form on the other tabs', async () => {
    // Given: a gateway whose engine is Kiro Agent
    renderWithProviders(<ProjectsPage />)
    await waitFor(() => expect(modes()).toHaveLength(4))
    for (const name of ['Compose', 'From Spec', 'From YAML']) {
      // When: the person picks one of the Task Runner's own tabs
      fireEvent.click(screen.getByRole('radio', { name }))
      // Then: its form shows with the Workspace row, and no workflow runs
      expect(screen.getByRole('textbox', { name: 'Workspace folder' })).toBeInTheDocument()
      expect(screen.queryByTestId('kas-task-runner-section')).toBeNull()
    }
  })

  it('keeps the picked workflow while the person visits another tab', async () => {
    // Given: the Workflows tab with a workflow picked
    vi.mocked(api.kasRecipes).mockResolvedValue({ recipes: [docsPass] })
    renderWithProviders(<ProjectsPage />)
    fireEvent.click(await screen.findByTestId('task-runner-workflows-tab'))
    // The picker is disabled until the project's recipes are read.
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Workflow' })).toBeEnabled(), chainedReads())
    fireEvent.click(screen.getByRole('combobox', { name: 'Workflow' }))
    fireEvent.click(await screen.findByRole('option', { name: 'docs-pass' }))
    expect(await screen.findByText('Pass over the docs')).toBeInTheDocument()
    // When: the person shows Compose, then comes back to Workflows
    fireEvent.click(screen.getByRole('radio', { name: 'Compose' }))
    expect(screen.queryByText('Pass over the docs')).toBeNull()
    fireEvent.click(screen.getByTestId('task-runner-workflows-tab'))
    // Then: the same workflow is picked, with its launch form
    expect(screen.getByRole('combobox', { name: 'Workflow' })).toHaveTextContent('docs-pass')
    expect(screen.getByText('Pass over the docs')).toBeInTheDocument()
    expect(screen.getByTestId('kas-launch-form')).toBeInTheDocument()
  })

  it('keeps the three tabs, and Compose for a remembered Workflows tab, while Kiro Agent does not own workflows', async () => {
    // Given: a Workflows tab remembered from earlier, on a gateway whose engine is Crew's
    sessionStorage.setItem('tr-mode', 'workflows')
    vi.mocked(api.workflowEngine).mockResolvedValue({ engine: 'crew', backend: 'kiro-cli' })
    renderWithProviders(
      <>
        <ProjectsPage />
        <EngineAnswered />
      </>,
    )
    // When: the page has the probe's answer
    await screen.findByTestId('engine-answered')
    // Then: three tabs, Compose drawn, and nothing read from Kiro Agent
    expect(modes()).toHaveLength(3)
    expect(screen.getByRole('radio', { name: 'Compose' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByRole('textbox', { name: 'Describe your task' })).toBeInTheDocument()
    expect(api.kasRuns).not.toHaveBeenCalled()
    expect(api.kasState).not.toHaveBeenCalled()
  })

  /** A recipe with one input, so its launch form can hold text. */
  const triage: KasRecipe = { ...docsPass, name: 'triage', description: 'Triage one issue', inputs: [{ name: 'issue', type: 'string' }] }
  const plan = { task_id: 't-1', name: 'Tidy the docs', status: 'planned', running: false, tasks: 2, completed: 0, started_at: 1 }

  /** Plans from Compose, then types into a workflow's form while the plan is made. */
  const typeWhilePlanning = async (button: 'Plan' | 'Run') => {
    vi.mocked(api.kasRecipes).mockResolvedValue({ recipes: [triage] })
    let made: (r: { ok: boolean; task_id: string }) => void = () => {}
    vi.mocked(api.planTask).mockReturnValue(new Promise(resolve => { made = resolve }) as never)
    renderWithProviders(
      <NavigationLeaveGuardProvider>
        <ProjectsPage />
      </NavigationLeaveGuardProvider>,
    )
    await waitFor(() => expect(modes()).toHaveLength(4))
    fireEvent.change(screen.getByRole('textbox', { name: 'Describe your task' }), { target: { value: 'tidy the docs' } })
    fireEvent.click(screen.getByRole('button', { name: button }))
    fireEvent.click(await screen.findByTestId('kas-rail-all-runs', {}, chainedReads()))
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Workflow' })).toBeEnabled(), chainedReads())
    fireEvent.click(screen.getByRole('combobox', { name: 'Workflow' }))
    fireEvent.click(await screen.findByRole('option', { name: 'triage' }))
    fireEvent.change(await screen.findByLabelText(/^Issue/), { target: { value: 'login fails on Safari' } })
    vi.mocked(api.taskRunnerStatus).mockResolvedValue({ running: false, available: true, runs: [plan] } as never)
    await act(async () => { made({ ok: true, task_id: 't-1' }) })
    await screen.findByRole('button', { name: 'Open project Tidy the docs' })
  }

  it('leaves a plan that is ready in the rail while a workflow form holds text, and says so', async () => {
    // Given: a plan that is ready while the person types a workflow's input
    await typeWhilePlanning('Plan')
    // Then: nothing takes the form's place or asks about it, and a notice names the plan
    expect(await screen.findByTestId('projects-status-notice')).toHaveTextContent("“Tidy the docs” is planned. Open it from the list when you're ready.")
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.queryByTestId('project-detail')).toBeNull()
    expect(screen.getByLabelText(/^Issue/)).toHaveValue('login fails on Safari')
    expect(api.executePlan).not.toHaveBeenCalled()
    // When: they open it from the rail, giving the text up
    fireEvent.click(screen.getByRole('button', { name: 'Open project Tidy the docs' }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Discard changes' }))
    // Then: it opens as a plan, and nothing has started it
    expect(await screen.findByTestId('project-detail')).toBeInTheDocument()
    expect(api.executePlan).not.toHaveBeenCalled()
  })

  it('starts a Run whose plan is ready while a workflow form holds text, and keeps the form', async () => {
    await typeWhilePlanning('Run')
    await waitFor(() => expect(api.executePlan).toHaveBeenCalledWith('t-1', expect.anything(), false))
    expect(api.executePlan).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(screen.getByLabelText(/^Issue/)).toHaveValue('login fails on Safari')
  })

  it('does not start a run later whose start link the person turned down for the text in a workflow form', async () => {
    // Given: a workflow form that holds text, and a link that opens a plan and starts it
    vi.mocked(api.kasRecipes).mockResolvedValue({ recipes: [triage] })
    vi.mocked(api.taskRunnerStatus).mockResolvedValue({ running: false, available: true, runs: [plan] } as never)
    renderWithProviders(
      <NavigationLeaveGuardProvider>
        <Link to="/projects?applied=t-1&autoRun=true">start it</Link>
        <ProjectsPage />
      </NavigationLeaveGuardProvider>,
    )
    fireEvent.click(await screen.findByTestId('kas-rail-all-runs', {}, chainedReads()))
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Workflow' })).toBeEnabled(), chainedReads())
    fireEvent.click(screen.getByRole('combobox', { name: 'Workflow' }))
    fireEvent.click(await screen.findByRole('option', { name: 'triage' }))
    fireEvent.change(await screen.findByLabelText(/^Issue/), { target: { value: 'login fails on Safari' } })
    // When: they keep the text, and open the plan from the rail after that
    fireEvent.click(screen.getByRole('link', { name: 'start it' }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    fireEvent.click(screen.getByRole('button', { name: 'Open project Tidy the docs' }))
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Discard changes' }))
    // Then: it opens, and is not started
    expect(await screen.findByTestId('project-detail')).toBeInTheDocument()
    await act(async () => {})
    expect(api.executePlan).not.toHaveBeenCalled()
  })

  it("keeps Compose's edited spec and workspace folder when a launch takes the person to its chat", async () => {
    // Given: a refined spec and a workspace folder the person changed
    vi.mocked(api.refineStatus).mockResolvedValue({ status: 'idle', text: 'REFINED', error: '' } as never)
    const first = renderWithProviders(<ProjectsPage />)
    fireEvent.change(await screen.findByLabelText('Refined spec'), { target: { value: 'REFINED, and add tests' } })
    fireEvent.change(screen.getByRole('textbox', { name: 'Workspace folder' }), { target: { value: '/p/sub' } })
    // When: the page is left, as a launch that opens its chat does, and opened again
    first.unmount()
    const second = renderWithProviders(<ProjectsPage />)
    // Then: both are as the person left them
    await waitFor(() => expect(screen.getByLabelText('Refined spec')).toHaveValue('REFINED, and add tests'))
    expect(screen.getByRole('textbox', { name: 'Workspace folder' })).toHaveValue('/p/sub')
    // and a later refine's text is not covered by the old edits
    second.unmount()
    vi.mocked(api.refineStatus).mockResolvedValue({ status: 'idle', text: 'A NEW SPEC', error: '' } as never)
    renderWithProviders(<ProjectsPage />)
    await waitFor(() => expect(screen.getByLabelText('Refined spec')).toHaveValue('A NEW SPEC'))
  })

  it('keeps the refined spec open when the person empties it to write it again', async () => {
    // Given: a refined spec
    vi.mocked(api.refineStatus).mockResolvedValue({ status: 'idle', text: 'REFINED', error: '' } as never)
    const first = renderWithProviders(<ProjectsPage />)
    const spec = await screen.findByLabelText('Refined spec')
    // When: they delete all of it
    fireEvent.change(spec, { target: { value: '' } })
    // Then: the box and Discard stay, and an empty spec cannot be planned or run
    expect(screen.getByLabelText('Refined spec')).toHaveValue('')
    expect(screen.getByRole('button', { name: 'Plan from Spec' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Discard' })).toBeEnabled()
    // and the box is there on the way back, ready for the new text
    first.unmount()
    renderWithProviders(<ProjectsPage />)
    fireEvent.change(await screen.findByLabelText('Refined spec'), { target: { value: 'MINE' } })
    expect(screen.getByRole('button', { name: 'Plan from Spec' })).toBeEnabled()
    // Discard closes it
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }))
    expect(screen.queryByLabelText('Refined spec')).toBeNull()
  })

  it('asks nothing of the page the person is on when a plan is ready after they left', async () => {
    // Given: a plan being made, and the person on another page with edits of its own
    let made: (r: { ok: boolean; task_id: string }) => void = () => {}
    vi.mocked(api.planTask).mockReturnValue(new Promise(resolve => { made = resolve }) as never)
    const app = (page: ReactNode) => <NavigationLeaveGuardProvider>{page}</NavigationLeaveGuardProvider>
    const view = renderWithProviders(app(<ProjectsPage />))
    fireEvent.change(await screen.findByRole('textbox', { name: 'Describe your task' }), { target: { value: 'tidy the docs' } })
    fireEvent.click(screen.getByRole('button', { name: 'Plan' }))
    await waitFor(() => expect(api.planTask).toHaveBeenCalled())
    view.rerender(app(<PageWithEdits />))
    // When: the plan is ready
    vi.mocked(api.taskRunnerStatus).mockClear()
    vi.mocked(api.taskRunnerStatus).mockResolvedValue({ running: false, available: true, runs: [plan] } as never)
    await act(async () => { made({ ok: true, task_id: 't-1' }) })
    await waitFor(() => expect(api.taskRunnerStatus).toHaveBeenCalled())
    await act(async () => {})
    // Then: no question about the edits
    expect(asked).not.toHaveBeenCalled()
  })
})
