// The Task Runner's Workflows tab: Kiro Agent's workflows sit in a fourth tab
// after Compose, From Spec and From YAML, and nowhere under the other three.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ProjectsPage from '../pages/ProjectsPage'
import { api, type KasRecipe } from '../api/client'
import { KAS_PROJECT_STORAGE_KEY } from '../components/workflows/kas/KasWorkflowsPanel'
import { useKasWorkflowsEnabled } from '../components/workflows/kas/useKasWorkflows'
import { kasControls, kasRow } from './kasFixtures'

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
    workflowEngine: vi.fn(),
    kasRecipes: vi.fn().mockResolvedValue({ recipes: [] }),
    kasState: vi.fn().mockResolvedValue({ runs: [], approvals: [], revision: 1, recipesRevision: 1 }),
    kasRuns: vi.fn(),
    kasChatRuns: vi.fn().mockResolvedValue({ runs: [], approvals: [], revision: 1 }),
  },
}))

/** Time for a test's first wait on what the reads draw on the Workflows tab: the engine probe answers first, and only then do the project's run and workflow reads start. */
const CHAINED_READS_TIMEOUT_MS = 5000

const modes = () => within(screen.getByRole('radiogroup', { name: 'Planning mode' })).getAllByRole('radio')

/** Drawn once the engine probe has answered, beside the page that reads the
 *  same probe: a case about what the page draws for an answer waits on it, not
 *  on the request, since a Crew answer and a probe in flight draw alike. */
function EngineAnswered() {
  const { loading } = useKasWorkflowsEnabled()
  return loading ? null : <span data-testid="engine-answered" />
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

  it('holds the project, the workflow picker and the runs, without the Agent and Workspace row', async () => {
    // Given: the Task Runner on its Compose tab
    renderWithProviders(<ProjectsPage />)
    expect(await screen.findByRole('textbox', { name: 'Workspace folder' })).toBeInTheDocument()
    // When: the person picks the Workflows tab
    fireEvent.click(await screen.findByTestId('task-runner-workflows-tab'))
    // Then: the tab shows the project's runs under the project field, and no Agent or Workspace row
    expect(await screen.findByRole('heading', { name: 'Runs in this project' })).toBeInTheDocument()
    expect(await screen.findByTestId('kas-run-card', {}, { timeout: CHAINED_READS_TIMEOUT_MS })).toHaveTextContent('docs-pass')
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
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Workflow' })).toBeEnabled(), { timeout: CHAINED_READS_TIMEOUT_MS })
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
})
